#!/usr/bin/env bash
# Install the A1 side of the observation watcher (observation_export.py).  Run ON A1.  Idempotent; touches no strategy.
#
#   sudo DEV_HOST=<dev private IP> DEV_HOST_KEY='ssh-ed25519 AAAA...' bash deploy/observation-export/install.sh
#
# - /opt/observation-export/{observation_export,observation_watch}.py  (root-owned; the second holds the shared whitelist)
# - /etc/observation-export/push_key      : made here on the first run, never leaves this host (only the .pub is printed)
# - /etc/observation-export/known_hosts   : exactly the dev host key given in DEV_HOST_KEY
# - observation-export.service / .timer   : installed; the timer is started only with START_TIMER=1, after the public key
#                                           has been accepted on the dev host and one manual push has worked
set -euo pipefail

die() { echo "INSTALL_FAILED: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || die "run with sudo"

SRC=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
DEV_HOST=${DEV_HOST:-}
DEV_HOST_KEY=${DEV_HOST_KEY:-}
START_TIMER=${START_TIMER:-0}
[[ $DEV_HOST =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || die "DEV_HOST must be the dev host's IP address"
[[ $DEV_HOST_KEY =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+$ ]] || die "DEV_HOST_KEY must be 'ssh-ed25519 <key>' (compare its fingerprint first)"
for file in observation_export.py observation_watch.py; do
  [[ -f $SRC/scripts/$file ]] || die "missing $SRC/scripts/$file"
done

CONF=/etc/observation-export
install -d -o root -g root -m 755 /opt/observation-export
install -d -o root -g root -m 700 "$CONF"
for file in observation_export.py observation_watch.py; do
  install -o root -g root -m 644 "$SRC/scripts/$file" "/opt/observation-export/$file"
done
[[ -f $CONF/push_key ]] || ssh-keygen -q -t ed25519 -N '' -C observation-export -f "$CONF/push_key"
( umask 077
  printf '%s %s\n' "$DEV_HOST" "$DEV_HOST_KEY" > "$CONF/known_hosts"
  printf '%s\n' "OBSERVATION_PUSH_TARGET=obs-inbox@$DEV_HOST" "OBSERVATION_PUSH_KEY=$CONF/push_key" \
    "OBSERVATION_PUSH_KNOWN_HOSTS=$CONF/known_hosts" > "$CONF/export.env" )
for unit in observation-export.service observation-export.timer; do
  install -o root -g root -m 644 "$SRC/deploy/observation-export/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
if [[ $START_TIMER == 1 ]]; then
  systemctl enable --now observation-export.timer
else
  # a re-run without START_TIMER=1 replaces the files but neither starts nor stops a timer
  echo "Timer left as it was: $(systemctl is-active observation-export.timer || true) (START_TIMER=1 starts it)."
fi
echo "Public key for the dev host's install.sh (A1_PUSH_KEY):"
cut -d' ' -f1,2 "$CONF/push_key.pub"
