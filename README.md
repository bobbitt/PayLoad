# PayLoad — Initial Access Billing

Secure, browser-based time tracking and billing for independent contractors. Django 5.2 (LTS) + MariaDB.
Hosted at `payload.example.com` (your own hostname); database on `db.example.com`. TLS, DNS and server sizing are yours (see "Reverse proxy" for the few headers the app expects).

> **Status:** written against the SRS v1.0. It was **not executed** by its author (no Django/MariaDB in the build sandbox), so run the
> test suite (step 7) and a manual smoke test before relying on it.

## Layout

| Path | Purpose |
|---|---|
| `config/` | Settings (all secrets from environment), URLs, WSGI |
| `core/models.py` | Users/roles, clients, projects, tasks, time entries, pauses, audit records, reset tokens |
| `core/services.py` | Billing maths, state machine (start/pause/resume/stop), validation, reporting — the only place calculations live |
| `core/views_*.py` | Presentation/controllers (auth, main, reports, admin, errors) |
| `core/accounts.py`, `audit.py`, `alerts.py`, `middleware.py` | Auth tokens, audit + attack detection, admin email alerts, default-deny + security headers |
| `core/templates`, `core/static` | UI. Theme colours are CSS variables at the top of `static/css/payload.css` |
| `scripts/setup_database.sh` | Repeatable DB initialisation + least-privilege grants |
| `docs/USER_GUIDE.md` | Functionality and roles |

## Install

System packages:

```bash
# Fedora / RHEL family (dnf)
sudo dnf install python3-devel gcc redhat-rpm-config mariadb-connector-c-devel mariadb pkgconf-pkg-config
# Debian / Ubuntu (apt)
sudo apt install python3-venv python3-dev build-essential libmariadb-dev pkg-config mariadb-client
```
(On Fedora `mariadb` is the *client* package providing the `mariadb` command; `venv` ships with `python3`.)
If `pip install` cannot find the MariaDB library, check `pkg-config --exists libmariadb && echo ok`.

```bash
sudo useradd --system --home /opt/payload payload           # service account
sudo mkdir -p /opt/payload && sudo chown payload: /opt/payload
# copy this project into /opt/payload, then as the payload user:
cd /opt/payload
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt
```

**SELinux (Fedora/RHEL):** if the service fails with permission errors, check `ausearch -m avc -ts recent`, run
`restorecon -Rv /opt/payload`, and allow the proxy to reach gunicorn with `setsebool -P httpd_can_network_connect 1`.

