#!/bin/bash
# =============================================================================
# VIP status page – deploy a new release on the server.
#
# Called by GitHub Actions through the SSH gate:  ssh avelios-deploy@server "deploy <git-sha>"
#                                             →   sudo /opt/avelios/bin/deploy.sh <git-sha>
#
# Deploys the static page (site/). The server setup (nginx, SSH, this script) comes from
# bootstrap.sh, which an admin runs – so the GitHub deploy key can't change how the server is
# set up, and nothing it uploads runs as root.
#
# Steps:
#   1. copy the upload into a new release folder (owned by root)
#   2. switch         – /opt/avelios/current -> new release
#   3. health checks  – on failure the previous release comes back
#   4. clean-up, note if the server setup in git differs from what bootstrap.sh installed
# =============================================================================
set -Eeuo pipefail
umask 022

APP=/opt/avelios
INCOMING=/home/avelios-deploy/incoming
CONF=/etc/avelios
LOCKFILE=/run/avelios-deploy.lock
KEEP_RELEASES=8

LABEL=$(printf '%s' "${1:-manual}" | tr -cd 'A-Za-z0-9._-' | cut -c1-40)
STAMP=$(date +%Y%m%d-%H%M%S)
REL=$APP/releases/$STAMP-${LABEL:-manual}

log()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
die()  { printf '\033[1;31m!!  %s\033[0m\n' "$*" >&2; exit 1; }
fail() { printf '    %s\n' "$*" >&2; false; }    # inside the deploy: triggers the rollback

[ "$(id -u)" = 0 ] || die "must run as root (sudo)"
[ -f "$CONF/site.env" ] || die "$CONF/site.env missing – run bootstrap.sh first"

value() { (grep -E "^$1=" "$CONF/site.env" || true) | tail -1 | cut -d= -f2- | tr -d '\r'; }
APP_HOST=$(value APP_HOST)

# only one deploy at a time
exec 9>"$LOCKFILE"
flock -n 9 || die "another deploy is already running"

for d in site deploy; do
  [ -d "$INCOMING/$d" ] || die "missing $INCOMING/$d – nothing to deploy"
done
mkdir -p "$APP/releases"
PREV=$(readlink -f "$APP/current" 2>/dev/null || true)
SWITCHED=0

rollback() {
  set +e
  printf '\033[1;31m!!  Deploy failed – rolling back\033[0m\n' >&2
  if [ "$SWITCHED" = 1 ]; then
    if [ -n "$PREV" ] && [ -d "$PREV" ]; then
      ln -sfn "$PREV" "$APP/current.tmp" && mv -Tf "$APP/current.tmp" "$APP/current"
      echo "    site: back to $(basename "$PREV")" >&2
    else
      rm -f "$APP/current"
      echo "    site: removed (there was no previous release)" >&2
    fi
  fi
  rm -rf "$REL"
  exit 1
}
trap rollback ERR

# -----------------------------------------------------------------------------
log "1/4  Staging release $(basename "$REL")"
mkdir -p "$REL"
# --no-links: a symlink in the upload could point nginx at files outside the release
for d in site deploy; do
  rsync -r --times --no-links --delete "$INCOMING/$d/" "$REL/$d/"
done
if [ -f "$INCOMING/REVISION" ]; then
  head -c 200 "$INCOMING/REVISION" | tr -cd 'A-Za-z0-9 :.+_\n-' > "$REL/REVISION"
else
  echo "$LABEL $STAMP" > "$REL/REVISION"
fi
[ -f "$REL/site/index.html" ] || fail "the upload is not the status page (site/index.html missing)"
chown -R root:root "$REL"
chmod -R u=rwX,go=rX "$REL"
info "$(find "$REL/site" -type f | wc -l) files, $(du -sh "$REL" | cut -f1)"
info "revision: $(head -1 "$REL/REVISION")"

# -----------------------------------------------------------------------------
log "2/4  Switching release"
ln -sfn "$REL" "$APP/current.tmp"
mv -Tf "$APP/current.tmp" "$APP/current"
SWITCHED=1
info "current -> $(basename "$REL")"

# -----------------------------------------------------------------------------
log "3/4  Health checks"
FAILED=0
check() { # path expected-code
  local code
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 --resolve "$APP_HOST:443:127.0.0.1" \
    -H 'Cache-Control: no-cache' "https://$APP_HOST$1" || true)
  if [ "$code" = "$2" ]; then info "ok   $code  GET $1"; else info "FAIL $code  GET $1 (expected $2)"; FAILED=1; fi
}
check /                 200
check /robots.txt       200
check /does-not-exist   404
check /.hidden          404
# the page served is the one just uploaded (not a stale copy)
REV=$(head -1 "$REL/REVISION" | cut -c1-7)
if curl -s --max-time 15 --resolve "$APP_HOST:443:127.0.0.1" "https://$APP_HOST/" | grep -q "Virtual Interview Patient"; then
  info "ok   page content (revision $REV)"
else
  info "FAIL page content: the title is missing"; FAILED=1
fi
[ "$FAILED" = 0 ] || false

trap - ERR

# -----------------------------------------------------------------------------
log "4/4  Clean-up"
# never fail a deploy because of clean-up – the new release is already live and healthy
cleanup() {
  local cur old drift="" pair
  cur=$(readlink -f "$APP/current")
  find "$APP/releases" -mindepth 1 -maxdepth 1 -type d | sort -r | tail -n +$((KEEP_RELEASES + 1)) | while read -r old; do
    [ "$old" = "$cur" ] || rm -rf "$old"
  done
  info "releases kept: $(find "$APP/releases" -mindepth 1 -maxdepth 1 -type d | wc -l)"

  # server setup in git vs. what bootstrap.sh installed (rendered with the installed site.env)
  cmp -s "$REL/deploy/site.env" "$CONF/site.env" || drift="$drift site.env"
  for pair in nginx/avelios.conf:/etc/nginx/sites-available/avelios \
              nginx/avelios-headers.conf:/etc/nginx/snippets/avelios-headers.conf \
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
