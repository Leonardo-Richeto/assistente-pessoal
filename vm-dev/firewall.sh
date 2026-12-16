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
# DOCKER-USER vem antes da política DROP do Docker no FORWARD; INPUT pega o que a VM manda ao próprio host.
ipt -N DOCKER-USER 2>/dev/null || true
ipt -C DOCKER-USER -j VMDEV-FWD 2>/dev/null || ipt -I DOCKER-USER 1 -j VMDEV-FWD
ipt -C INPUT -j VMDEV-IN 2>/dev/null || ipt -I INPUT 1 -j VMDEV-IN
echo "firewall da VM: ok"
