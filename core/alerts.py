"""Email alerts to application administrators (security events, unexpected errors)."""
import logging
import re
import threading
import traceback

from django.conf import settings
from django.core.mail import send_mail

log = logging.getLogger("payload.alerts")


def admin_emails():
    from .models import Role, User
    try:
        emails = set(User.objects.filter(role=Role.ADMIN, is_active=True).values_list("email", flat=True))
    except Exception:  # database down: still alert the configured addresses
        emails = set()
    return sorted(emails | set(settings.ALERT_EMAILS))


def _send(subject, body, recipients):
    try:
        send_mail(f"[PayLoad] {subject}", body, None, recipients, fail_silently=False)
    except Exception:
        log.warning("Could not send alert email: %s", subject)


def alert_admins(subject, body):
    recipients = admin_emails()
    if not recipients:
        return
    if settings.ALERTS_SYNC:
        _send(subject, body, recipients)
    else:
        threading.Thread(target=_send, args=(subject, body, recipients), daemon=True).start()


_TOKEN_PATH = re.compile(r"(/password/reset/)[^/\s]+")


class AdminAlertHandler(logging.Handler):
    """Emails unexpected server errors to admins. Never includes cookies, POST data or reset tokens."""

    def emit(self, record):
        try:
            tb = ""
            if record.exc_info:
                tb = "".join(traceback.format_exception(*record.exc_info))
            request = getattr(record, "request", None)
            where = f"{request.method} {request.path}" if request is not None else "n/a"
            text = f"{record.getMessage()}\nRequest: {where}\n\n{tb}"
            alert_admins("Application error", _TOKEN_PATH.sub(r"\1<redacted>", text))
        except Exception:
            pass
