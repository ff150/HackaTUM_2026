#!/bin/bash
# =============================================================================
# VIP status page – everything the GitHub deploy key is allowed to do.
#
# Installed by bootstrap.sh as /opt/avelios/bin/ssh-gate and set as the key's forced command
# in /home/avelios-deploy/.ssh/authorized_keys. Whatever command the client asks for, only
# these two run:
#   rsync upload    → write-only into ~/incoming (rrsync: no reading, nothing outside that folder)
#   deploy <label>  → sudo /opt/avelios/bin/deploy.sh <label>
# =============================================================================
set -euo pipefail

cmd=${SSH_ORIGINAL_COMMAND:-}
case "$cmd" in
  "rsync --server "*)
    exec /usr/bin/rrsync -wo /home/avelios-deploy/incoming
    ;;
  deploy | "deploy "*)
    label=${cmd#deploy}
    exec sudo -n /opt/avelios/bin/deploy.sh "${label# }"
    ;;
  *)
    echo "ssh-gate: not allowed (only the rsync upload and 'deploy <label>')" >&2
    exit 1
    ;;
esac
