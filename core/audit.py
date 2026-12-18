"""Audit logging and brute-force / attack detection. Failed-login counters are derived from the audit log."""
import hashlib
import json
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .alerts import alert_admins
from .models import AuditRecord

_SENSITIVE = ("password", "token", "secret", "session", "csrf")

LOGIN_WINDOW = timedelta(minutes=15)
MAX_FAILS_PER_ACCOUNT = 5
MAX_FAILS_PER_IP = 20
DENIED_WINDOW = timedelta(minutes=10)
DENIED_ALERT_AT = 10


def client_ip(request):
    header = settings.CLIENT_IP_HEADER
    value = request.META.get(header) if header else None
    value = (value or request.META.get("REMOTE_ADDR") or "").split(",")[0].strip()
    return value or None


def _scrub(detail):
    clean = {}
    for key, val in (detail or {}).items():
        clean[key] = "[redacted]" if any(s in str(key).lower() for s in _SENSITIVE) else val
    return clean


def log(event, request=None, actor=None, object_type="", object_id="", detail=None):
    if actor is None and request is not None and getattr(request, "user", None) and request.user.is_authenticated:
        actor = request.user
    return AuditRecord.objects.create(
        actor_id=getattr(actor, "pk", None),
        actor_username=getattr(actor, "username", "") or "",
        event_type=event,
        object_type=object_type,
        object_id=str(object_id)[:64],
        detail=json.dumps(_scrub(detail), default=str, sort_keys=True) if detail else "",
        ip_address=client_ip(request) if request is not None else None,
    )


def username_key(username):
    return hashlib.sha256(username.strip().lower().encode()).hexdigest()[:32]


def login_blocked(request, username):
    since = timezone.now() - LOGIN_WINDOW
    fails = AuditRecord.objects.filter(event_type="auth.login_failed", timestamp__gte=since)
    ip = client_ip(request)
    if ip and fails.filter(ip_address=ip).count() >= MAX_FAILS_PER_IP:
        return True
    return fails.filter(object_type="login_key", object_id=username_key(username)).count() >= MAX_FAILS_PER_ACCOUNT


def record_failed_login(request, username, user=None):
    """Logs the failure keyed by a hash of the attempted username (so typed passwords are never stored)."""
    log("auth.login_failed", request=request, actor=user, object_type="login_key", object_id=username_key(username),
        detail={"known_account": bool(user)})
    since = timezone.now() - LOGIN_WINDOW
    ip = client_ip(request)
    if ip:
        n = AuditRecord.objects.filter(event_type="auth.login_failed", ip_address=ip, timestamp__gte=since).count()
        if n == MAX_FAILS_PER_IP:
            alert_admins("Possible brute-force attack",
                         f"{n} failed sign-in attempts from {ip} in the last {int(LOGIN_WINDOW.total_seconds() // 60)} minutes.")


def record_denied(request, event="security.denied"):
    """Direct unauthorized requests / CSRF failures. Alerts admins when one source keeps probing."""
    log(event, request=request, object_type="path", object_id=request.path[:60],
        detail={"method": request.method})
    since = timezone.now() - DENIED_WINDOW
    qs = AuditRecord.objects.filter(event_type__in=["security.denied", "security.csrf_failure"], timestamp__gte=since)
    ip = client_ip(request)
    if ip and qs.filter(ip_address=ip).count() == DENIED_ALERT_AT:
        who = request.user.username if request.user.is_authenticated else "anonymous"
        alert_admins("Repeated unauthorized requests",
                     f"{DENIED_ALERT_AT} rejected requests from {ip} (user: {who}) in the last "
                     f"{int(DENIED_WINDOW.total_seconds() // 60)} minutes. Latest path: {request.path[:60]}")


def too_many_reset_requests(request):
    since = timezone.now() - timedelta(hours=1)
    ip = client_ip(request)
    return bool(ip) and AuditRecord.objects.filter(event_type="auth.reset_requested", ip_address=ip,
                                                  timestamp__gte=since).count() >= 5
