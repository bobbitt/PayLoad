import uuid

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST
from django.forms import formset_factory

from . import audit, services
from .decorators import role_required
from .forms import EntryForm, PauseForm, StartForm, StopForm, keep_same_second
from .models import Role, TimeEntry
from .services import EntryError, OperationError

TRACKERS = (Role.ADMIN, Role.USER)
PauseFormSet = formset_factory(PauseForm, extra=2)

# Documented sort rule for "Recent time entries": most recently modified first (stopping, editing, pausing and
# submitting all update `modified`); ties are broken by highest entry id.
RECENT_ORDER = ("-modified", "-id")


def _row(entry, now):
    metrics, _ = services.entry_metrics(entry, now)
    return {"entry": entry, "m": metrics}


def main(request):
    user, now = request.user, timezone.now()
    auditor = user.role == Role.AUDITOR
    scope = TimeEntry.objects.all() if auditor else TimeEntry.objects.filter(user=user)
    open_entry = None if auditor else services.get_open_entry(user)
    try:
        limit = max(5, min(int(request.GET.get("limit", 5)), 200))
    except ValueError:
        limit = 5
    recent_qs = scope.exclude(pk=open_entry.pk) if open_entry else scope
    recent = list(recent_qs.select_related("user", "client", "project", "task").prefetch_related("pauses")
                  .order_by(*RECENT_ORDER)[:limit + 1])
    has_more = len(recent) > limit
    ctx = {
        "rows": [_row(e, now) for e in recent[:limit]],
        "has_more": has_more, "next_limit": limit + 10,
        "auditor": auditor,
        "unsubmitted": None if auditor else scope.filter(submitted=False, status=TimeEntry.Status.STOPPED).count(),
        "open": open_entry, "token": uuid.uuid4().hex,
    }
    if open_entry:
        ctx["m"] = services.entry_metrics(open_entry, now)[0]
        ctx["pauses"] = list(open_entry.pauses.all())
    return render(request, "core/main.html", ctx)


@role_required(*TRACKERS)
def start(request):
    user = request.user
    defaults = services.default_selection(user)
    complete = len(defaults) == 3
    if request.method == "POST":
        token = (request.POST.get("token") or "")[:64] or None
        if not request.POST.get("client") and complete:  # one-tap start using the most recent selections
            picks = defaults
        else:
            form = StartForm(request.POST)
            if not form.is_valid():
                return render(request, "core/form_page.html", {"form": form, "title": "Log new time entry",
                                                               "submit": "Start", "icon": "start", "token": token})
            picks = form.cleaned_data
        try:
            entry, created = services.start_entry(user, picks["client"], picks["project"], picks["task"], token)
        except OperationError as exc:
            messages.error(request, str(exc))
            return redirect("main")
        if created:
            audit.log("time_entry.created", request=request, object_type="time_entry", object_id=entry.pk,
                      detail={"via": "timer"})
            messages.success(request, "Timer started.")
        return redirect("main")
    if services.get_open_entry(user):
        messages.error(request, "You already have a running time entry.")
        return redirect("main")
    form = StartForm(initial={k: v.pk for k, v in defaults.items()})
    return render(request, "core/form_page.html", {"form": form, "title": "Log new time entry", "submit": "Start",
                                                   "icon": "start", "token": uuid.uuid4().hex})


def _entry_for_write(request, pk):
    """Owner or Administrator only; Auditors are read-only."""
    entry = get_object_or_404(TimeEntry.objects.select_related("user", "client", "project", "task"), pk=pk)
    if request.user.role == Role.ADMIN or (request.user.role == Role.USER and entry.user_id == request.user.pk):
        return entry
    if entry.user_id != request.user.pk and request.user.role == Role.USER:
        raise Http404  # do not reveal other users' entry ids
    raise PermissionDenied


def _pause_initial(entry):
    return [{"id": p.pk, "start": p.start, "end": p.end} for p in entry.pauses.all()] if entry else []


