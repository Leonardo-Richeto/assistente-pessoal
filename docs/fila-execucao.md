# Fila de desenvolvimento Mac + i7: execução real, controles, avisos e métricas

Instalação, ativação, reversão e roteiro do primeiro teste real. Escrito e testado no Compose de teste
(`tarefa-noite-fila-1812`) na noite de 18 para 19/12/2026; **ativado em produção em 20/12/2026** (seção 0).

## 0. Estado em produção (2026-12-20)

Ligado: migrações até a 0011, `porta-fila`, túneis do i7 para a VM e do Mac para o i7, `fila-executor` na VM, cliente
do Mac em modo manual (`passo`), `FILA_TITULAR`, `FILA_ENFILEIRAR=true` e avisos pelo Telegram (`avisos-fila`, perfil
`avisos`). Desligado: `FILA_CONTROLAR` (falta o roteiro 8.3). Primeiro trabalho concluído de ponta a ponta: o 3.

**Desde 20/12/2026 (Leonardo): nada da fila roda no Mac.** O papel do Mac nos trabalhos remotos passou para o
integrador no i7 (`ferramentas/fila/integrador/`, máquina `i7`, papel `integrador`); a VM devolve para `i7`. A
máquina `mac` saiu de `PORTA_FILA_MAQUINAS` (token antigo recusado) e o túnel do Mac foi desligado. Trabalho
iniciado no Mac não usa a fila. A seção 5 fica como histórico.

Diferenças da instalação real em relação às seções 3 a 5:

- **Túnel da VM** é serviço do sistema (`/etc/systemd/system/tunel-fila-vm.service`, `User=fila`), não de usuário;
  um arquivo em `/etc/sudoers.d/` deixa o usuário de operação só ligar, desligar e reiniciar esse serviço.
- **Override** `compose.fila.yml` mora ao lado do `.env` e entra no `COMPOSE_FILE` como `../compose.fila.yml`:
  caminho absoluto quebra o `verificar.sh` (que prefixa a pasta do app). Segredos da porta num `fila.env` próprio
  (600), não no `.env`; o `avisos-fila` recebe só o titular e o `telegram.env`, sem os tokens das máquinas.
- **Reiniciar o `servidor` sempre junto com o `tailscale`** (`network_mode: service:servidor`): reiniciar só o
  servidor deixa o tailscale sem rede e o conector cai com 502 (aconteceu em 20/12/2026, cerca de 45 min).
- **Base isolada:** o repo do agente passa de 128 MB por causa de `eval/runs`; o Mac usa um repo próprio com a
  árvore do agente sem essa pasta. A base Git dos planos é um commit desse repo.
- **Teste automático da VM:** `teste_vm` no `executor.json` (imagem de teste construída na VM a partir do
  `Dockerfile`, alvo `test`, e testes deselecionados). Sem ele o executor não gera a evidência que o Mac exige.
  O aceite do Mac é um script fixo que roda os unitários numa cópia, em contêiner sem rede.
- **Estado local de outro banco:** IDs recomeçam em 1 na produção. O executor agora só retoma estado aberto do
  mesmo plano e base; o resto vai para `~/tarefas/.fila/antigos` sem apagar (trabalho 1 falhou por isso).
- Uma sessão do Claude Code aberta antes de ligar `FILA_ENFILEIRAR` não vê `enfileirar_plano`: use sessão nova.
- **Controle da VM sem senha:** `/etc/sudoers.d/vm-dev` deixa o usuário de operação ligar, desligar, reiniciar e
  forçar o desligamento só do domínio `dev`, além de ler estado, IP, XML e log dele (nada de criar ou apagar). No
  sudoers, o `:` de `qemu:///system` precisa de `\:`; valide com `visudo -cf` num arquivo temporário antes de instalar.
- **Reboot da VM:** em 20/12/2026 um `systemctl reboot` dentro da VM a deixou desligada (libvirt registrou
  `reason=shutdown`). Depois de um `virsh start` limpo, `virsh reboot dev` volta em menos de 1 min. Provável causa: a
  VM rodava com a configuração viva de um início antigo; não confirmado.
- Roteiro 8 feito em produção em 20/12/2026: 8.1.1–8.1.3, 8.2 (trabalhos 3, 4 e 6), 8.3 e 8.4. Falta o 8.5.

