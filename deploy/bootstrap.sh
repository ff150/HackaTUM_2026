#!/bin/bash
# =============================================================================
# VIP – server setup (voice app, status page, backend), next to Gym Grébovka, Montessori and the
# other projects on the same server.
#
# Run as your admin user from a copy of this deploy/ folder (see deploy/README.md):
#   tar -czf $env:TEMP\avelios-deploy.tar.gz deploy               (PowerShell, in the repo folder)
#   pscp -i C:\path\to\your_key.ppk $env:TEMP\avelios-deploy.tar.gz frantisek@46.225.215.2:/tmp/
#   (server) unpack into ~/avelios-deploy, then: sudo bash ~/avelios-deploy/bootstrap.sh
#
# Safe to run again – every step checks what is already there. Run it again whenever something
# in deploy/ changes: GitHub deploys only the app, the backend code and the case files.
#
# Expects the base setup from Grebovka's server/bootstrap.sh (nginx, certbot, ufw, fail2ban,
# SSH hardening) and never changes it. It only adds its own things, all named avelios*:
#    1. checks + packages it needs (rsync, curl, python3-venv)
#    2. users: avelios-deploy (GitHub Actions), avelios-api (runs the backend)
#    3. folders, /etc/avelios/site.env + app.env (from git), /etc/avelios/secrets.env (you fill it in)
#    4. scripts + the GitHub deploy key (may only upload files and run deploy.sh)
#    5. SSH: lets avelios-deploy log in
#    6. TLS certificate
#    7. backend service (avelios-api, 127.0.0.1:8096) + nginx site
#
# Options (environment variables):
#   CERT_EMAIL=...      email for Let's Encrypt (only asked when certbot has no account yet)
#   NEW_DEPLOY_KEY=1    generate a new GitHub deploy key even if one exists
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")"
SRC=$(pwd)

APP=/opt/avelios
CONF=/etc/avelios
DEPLOY_HOME=/home/avelios-deploy
CERT=avelios
REPO=ff150/HackaTUM_2026
SERVICE=avelios-api
PORT=8096
LOGS=/var/lib/avelios/logs

step() { printf '\n\033[1;32m[%s]\033[0m %s\n' "$1" "$2"; }
info() { printf '    %s\n' "$*"; }
die()  { printf '\033[1;31m!!  %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run with sudo"
if [ ! -f "$SRC/deploy.sh" ] || [ ! -f "$SRC/site.env" ]; then die "run from the deploy/ folder (deploy.sh not found)"; fi
export DEBIAN_FRONTEND=noninteractive

value() { (grep -E "^$1=" "$SRC/site.env" || true) | tail -1 | cut -d= -f2- | tr -d '\r'; }
render() { bash "$SRC/render.sh" "$SRC/site.env" "$1"; }
APP_HOST=$(value APP_HOST)
render /dev/null >/dev/null || die "fix site.env"

# -----------------------------------------------------------------------------
step 1/7 "Checks"
for c in nginx certbot ufw; do
  command -v "$c" >/dev/null || die "$c is missing – set up the base server first (Grebovka's server/bootstrap.sh)"
done
if [ ! -f /etc/letsencrypt/options-ssl-nginx.conf ] || [ ! -f /etc/letsencrypt/ssl-dhparams.pem ]; then
  die "/etc/letsencrypt/options-ssl-nginx.conf or ssl-dhparams.pem missing – run Grebovka's bootstrap first"
fi
MISSING=""
for p in rsync curl python3-venv; do
  dpkg -s "$p" >/dev/null 2>&1 || MISSING="$MISSING $p"
done
if [ -n "$MISSING" ]; then
  apt-get update -qq
  # shellcheck disable=SC2086
  apt-get install -y -qq $MISSING >/dev/null
  info "installed:$MISSING"
fi
[ -x /usr/bin/rrsync ] || die "/usr/bin/rrsync not found (comes with rsync on Ubuntu 24.04+)"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || die "the backend needs Python 3.11+ ($(python3 --version))"
port_free() { ! ss -Hltn "( sport = :$1 )" | grep -q .; }
port_free "$PORT" || systemctl is-active --quiet "$SERVICE" || die "port $PORT is used by something else"
IPS=$(hostname -I)
ip=$(getent ahostsv4 "$APP_HOST" | awk '{print $1; exit}' || true)
case " $IPS " in
  *" $ip "*) info "$APP_HOST -> $ip (this server)" ;;
  *) info "WARNING: $APP_HOST resolves to '${ip:-nothing}', not this server – the certificate step will fail" ;;
