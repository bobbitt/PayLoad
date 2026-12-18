"""Business logic: billing maths, time-entry state machine, validation, reporting.

All timestamps are timezone-aware UTC datetimes. Elapsed/paused time is computed from persisted timestamps
(never from a browser clock). Money is Decimal; only the *displayed/exported* value is rounded to cents.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from .models import Client, PauseInterval, Project, Task, TimeEntry

ZERO = timedelta(0)
CENT = Decimal("0.01")
MICROS_PER_HOUR = Decimal(3_600_000_000)
FUTURE_TOLERANCE = timedelta(minutes=5)


class OperationError(Exception):
    """A user-correctable problem with a requested operation."""


class EntryError(Exception):
    def __init__(self, messages):
        self.messages = list(messages)
        super().__init__("; ".join(self.messages))


# ------------------------------------------------------------------ maths
def money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def _micros(td):
    return td // timedelta(microseconds=1)


@dataclass
class Metrics:
    elapsed: timedelta = ZERO
    paused: timedelta = ZERO
    billable: timedelta = ZERO
    value: Decimal = Decimal(0)  # unrounded

    @property
    def value_rounded(self):
        return money(self.value)


def _clip(start, end, lo, hi):
    if lo is not None and start < lo:
        start = lo
    if hi is not None and end > hi:
        end = hi
    return (start, end) if end > start else None


def compute_metrics(start, end, pauses, rate, now=None, window=None):
    """Return (Metrics, clipped_pause_list).

    `end=None` means still open (now is the provisional end); an open pause (end=None) runs to the entry end/now.
    `window=(lo, hi)` prorates the entry and its pauses to a reporting period.
    """
    now = now or timezone.now()
    stop = end if end is not None else now
    lo, hi = window if window else (None, None)
    span = _clip(start, stop, lo, hi)
    if span is None:
        return Metrics(), []
    s, e = span
    paused, clipped = ZERO, []
    for p_start, p_end in pauses:
        piece = _clip(p_start, p_end if p_end is not None else stop, s, e)
        if piece:
            clipped.append(piece)
            paused += piece[1] - piece[0]
    paused = min(paused, e - s)
    billable = (e - s) - paused
    value = Decimal(rate) * Decimal(_micros(billable)) / MICROS_PER_HOUR
    return Metrics(e - s, paused, billable, value), sorted(clipped)


def entry_metrics(entry, now=None, window=None):
    pauses = [(p.start, p.end) for p in entry.pauses.all()]
    return compute_metrics(entry.start, entry.end, pauses, entry.rate, now, window)


# ------------------------------------------------------------- validation
def validate_times(start, end, pauses, status, now=None):
    """pauses: iterable of (start, end-or-None). Raises EntryError listing every problem."""
    now = now or timezone.now()
    errors = []
    if start is None:
        raise EntryError(["Start date/time is required."])
    if end is not None:
        if end < start:
            errors.append("End date/time cannot be earlier than the start date/time.")
        if end > now + FUTURE_TOLERANCE:
            errors.append("End date/time cannot be in the future.")
    open_count = 0
    spans = []
    for p_start, p_end in pauses:
        if p_start is None:
            errors.append("Every pause needs a start date/time.")
            continue
        if p_end is None:
            open_count += 1
        elif p_end < p_start:
            errors.append("A pause cannot end before it starts.")
        if p_start < start:
            errors.append("A pause cannot start before the time entry starts.")
        if end is not None and ((p_end or p_start) > end):
            errors.append("A pause cannot extend past the end of the time entry.")
        spans.append((p_start, p_end))
    if open_count > 1:
        errors.append("Only one pause can be open (without an end) at a time.")
    if status == TimeEntry.Status.STOPPED and open_count:
        errors.append("A stopped time entry cannot have an open pause.")
    spans.sort(key=lambda p: p[0])
    for (a_start, a_end), (b_start, _b_end) in zip(spans, spans[1:]):
        if a_end is None or b_start < a_end:
            errors.append("Pauses cannot overlap.")
            break
    if errors:
        raise EntryError(dict.fromkeys(errors))  # de-duplicated, order kept


# ------------------------------------------------------ state transitions
def get_open_entry(user):
    return TimeEntry.objects.filter(user=user, status__in=TimeEntry.OPEN).first()


def default_selection(user):
    """Client/Project/Task of the user's most recent entry, limited to ones that are still active."""
    last = (TimeEntry.objects.filter(user=user).select_related("client", "project", "task")
            .order_by("-start", "-id").first())
    if not last:
        return {}
    picks = {"client": last.client, "project": last.project, "task": last.task}
    return {k: v for k, v in picks.items() if v.is_active}


