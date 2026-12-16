#!/usr/bin/env bash
# Cria a VM de desenvolvimento no i7 (KVM + libvirt). Roda como root. Uso: criar-vm.sh <chave_publica>...
# Sem inicialização automática (a VM não liga sozinha com o i7). --video vga é obrigatório: sem placa de vídeo a
# imagem do Debian 13 reinicia em ciclo logo depois do GRUB (visto em 2026-12-16).
set -euo pipefail
cd "$(dirname "$0")"; source ./comum.sh
[ $# -ge 1 ] || { echo "uso: $0 <arquivo .pub>..."; exit 1; }
virsh dominfo "$VM_NOME" >/dev/null 2>&1 && { echo "a VM $VM_NOME já existe"; exit 0; }
livre=$(df -BG --output=avail / | tail -1 | tr -dc 0-9)
[ "$livre" -ge 68 ] || { echo "só ${livre} GiB livres no SSD; o mínimo é 68 GiB (plano, seção 2)"; exit 1; }
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/base.qcow2" "$VM_IMAGEM_URL"
curl -fsSL -o "$tmp/SHA512SUMS" "$VM_SOMAS_URL"
nome=$(basename "$VM_IMAGEM_URL")
( cd "$tmp" && grep " $nome\$" SHA512SUMS | sed "s/ $nome\$/ base.qcow2/" | sha512sum -c --quiet )
install -m 600 "$tmp/base.qcow2" "$VM_DISCO"
qemu-img resize -q "$VM_DISCO" "${VM_DISCO_GIB}G"
chaves=$(for f in "$@"; do printf '      - %s\n' "$(cat "$f")"; done)
cat > "$tmp/user-data" <<UD
#cloud-config
hostname: $VM_NOME
users:
  - name: dev
    groups: [docker]
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys:
$chaves
ssh_pwauth: false
package_update: true
packages: [docker.io, docker-compose, git, tmux, curl, ca-certificates, python3]
runcmd:
  - [systemctl, enable, --now, docker]
UD
os=debian13; osinfo-query os 2>/dev/null | grep -q " debian13 " || os=debian12
virt-install --name "$VM_NOME" --memory "$VM_RAM_MIB" --vcpus "$VM_VCPUS" --cpu host-passthrough \
  --disk "path=$VM_DISCO,format=qcow2,bus=virtio" --import --osinfo "$os" --network network=default \
  --cloud-init "user-data=$tmp/user-data" --graphics none --video vga --noautoconsole
virsh autostart --disable "$VM_NOME" >/dev/null
echo "VM $VM_NOME criada"
