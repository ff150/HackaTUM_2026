#!/bin/bash
# =============================================================================
# VIP status page – fill a config template with the values from site.env.
#
#   bash deploy/render.sh deploy/site.env deploy/nginx/avelios.conf > out.conf
#
# Replaces @APP_HOST@. Used by bootstrap.sh, deploy.sh and the GitHub workflow, so the server
# and the checks always render the same files.
# =============================================================================
set -euo pipefail

[ $# = 2 ] || { echo "usage: render.sh SITE_ENV TEMPLATE" >&2; exit 2; }

value() { (grep -E "^$1=" "$2" || true) | tail -1 | cut -d= -f2- | tr -d '\r'; }
APP_HOST=$(value APP_HOST "$1")

host_ok() { [[ $1 =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]]; }
host_ok "$APP_HOST" || { echo "render.sh: APP_HOST '$APP_HOST' is not a valid host name" >&2; exit 1; }

sed -e "s/@APP_HOST@/$APP_HOST/g" "$2"