def start_entry(user, client, project, task, token=None, now=None):
    """Returns (entry, created). Safe against double clicks: same token returns the existing entry."""
    now = now or timezone.now()
    if token:
        existing = TimeEntry.objects.filter(request_token=token, user=user).first()
        if existing:
            return existing, False
    for label, ref in (("client", client), ("project", project), ("task", task)):
        if ref is None or not ref.is_active:
            raise OperationError(f"Please choose an active {label}.")
    try:
        with transaction.atomic():
            entry = TimeEntry.objects.create(user=user, client=client, project=project, task=task, start=now,
                                             rate=task.hourly_rate, status=TimeEntry.Status.ACTIVE,
                                             request_token=token or None)
    except IntegrityError:
        existing = TimeEntry.objects.filter(request_token=token, user=user).first() if token else None
        if existing:
            return existing, False
        raise OperationError("You already have a running time entry. Stop it before starting a new one.")
    return entry, True


def _locked(pk, user=None):
    qs = TimeEntry.objects.select_for_update()
    if user is not None:
        qs = qs.filter(user=user)
    return qs.get(pk=pk)


def pause_entry(pk, user=None, now=None):
    now = now or timezone.now()
    with transaction.atomic():
        entry = _locked(pk, user)
        if entry.status != TimeEntry.Status.ACTIVE:
            raise OperationError("Only a running time entry can be paused.")
        PauseInterval.objects.create(entry=entry, start=max(now, entry.start))
        entry.status = TimeEntry.Status.PAUSED
        entry.save()
    return entry


def resume_entry(pk, user=None, now=None):
    now = now or timezone.now()
    with transaction.atomic():
        entry = _locked(pk, user)
        if entry.status != TimeEntry.Status.PAUSED:
            raise OperationError("Only a paused time entry can be resumed.")
        pause = entry.pauses.select_for_update().filter(end__isnull=True).first()
        if pause is None:
            raise OperationError("This entry has no open pause to resume.")
        pause.end = max(now, pause.start)
        pause.save()
        entry.status = TimeEntry.Status.ACTIVE
        entry.save()
    return entry


def stop_entry(pk, user=None, end=None, now=None):
    now = now or timezone.now()
    end = end or now
    with transaction.atomic():
        entry = _locked(pk, user)
        if entry.status == TimeEntry.Status.STOPPED:
            raise OperationError("This time entry is already stopped.")
        pauses = list(entry.pauses.select_for_update())
        open_pause = next((p for p in pauses if p.end is None), None)
        problems = []
        if end < entry.start:
            problems.append("The end time cannot be before the start time.")
        if end > now + FUTURE_TOLERANCE:
            problems.append("The end time cannot be in the future.")
        for p in pauses:
            if (p.end or p.start) > end:
                problems.append("The end time cannot be before a recorded pause. Edit the pauses first.")
                break
        if problems:
            raise OperationError(" ".join(problems))
        if open_pause:
            open_pause.end = end
            open_pause.save()
        entry.end = end
        entry.status = TimeEntry.Status.STOPPED
        entry.save()
    return entry


