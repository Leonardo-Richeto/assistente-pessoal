# Controle do i7 (Ficha 23)

Ferramentas do assistente para ver o estado do i7 e agir em serviços e no host, sem comando livre. Regras de
negócio: `docs/regras-de-negocio.md`, Ficha 23.

## Como funciona

- O container `controle` (perfil `controle`) é o único com o socket do Docker. Código: `servidor/assistente/controle.py`.
- O servidor fala com ele por `http://controle:8090`, com o `CONTROLE_TOKEN`. Sem porta publicada.
- Ferramentas (`servidor/assistente/i7.py`): `consultar_servidor`, `consultar_logs_servico`, `controlar_servico` e
  `controlar_i7`. Escrita pede `confirmar=true` e grava em `auditoria` com tabela `i7`.
- Serviço é `projeto/servico` (rótulos do Docker Compose). No projeto do próprio controle, `servidor`, `tailscale`,
  `postgres` e `controle` só reiniciam.
- Reiniciar ou desligar o host: um container temporário, privilegiado e com o PID do host, roda
  `nsenter -t 1 ... systemctl reboot|poweroff`. O comando é fixo no código.
- Quedas de energia: lidas do wtmpdb do host (`/var/lib/wtmpdb/wtmp.db`, o mesmo do `last -x`), montado só leitura.
- O container não vê o disco do host (desde 2026-12-25): só uma pasta vazia, para medir o espaço, e o wtmpdb. O socket do
  Docker continua com ele e dá poder de root no i7 a quem tomar o processo; por isso o código só tem ações fixas.

## Deploy no i7

Antes, no Mac: commit e push. No i7:

```bash
openssl rand -hex 32          # vira o CONTROLE_TOKEN; guarde também em /srv/segredos/.env
nano /srv/assistente/.env     # CONTROLE_TOKEN=..., CONTROLE_URL=http://controle:8090,
                              # CONTROLE_PROJETO_NATHALIA=<projeto dela> e `controle` no COMPOSE_PROFILES
cd /srv/assistente/app && git pull && docker compose up -d --build
docker compose ps controle    # esperado: healthy
docker compose exec controle sh -c 'command -v nsenter && ls -l /wtmp.db'
```

- O `up -d --build` recria o servidor e o `tailscale`: o Funnel pode levar até ~20 min para voltar.
- A instância da Nathalia não ganha o perfil nem o `CONTROLE_URL`.
- Teste no app: "como está o servidor?" e "reinicia o paperless" (deve pedir confirmação).

## Ligar o i7 de fora de casa

A Alexa não manda Wake on LAN. O caminho é a tomada inteligente do i7 mais a BIOS:

1. BIOS (F10 no boot, placa HP 8054): "After Power Loss" em **Power On** (não "Previous State").
2. Teste: `sudo poweroff` no i7; pelo app da Alexa, desligue a tomada, espere 10 s e ligue. O i7 deve ligar sozinho.
3. A tomada já volta "ligada" depois de queda (conferido em 2026-12-05).