Valores entre `<...>` são do ambiente de Leonardo e não vão para o repo (D22): usuário, hosts, tokens, caminhos.

### Mais de um projeto (P11.2, 2026-12-25)

Cada projeto tem um perfil escrito pelo dono em três lugares. Nada disso vem da fila.

| Onde | O quê |
|---|---|
| i7, `FILA_PROJETOS` no `.env` (servidor) e no `fila.env` (porta) | nomes aceitos, separados por vírgula |
| i7, integrador | base Git em `fila-base/<projeto>` e `aceite-<projeto>.sh` na imagem |
| VM, `~/.config/fila/executor.json` | `perfis`, abaixo |

```json
{"titular": "<identidade>", "maquina": "vm-dev", "devolver_para": "i7", "socket": "<socket>",
 "perfis": {
  "agente-whatsapp": {"teste_vm": {"imagem": "<imagem do agente>", "deselecionar": ["<teste>"]}},
  "assistente-pessoal": {
   "teste_vm": {"imagem": "fila-teste-assistente:1", "pasta": "servidor", "testes": "tests", "marca": "",
                "pythonpath": ".", "processos": 2},
   "env": {"COMPOSE_FILE": "docker-compose.teste.yml"}, "testar_durante": true,
   "modelo": ["claude-sonnet-5-6", "medium"], "modelos": {"c1": ["claude-opus-5-6", "medium"]}}}}
```

- Sem `perfis`, vale o formato antigo: só o agente WhatsApp. Projeto sem perfil é recusado.
- `modelos` associa o nome do plano ao modelo e ao esforço. Plano fora da lista usa `modelo`.
- `testar_durante`: o Claude também roda o Compose de teste (com Postgres). No fim, o executor remove os contêineres
  daquela tarefa.
- A imagem do teste sai de `docker build --target teste -t fila-teste-assistente:1 servidor`. Dependência nova pede
  imagem nova na VM e no integrador.
- **`executor_fila.py`, `retomada.py`, `unidade.py` e `canal.py` sobem juntos.** Versões misturadas não funcionam.
- Um projeto parado ou com problema não segura o outro. O motivo aparece no log do executor e do integrador.
- A suíte do assistente leva cerca de 2,5 min na VM. O executor renova as reservas durante o teste.

## 1. Peças e onde rodam

| Peça | Arquivo | Onde | Liga com | Padrão |
|---|---|---|---|---|
| Contrato da fila | `servidor/assistente/trabalhos.py` | i7 (biblioteca) | — | — |
| Migração aditiva | `servidor/alembic/versions/0010_fila_execucao.py` | i7 | `alembic upgrade head` | não aplicada |
| Porta da fila | `servidor/assistente/porta_fila.py` | i7 | `PORTA_FILA_ATIVA=true` | desligada |
| Controles remotos MCP | `servidor/assistente/controle_fila.py` | i7 (servidor MCP) | `FILA_CONTROLAR=true` + `FILA_TITULAR` | desligados |
| Caixa de saída (P8) | `servidor/assistente/notificacoes.py` | i7 | `NOTIFICACOES_CANAL=telegram` (ou `webhook`) | desligada |
| Revisão e cota (P9) | `servidor/assistente/revisao_fila.py` | biblioteca | — | só simulação |
| Métricas (P10) | `servidor/assistente/metricas_fila.py` | biblioteca | — | só gravação explícita |
| Executor da VM | `vm-dev/executor_fila.py` (+ `ferramentas/fila/unidade.py`, `canal.py`) | VM `vm-dev` | serviço systemd de usuário | não instalado |
| Cliente do Mac | `ferramentas/fila/cliente_mac.py` (+ `unidade.py`, `canal.py`) | Mac | `python3 cliente_mac.py passo` | não instalado |

Fluxo P7: o Mac reserva o trabalho, empacota a **ida** (commit da base + arquivos; `.env` e segredos não viajam,
só o hash), envia o artefato pela porta e passa a reserva à `vm-dev`. A VM confere titular, projeto, hash do plano,
permissões e a base Git (pelos objetos do Git, sem confiar no texto), materializa a cópia isolada com `HEAD` na base,
roda o `retomada.py` sem alterá-lo, recusa qualquer commit, empacota a **volta** (mudanças + árvore + evidências) e
passa a reserva de volta ao Mac. O Mac confere, aplica numa pasta de revisão, roda o teste dele e conclui.

## 2. Pré-requisitos (ordem obrigatória)

