from django.contrib import messages
from django.forms import modelform_factory
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import accounts, audit
from .decorators import role_required
from .forms import ReferenceForm, UserForm
from .models import Client, Project, Role, Task, User
from .services import OperationError

ADMIN = (Role.ADMIN,)
REFS = {
    "clients": (Client, "Clients", "client", ["name"]),
    "projects": (Project, "Projects", "project", ["name"]),
    "tasks": (Task, "Tasks", "task", ["name", "hourly_rate"]),
}


def _ref(kind):
    if kind not in REFS:
        raise Http404
    model, label, icon, fields = REFS[kind]
    return model, label, icon, modelform_factory(model, form=ReferenceForm, fields=fields)


@role_required(*ADMIN)
def index(request):
    return redirect("manage_ref", kind="clients")


@role_required(*ADMIN)
def ref_list(request, kind):
    model, label, icon, Form = _ref(kind)
    form = Form(request.POST or None)
    if request.method == "POST" and form.is_valid():
        obj = form.save()
        audit.log(f"{model.__name__.lower()}.created", request=request, object_type=model.__name__.lower(),
                  object_id=obj.pk, detail={"name": obj.name, **({"rate": str(obj.hourly_rate)} if kind == "tasks" else {})})
        messages.success(request, f"{obj.name} added.")
        return redirect("manage_ref", kind=kind)
    return render(request, "core/manage_ref.html", {"kind": kind, "label": label, "icon": icon, "form": form,
                                                    "items": model.objects.all()})


@role_required(*ADMIN)
def ref_edit(request, kind, pk):
    model, label, icon, Form = _ref(kind)
    obj = get_object_or_404(model, pk=pk)
    old_rate = getattr(obj, "hourly_rate", None)
    old_name = obj.name
    form = Form(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        obj = form.save()
        name = model.__name__.lower()
        audit.log(f"{name}.updated", request=request, object_type=name, object_id=obj.pk,
                  detail={"old_name": old_name, "name": obj.name})
        if kind == "tasks" and old_rate != obj.hourly_rate:
            audit.log("task.rate_changed", request=request, object_type="task", object_id=obj.pk,
                      detail={"old_rate": str(old_rate), "new_rate": str(obj.hourly_rate)})
        messages.success(request, "Saved. Existing time entries keep their historical rate." if kind == "tasks" else "Saved.")
        return redirect("manage_ref", kind=kind)
    return render(request, "core/form_page.html", {"form": form, "title": f"Edit {obj.name}", "submit": "Save",
                                                   "icon": icon, "cancel": ("manage_ref", kind)})


@require_POST
@role_required(*ADMIN)
def ref_toggle(request, kind, pk):
    model, label, icon, _form = _ref(kind)
    obj = get_object_or_404(model, pk=pk)
    obj.is_active = not obj.is_active
    obj.save()
    name = model.__name__.lower()
    audit.log(f"{name}.{'reactivated' if obj.is_active else 'deactivated'}", request=request, object_type=name,
              object_id=obj.pk, detail={"name": obj.name})
    messages.success(request, f"{obj.name} {'reactivated' if obj.is_active else 'deactivated'}.")
    return redirect("manage_ref", kind=kind)


@role_required(*ADMIN)
def users(request):
    return render(request, "core/manage_users.html", {"items": User.objects.order_by("username")})


@role_required(*ADMIN)
def user_edit(request, pk=None):
    target = get_object_or_404(User, pk=pk) if pk else None
    original = User.objects.get(pk=target.pk) if target else None  # the form mutates `target` while validating
    old_role = original.role if original else None
    form = UserForm(request.POST or None, instance=target)
    if request.method == "POST" and form.is_valid():
        try:
            if target:
                accounts.ensure_admin_remains(original, new_role=form.cleaned_data["role"])
        except OperationError as exc:
            form.add_error("role", str(exc))
        else:
            user = form.save(commit=False)
            invited = target is None
            if invited:
                user.set_unusable_password()  # the user chooses their own password via the emailed link
            user.save()
            if invited:
                audit.log("user.created", request=request, object_type="user", object_id=user.pk,
                          detail={"username": user.username, "role": user.role})
                accounts.send_token_email(user, accounts.issue_token(user, "invite"), invite=True)
                messages.success(request, f"User created. An email was sent to {user.email} to set their password.")
            else:
                audit.log("user.updated", request=request, object_type="user", object_id=user.pk,
                          detail={"username": user.username, "changed": form.changed_data})
                if old_role != user.role:
                    audit.log("user.role_changed", request=request, object_type="user", object_id=user.pk,
                              detail={"old": old_role, "new": user.role})
                messages.success(request, "User saved.")
            return redirect("manage_users")
    return render(request, "core/form_page.html", {
        "form": form, "title": f"Edit {target.username}" if target else "New user",
        "submit": "Save" if target else "Create and email invitation", "icon": "admin",
        "cancel": ("manage_users",), "autotz": target is None})


@require_POST
@role_required(*ADMIN)
def user_toggle(request, pk):
    target = get_object_or_404(User, pk=pk)
    new_active = not target.is_active
    try:
        accounts.ensure_admin_remains(target, new_active=new_active)
    except OperationError as exc:
        messages.error(request, str(exc))
        return redirect("manage_users")
    target.is_active = new_active
    target.save()
    if not new_active:
        accounts.invalidate_sessions(target)
    audit.log("user.reactivated" if new_active else "user.deactivated", request=request, object_type="user",
              object_id=target.pk, detail={"username": target.username})
    messages.success(request, f"{target.username} {'reactivated' if new_active else 'deactivated'}.")
    return redirect("manage_users")


@require_POST
@role_required(*ADMIN)
def user_force_reset(request, pk):
    target = get_object_or_404(User, pk=pk)
    if not target.is_active:
        messages.error(request, "Reactivate the account first.")
        return redirect("manage_users")
    target.set_unusable_password()  # old password stops working immediately
    target.save()
    accounts.invalidate_sessions(target)
    accounts.send_token_email(target, accounts.issue_token(target, "reset"))
    audit.log("auth.reset_forced", request=request, object_type="user", object_id=target.pk,
              detail={"username": target.username})
    messages.success(request, f"{target.username} was signed out and emailed a password-reset link.")
    return redirect("manage_users")
