# VM de desenvolvimento no i7

Piloto do fluxo Mac + i7 (nota `fluxo-de-desenvolvimento-mac-i7` do vault, M2). Debian 13 em KVM/libvirt, 4 GiB,
2 vCPUs, disco de 24 GiB no SSD. A criação deixa a VM desligada no boot até validar o isolamento.
Na VM `dev` do piloto, o início automático foi habilitado em 17/12/2026 após essa validação.

- **Início no boot do host.** Confira `virsh -r -c qemu:///system dominfo dev` e `virsh -r -c qemu:///system net-info default`.
  A rede, o firewall e o vigia precisam estar habilitados. Para ativar ou desfazer o início automático da VM,
  use `sudo virsh -c qemu:///system autostart dev` ou acrescente `--disable`. Isso preserva a execução atual.
- **Isolamento** (`firewall.sh`, `vm-dev-firewall.service`): a VM sai para a internet por NAT. Não alcança a rede
  de casa, o Tailscale, os containers do host nem o próprio host (só DHCP e DNS do libvirt). Não tem volume de
  produção, socket do Docker do host, vault nem credencial de administração.
- **Hook** (`hook-rede-libvirt`, instalado em `/etc/libvirt/hooks/network`): reaplica o isolamento quando a rede sobe.
- **Vigia** (`vigia.sh`, timer de 2 min): desliga a VM se o SSD do host passar de 85% ou a memória livre cair de 3 GiB.
- **Criar:** `sudo vm-dev/criar-vm.sh <chave.pub>...` (exige 68 GiB livres). Entrar: `ssh -J <usuario>@i7 dev@<ip da VM>`;
  o IP sai de `sudo virsh domifaddr dev`.
- **Ligar e desligar:** `sudo virsh start dev` / `sudo virsh shutdown dev`.
- **Desfazer:** `sudo virsh destroy dev; sudo virsh undefine dev --remove-all-storage`; desligar os dois units.

## Retomada automática do M3

Na VM, cada tarefa nova tem uma unidade `tarefa@nome.service` do usuário. O início habilita a unidade
no `default.target`. Se o processo morrer ou a VM voltar, o executor usa a mesma sessão do Claude e
pede que ele confira o trabalho em disco antes de continuar. Há no máximo três retornos automáticos.
O executor guarda pedido, hash, cópia, base Git, modelo, UUID e eventos em `~/tarefas/nome`.
A VM processa uma tarefa do executor por vez. O Remote Control permanece independente.

Pelo Duet ou pelo app, peça uma tarefa longa ao executor do i7. Confirme o nome recebido.
Para iniciar diretamente na VM, use um nome novo e um pedido em arquivo ou pela entrada padrão.

```bash
~/bin/tarefa.sh revisao-01 --delegar ~/pedidos/revisao.md
~/bin/tarefa.sh --listar
~/bin/tarefa.sh revisao-01 --estado
~/bin/tarefa.sh revisao-01 --pausar
~/bin/tarefa.sh revisao-01 --retomar
~/bin/tarefa.sh revisao-01 --cancelar
```

- `--delegar -` recebe o pedido pela entrada padrão. A cópia em `~/trabalhos/nome/repo` inclui o conteúdo
  atual dos arquivos rastreados da pasta do piloto. Exclui histórico Git, arquivos novos fora do índice,
  .env, chaves, sessões, secrets e eval/runs. Gera uma base Git local sem remoto e variáveis fictícias
  para carregar o perfil de teste. Confira a entrega e o diff nessa cópia antes de integrar.
- Para uma cópia especial já preparada, use `~/bin/tarefa.sh nome --iniciar /caminho/da/copia pedido.md`.
  O comando sem `--iniciar` aguarda a entrega. Reserve `~/agente-whatsapp` ao Remote Control.
  O roteiro do M4 e os registros do piloto são históricos. Não reutilize seus nomes.
- O executor usa Sonnet 5.5 e esforço médio por padrão. `TAREFA_MODELO` e `TAREFA_ESFORCO` na criação
  persistem na retomada. O modo `dontAsk` limita as ferramentas a leitura, edição, consultas Git e
  testes em projeto Compose próprio. A CLI usa o login da automação já configurado na VM.
- Pausa e cancelamento impedem o reinício. Resultado final, erro de CLI, mudança de identidade da cópia
  ou tentativas esgotadas encerram a repetição. Consulte `--estado` e `erros.log` antes de retomar.
  Uma sessão com resultado final não é reaberta. A conclusão da CLI precisa de verificação da entrega.
  Só entram na recuperação tarefas registradas pelo executor. Conversas interativas ficam fora dela.

### Instalação e prova

Com o gerenciador do usuário ativo no boot (linger), instale `tarefa.sh` executável, `retomada.py` e
`test_retomada.py` em `~/bin`. Instale `systemd/tarefa@.service` em `~/.config/systemd/user/` e mantenha
um link para o arquivo em `~/bin/systemd/tarefa@.service` para o simulador. Rode
`systemctl --user daemon-reload`. Cada tarefa habilita e desabilita sua própria instância.

Execute `python3 -B test_retomada.py` localmente ou `bash m3/iniciar.sh` na VM com systemd.
O simulador usa um executável fictício e uma pasta temporária. Simula a queda após o terceiro passo
e a volta da unidade durante uma tarefa. Confere a sessão, os seis passos únicos e a remoção da
inicialização automática ao terminar. O teste preserva as sessões reais e o histórico do M3 original.