1. Ficha 24 aprovada (P3.md, 18/12/2026). Qualquer ampliação de permissão volta para Leonardo.
2. Migração 0009 aplicada em produção (P3.md).
3. Backup do Postgres antes da 0010 (procedimento de `docs/IMPLANTACAO.md`).
4. Validação do cliente MCP real (Duet/celular) antes de ligar `FILA_CONTROLAR` — ainda não feita (PLANO.md).
5. Canal de aviso: Telegram direto, num bot só de avisos (escolhido pelo Claude por delegação de Leonardo em
   19/12/2026; Ficha 24, "Finalizar e avisar"). O bot só envia ao chat do titular e não lê mensagens.

## 3. Instalação no i7

### 3.1 Migração 0010

Aditiva: seis tabelas novas (`trabalho_passagens`, `trabalho_pausas`, `trabalho_sessoes`, `trabalho_artefatos`,
`notificacoes`, `metricas_entregas`), `REVOKE ALL` e GRANTs mínimos (escrita: SELECT/INSERT e UPDATE só nas colunas
de estado; leitura: SELECT), gatilhos que recusam DELETE e alteração de identidade. Nenhuma tabela da 0009 muda.
Cada `CREATE` só roda se a tabela não existir.

```bash
# no i7, pelo procedimento normal de deploy (backup antes)
docker compose run --rm --build migracao                              # roda alembic upgrade head (0009 e 0010)
docker compose run --rm migracao alembic current                      # espera 0010
```

Conferência sem aplicar: `alembic upgrade 0009:0010 --sql` mostra o SQL (o teste
`test_migracao_0010_offline_e_aditiva` confere os trechos principais).

### 3.2 Usuário e pasta da porta

A porta roda como um usuário dedicado do host (`fila`, sem shell de login), dono do socket e dos artefatos.

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin fila
sudo install -d -o fila -g fila -m 0700 /srv/fila/run /srv/fila/artefatos
```

### 3.3 Tokens por máquina

Um token por máquina, 32+ caracteres, gerado no i7 e copiado por canal seguro:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # uma vez para vm-dev, outra para mac
```

No `.env` do i7 (nunca no git):

```dotenv
PORTA_FILA_ATIVA=true
FILA_TITULAR=<identidade autenticada de Leonardo, igual à do conector>
PORTA_FILA_MAQUINAS=vm-dev=executor:<token-vm>,mac=integrador:<token-mac>
PORTA_FILA_ARTEFATOS=/fila/artefatos
PORTA_FILA_SOCKET=/fila/run/porta.sock
PORTA_FILA_MAX_RESERVAS=1
```

Papéis: `executor` (VM) só reserva trabalho que já passou para ela e cujo plano aprova exatamente leitura, edição e
testes; `integrador` (Mac) reserva trabalho novo com qualquer subconjunto dessas três que inclua leitura.
`criar_commit` nunca cabe em papel nenhum.

### 3.4 Serviço da porta (arquivo de override separado)

Não edite o `docker-compose.yml`. Crie no i7, fora do repo, um override (`compose.fila.yml`) a partir deste modelo,
que é o arquivo em produção desde 2026-12-25 (sem segredo: os tokens ficam nos `*.env` ao lado).
O serviço fica na rede padrão do projeto, a mesma do Postgres, sem porta publicada:

