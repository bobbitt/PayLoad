from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q


class Role(models.TextChoices):
    ADMIN = "admin", "Administrator"
    USER = "user", "Normal User"
    AUDITOR = "auditor", "Auditor"


class User(AbstractUser):
    email = models.EmailField("email address", unique=True)
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.USER)
    timezone = models.CharField(max_length=64, default=settings.DISPLAY_TIMEZONE)
    # AbstractUser supplies username (unique), password (Argon2id hash), is_active,
    # date_joined (account creation) and last_login (last successful login).

    REQUIRED_FIELDS = ["email"]

    def save(self, *args, **kwargs):
        if self.email:
            self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    @property
    def is_admin(self):
        return self.role == Role.ADMIN

    @property
    def is_auditor(self):
        return self.role == Role.AUDITOR

    @property
    def can_track_time(self):
        return self.role in (Role.ADMIN, Role.USER)


class NamedReference(models.Model):
    name = models.CharField(max_length=120, unique=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        abstract = True
        ordering = ["name"]

    def __str__(self):
        return self.name


class Client(NamedReference):
    pass


class Project(NamedReference):
    pass


class Task(NamedReference):
    hourly_rate = models.DecimalField(
        "Hourly rate (CAD $)", max_digits=10, decimal_places=2, default=0,
        validators=[MinValueValidator(0)],
    )

    class Meta(NamedReference.Meta):
        constraints = [models.CheckConstraint(condition=Q(hourly_rate__gte=0), name="task_rate_non_negative")]


class TimeEntry(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        STOPPED = "stopped", "Stopped"

    OPEN = (Status.ACTIVE, Status.PAUSED)

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="entries")
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="entries")
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="entries")
    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="entries")
    start = models.DateTimeField(db_index=True)                       # UTC
    end = models.DateTimeField(null=True, blank=True, db_index=True)  # UTC; null while open
    rate = models.DecimalField("Hourly rate (CAD $)", max_digits=10, decimal_places=2,
                               validators=[MinValueValidator(0)])     # historical rate copied from the task
    notes = models.TextField(blank=True)
    submitted = models.BooleanField(default=False)
    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True, db_index=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    # Database-enforced "one active/paused entry per user": equals user_id while open, NULL when stopped.
    # (NULLs never collide in a UNIQUE index, so any number of stopped entries is allowed.)
    open_marker = models.PositiveBigIntegerField(null=True, blank=True, unique=True, editable=False)
    # Idempotency token to collapse double-clicks / network retries of "start".
    request_token = models.CharField(max_length=64, null=True, blank=True, unique=True, editable=False)

    class Meta:
        indexes = [models.Index(fields=["user", "-start"]), models.Index(fields=["user", "submitted"])]
        constraints = [
            models.CheckConstraint(condition=Q(end__isnull=True) | Q(end__gte=F("start")), name="entry_end_after_start"),
            models.CheckConstraint(condition=Q(rate__gte=0), name="entry_rate_non_negative"),
        ]

    def save(self, *args, **kwargs):
        self.open_marker = self.user_id if self.status in self.OPEN else None
        super().save(*args, **kwargs)

    @property
    def is_open(self):
        return self.status in self.OPEN


class PauseInterval(models.Model):
    entry = models.ForeignKey(TimeEntry, on_delete=models.CASCADE, related_name="pauses")
    start = models.DateTimeField()
    end = models.DateTimeField(null=True, blank=True)
    # equals entry_id while this pause is open: at most one open pause per entry (DB enforced)
    open_marker = models.PositiveBigIntegerField(null=True, blank=True, unique=True, editable=False)

    class Meta:
        ordering = ["start", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(end__isnull=True) | Q(end__gte=F("start")), name="pause_end_after_start"),
        ]

    def save(self, *args, **kwargs):
        self.open_marker = self.entry_id if self.end is None else None
        super().save(*args, **kwargs)

    @property
    def duration(self):
        return (self.end - self.start) if self.end else None


class AuditQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise PermissionError("Audit records are immutable.")

    def delete(self):
        raise PermissionError("Audit records are immutable.")

    def bulk_update(self, *args, **kwargs):
        raise PermissionError("Audit records are immutable.")


class AuditRecord(models.Model):
    """Append-only. Not linked by foreign key so it survives any change to user/entry rows."""
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    actor_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    actor_username = models.CharField(max_length=150, blank=True)
    event_type = models.CharField(max_length=64, db_index=True)
    object_type = models.CharField(max_length=32, blank=True)
    object_id = models.CharField(max_length=64, blank=True, db_index=True)
    detail = models.TextField(blank=True)  # JSON; never contains secrets
    ip_address = models.GenericIPAddressField(null=True, blank=True, db_index=True)

    objects = AuditQuerySet.as_manager()

    class Meta:
        ordering = ["-timestamp", "-id"]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise PermissionError("Audit records are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Audit records are immutable.")


class PasswordResetToken(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reset_tokens")
    token_hash = models.CharField(max_length=64, unique=True)  # SHA-256 of the emailed token; raw token never stored
    purpose = models.CharField(max_length=10, default="reset")  # reset | invite
    created = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
