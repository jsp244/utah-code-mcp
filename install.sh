#!/bin/bash
# Install utcode on Debian 12/13 or Ubuntu 24.04+ (a VM or container is fine). Run as root from the repo folder.
# Safe to run again: it updates the app files and keeps your settings and data.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run as root." >&2; exit 1; }
SRC=$(cd "$(dirname "$0")" && pwd)
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8 PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

apt-get update -qq
apt-get install -y -qq postgresql python3-venv curl ca-certificates >/dev/null
PG=$(ls /usr/lib/postgresql | sort -V | tail -1)
apt-get install -y -qq "postgresql-$PG-pgvector" >/dev/null

id utcode >/dev/null 2>&1 || useradd --system --home /var/lib/utcode --shell /usr/sbin/nologin utcode
id utcode_ro >/dev/null 2>&1 || useradd --system --home /nonexistent --shell /usr/sbin/nologin utcode_ro
install -d -o utcode -g utcode -m 750 /var/lib/utcode
install -d -m 755 /opt/utcode
install -m 644 "$SRC"/app/*.py "$SRC"/app/schema.sql /opt/utcode/
install -d -m 755 /opt/utcode/tests && install -m 644 "$SRC"/tests/*.py /opt/utcode/tests/
[ -x /opt/utcode/venv/bin/python ] || python3 -m venv /opt/utcode/venv
/opt/utcode/venv/bin/pip install -q --upgrade pip
/opt/utcode/venv/bin/pip install -q -r "$SRC/requirements.txt"
[ -f /etc/utcode.env ] || install -m 644 "$SRC/utcode.env.example" /etc/utcode.env
install -m 755 "$SRC/deploy/utcode" /usr/local/bin/utcode
install -m 755 "$SRC/deploy/utcode-token" /usr/local/sbin/utcode-token
install -d -m 750 -o root -g utcode_ro /etc/utcode

# Database: local socket only, peer login. utcode owns the data; utcode_ro (the server) can only read.
pg() { runuser -u postgres -- psql -qAt "$@"; }
[ "$(pg -c "select 1 from pg_roles where rolname='utcode'")" = 1 ] || pg -c "create role utcode login"
[ "$(pg -c "select 1 from pg_roles where rolname='utcode_ro'")" = 1 ] || pg -c "create role utcode_ro login"
[ "$(pg -c "select 1 from pg_database where datname='utcode'")" = 1 ] ||
  pg -c "create database utcode owner utcode encoding 'UTF8' locale 'C.UTF-8' template template0"
pg -d utcode -c "create extension if not exists vector; create extension if not exists pg_trgm;"
utcode init >/dev/null
pg -d utcode -c "grant usage on schema public to utcode_ro; grant select on all tables in schema public to utcode_ro;
                 alter default privileges for role utcode in schema public grant select on tables to utcode_ro;"

install -m 644 "$SRC"/deploy/utcode-mcp.service "$SRC"/deploy/utcode-update.service "$SRC"/deploy/utcode-update.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now utcode-update.timer
systemctl enable utcode-mcp.service
systemctl restart utcode-mcp.service
sleep 3
set -a; . /etc/utcode.env; set +a
echo "Server: $(curl -s "http://127.0.0.1:${UTCODE_PORT:-8095}/health")"
cat <<EOF

Installed. Next:
  1. Check /etc/utcode.env (embedding service, which host names may reach the server, alerts).
  2. First load, about an hour with embeddings:   utcode update
     (try a single title first if you like:      utcode update --titles 52)
  3. Point your MCP client at http://<this machine>:${UTCODE_PORT:-8095}/mcp  (see README.md)
EOF