```yaml
# Fila de desenvolvimento (docs/fila-execucao.md 3.4 e 6.6). Fora do repo; entra pelo COMPOSE_FILE do .env.
# Desligar: tirar este arquivo do COMPOSE_FILE e `docker compose stop porta-fila avisos-fila`.
x-fila-base: &fila-base
  image: assistente-servidor:latest
  pull_policy: never
  restart: unless-stopped
  read_only: true
  tmpfs: [/tmp]
  cap_drop: [ALL]
  security_opt: ["no-new-privileges:true"]
  environment:
    DATABASE_URL_LEITURA: postgresql+psycopg://assistente_leitura:${SENHA_LEITURA}@postgres/assistente
    DATABASE_URL_ESCRITA: postgresql+psycopg://assistente_escrita:${SENHA_ESCRITA}@postgres/assistente
    TZ: America/Sao_Paulo
  depends_on:
    servidor: { condition: service_started }

services:
  porta-fila:
    <<: *fila-base
    user: "<uid de fila>:<gid de fila>"
    env_file: [/srv/assistente/fila.env]
    command: ["python", "-m", "assistente.porta_fila", "unix"]
    volumes:
      - /srv/fila/run:/fila/run
      - /srv/fila/artefatos:/fila/artefatos

  avisos-fila:
    <<: *fila-base
    profiles: [avisos]
    # Só o titular e o bot: os tokens das máquinas (fila.env) não entram aqui.
    env_file: [/srv/assistente/telegram.env]
    environment:
      DATABASE_URL_LEITURA: postgresql+psycopg://assistente_leitura:${SENHA_LEITURA}@postgres/assistente
      DATABASE_URL_ESCRITA: postgresql+psycopg://assistente_escrita:${SENHA_ESCRITA}@postgres/assistente
      TZ: America/Sao_Paulo
      NOTIFICACOES_CANAL: telegram
      FILA_TITULAR: ${FILA_TITULAR:-}
      VAULT_PATH: /vault
    volumes:
      # Resumo da manha (Ficha 13): so a pasta da nota onde-parei, so leitura.
      - /srv/assistente/vault/00-inbox:/vault/00-inbox:ro
    command: ["python", "-m", "assistente.notificacoes", "vigiar"]
    dns: [1.1.1.1, 8.8.8.8]

  # Integrador no i7 (2026-12-20): faz o papel que era do Mac nos trabalhos remotos. Sem rede: só o socket da porta.
  integrador-fila:
    image: fila-integrador:3
    pull_policy: never
    restart: unless-stopped
    network_mode: none
    read_only: true
    tmpfs: ["/tmp:exec"]
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    env_file: [/srv/assistente/fila-integrador.env]
    volumes:
      - /srv/fila/run:/fila/run
      - /srv/assistente/fila-base:/base:ro
      - fila-integrador:/estado
      - fila-pedidos:/pedidos
      - fila-respostas:/respostas:ro
    depends_on:
      porta-fila: { condition: service_started }

  # Roda o código das entregas (2026-12-25): sem token, sem estado, sem base e sem o socket da porta. Um pedido por vida.
  aceite-fila:
    image: fila-integrador:3
    pull_policy: never
    restart: unless-stopped
    network_mode: none
    user: "987:987"
    entrypoint: ["python3", "-B", "/app/aceite_fila.py", "atender"]
    init: true
    read_only: true
    tmpfs: ["/tmp:exec"]
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    pids_limit: 512
    volumes:
      - fila-pedidos:/pedidos:ro
      - fila-respostas:/respostas

volumes:
  fila-integrador: {}
  fila-pedidos: {}
  fila-respostas: {}
```

```bash
docker compose -f docker-compose.yml -f deploy/paperless/rede.yml -f compose.fila.yml up -d porta-fila
ls -l /srv/fila/run/porta.sock     # srw------- fila fila
```

### 3.5 Canal da VM: túnel SSH aberto pelo i7

A VM não tem rota para o host e continua sem ter. O i7 abre um túnel reverso de socket Unix para dentro da VM.

Na VM, em `/etc/ssh/sshd_config.d/fila.conf`:

```
StreamLocalBindUnlink yes
StreamLocalBindMask 0177
```

No i7, uma unidade systemd do usuário `fila` (`~fila/.config/systemd/user/tunel-fila-vm.service`):

```ini
[Unit]
Description=Túnel da porta da fila para a vm-dev
After=network-online.target

[Service]
ExecStart=/usr/bin/ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
  -i %h/.ssh/vm-dev-fila -R /home/<usuario-vm>/.fila/porta.sock:/srv/fila/run/porta.sock <usuario-vm>@<vm-dev>
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
```

A chave `vm-dev-fila` entra no `authorized_keys` da VM com `restrict,port-forwarding,command="/bin/false"`.
O socket do lado da VM nasce 0600 do usuário da VM. Queda do túnel = o executor vê `ErroTransporte`, tenta de novo e,
passados 120 s, a fila marca contato incerto até a reconciliação.

### 3.6 Canal do Mac

Duas opções; escolher uma no teste real.

- **Socket por túnel local** (recomendado): no Mac,
  `ssh -N -L /Users/<usuario>/.fila/porta.sock:/srv/fila/run/porta.sock fila@<i7>` com a chave do Mac no
  `authorized_keys` de `fila` como `restrict,port-forwarding,command="/bin/false"`. Configuração `"socket"`.
