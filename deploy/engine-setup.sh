#!/bin/bash
# =============================================================================
# VIP – answer engine on the server: packages, models, and the question banks. Run as admin, as root:
#
#   sudo bash /opt/avelios/current/deploy/engine-setup.sh
#
# Run it once after bootstrap.sh has applied app.env and the systemd unit, and again after every push that
# changes a bank (backend/vector-retrival/data/cases) or requirements.txt (that builds a new Python environment
# without the engine packages). Safe to repeat: pip and the model download skip what is there, and the ingest
# replaces each bank. The engine is optional: if anything here fails the backend still runs on the Realtime model.
# =============================================================================
set -Eeuo pipefail

APP=/opt/avelios
ENGINE=/var/lib/avelios/engine
SERVICE=avelios-api
PORT=8096
CUR=$APP/current/backend

die() { printf '\033[1;31m!!  %s\033[0m\n' "$*" >&2; exit 1; }
log() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }

[ "$(id -u)" = 0 ] || die "must run as root (sudo)"
[ -d "$CUR/vector-retrival/data/cases" ] || die "no release with banks at $CUR – deploy first"
[ -x "$APP/venv/bin/python" ] || die "no Python environment at $APP/venv – deploy first"
id avelios-api > /dev/null 2>&1 || die "user avelios-api missing – run bootstrap.sh first"

log "1/4  Folders"
install -d -m 750 -o avelios-api -g avelios-api "$ENGINE" "$ENGINE/qdrant" "$ENGINE/models" "$ENGINE/hf"

log "2/4  Engine packages"
"$APP/venv/bin/pip" install -q --disable-pip-version-check --no-cache-dir -r "$CUR/requirements-engine.txt"

# everything below runs as the service user, with the same settings the service gets from app.env
run_as_service() {
  (cd "$CUR/vector-retrival" && sudo -u avelios-api env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src HF_HOME="$ENGINE/hf"     PSIM_MODEL_CACHE_DIR="$ENGINE/models/fastembed" PSIM_CROSS_ENCODER_DIR="$ENGINE/models/quora-distilroberta-base"     "$APP/venv/bin/python" "$@")
}

log "3/4  Gate model"
if [ -s "$ENGINE/models/quora-distilroberta-base/onnx/model.onnx" ]; then
  echo "    already there"
else
  run_as_service scripts/fetch_models.py
fi

log "4/4  Ingest the banks (stopping the backend: the embedded vector store allows one process)"
systemctl stop "$SERVICE"
restart() { systemctl start "$SERVICE"; }
trap restart EXIT
run_as_service scripts/ingest_cases.py --path "$ENGINE/qdrant"
trap - EXIT
restart

for _ in $(seq 1 60); do
  curl -fsS --max-time 2 -o /dev/null "http://127.0.0.1:$PORT/api/health" 2> /dev/null && break
  sleep 1
done
curl -fsS --max-time 2 -o /dev/null "http://127.0.0.1:$PORT/api/health" || die "the backend did not come back (journalctl -u $SERVICE)"
journalctl -u "$SERVICE" -n 40 --no-pager | grep -E "answer engine" || echo "    no 'answer engine' line in the log yet: check journalctl -u $SERVICE"
log "Done"
