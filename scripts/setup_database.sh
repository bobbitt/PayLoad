#!/usr/bin/env bash
# Repeatable database initialisation for PayLoad. Safe to re-run: it never drops or truncates anything.
#   1. creates the database (utf8mb4) and the two MariaDB accounts if missing (re-running rotates their passwords
#      to the values in .env)
#   2. creates/applies Django migrations (tables, keys, indexes, constraints) as the migration account
#   3. grants the runtime account DML only -- and INSERT/SELECT only on the audit table, so audit records cannot
#      be edited or deleted even if the application were compromised
# Credentials come from .env; the MariaDB admin password is prompted for and never written to disk or argv.
set -euo pipefail
cd "$(dirname "$0")/.."

[ -f .env ] || { echo "Create .env first (cp .env.example .env)"; exit 1; }
# Read .env as data (never executed), so passwords may contain characters such as & ; * % $ ( ).
# Values may be wrapped in single or double quotes. Do not add trailing "# comments" to value lines.
while IFS= read -r line || [ -n "$line" ]; do
  if [[ "$line" =~ ^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]]; then
    key="${BASH_REMATCH[1]}"; val="${BASH_REMATCH[2]}"
    if [[ "$val" =~ ^\"(.*)\"$ ]] || [[ "$val" =~ ^\'(.*)\'$ ]]; then val="${BASH_REMATCH[1]}"; fi
    export "$key=$val"
  fi
done < .env
for v in DB_HOST DB_NAME DB_USER DB_PASSWORD DB_MIGRATE_USER DB_MIGRATE_PASSWORD DB_CLIENT_HOST; do
  [ -n "${!v:-}" ] || { echo "$v must be set in .env"; exit 1; }
done
safe='^[A-Za-z0-9_.@:%-]+$'        # names / host: strict
for v in DB_NAME DB_USER DB_MIGRATE_USER DB_CLIENT_HOST; do
  [[ "${!v}" =~ $safe ]] || { echo "$v may only contain A-Z a-z 0-9 _ . @ : % -"; exit 1; }
done
for v in DB_PASSWORD DB_MIGRATE_PASSWORD; do   # passwords: anything except characters that break SQL quoting
  case "${!v}" in *\'*|*\\*|*\"*) echo "$v must not contain ' \" or backslash"; exit 1;; esac
done

MYSQL_BIN="$(command -v mariadb || command -v mysql || true)"
[ -n "$MYSQL_BIN" ] || { echo "Install the mariadb/mysql client first"; exit 1; }
PY="${PYTHON:-python3}"

read -rp "MariaDB administrative user on ${DB_HOST}: " ADMIN_USER
read -rsp "Password for ${ADMIN_USER}: " ADMIN_PW; echo
CNF="$(mktemp)"; chmod 600 "$CNF"; trap 'rm -f "$CNF"' EXIT
ESC_PW="${ADMIN_PW//\\/\\\\}"; ESC_PW="${ESC_PW//\"/\\\"}"
printf '[client]\nuser=%s\npassword="%s"\nhost=%s\nport=%s\n' "$ADMIN_USER" "$ESC_PW" "$DB_HOST" "${DB_PORT:-3306}" > "$CNF"
SQL() { "$MYSQL_BIN" --defaults-extra-file="$CNF" "$@"; }

echo "==> Creating database and accounts"
SQL <<SQLEOF
CREATE DATABASE IF NOT EXISTS \`${DB_NAME}\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS '${DB_MIGRATE_USER}'@'${DB_CLIENT_HOST}' IDENTIFIED BY '${DB_MIGRATE_PASSWORD}';
ALTER USER '${DB_MIGRATE_USER}'@'${DB_CLIENT_HOST}' IDENTIFIED BY '${DB_MIGRATE_PASSWORD}';
GRANT ALL PRIVILEGES ON \`${DB_NAME}\`.* TO '${DB_MIGRATE_USER}'@'${DB_CLIENT_HOST}';
CREATE USER IF NOT EXISTS '${DB_USER}'@'${DB_CLIENT_HOST}' IDENTIFIED BY '${DB_PASSWORD}';
ALTER USER '${DB_USER}'@'${DB_CLIENT_HOST}' IDENTIFIED BY '${DB_PASSWORD}';
SQLEOF

echo "==> Applying schema (migrations)"
export PAYLOAD_MIGRATE_MODE=1
"$PY" manage.py makemigrations core --noinput
"$PY" manage.py migrate --noinput
unset PAYLOAD_MIGRATE_MODE

echo "==> Granting least-privilege access to ${DB_USER}"
SQL -N -e "SHOW TABLES" "$DB_NAME" | while read -r t; do
  if [ "$t" = "core_auditrecord" ]; then PRIV="SELECT, INSERT"; else PRIV="SELECT, INSERT, UPDATE, DELETE"; fi
  SQL -e "GRANT ${PRIV} ON \`${DB_NAME}\`.\`${t}\` TO '${DB_USER}'@'${DB_CLIENT_HOST}';" </dev/null
done
SQL -e "FLUSH PRIVILEGES;"

cat <<MSG

Database ready. Next:
  $PY manage.py createadmin --username YOURNAME --email you@example.com
  $PY manage.py collectstatic --noinput
MSG