- **Uma conexão por chamada**: chave do Mac com
  `restrict,command="/usr/bin/socat - UNIX-CONNECT:/srv/fila/run/porta.sock"` e configuração
  `"ssh": ["ssh", "-i", "<chave>", "fila@<i7>"]`. Exige `socat` no i7 (instalação fora desta entrega).

O modo `stdio --maquina` da porta existe para quando a porta roda direto no host; com a porta em contêiner, use as
opções acima.

## 4. Instalação na VM (`vm-dev`)

```bash
# ao lado do retomada.py da instalação ativa (~/bin, vm-dev/README.md), sem alterá-lo nem sobrescrevê-lo
install -m 0755 vm-dev/executor_fila.py ~/bin/
install -m 0644 ferramentas/fila/unidade.py ferramentas/fila/canal.py ~/bin/
install -d -m 0700 ~/.config/fila ~/.fila
```

O executor importa `retomada`, `unidade` e `canal` da própria pasta (ou de `../ferramentas/fila`).

`~/.config/fila/executor.json`:

```json
{"titular": "<identidade de Leonardo>", "maquina": "vm-dev", "devolver_para": "mac",
 "socket": "/home/<usuario-vm>/.fila/porta.sock"}
```

`~/.config/fila/token`: o `<token-vm>`, arquivo regular, 0600, do usuário (o executor recusa outro modo).

Serviço de usuário (`~/.config/systemd/user/fila-executor.service`):

```ini
[Unit]
Description=Executor da fila (vm-dev)

[Service]
ExecStart=/usr/bin/python3 %h/bin/executor_fila.py
Restart=on-failure
RestartSec=10
NoNewPrivileges=yes
UMask=0077

[Install]
WantedBy=default.target
```

O executor usa o mesmo diretório de tarefas do `retomada.py` com nomes `fila-<id>-g<geração>`, que não colidem com
tarefas manuais. Ele nunca comita, não faz push e não tem comando livre: a única execução é a do `retomada.py`.
Abaixo de 4 GiB livres, não reserva.

## 5. Instalação no Mac

```bash
install -d -m 0700 ~/.config/fila ~/.local/state/fila ~/fila
cp ferramentas/fila/{cliente_mac.py,unidade.py,canal.py} ~/fila/
```

`~/.config/fila/mac.json`:

```json
{"titular": "<identidade de Leonardo>", "projeto": "agente-whatsapp",
 "token": "~/.config/fila/token", "socket": "/Users/<usuario>/.fila/porta.sock",
 "repo": "~/<caminho do repo do agente>", "teste": ["<comando de teste fixo>"],
 "pasta": "~/.local/state/fila", "destino": "vm-dev"}
```

O comando de teste é escrito pelo próprio Leonardo e nunca vem da fila. Uso: `python3 ~/fila/cliente_mac.py passo`
(um passo por chamada; repetir até `concluido`). O resultado da VM é aplicado em
`<pasta>/<id>-g<geração>-revisao`, nunca no repo de trabalho; promover para o repo é ação manual de Leonardo.

## 6. Ativação (ordem, uma de cada vez)

1. 0010 aplicada e conferida (3.1).
2. Porta (3.2–3.4) e túnel da VM (3.5). Conferir `minhas_reservas` vazio pelo executor em modo manual.
3. Executor na VM (4) com `systemctl --user enable --now fila-executor`.
4. Cliente do Mac (5), em modo manual (`passo`).
5. `FILA_CONTROLAR=true` só depois de validar o cliente MCP real (roteiro 8.3).
6. Avisos: `NOTIFICACOES_CANAL=telegram`, `NOTIFICACOES_TOKEN` (token do bot) e `NOTIFICACOES_CHAT` (id numérico do
   chat do titular) num arquivo de ambiente com modo 600. Achar o id: o titular manda `/start` ao bot e roda
   `python -m assistente.notificacoes descobrir-chat`. Conferir com `python -m assistente.notificacoes testar`.
   Serviço: `python -m assistente.notificacoes vigiar` com as URLs de banco do servidor e `FILA_TITULAR`, numa rede
   com saída para `api.telegram.org`. O token vai na URL da API: o canal sobe o log do `httpx2` para WARNING e os
   erros gravados trazem só o código HTTP. O Telegram não tem chave de idempotência; a chave do aviso vai no fim do
   texto, entre colchetes, para reconhecer uma repetição. Alternativa: `NOTIFICACOES_CANAL=webhook`,
   `NOTIFICACOES_URL` (https) e `NOTIFICACOES_TOKEN`.