# ----------------------------------------------------------- edit / create
def save_entry(entry, cleaned, pause_rows, actor, now=None):
    """Create or update an entry plus its pauses atomically.

    cleaned: start, end, client, project, task, notes, submitted, rate(optional; admins only)
    pause_rows: [{"id": int|None, "start": dt, "end": dt|None, "delete": bool}]
    Returns the list of changed field names (for the audit log).
    """
    now = now or timezone.now()
    creating = entry.pk is None
    with transaction.atomic():
        if not creating:
            entry = _locked(entry.pk)
        existing = {p.pk: p for p in entry.pauses.select_for_update()} if not creating else {}
        keep, final = [], []
        for row in pause_rows:
            pid = row.get("id")
            if pid and pid not in existing:
                raise EntryError(["Unknown pause interval."])
            if row.get("delete"):
                continue
            keep.append(row)
            final.append((row["start"], row.get("end")))
        status = TimeEntry.Status.STOPPED if creating else entry.status
        end = cleaned.get("end") if status == TimeEntry.Status.STOPPED else None
        if status == TimeEntry.Status.STOPPED and end is None:
            raise EntryError(["End date/time is required for a stopped entry."])
        validate_times(cleaned["start"], end, final, status, now)

        changed = []
        original_task = entry.task_id
        original_rate = entry.rate
        for field in ("start", "client", "project", "task", "notes", "submitted"):
            if creating or getattr(entry, field) != cleaned[field]:
                changed.append(field)
            setattr(entry, field, cleaned[field])
        if status == TimeEntry.Status.STOPPED and (creating or entry.end != end):
            changed.append("end")
        entry.end = end
        # Historical rate rules: explicit admin correction wins; otherwise a changed task brings its current rate.
        if creating:
            entry.user = actor if not entry.user_id else entry.user
            entry.rate = cleaned.get("rate") if cleaned.get("rate") is not None else entry.task.hourly_rate
        elif cleaned.get("rate") is not None and cleaned["rate"] != original_rate:
            entry.rate = cleaned["rate"]
        elif entry.task_id != original_task:
            entry.rate = entry.task.hourly_rate
        if entry.rate != original_rate and not creating:
            changed.append("rate")
        entry.status = status
        entry.save()

        for pid, pause in existing.items():
            if not any(r.get("id") == pid for r in keep):
                pause.delete()
        # closed pauses first so the one-open-pause unique marker is never violated mid-save
        for row in sorted(keep, key=lambda r: r.get("end") is None):
            pause = existing.get(row.get("id")) or PauseInterval(entry=entry)
            if (pause.pk is None) or pause.start != row["start"] or pause.end != row.get("end"):
                pause.start, pause.end = row["start"], row.get("end")
                pause.save()
                if "pauses" not in changed:
                    changed.append("pauses")
        if len(existing) != len([r for r in keep if r.get("id")]) and "pauses" not in changed:
            changed.append("pauses")
        if entry.status != TimeEntry.Status.STOPPED:  # derive state from the pauses
            entry.status = (TimeEntry.Status.PAUSED if entry.pauses.filter(end__isnull=True).exists()
                            else TimeEntry.Status.ACTIVE)
            entry.save()
    return entry, changed


# --------------------------------------------------------------- reporting
@dataclass
class Totals:
    elapsed: timedelta = ZERO
    paused: timedelta = ZERO
    billable: timedelta = ZERO
    value: Decimal = Decimal(0)

    def add(self, m):
        self.elapsed += m.elapsed
        self.paused += m.paused
        self.billable += m.billable
        self.value += m.value

    @property
    def value_rounded(self):
        return money(self.value)


@dataclass
class ReportRow:
    entry: TimeEntry
    metrics: Metrics
    pauses: list


@dataclass
class Report:
    rows: list = field(default_factory=list)
    totals: Totals = field(default_factory=Totals)
    by_client: dict = field(default_factory=dict)
    by_project: dict = field(default_factory=dict)
    by_task: dict = field(default_factory=dict)


def build_report(start, end, clients=(), projects=(), tasks=(), submitted="both", user=None, now=None):
    """Entries overlapping [start, end]; time and pauses are prorated to the window; value uses each entry's own rate.
    Empty clients/projects/tasks lists mean "no restriction"."""
    now = now or timezone.now()
    qs = (TimeEntry.objects.select_related("user", "client", "project", "task").prefetch_related("pauses")
          .filter(start__lt=end).filter(Q(end__isnull=True) | Q(end__gt=start)))
    if user is not None:
        qs = qs.filter(user=user)
    if clients:
        qs = qs.filter(client__in=clients)
    if projects:
        qs = qs.filter(project__in=projects)
    if tasks:
        qs = qs.filter(task__in=tasks)
    if submitted == "yes":
        qs = qs.filter(submitted=True)
    elif submitted == "no":
        qs = qs.filter(submitted=False)
    report = Report()
    for entry in qs.order_by("start", "id"):
        metrics, pauses = entry_metrics(entry, now, (start, end))
        if metrics.elapsed <= ZERO:
            continue
        report.rows.append(ReportRow(entry, metrics, pauses))
        report.totals.add(metrics)
        for bucket, key in ((report.by_client, entry.client.name), (report.by_project, entry.project.name),
                            (report.by_task, entry.task.name)):
            bucket.setdefault(key, Totals()).add(metrics)
    for name in ("by_client", "by_project", "by_task"):
        setattr(report, name, dict(sorted(getattr(report, name).items(), key=lambda kv: kv[0].lower())))
    return report
