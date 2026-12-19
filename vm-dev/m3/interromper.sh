#!/usr/bin/env bash
# A queda ocorre dentro do próprio processo fictício.
set -euo pipefail
exec bash "$(dirname "$0")/iniciar.sh" Teste.test_systemd