esac

# -----------------------------------------------------------------------------
step 2/7 "Users"
if id avelios-deploy >/dev/null 2>&1; then
  info "avelios-deploy exists"
else
  # needs a real shell: sshd runs the forced command (ssh-gate) through it
  adduser --system --group --home "$DEPLOY_HOME" --shell /bin/bash avelios-deploy >/dev/null
  info "avelios-deploy created"
fi
if id avelios-api >/dev/null 2>&1; then
  info "avelios-api exists"
else
  useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin avelios-api
  info "avelios-api created (runs the backend)"
fi

# -----------------------------------------------------------------------------
step 3/7 "Folders and settings"
install -d -m 755 -o root -g root "$APP" "$APP/bin" "$APP/releases" "$APP/venvs" "$CONF"
install -d -m 750 -o avelios-api -g avelios-api /var/lib/avelios "$LOGS"
APP_ENV_CHANGED=0
for f in site.env app.env; do
  if ! cmp -s "$SRC/$f" "$CONF/$f"; then
    install -m 644 "$SRC/$f" "$CONF/$f"
    info "$f updated"
    [ "$f" = app.env ] && APP_ENV_CHANGED=1
  else
    info "$f unchanged"
  fi
done
# secrets: read by systemd (root) and handed to the backend as environment – never in git
if [ ! -f "$CONF/secrets.env" ]; then
  cat > "$CONF/secrets.env" <<'ENV'
# VIP backend – secrets (root-only; see deploy/README.md). Never in git.
# After editing: sudo systemctl restart avelios-api
#
# The OpenAI key (Avelios key, or a teammate's own key with a spend limit)
OPENAI_API_KEY=
#
# Everyone who starts a session types this code once (the browser remembers it).
# Required: on this public server no session starts until it is set.
ACCESS_CODE=
ENV
  info "created $CONF/secrets.env – fill in OPENAI_API_KEY and ACCESS_CODE when the key arrives"
fi
chown root:root "$CONF/secrets.env"
chmod 600 "$CONF/secrets.env"
if grep -qE '^OPENAI_API_KEY=.+' "$CONF/secrets.env"; then
  info "OpenAI key: set"
else
  info "OpenAI key: not set yet (the app runs, sessions can't start)"
fi
if grep -qE '^ACCESS_CODE=.+' "$CONF/secrets.env"; then
  info "access code: set"
else
  info "access code: not set yet (required before sessions can start)"
fi

# -----------------------------------------------------------------------------
step 4/7 "Scripts and GitHub deploy key"
install -m 755 -o root -g root "$SRC/deploy.sh" "$APP/bin/deploy.sh"
install -m 755 -o root -g root "$SRC/render.sh" "$APP/bin/render.sh"
install -m 755 -o root -g root "$SRC/ssh-gate.sh" "$APP/bin/ssh-gate"
echo "avelios-deploy ALL=(root) NOPASSWD: $APP/bin/deploy.sh" > /etc/sudoers.d/avelios-deploy
chmod 440 /etc/sudoers.d/avelios-deploy
visudo -cf /etc/sudoers.d/avelios-deploy >/dev/null || { rm -f /etc/sudoers.d/avelios-deploy; die "sudoers syntax error"; }
info "sudo allowed only for $APP/bin/deploy.sh"

