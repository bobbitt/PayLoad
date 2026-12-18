from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from django.views.decorators.debug import sensitive_post_parameters

from . import accounts, audit
from .forms import AccountForm, ForgotForm, LoginForm
from .models import User

GENERIC_FAIL = "Invalid username or password."
FORGOT_DONE = "If that email address belongs to an active account, a reset link has been sent."


def _safe_next(request):
    nxt = request.POST.get("next") or request.GET.get("next") or ""
    ok = url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure())
    return nxt if ok else "/"


@sensitive_post_parameters("password")
@never_cache
def login_view(request):
    if request.user.is_authenticated:
        return redirect("main")
    form = LoginForm(request.POST or None)
    error, status = None, 200
    if request.method == "POST" and form.is_valid():
        username = form.cleaned_data["username"]
        if audit.login_blocked(request, username):
            error, status = "Too many sign-in attempts. Please wait a few minutes and try again.", 429
        else:
            user = authenticate(request, username=username, password=form.cleaned_data["password"])
            if user is None:  # unknown user, wrong password and inactive account are indistinguishable
                known = User.objects.filter(username=username).first()
                audit.record_failed_login(request, username, known)
                error, status = GENERIC_FAIL, 200
            else:
                login(request, user)  # rotates the session id
                audit.log("auth.login_success", request=request, actor=user, object_type="user", object_id=user.pk)
                return redirect(_safe_next(request))
    return render(request, "core/login.html", {"form": form, "error": error, "next": request.GET.get("next", "")},
                  status=status)


@require_POST
def logout_view(request):
    audit.log("auth.logout", request=request, object_type="user", object_id=request.user.pk)
    logout(request)
    return redirect("login")


@never_cache
def password_forgot(request):
    form = ForgotForm(request.POST or None)
    done = False
    if request.method == "POST" and form.is_valid():
        audit.log("auth.reset_requested", request=request)
        if not audit.too_many_reset_requests(request):
            user = User.objects.filter(email__iexact=form.cleaned_data["email"], is_active=True).first()
            if user:
                accounts.send_token_email(user, accounts.issue_token(user, "reset"))
        done = True  # identical response whether or not the address exists
    return render(request, "core/forgot.html", {"form": form, "done": done, "message": FORGOT_DONE})


@sensitive_post_parameters("new_password1", "new_password2")
@never_cache
def password_reset(request, token):
    record = accounts.find_token(token)
    if record is None:
        return render(request, "core/reset_invalid.html", status=400)
    form = SetPasswordForm(record.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        if not accounts.consume_token(record):  # lost a race: token already used
            return render(request, "core/reset_invalid.html", status=400)
        user = form.save()
        accounts.invalidate_sessions(user)
        audit.log("auth.password_reset", request=request, actor=user, object_type="user", object_id=user.pk,
                  detail={"via": record.purpose})
        messages.success(request, "Password set. You can now sign in.")
        return redirect("login")
    return render(request, "core/form_page.html", {"form": form, "title": "Set a new password",
                                                   "submit": "Set password", "public": True, "icon": "login"})


def account(request):
    form = AccountForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        audit.log("user.timezone_changed", request=request, object_type="user", object_id=request.user.pk)
        messages.success(request, "Timezone saved.")
        return redirect("account")
    return render(request, "core/form_page.html", {
        "form": form, "title": "Account", "submit": "Save timezone", "icon": "time",
        "extra_link": ("Change password", "password_change"), "autotz": False})


@sensitive_post_parameters("old_password", "new_password1", "new_password2")
def password_change(request):
    form = PasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        accounts.invalidate_sessions(user, keep_key=request.session.session_key)
        audit.log("auth.password_changed", request=request, object_type="user", object_id=user.pk)
        messages.success(request, "Password changed.")
        return redirect("account")
    return render(request, "core/form_page.html", {"form": form, "title": "Change password",
                                                   "submit": "Change password", "icon": "login"})