## 7. Reversão

Nada é apagado; reverter é desligar.

| Para desfazer | Faça | Efeito |
|---|---|---|
| Executor da VM | `systemctl --user disable --now fila-executor` | trabalho reservado vira incerto em 120 s; reconciliar ou liberar pelo titular |
| Porta | `docker compose -f docker-compose.yml -f deploy/paperless/rede.yml -f compose.fila.yml stop porta-fila` e `PORTA_FILA_ATIVA=false` | nenhuma máquina alcança a fila |
| Túnel | `sudo systemctl disable --now tunel-fila-vm.service` no i7; no Mac, `launchctl bootout gui/$(id -u)/<rótulo do túnel>` | a VM perde o canal |
| Controles MCP | `FILA_CONTROLAR=false` e reiniciar o servidor | as quatro ferramentas somem |
| Avisos | parar `vigiar` ou esvaziar `NOTIFICACOES_CANAL` | linhas ficam pendentes no banco |
| Tokens | tirar a máquina de `PORTA_FILA_MAQUINAS` e reiniciar a porta | token antigo recusado |
| Migração 0010 | não há downgrade destrutivo (de propósito) | as tabelas ficam, sem uso |

## 8. Roteiro do primeiro teste real (posterior; nada disto foi feito)

Usar um plano de ensaio em cópia isolada do agente WhatsApp, sem dado real, com permissões
`ler_repositorio, escrever_repositorio, executar_testes`.

### 8.1 Canal e identidade
1. Pela VM, chamar `estado` com token errado: `negado`/`token_invalido` na auditoria `porta_fila`.
2. Com o token do Mac na VM (troca proposital): a reserva só passagem é recusada pelo papel.
3. Derrubar o túnel por 3 minutos durante uma execução: trabalho fica `incerto`, o executor reconcilia ao voltar.

### 8.2 Ponta a ponta P7
1. Aprovar e enfileirar pelo conector (Ficha 24).
2. Mac: `passo` até `na_vm`. VM: o serviço reserva, materializa e roda. Conferir em `~/trabalhos/fila-<id>-g<g>/repo`
   que `git log -1` é a base e que `.env` é o fictício.
3. Mac: `passo` até `concluido`. Conferir a pasta de revisão, as evidências (`volta-sha256`, `eventos-sha256`, teste)
   e `consultar_entrega`.
4. Repetir com o Mac desligado depois do envio: a VM termina e espera; ao religar, o Mac recebe.
5. Reiniciar a VM no meio: o executor adota a reserva e segue.

### 8.3 Controles remotos (cliente real)
1. Duet/celular: `pausar_trabalho` durante a execução → a pausa vale no próximo ponto seguro e aparece a pendência.
2. `responder_pendencia` com "retomar"; repetir a resposta: recusada.
3. `cancelar_trabalho`: sem formulário. O Claude confirma a intenção uma vez na conversa. Sem `intencao_confirmada=true`
   a ferramenta recusa e nada muda; com ele, cancela e o histórico fica. A pergunta da pausa também aceita "cancelar".

### 8.4 Avisos
1. Bot de teste no Telegram; conferir chegada em até 60 s depois da entrega (`enviada_em` menos `encerrado_em`).
2. Derrubar o destino (tirar o vigia da rede com saída): até 5 tentativas, depois `falhou`; o trabalho não muda.

### 8.5 Métricas
Gravar com `origem="medida"` as cinco entregas reais do piloto e a linha de base medida antes; o relatório só vale
para aceite com as duas origens `medida` e a meta atingida.

## 9. Limites conhecidos

- O executor exige que o plano aprove exatamente leitura, edição e testes, porque o `retomada.py` concede os três;
  plano só de leitura fica para o Mac.
- Nenhuma ferramenta da fila usa formulário MCP (Leonardo, 2026-12-20). `cancelar_trabalho` exige o parâmetro
  `intencao_confirmada=true`, que o Claude só passa depois de confirmar a intenção com o dono, uma vez.
- Revisão independente e troca de provedor são simulações (P9); a Ficha 24 proíbe troca real.
- A conferência de base Git usa só objetos SHA-1 (repositórios SHA-256 do Git não são suportados).
