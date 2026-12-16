#!/usr/bin/env bash
# Desliga a VM se o SSD do host ou a memória livre passarem do limite (produção primeiro). Timer a cada 2 min.
set -uo pipefail
source "$(dirname "$0")/comum.sh"
virsh -q domstate "$VM_NOME" 2>/dev/null | grep -q running || exit 0
uso=$(df --output=pcent / | tail -1 | tr -dc 0-9)
livre=$(awk '/MemAvailable/{print int($2/1024)}' /proc/meminfo)
if [ "$uso" -gt "$VIGIA_DISCO_MAX_PCT" ] || [ "$livre" -lt "$VIGIA_RAM_MIN_MIB" ]; then
  logger -t vm-dev-vigia "desligando $VM_NOME: SSD ${uso}%, memória livre ${livre} MiB"
  virsh shutdown "$VM_NOME" >/dev/null
fi
