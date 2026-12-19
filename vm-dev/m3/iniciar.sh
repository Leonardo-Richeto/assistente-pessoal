#!/usr/bin/env bash
# Repete o M3 com Claude fictício, sem interromper a sessão interativa ou usar credenciais.
set -euo pipefail
base="$(cd "$(dirname "$0")/.." && pwd)"
if [[ ! -f "$base/test_retomada.py" ]]; then base="$HOME/bin"; fi
M3_SYSTEMD=1 exec /usr/bin/python3 -B "$base/test_retomada.py" "$@"
