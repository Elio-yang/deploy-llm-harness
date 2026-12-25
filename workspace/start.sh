#!/usr/bin/env bash
# Stay attached to the SSH session that owns the private Unix forward.
set -euo pipefail
umask 077
ulimit -c 0
root=$(cd -- "$(dirname -- "$(readlink -f -- "$0")")" && pwd)
uid=$(/usr/bin/id -u)
exec /usr/bin/env -i HOME="$HOME" USER="$(id -un)" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" \
  SSH_TTY="${SSH_TTY:-}" /usr/bin/python3 -IBS "$root/server.py"