### 1. Configure
```bash
cp .env.example .env && chmod 600 .env
python -c "import secrets; print(secrets.token_urlsafe(64))"   # -> SECRET_KEY
```
Fill in `.env` (every variable is documented there): `SECRET_KEY`, `DB_PASSWORD`, `DB_MIGRATE_PASSWORD` (long random
alphanumeric strings), `DB_CLIENT_HOST` (this server's address as seen by `db.example.com`), and the email settings
(password resets and security alerts are sent by email).

### 2. Initialise the database (repeatable)
```bash
./scripts/setup_database.sh
```
You are prompted for a MariaDB administrative account on `db.example.com` (its password is never stored). The script:
creates the `payload` database (utf8mb4); creates two accounts restricted to `DB_CLIENT_HOST` — a **migration** account
(DDL, used only for setup/upgrades) and a **runtime** account; creates all tables, keys, indexes and CHECK/UNIQUE
constraints via Django migrations; and grants the runtime account `SELECT/INSERT/UPDATE/DELETE` on every table **except
the audit table, where it only gets `SELECT/INSERT`** — so audit records cannot be altered even if the app is compromised.
Re-running it is safe: nothing is dropped or truncated (it re-syncs account passwords from `.env` and re-applies grants).
Commit the generated `core/migrations/0001_initial.py` so every install builds the identical schema.

### 3. Create the first Administrator
```bash
python manage.py createadmin --username YOURNAME --email you@example.com
```
The password is prompted for (hidden) and validated (12+ chars, not common). Further users are created in **Admin → Users**;
they receive an email link to choose their own password.

### 4. Static files, then run
```bash
python manage.py collectstatic --noinput
```
`/etc/systemd/system/payload.service`:
```ini
[Unit]
Description=PayLoad
After=network.target

[Service]
User=payload
WorkingDirectory=/opt/payload
ExecStart=/opt/payload/venv/bin/gunicorn config.wsgi:application --bind 127.0.0.1:8000 --workers 3 --access-logfile -
Restart=on-failure
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/opt/payload/staticfiles

[Install]
WantedBy=multi-user.target
```
`sudo systemctl enable --now payload`

### Reverse proxy expectations
The app listens on 127.0.0.1:8000; your proxy terminates TLS (use TLS 1.3 only) and must send:
`X-Forwarded-Proto: https` and a **overwritten** client-IP header (e.g. nginx `proxy_set_header X-Real-IP $remote_addr;` then set
`CLIENT_IP_HEADER=HTTP_X_REAL_IP`). The IP is used for rate limiting and audit records; leaving it blank records the proxy's
address. Cookies are `Secure`, `HttpOnly`, `SameSite=Lax`; HSTS and a strict CSP are sent by the app.

### 5. Backups
Nightly, from a host allowed to reach the DB: `mysqldump --single-transaction --routines payload | gzip > payload-$(date +%F).sql.gz`
(store off-box, encrypt, test restores). Back up `/opt/payload/.env` separately and securely. Audit records live in the same database.

### 6. Maintenance
* Updates: `pip install -U -r requirements.txt && pip-audit`, then `PAYLOAD_MIGRATE_MODE=1 python manage.py migrate` (needs the migration
  account; or re-run `scripts/setup_database.sh`, which also re-applies grants for new tables), `collectstatic`, restart.
* Expired sessions: `python manage.py clearsessions` daily (cron).
* Watch the alert emails: they arrive for brute-force bursts, repeated rejected requests, and unexpected server errors.

### 7. Tests
```bash
SECRET_KEY=test DB_ENGINE=sqlite INSECURE_COOKIES_FOR_DEV=true python manage.py test
```
Covers authentication (lockout, enumeration safety, reset tokens, Argon2id), authorization matrix, calculations, pause handling,
billing/rate history, report filters/proration, CSV export and audit immutability. They use SQLite and a fast hasher; run a
smoke test against MariaDB too (`MariaDB` enforces the CHECK/UNIQUE constraints the same way, but verify).

## Decisions and interpretations (please review)

1. **Audit log is visible only to Auditors**, as specified — Administrators cannot open it. Auditors get an "Audit log" link in the top bar (a fourth navigation item beyond the three required).
2. **Audit immutability** is enforced three ways: no edit/delete code paths, model/queryset guards, and database grants (INSERT/SELECT only).
3. **One active/paused entry per user** and **one open pause per entry** are enforced by the database (unique "open marker" columns), not only by code. Double-clicks/retries are collapsed with a per-form idempotency token.
4. **Reports:** a user's report always shows only their own entries; Admins/Auditors see everyone (optional User filter). The default selection is all *active* clients/projects/tasks, so entries for since-deactivated ones appear only after you tick them (they are listed as "(inactive)"). An empty multi-select means "no restriction". The default range ends at 00:00 on the first of next month.
5. **Totals vs rows:** each row's value is rounded for display, but totals/breakdowns sum the unrounded values then round once, so a total can differ by a cent from the sum of displayed rows (as specified: no cumulative rounding error).
6. **"Not submitted" count** counts *stopped* entries (a running timer can't be submitted). Recent entries are sorted by most recently modified, ties by highest id; the running entry is shown above, not in the list.
7. **Rate corrections** on an existing entry are an Administrator-only field. Changing an entry's task copies the new task's current rate.
8. **Users have a single role.** Administrators can record their own time and can edit any user's entries (from Reports → Expand → edit).
9. **Reset links** carry the token in the URL path (hashed at rest, single use, 1h). Proxy access logs will therefore see them; error-alert emails redact them.
10. **Icons** are emoji (no external assets, strict CSP); swap them in `core/templatetags/payload_tags.py`.
11. **Timezones:** stored UTC, displayed per user. A new-user form preselects the *administrator's* browser timezone (the new user's browser isn't available); users can correct it under Account.
12. Time-entry **deletion** is available to the owner/Administrator and is audited with a snapshot of the entry.