install -d -m 700 -o avelios-deploy -g avelios-deploy "$DEPLOY_HOME/.ssh"
install -d -m 755 -o avelios-deploy -g avelios-deploy "$DEPLOY_HOME/incoming"
SHOW_KEY=0
if [ ! -s "$DEPLOY_HOME/.ssh/authorized_keys" ] || [ "${NEW_DEPLOY_KEY:-0}" = 1 ]; then
  KEYTMP=$(mktemp -d)
  ssh-keygen -q -t ed25519 -N "" -C "github-actions-deploy@$APP_HOST" -f "$KEYTMP/key"
  # restrict = no forwarding, no pty; command = whatever the client asks, only ssh-gate runs
  echo "restrict,command=\"$APP/bin/ssh-gate\" $(cat "$KEYTMP/key.pub")" > "$DEPLOY_HOME/.ssh/authorized_keys"
  chown avelios-deploy:avelios-deploy "$DEPLOY_HOME/.ssh/authorized_keys"
  chmod 600 "$DEPLOY_HOME/.ssh/authorized_keys"
  SHOW_KEY=1
  info "new deploy key generated (shown at the end, once)"
else
  info "deploy key already installed (NEW_DEPLOY_KEY=1 to replace it)"
fi

# -----------------------------------------------------------------------------
step 5/7 "SSH login for avelios-deploy"
DROPIN=/etc/ssh/sshd_config.d/10-avelios.conf
install -d -m 755 /run/sshd
SSHERR=$(mktemp)
# allowed SSH users: from the effective config (sshd -T); if that lists none, straight from the config files
allowed() {
  local list
  list=$(sshd -T 2>"$SSHERR" | awk '$1 == "allowusers" { for (i = 2; i <= NF; i++) print $i }' | sort -u)
  if [ -z "$list" ]; then
    list=$(cat /etc/ssh/sshd_config /etc/ssh/sshd_config.d/*.conf 2>/dev/null | tr -d '\r' | awk 'tolower($1) == "allowusers" { for (i = 2; i <= NF; i++) print $i }' | sort -u)
    [ -n "$list" ] && : > "$SSHERR"
  fi
  printf '%s\n' "$list" | sed '/^$/d'
}
if [ -f "$DROPIN" ] && cmp -s "$SRC/ssh/10-avelios.conf" "$DROPIN"; then
  # already installed and unchanged – never touch a working SSH setup
  info "unchanged ($DROPIN)"
else
  BEFORE=$(allowed)
  if [ -z "$BEFORE" ] && [ -s "$SSHERR" ]; then
    die "'sshd -T' failed, so the allowed SSH users can't be checked – nothing changed: $(head -c 300 "$SSHERR")"
  fi
  if [ -z "$BEFORE" ] && [ ! -f "$DROPIN" ]; then
    info "this server has no AllowUsers list – nothing to add"
  else
    OLDCOPY=""
    if [ -f "$DROPIN" ]; then OLDCOPY=$(mktemp); cp -p "$DROPIN" "$OLDCOPY"; fi
    # on any problem put back exactly what was there before (the previous version, or nothing)
    undo() { if [ -n "$OLDCOPY" ]; then cp -p "$OLDCOPY" "$DROPIN"; else rm -f "$DROPIN"; fi; }
    install -m 644 "$SRC/ssh/10-avelios.conf" "$DROPIN"
    if ! sshd -t; then undo; die "sshd config test failed – $DROPIN put back as it was"; fi
    AFTER=$(allowed)
    if [ -z "$AFTER" ] && [ -s "$SSHERR" ]; then
      undo
      die "'sshd -T' failed, so the allowed users can't be checked – $DROPIN put back as it was: $(head -c 300 "$SSHERR")"
    fi
    LOST=$(comm -23 <(printf '%s\n' "$BEFORE") <(printf '%s\n' "$AFTER") | sed '/^$/d')
    if [ -n "$LOST" ] || ! printf '%s\n' "$AFTER" | grep -qx avelios-deploy; then
      undo
      die "SSH user list would change unexpectedly (lost: ${LOST:-none}, avelios-deploy allowed: $(printf '%s\n' "$AFTER" | grep -qx avelios-deploy && echo yes || echo no)) – $DROPIN put back as it was"
    fi
    systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || true
    # shellcheck disable=SC2086
    info "allowed users: $(printf '%s ' $AFTER)"
  fi
fi
rm -f "$SSHERR"

# -----------------------------------------------------------------------------
step 6/7 "TLS certificate ($CERT)"
covers() {
  openssl x509 -noout -ext subjectAltName -in "/etc/letsencrypt/live/$CERT/fullchain.pem" 2>/dev/null \
    | tr ',' '\n' | tr -d ' ' | grep -qx "DNS:$1"
}
if covers "$APP_HOST"; then
  info "certificate exists ($(openssl x509 -enddate -noout -in "/etc/letsencrypt/live/$CERT/fullchain.pem" | cut -d= -f2))"
else
  mkdir -p /var/www/letsencrypt
  TEMP_SITE=0
  if [ ! -e /etc/nginx/sites-enabled/avelios ]; then
    # temporary plain-http site so certbot can verify the name (only this name; other sites untouched)
    cat > /etc/nginx/sites-available/avelios-acme <<NGINX
server { listen 80; listen [::]:80; server_name $APP_HOST;
         location /.well-known/acme-challenge/ { root /var/www/letsencrypt; } }
NGINX
    ln -sfn /etc/nginx/sites-available/avelios-acme /etc/nginx/sites-enabled/avelios-acme
    nginx -t 2>/dev/null && systemctl reload nginx
    TEMP_SITE=1
  fi
  EMAIL_ARGS=()
  if [ -z "$(ls -A /etc/letsencrypt/accounts 2>/dev/null)" ]; then
    if [ -z "${CERT_EMAIL:-}" ]; then read -r -p "    Email for Let's Encrypt: " CERT_EMAIL; fi
    EMAIL_ARGS=(-m "$CERT_EMAIL")
  fi
  set +e
  certbot certonly --webroot -w /var/www/letsencrypt --non-interactive --agree-tos "${EMAIL_ARGS[@]}" \
    --cert-name "$CERT" -d "$APP_HOST"
  OK=$?
  set -e
  if [ "$TEMP_SITE" = 1 ]; then
    rm -f /etc/nginx/sites-enabled/avelios-acme /etc/nginx/sites-available/avelios-acme
    nginx -t 2>/dev/null && systemctl reload nginx
  fi
  [ "$OK" = 0 ] || die "certbot failed – check that $APP_HOST points at this server"
  info "certificate issued for $APP_HOST"
fi
# renewals run via certbot's timer; make sure nginx reloads afterwards
if ! grep -qs 'reload nginx' /etc/letsencrypt/renewal-hooks/deploy/*; then
  install -d /etc/letsencrypt/renewal-hooks/deploy
  printf '#!/bin/sh\nsystemctl reload nginx\n' > /etc/letsencrypt/renewal-hooks/deploy/avelios-reload-nginx.sh
  chmod 755 /etc/letsencrypt/renewal-hooks/deploy/avelios-reload-nginx.sh
fi

# -----------------------------------------------------------------------------
step 7/7 "Backend service and nginx"
TMP=$(mktemp -d)
UNIT=$SERVICE.service
render "$SRC/systemd/$UNIT" > "$TMP/$UNIT"
UNIT_CHANGED=0
cmp -s "$TMP/$UNIT" "/etc/systemd/system/$UNIT" || UNIT_CHANGED=1
install -m 644 "$TMP/$UNIT" "/etc/systemd/system/$UNIT"
systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null 2>&1
if [ -d "$APP/current/backend" ] && [ -x "$APP/venv/bin/python" ]; then
  if [ "$UNIT_CHANGED" = 1 ] || [ "$APP_ENV_CHANGED" = 1 ] || ! systemctl is-active --quiet "$SERVICE"; then
    systemctl restart "$SERVICE"
  fi
  for _ in $(seq 1 30); do
    curl -fsS --max-time 2 -o /dev/null "http://127.0.0.1:$PORT/api/health" 2>/dev/null && break
    sleep 1
  done
  if curl -fsS --max-time 2 -o /dev/null "http://127.0.0.1:$PORT/api/health" 2>/dev/null; then
    info "$SERVICE: running on 127.0.0.1:$PORT"
  else
    journalctl -u "$SERVICE" -n 20 --no-pager | sed 's/^/    /'
    die "$SERVICE did not start"
  fi
else
  info "$SERVICE: installed; it starts with the first deploy of the app"
fi

# nginx: install our files, test the whole config, put the old ones back if the test fails
render "$SRC/nginx/avelios.conf" > "$TMP/avelios.conf"
SITE=/etc/nginx/sites-available/avelios
SNIPS="avelios-headers.conf avelios-proxy.conf"
same=1
cmp -s "$TMP/avelios.conf" "$SITE" || same=0
for s in $SNIPS; do cmp -s "$SRC/nginx/$s" "/etc/nginx/snippets/$s" || same=0; done
[ -L /etc/nginx/sites-enabled/avelios ] || same=0
if [ "$same" = 1 ]; then
  info "nginx: unchanged"
else
  install -d "$TMP/old" /etc/nginx/snippets
  [ -f "$SITE" ] && cp -a "$SITE" "$TMP/old/site"
  for s in $SNIPS; do [ -f "/etc/nginx/snippets/$s" ] && cp -a "/etc/nginx/snippets/$s" "$TMP/old/$s"; done
  for s in $SNIPS; do install -m 644 "$SRC/nginx/$s" "/etc/nginx/snippets/$s"; done
  install -m 644 "$TMP/avelios.conf" "$SITE"
  ln -sfn "$SITE" /etc/nginx/sites-enabled/avelios
  if nginx -t 2>&1 | sed 's/^/    /'; then
    systemctl reload nginx
    info "nginx: $APP_HOST enabled"
  else
    if [ -f "$TMP/old/site" ]; then cp -a "$TMP/old/site" "$SITE"; else rm -f "$SITE" /etc/nginx/sites-enabled/avelios; fi
    for s in $SNIPS; do
      if [ -f "$TMP/old/$s" ]; then cp -a "$TMP/old/$s" "/etc/nginx/snippets/$s"; else rm -f "/etc/nginx/snippets/$s"; fi
    done
    rm -rf "$TMP"
    die "nginx config test failed – previous config restored, nothing reloaded"
  fi
fi
rm -rf "$TMP"

# -----------------------------------------------------------------------------
echo
echo "============================================================================="
echo " VIP is set up."
echo "============================================================================="
if [ "$SHOW_KEY" = 1 ]; then
  IP=$(hostname -I | awk '{print $1}')
  HOSTKEY=$(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)
  echo
  echo " Add these 3 secrets in GitHub → $REPO → Settings → Secrets and variables → Actions:"
  echo
  echo " ── DEPLOY_HOST ──────────────────────────────────────────────────────────────"
  echo "$IP"
  echo
  echo " ── DEPLOY_KNOWN_HOSTS ───────────────────────────────────────────────────────"
  echo "$IP $HOSTKEY"
  echo
  echo " ── AVELIOS_DEPLOY_KEY (copy everything incl. the BEGIN/END lines) ───────────"
  cat "$KEYTMP/key"
  echo
  shred -u "$KEYTMP/key" 2>/dev/null || rm -f "$KEYTMP/key"
  rm -rf "$KEYTMP"
  echo " The private key above has now been deleted from the server – it only exists in"
  echo " this terminal. If you lose it, run again with NEW_DEPLOY_KEY=1."
fi
echo
if [ -d "$APP/current/backend" ]; then
  echo " Live: https://$APP_HOST   (status page: https://$APP_HOST/status/)"
else
  echo " Next: push to main, or GitHub → $REPO → Actions → Checks and deploy → Run workflow (main)."
  echo "       Then open https://$APP_HOST"
fi
if ! grep -qE '^OPENAI_API_KEY=.+' "$CONF/secrets.env" || ! grep -qE '^ACCESS_CODE=.+' "$CONF/secrets.env"; then
  echo " When the OpenAI key arrives: sudo nano $CONF/secrets.env  (OPENAI_API_KEY and ACCESS_CODE)"
  echo "                              sudo systemctl restart $SERVICE"
fi
