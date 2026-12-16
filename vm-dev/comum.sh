# Valores da VM de desenvolvimento (piloto Mac + i7). Sem IP de casa nem segredo aqui.
VM_NOME=dev
VM_RAM_MIB=4096
VM_VCPUS=2
VM_DISCO_GIB=24
VM_DISCO=/var/lib/libvirt/images/dev.qcow2
VM_IMAGEM_URL=https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2
VM_SOMAS_URL=https://cloud.debian.org/images/cloud/trixie/latest/SHA512SUMS
VM_PONTE=virbr0
# Destinos que a VM não alcança: redes privadas (casa, Docker do host), Tailscale e link-local.
VM_BLOQUEADOS="10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 169.254.0.0/16"
# Vigia: desliga a VM se o SSD do host passar disto ou a memória livre cair abaixo disto.
VIGIA_DISCO_MAX_PCT=85
VIGIA_RAM_MIN_MIB=3072
