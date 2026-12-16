#!/usr/bin/env bash
# Isola a VM: sai para a internet por NAT, mas não fala com a rede de casa, o Tailscale, os containers nem o host
# (exceto DHCP e DNS do libvirt). Idempotente; roda no boot depois do Docker e do libvirt (vm-dev-firewall.service).
set -euo pipefail
source "$(dirname "$0")/comum.sh"
ipt() { iptables -w "$@"; }
for c in VMDEV-FWD VMDEV-IN; do ipt -N "$c" 2>/dev/null || ipt -F "$c"; done
ipt -A VMDEV-FWD -o "$VM_PONTE" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
for rede in $VM_BLOQUEADOS; do ipt -A VMDEV-FWD -i "$VM_PONTE" -d "$rede" -j DROP; done
ipt -A VMDEV-FWD -i "$VM_PONTE" -j ACCEPT
ipt -A VMDEV-IN -i "$VM_PONTE" -p udp -m multiport --dports 53,67 -j ACCEPT
ipt -A VMDEV-IN -i "$VM_PONTE" -p tcp --dport 53 -j ACCEPT
ipt -A VMDEV-IN -i "$VM_PONTE" -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
ipt -A VMDEV-IN -i "$VM_PONTE" -j DROP
# Primeira regra do FORWARD e do INPUT: as do libvirt aceitam a VM antes do DOCKER-USER (visto em 2026-12-16).
# O libvirt põe as dele no topo de novo quando a rede sobe; o hook vm-dev/hook-rede-libvirt reaplica este script.
for par in "FORWARD VMDEV-FWD" "INPUT VMDEV-IN"; do
  set -- $par
  while ipt -D "$1" -j "$2" 2>/dev/null; do :; done
  ipt -I "$1" 1 -j "$2"
done
ipt -D DOCKER-USER -j VMDEV-FWD 2>/dev/null || true
echo "firewall da VM: ok"
