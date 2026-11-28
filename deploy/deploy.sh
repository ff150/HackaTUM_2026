#!/bin/bash
# =============================================================================
# VIP – deploy a new release on the server: the voice app (web/), the status page (web/status/),
# the backend (backend/) and the case files (cases/).
#
# Called by GitHub Actions through the SSH gate:  ssh avelios-deploy@server "deploy <git-sha>"
#                                             →   sudo /opt/avelios/bin/deploy.sh <git-sha>
#
# The server setup (nginx, systemd, SSH, settings, this script) comes from bootstrap.sh, which an
# admin runs – so the GitHub deploy key can't change how the server is set up.
#
# Steps:
#   1. copy the upload into a new release folder (owned by root)
#   2. Python environment for the backend (only rebuilt when requirements.txt changes)
#   3. switch /opt/avelios/current, restart the backend, wait until it is healthy
#   4. health checks through nginx  – on any failure the previous release comes back
#   5. clean-up, note if the server setup in git differs from what bootstrap.sh installed
# =============================================================================
set -Eeuo pipefail
umask 022

APP=/opt/avelios
INCOMING=/home/avelios-deploy/incoming
CONF=/etc/avelios
LOCKFILE=/run/avelios-deploy.lock
SERVICE=avelios-api
PORT=8096
KEEP_RELEASES=8
KEEP_VENVS=3

LABEL=$(printf '%s' "${1:-manual}" | tr -cd 'A-Za-z0-9._-' | cut -c1-40)
STAMP=$(date +%Y%m%d-%H%M%S)
REL=$APP/releases/$STAMP-${LABEL:-manual}

log()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die()  { printf '\033[1;31m!!  %s\033[0m\n' "$*" >&2; exit 1; }
fail() { printf '    %s\n' "$*" >&2; false; }    # inside the deploy: triggers the rollback

[ "$(id -u)" = 0 ] || die "must run as root (sudo)"
[ -f "$CONF/site.env" ] || die "$CONF/site.env missing – run bootstrap.sh first"
[ -f "/etc/systemd/system/$SERVICE.service" ] || die "$SERVICE.service missing – run the new bootstrap.sh first (deploy/README.md)"

value() { (grep -E "^$1=" "$CONF/site.env" || true) | tail -1 | cut -d= -f2- | tr -d '\r'; }
APP_HOST=$(value APP_HOST)

# only one deploy at a time
exec 9>"$LOCKFILE"
flock -n 9 || die "another deploy is already running"

for d in web backend cases deploy; do
  [ -d "$INCOMING/$d" ] || die "missing $INCOMING/$d – nothing to deploy"
done
mkdir -p "$APP/releases" "$APP/venvs"
PREV=$(readlink -f "$APP/current" 2>/dev/null || true)
PREV_VENV=$(readlink -f "$APP/venv" 2>/dev/null || true)
SWITCHED=0; VENV_SWITCHED=0; NEW_VENV=""

rollback() {
  set +e
  printf '\033[1;31m!!  Deploy failed – rolling back\033[0m\n' >&2
  if [ "$VENV_SWITCHED" = 1 ] && [ -n "$PREV_VENV" ] && [ -d "$PREV_VENV" ]; then
    ln -sfn "$PREV_VENV" "$APP/venv.tmp" && mv -Tf "$APP/venv.tmp" "$APP/venv"
    echo "    python environment: back to $(basename "$PREV_VENV")" >&2
  fi
  if [ "$SWITCHED" = 1 ]; then
    if [ -n "$PREV" ] && [ -d "$PREV" ]; then
      ln -sfn "$PREV" "$APP/current.tmp" && mv -Tf "$APP/current.tmp" "$APP/current"
      echo "    release: back to $(basename "$PREV")" >&2
    else
      rm -f "$APP/current"
      echo "    release: removed (there was no previous release)" >&2
    fi
    if [ -d "$APP/current/backend" ]; then
      systemctl restart "$SERVICE" && echo "    backend: restarted with the previous release" >&2
    else
      systemctl stop "$SERVICE"
    fi
  fi
  [ -n "$NEW_VENV" ] && [ "$NEW_VENV" != "$PREV_VENV" ] && rm -rf "$NEW_VENV"
  rm -rf "$REL"
  exit 1
}
trap rollback ERR

