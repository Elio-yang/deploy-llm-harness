#!/usr/bin/env bash
# Run this in the foreground of the SSH connection that forwards terminal.sock.
set -euo pipefail
umask 077
ulimit -c 0
exec /usr/bin/python3 -IS "$(dirname -- "$(readlink -f -- "$0")")/session.py"
