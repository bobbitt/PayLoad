import getpass
import os

from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from core import audit
from core.models import Role, User


class Command(BaseCommand):
    help = ("Create the initial Administrator account. The password is prompted for interactively (never passed on "
            "the command line) unless --password-env names an environment variable that holds it.")

    def add_arguments(self, parser):
        parser.add_argument("--username", required=True)
        parser.add_argument("--email", required=True)
        parser.add_argument("--timezone", default=None)
        parser.add_argument("--password-env", help="Name of an environment variable containing the password (for automation).")

    def handle(self, *args, **opts):
        username, email = opts["username"].strip(), opts["email"].strip().lower()
        if User.objects.filter(username__iexact=username).exists() or User.objects.filter(email__iexact=email).exists():
            raise CommandError("A user with that username or email already exists.")
        if opts["password_env"]:
            password = os.environ.get(opts["password_env"], "")
        else:
            password = getpass.getpass("Password: ")
            if password != getpass.getpass("Password (again): "):
                raise CommandError("Passwords do not match.")
        user = User(username=username, email=email, role=Role.ADMIN)
        if opts["timezone"]:
            user.timezone = opts["timezone"]
        try:
            password_validation.validate_password(password, user)
        except ValidationError as exc:
            raise CommandError("Password rejected: " + " ".join(exc.messages))
        user.set_password(password)
        user.save()
        audit.log("user.created", actor=user, object_type="user", object_id=user.pk,
                  detail={"username": username, "role": Role.ADMIN, "via": "createadmin"})
        self.stdout.write(self.style.SUCCESS(f"Administrator '{username}' created."))
