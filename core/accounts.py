"""Password-reset / invitation tokens, session invalidation, last-admin protection, email sending."""
import hashlib
import secrets
import threading
from datetime import timedelta

from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.mail import send_mail
from django.utils import timezone

from .models import PasswordResetToken, Role, User
from .services import OperationError


def _hash(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def issue_token(user, purpose="reset"):
    """Invalidates earlier unused tokens; returns the raw token (only its hash is stored)."""
    now = timezone.now()
    PasswordResetToken.objects.filter(user=user, used_at__isnull=True).update(used_at=now)
    raw = secrets.token_urlsafe(32)
    hours = settings.INVITE_HOURS if purpose == "invite" else settings.PASSWORD_RESET_HOURS
    PasswordResetToken.objects.create(user=user, token_hash=_hash(raw), purpose=purpose,
                                      expires_at=now + timedelta(hours=hours))
    return raw


def find_token(raw):
    token = (PasswordResetToken.objects.select_related("user")
             .filter(token_hash=_hash(raw or ""), used_at__isnull=True, expires_at__gt=timezone.now()).first())
    return token if token and token.user.is_active else None


def consume_token(token):
    """Atomically marks the token used; False if someone else already did (single use)."""
    return PasswordResetToken.objects.filter(pk=token.pk, used_at__isnull=True).update(used_at=timezone.now()) == 1


def invalidate_sessions(user, keep_key=None):
    for session in Session.objects.filter(expire_date__gte=timezone.now()):
        if session.session_key != keep_key and str(session.get_decoded().get("_auth_user_id")) == str(user.pk):
            session.delete()


def _send(subject, body, to):
    try:
        send_mail(subject, body, None, [to], fail_silently=False)
    except Exception:
        pass


def send_token_email(user, raw, invite=False):
    link = f"{settings.BASE_URL}/password/reset/{raw}/"
    hours = settings.INVITE_HOURS if invite else settings.PASSWORD_RESET_HOURS
    if invite:
        subject = "Your PayLoad account"
        intro = f"An account was created for you on PayLoad (username: {user.username}). Set your password here:"
    else:
        subject = "PayLoad password reset"
        intro = "A password reset was requested for your PayLoad account. Set a new password here:"
    body = (f"{intro}\n\n{link}\n\nThis link works once and expires in {hours} hour(s). "
            "If you did not expect this email, you can ignore it.")
    if settings.ALERTS_SYNC:
        _send(subject, body, user.email)
    else:  # background send keeps response timing identical whether or not the account exists
        threading.Thread(target=_send, args=(subject, body, user.email), daemon=True).start()


def ensure_admin_remains(target, new_role=None, new_active=None):
    """Refuse changes that would leave no active Administrator."""
    role = new_role if new_role is not None else target.role
    active = new_active if new_active is not None else target.is_active
    if target.role == Role.ADMIN and target.is_active and not (role == Role.ADMIN and active):
        others = User.objects.filter(role=Role.ADMIN, is_active=True).exclude(pk=target.pk).exists()
        if not others:
            raise OperationError("This is the last active Administrator account; it cannot be demoted or deactivated.")
