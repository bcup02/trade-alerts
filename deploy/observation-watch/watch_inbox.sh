#!/usr/bin/env bash
# The account A1 pushes its snapshot to (sourced by install.sh; tested on its own).
#
#   watch_authorized_key <public key> <sender IP>    prints the one authorized_keys line, or fails
#   ensure_watch_inbox <watch-user> <public key or empty> <sender IP>
#
# obs-inbox has no password and no sudo.  Its only key is root-owned (the account cannot change it), works from A1's address
# only, and always runs observation_receive.py, whatever the sender asks for: no shell, no forwarding, no other file.

INBOX_HOME=/var/lib/observation-inbox
INBOX_FILE=$INBOX_HOME/data/a1-snapshot.json

watch_authorized_key() {
  local key=$1 from=$2
  [[ $key =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+$ ]] || { echo "INSTALL_FAILED: A1_PUSH_KEY must be 'ssh-ed25519 <key>'" >&2; return 1; }
  [[ $from =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || { echo "INSTALL_FAILED: A1_PUSH_FROM must be an IP address" >&2; return 1; }
  printf 'restrict,from="%s",command="/usr/bin/python3 -I /opt/observation-watch/observation_receive.py %s" %s observation-export\n' "$from" "$INBOX_FILE" "$key"
}

ensure_watch_inbox() {
  local watch_user=$1 key=$2 from=$3 line group
  group=$(id -gn "$watch_user") && [[ -n $group ]] || return 1
  id obs-inbox >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir "$INBOX_HOME" --shell /bin/sh obs-inbox || return 1
  install -d -o root -g root -m 755 "$INBOX_HOME" "$INBOX_HOME/.ssh" || return 1
  # setgid: what obs-inbox stores belongs to the watcher's group, and nobody else can read it
  install -d -o obs-inbox -g "$group" -m 2750 "$INBOX_HOME/data" || return 1
  if [[ -n $key ]]; then
    line=$(watch_authorized_key "$key" "$from") || return 1
    printf '%s\n' "$line" > "$INBOX_HOME/.ssh/authorized_keys" || return 1
    chown root:root "$INBOX_HOME/.ssh/authorized_keys" && chmod 644 "$INBOX_HOME/.ssh/authorized_keys" || return 1
  elif [[ ! -s $INBOX_HOME/.ssh/authorized_keys ]]; then
    echo "WARNING: no key for A1 yet (A1_PUSH_KEY): nothing can arrive, so every A1 check will report an error." >&2
  fi
}