wait_for() { # url seconds
  for _ in $(seq 1 "$2"); do
    curl -fsS --max-time 2 -o /dev/null "$1" 2>/dev/null && return 0
    sleep 1
  done
  return 1
}

# -----------------------------------------------------------------------------
log "1/5  Staging release $(basename "$REL")"
mkdir -p "$REL"
# --no-links: a symlink in the upload could point nginx or the backend at files outside the release
for d in web backend cases deploy; do
  rsync -r --times --no-links --delete "$INCOMING/$d/" "$REL/$d/"
done
if [ -f "$INCOMING/REVISION" ]; then
  head -c 200 "$INCOMING/REVISION" | tr -cd 'A-Za-z0-9 :.+_\n-' > "$REL/REVISION"
else
  echo "$LABEL $STAMP" > "$REL/REVISION"
fi
for f in web/index.html web/status/index.html backend/app/main.py backend/requirements.txt; do
  [ -f "$REL/$f" ] || fail "the upload is not a VIP release ($f missing)"
done
ls "$REL"/cases/*.json >/dev/null 2>&1 || fail "the upload has no case files"
chown -R root:root "$REL"
chmod -R u=rwX,go=rX "$REL"
info "$(find "$REL/web" -type f | wc -l) web files, $(find "$REL/cases" -name '*.json' | wc -l) case(s), $(du -sh "$REL" | cut -f1)"
info "revision: $(head -1 "$REL/REVISION")"

# -----------------------------------------------------------------------------
log "2/5  Python environment"
REQ_HASH=$(sha256sum "$REL/backend/requirements.txt" | cut -c1-16)
NEW_VENV=$APP/venvs/$REQ_HASH
if [ -x "$NEW_VENV/bin/python" ] && [ -f "$NEW_VENV/.complete" ]; then
  info "unchanged ($REQ_HASH)"
else
  rm -rf "$NEW_VENV"
  python3 -m venv "$NEW_VENV"
  "$NEW_VENV/bin/pip" install -q --disable-pip-version-check --no-cache-dir -r "$REL/backend/requirements.txt"
  touch "$NEW_VENV/.complete"
  chmod -R u=rwX,go=rX "$NEW_VENV"
  info "built $REQ_HASH ($("$NEW_VENV/bin/python" -c 'import fastapi, uvicorn, websockets; print("fastapi", fastapi.__version__, "uvicorn", uvicorn.__version__, "websockets", websockets.__version__)'))"
fi
# the backend imports cleanly with this environment (before anything goes live)
(cd "$REL/backend" && env -i PATH=/usr/bin:/bin LOG_DIR=/tmp "$NEW_VENV/bin/python" -c 'import app.main') \
  || fail "the backend doesn't import with the new environment"

# -----------------------------------------------------------------------------
log "3/5  Switching release and restarting the backend"
if [ "$(readlink -f "$NEW_VENV")" != "$PREV_VENV" ]; then
  ln -sfn "$NEW_VENV" "$APP/venv.tmp"
  mv -Tf "$APP/venv.tmp" "$APP/venv"
  VENV_SWITCHED=1
fi
ln -sfn "$REL" "$APP/current.tmp"
mv -Tf "$APP/current.tmp" "$APP/current"
SWITCHED=1
info "current -> $(basename "$REL")"
systemctl restart "$SERVICE"
if wait_for "http://127.0.0.1:$PORT/api/health" 30; then
  info "backend healthy on 127.0.0.1:$PORT"
else
  journalctl -u "$SERVICE" -n 30 --no-pager | sed 's/^/    /' >&2
  fail "the backend did not start"
fi

# -----------------------------------------------------------------------------
log "4/5  Health checks"
FAILED=0
check() { # method path expected-code [text the body must contain]
  local code body
  body=$(mktemp)
  code=$(curl -s -o "$body" -w '%{http_code}' --max-time 15 --resolve "$APP_HOST:443:127.0.0.1" \
    -X "$1" -H 'Cache-Control: no-cache' "https://$APP_HOST$2" || true)
  if [ "$code" != "$3" ]; then
    info "FAIL $code  $1 $2 (expected $3)"; FAILED=1
  elif [ -n "${4:-}" ] && ! grep -q "$4" "$body"; then
    info "FAIL $code  $1 $2 (body lacks '$4')"; FAILED=1
  else
    info "ok   $code  $1 $2"
  fi
  rm -f "$body"
}
check GET /                    200 '<div id="root">'
check GET /status/             200 'Virtual Interview Patient'
check GET /status/missing      404
check GET /api/health          200 '"ok":true'
check GET /api/config          200 '"cases"'
check GET /api/session         405     # routed to the backend; starting a session needs POST
check GET /.hidden             404
[ "$FAILED" = 0 ] || false

trap - ERR

# -----------------------------------------------------------------------------
log "5/5  Clean-up"
# never fail a deploy because of clean-up – the new release is already live and healthy
cleanup() {
  local cur old v drift="" pair
  cur=$(readlink -f "$APP/current")
  find "$APP/releases" -mindepth 1 -maxdepth 1 -type d | sort -r | tail -n +$((KEEP_RELEASES + 1)) | while read -r old; do
    [ "$old" = "$cur" ] || rm -rf "$old"
  done
  v=$(readlink -f "$APP/venv")
  find "$APP/venvs" -mindepth 1 -maxdepth 1 -type d -printf '%T@ %p\n' | sort -rn | tail -n +$((KEEP_VENVS + 1)) | cut -d' ' -f2- | while read -r old; do
    [ "$old" = "$v" ] || rm -rf "$old"
  done
  info "releases kept: $(find "$APP/releases" -mindepth 1 -maxdepth 1 -type d | wc -l), python environments: $(find "$APP/venvs" -mindepth 1 -maxdepth 1 -type d | wc -l)"

  local key="NOT set" code="NOT set"
  if [ -s "$CONF/secrets.env" ] && grep -qE '^OPENAI_API_KEY=.+' "$CONF/secrets.env"; then key="set"; fi
  if [ -s "$CONF/secrets.env" ] && grep -qE '^ACCESS_CODE=.+' "$CONF/secrets.env"; then code="set"; fi
  info "OpenAI key: $key, access code: $code (both in $CONF/secrets.env; sessions start only when both are set)"

  # server setup in git vs. what bootstrap.sh installed (rendered with the installed site.env)
  cmp -s "$REL/deploy/site.env" "$CONF/site.env" || drift="$drift site.env"
  cmp -s "$REL/deploy/app.env" "$CONF/app.env" || drift="$drift app.env"
  for pair in nginx/avelios.conf:/etc/nginx/sites-available/avelios \
              nginx/avelios-headers.conf:/etc/nginx/snippets/avelios-headers.conf \
              nginx/avelios-proxy.conf:/etc/nginx/snippets/avelios-proxy.conf \
              systemd/avelios-api.service:/etc/systemd/system/avelios-api.service \
              ssh/10-avelios.conf:/etc/ssh/sshd_config.d/10-avelios.conf; do
    "$APP/bin/render.sh" "$CONF/site.env" "$REL/deploy/${pair%%:*}" 2>/dev/null | cmp -s - "${pair#*:}" || drift="$drift ${pair%%:*}"
  done
  for pair in deploy.sh:deploy.sh render.sh:render.sh ssh-gate.sh:ssh-gate; do
    cmp -s "$REL/deploy/${pair%%:*}" "$APP/bin/${pair#*:}" || drift="$drift ${pair%%:*}"
  done
  if [ -n "$drift" ]; then
    info "NOTE: the server setup in git changed:$drift"
    info "      apply it as admin: copy deploy/ to the server and run 'sudo bash bootstrap.sh'"
  fi
}
( set +e +o pipefail; cleanup ) || info "WARNING: clean-up reported a problem (the deploy itself succeeded)"

echo
log "Deployed $(basename "$REL") – https://$APP_HOST"