@role_required(*TRACKERS)
def entry_edit(request, pk=None):
    entry = _entry_for_write(request, pk) if pk else TimeEntry(user=request.user)
    creating = pk is None
    form = EntryForm(request.POST or None, instance=entry, actor=request.user)
    pauses = PauseFormSet(request.POST or None, initial=_pause_initial(entry) if not creating else None, prefix="pauses")
    if request.method == "POST" and form.is_valid() and pauses.is_valid():
        rows = []
        stored = {p.pk: p for p in entry.pauses.all()} if not creating else {}
        for f in pauses:
            cd = f.cleaned_data
            if cd:
                old = stored.get(cd.get("id"))
                rows.append({"id": cd.get("id"),
                             "start": keep_same_second(cd["start"], old.start if old else None),
                             "end": keep_same_second(cd.get("end"), old.end if old else None),
                             "delete": cd.get("delete", False)})
        cleaned = dict(form.cleaned_data)
        try:
            saved, changed = services.save_entry(entry, cleaned, rows, request.user)
        except EntryError as exc:
            for msg in exc.messages:
                form.add_error(None, msg)
        else:
            if creating:
                audit.log("time_entry.created", request=request, object_type="time_entry", object_id=saved.pk,
                          detail={"via": "manual"})
            elif changed:
                audit.log("time_entry.updated", request=request, object_type="time_entry", object_id=saved.pk,
                          detail={"fields": changed, "owner": saved.user.username})
                if "submitted" in changed:
                    audit.log("time_entry.submitted_changed", request=request, object_type="time_entry",
                              object_id=saved.pk, detail={"submitted": saved.submitted})
                if "rate" in changed:
                    audit.log("time_entry.rate_corrected", request=request, object_type="time_entry",
                              object_id=saved.pk, detail={"rate": str(saved.rate)})
            messages.success(request, "Time entry saved.")
            return redirect("main")
    elif request.method == "POST":
        messages.error(request, "Please correct the highlighted problems.")
    return render(request, "core/entry_form.html", {"form": form, "pauses": pauses, "entry": None if creating else entry,
                                                    "title": "Add past time entry" if creating else "Edit time entry"})


def _transition(request, pk, func, verb):
    entry = _entry_for_write(request, pk)
    try:
        func(entry.pk, None)
    except OperationError as exc:
        messages.error(request, str(exc))
    else:
        audit.log("time_entry.updated", request=request, object_type="time_entry", object_id=entry.pk,
                  detail={"action": verb, "owner": entry.user.username})
        messages.success(request, f"Time entry {verb}.")
    return redirect("main")


@require_POST
@role_required(*TRACKERS)
def pause(request, pk):
    return _transition(request, pk, services.pause_entry, "paused")


@require_POST
@role_required(*TRACKERS)
def resume(request, pk):
    return _transition(request, pk, services.resume_entry, "resumed")


@role_required(*TRACKERS)
def stop(request, pk):
    entry = _entry_for_write(request, pk)
    if not entry.is_open:
        messages.error(request, "This time entry is already stopped.")
        return redirect("main")
    form = StopForm(request.POST or None, initial={"end": timezone.now()})
    if request.method == "POST" and form.is_valid():
        try:
            services.stop_entry(entry.pk, None, form.cleaned_data["end"])
        except OperationError as exc:
            form.add_error(None, str(exc))
        else:
            audit.log("time_entry.updated", request=request, object_type="time_entry", object_id=entry.pk,
                      detail={"action": "stopped", "owner": entry.user.username})
            messages.success(request, "Time entry stopped.")
            return redirect("main")
    return render(request, "core/form_page.html", {"form": form, "title": "Stop time entry", "submit": "Stop",
                                                   "icon": "stop", "danger": True,
                                                   "help": "The current time is the default end time. Adjust it if you stopped working earlier."})


@require_POST
@role_required(*TRACKERS)
def delete(request, pk):
    entry = _entry_for_write(request, pk)
    audit.log("time_entry.deleted", request=request, object_type="time_entry", object_id=entry.pk,
              detail={"owner": entry.user.username, "start": entry.start.isoformat(),
                      "client": entry.client.name, "project": entry.project.name, "task": entry.task.name,
                      "rate": str(entry.rate)})
    entry.delete()
    messages.success(request, "Time entry deleted.")
    return redirect("main")


@require_POST
@role_required(*TRACKERS)
def toggle_submitted(request, pk):
    entry = _entry_for_write(request, pk)
    if entry.is_open:
        messages.error(request, "Stop the time entry before submitting it.")
        return redirect("main")
    entry.submitted = not entry.submitted
    entry.save()
    audit.log("time_entry.submitted_changed", request=request, object_type="time_entry", object_id=entry.pk,
              detail={"submitted": entry.submitted, "owner": entry.user.username})
    return redirect("main")


@require_GET
@role_required(*TRACKERS)
def api_current(request):
    """Authoritative server-side figures used to re-sync the browser's live timer."""
    entry = services.get_open_entry(request.user)
    if not entry:
        return JsonResponse({"status": "none"})
    m, _ = services.entry_metrics(entry)
    return JsonResponse({"status": entry.status, "id": entry.pk, "elapsed": m.elapsed.total_seconds(),
                         "paused": m.paused.total_seconds(), "rate": str(entry.rate)})
