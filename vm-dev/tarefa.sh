#!/usr/bin/env bash
set -eu
exec /usr/bin/python3 "$(dirname "$0")/retomada.py" "$@"
