"""PayLoad settings. Secrets and environment-specific values come from the environment, never from code."""
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(os.environ.get("PAYLOAD_ENV_FILE", BASE_DIR / ".env"))


def env(name, default=None, required=False):
    value = os.environ.get(name, default)
    if required and (value is None or value == ""):
        raise ImproperlyConfigured(f"Environment variable {name} is required.")
    return value


def env_bool(name, default=False):
    return str(os.environ.get(name, str(default))).strip().lower() in ("1", "true", "yes", "on")


def env_list(name, default=""):
    return [v.strip() for v in os.environ.get(name, default).split(",") if v.strip()]


SECRET_KEY = env("SECRET_KEY", required=True)
DEBUG = env_bool("DEBUG", False)
ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "payload.example.com")
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS", "https://payload.example.com")
BASE_URL = env("BASE_URL", "https://payload.example.com").rstrip("/")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.middleware.LoginRequiredMiddleware",
    "core.middleware.UserTimezoneMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.middleware.SecurityHeadersMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]

# ---------------------------------------------------------------- database
if env("DB_ENGINE", "mysql") == "sqlite":  # development / automated tests only
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3",
                             "NAME": env("DB_NAME", str(BASE_DIR / "db.sqlite3"))}}
else:
    _migrate = env_bool("PAYLOAD_MIGRATE_MODE")  # set only by scripts/setup_database.sh
    _options = {"charset": "utf8mb4", "init_command": "SET sql_mode='STRICT_ALL_TABLES'"}
    if env("DB_SSL_CA"):
        _options["ssl"] = {"ca": env("DB_SSL_CA")}
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": env("DB_NAME", "payload"),
        "USER": env("DB_MIGRATE_USER" if _migrate else "DB_USER", required=True),
        "PASSWORD": env("DB_MIGRATE_PASSWORD" if _migrate else "DB_PASSWORD", required=True),
        "HOST": env("DB_HOST", "db.example.com"),
        "PORT": env("DB_PORT", "3306"),
        "CONN_MAX_AGE": 60,
        "OPTIONS": _options,
    }}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# -------------------------------------------------------------------- auth
AUTH_USER_MODEL = "core.User"
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher"]  # Argon2id, unique salt per password
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
PASSWORD_RESET_HOURS = int(env("PASSWORD_RESET_HOURS", "1"))
INVITE_HOURS = 48

# ---------------------------------------------------------------- sessions
SESSION_COOKIE_AGE = int(float(env("SESSION_IDLE_HOURS", "8")) * 3600)  # idle timeout (sliding)
SESSION_SAVE_EVERY_REQUEST = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_FAILURE_VIEW = "core.views_errors.csrf_failure"
SESSION_COOKIE_SECURE = not env_bool("INSECURE_COOKIES_FOR_DEV", False)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE

# --------------------------------------------------------------- transport
if env_bool("TRUST_FORWARDED_PROTO", True):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", False)
SECURE_HSTS_SECONDS = int(env("HSTS_SECONDS", "31536000"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
#SECURE_REFERRER_POLICY = "no-referrer"
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
CLIENT_IP_HEADER = env("CLIENT_IP_HEADER", "")

# ------------------------------------------------------------ i18n / time
LANGUAGE_CODE = "en-ca"
TIME_ZONE = "UTC"                    # all timestamps are stored in UTC
USE_TZ = True
DISPLAY_TIMEZONE = env("DISPLAY_TIMEZONE", "America/Halifax")

# ------------------------------------------------------------------ static
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

# ------------------------------------------------------------------- email
EMAIL_HOST = env("EMAIL_HOST", "localhost")
EMAIL_PORT = int(env("EMAIL_PORT", "25"))
EMAIL_HOST_USER = env("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", False)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", "payload@example.com")
SERVER_EMAIL = env("SERVER_EMAIL", DEFAULT_FROM_EMAIL)
ALERT_EMAILS = env_list("ALERT_EMAILS")
ALERTS_SYNC = False  # automated tests set True so alert mail is sent inline

# ----------------------------------------------------------------- logging
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "plain"},
        "admin_alert": {"class": "core.alerts.AdminAlertHandler", "level": "ERROR"},
    },
    "loggers": {
        "django.request": {"handlers": ["console", "admin_alert"], "level": "ERROR", "propagate": False},
        "payload": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
