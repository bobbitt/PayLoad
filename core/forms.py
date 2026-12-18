from zoneinfo import available_timezones

from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm  # noqa: F401  (re-exported)

from .models import Client, Project, Role, Task, TimeEntry, User

TIMEZONE_CHOICES = [(tz, tz) for tz in sorted(available_timezones()) if "/" in tz or tz == "UTC"]
DT_FORMAT = "%Y-%m-%dT%H:%M:%S"


def dt_widget():
    return forms.DateTimeInput(attrs={"type": "datetime-local", "step": 1}, format=DT_FORMAT)


class DateTimeLocalField(forms.DateTimeField):
    """Browser datetime-local input, interpreted in the signed-in user's timezone (DST-aware)."""
    widget = forms.DateTimeInput(attrs={"type": "datetime-local", "step": 1}, format=DT_FORMAT)

    def __init__(self, **kwargs):
        kwargs.setdefault("input_formats", ["%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"])
        kwargs.setdefault("widget", dt_widget())
        super().__init__(**kwargs)


def keep_same_second(new, old):
    """datetime-local inputs only carry whole seconds. If the user didn't change the value, keep the stored
    (microsecond-precise) original instead of silently truncating it."""
    if new is not None and old is not None and new == old.replace(microsecond=0):
        return old
    return new


class LoginForm(forms.Form):
    username = forms.CharField(max_length=150, strip=True, widget=forms.TextInput(attrs={"autocomplete": "username", "autofocus": True}))
    password = forms.CharField(strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))


class ForgotForm(forms.Form):
    email = forms.EmailField(widget=forms.EmailInput(attrs={"autocomplete": "email", "autofocus": True}))


class AccountForm(forms.ModelForm):
    timezone = forms.ChoiceField(choices=TIMEZONE_CHOICES)

    class Meta:
        model = User
        fields = ["timezone"]


class StartForm(forms.Form):
    client = forms.ModelChoiceField(Client.objects.none(), empty_label="— choose —")
    project = forms.ModelChoiceField(Project.objects.none(), empty_label="— choose —")
    task = forms.ModelChoiceField(Task.objects.none(), empty_label="— choose —")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["client"].queryset = Client.objects.filter(is_active=True)
        self.fields["project"].queryset = Project.objects.filter(is_active=True)
        self.fields["task"].queryset = Task.objects.filter(is_active=True)


class EntryForm(forms.ModelForm):
    start = DateTimeLocalField(label="Start date/time")
    end = DateTimeLocalField(label="End date/time", required=False)

    class Meta:
        model = TimeEntry
        fields = ["start", "end", "client", "project", "task", "rate", "notes", "submitted"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def clean_start(self):
        return keep_same_second(self.cleaned_data["start"], self.instance.start if self.instance.pk else None)

    def clean_end(self):
        return keep_same_second(self.cleaned_data.get("end"), self.instance.end if self.instance.pk else None)

    def __init__(self, *args, actor=None, **kwargs):
        super().__init__(*args, **kwargs)
        inst = self.instance
        for name, model in (("client", Client), ("project", Project), ("task", Task)):
            q = model.objects.filter(is_active=True)
            current = getattr(inst, f"{name}_id", None)
            if current:  # keep an already-assigned (possibly deactivated) value selectable
                q = model.objects.filter(is_active=True) | model.objects.filter(pk=current)
            self.fields[name].queryset = q.distinct().order_by("name")
        if actor is None or not actor.is_admin:
            del self.fields["rate"]  # historical rate corrections are an administrator function
        else:
            self.fields["rate"].required = False
            self.fields["rate"].help_text = "Leave unchanged unless correcting the historical rate."
        if inst.pk and inst.status != TimeEntry.Status.STOPPED:
            del self.fields["end"]  # open entries end through the Stop button
        elif inst.pk is None:
            self.fields["end"].required = True


class PauseForm(forms.Form):
    id = forms.IntegerField(required=False, widget=forms.HiddenInput)
    start = DateTimeLocalField(label="Pause start")
    end = DateTimeLocalField(label="Pause end", required=False)
    delete = forms.BooleanField(required=False, label="Remove")


class StopForm(forms.Form):
    end = DateTimeLocalField(label="End date/time")


class ReportFilterForm(forms.Form):
    start = DateTimeLocalField(label="From")
    end = DateTimeLocalField(label="To")
    client = forms.ModelMultipleChoiceField(Client.objects.all(), required=False)
    project = forms.ModelMultipleChoiceField(Project.objects.all(), required=False)
    task = forms.ModelMultipleChoiceField(Task.objects.all(), required=False)
    submitted = forms.ChoiceField(choices=[("both", "Both"), ("yes", "Submitted"), ("no", "Not submitted")], required=False)
    user = forms.ModelChoiceField(User.objects.all(), required=False, empty_label="All users")

    def __init__(self, *args, show_user=False, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("client", "project", "task"):
            self.fields[name].label_from_instance = lambda o: o.name if o.is_active else f"{o.name} (inactive)"
        if not show_user:
            del self.fields["user"]

    def clean_submitted(self):
        return self.cleaned_data.get("submitted") or "both"

    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["end"] <= data["start"]:
            self.add_error("end", "The end of the range must be after the start.")
        return data


class ReferenceForm(forms.ModelForm):
    class Meta:
        fields = ["name"]


class UserForm(forms.ModelForm):
    timezone = forms.ChoiceField(choices=TIMEZONE_CHOICES)
    role = forms.ChoiceField(choices=Role.choices)

    class Meta:
        model = User
        fields = ["username", "email", "role", "timezone"]

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        clash = User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("A user with this email address already exists.")
        return email

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        clash = User.objects.filter(username__iexact=username).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("A user with this username already exists.")
        return username
