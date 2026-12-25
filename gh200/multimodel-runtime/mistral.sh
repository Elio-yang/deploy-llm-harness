#!/bin/bash
set -eu
exec "$(/usr/bin/dirname -- "$0")/run-private.sh" mistral "$@"
