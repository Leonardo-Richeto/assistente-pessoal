# VM de desenvolvimento no i7

Piloto do fluxo Mac + i7 (nota `fluxo-de-desenvolvimento-mac-i7` do vault, M2). Debian 13 em KVM/libvirt, 4 GiB,
2 vCPUs, disco de 24 GiB no SSD. Sem inicialização automática.

- **Isolamento** (`firewall.sh`, `vm-dev-firewall.service`): a VM sai para a internet por NAT. Não alcança a rede
  de casa, o Tailscale, os containers do host nem o próprio host (só DHCP e DNS do libvirt). Não tem volume de
  produção, socket do Docker do host, vault nem credencial de administração.
- **Hook** (`hook-rede-libvirt`, instalado em `/etc/libvirt/hooks/network`): reaplica o isolamento quando a rede sobe.
- **Vigia** (`vigia.sh`, timer de 2 min): desliga a VM se o SSD do host passar de 85% ou a memória livre cair de 3 GiB.
- **Criar:** `sudo vm-dev/criar-vm.sh <chave.pub>...` (exige 68 GiB livres). Entrar: `ssh -J <usuario>@i7 dev@<ip da VM>`;
  o IP sai de `sudo virsh domifaddr dev`.
- **Ligar e desligar:** `sudo virsh start dev` / `sudo virsh shutdown dev`.
- **Desfazer:** `sudo virsh destroy dev; sudo virsh undefine dev --remove-all-storage`; desligar os dois units.
