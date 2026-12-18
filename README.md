# Assistente pessoal

Servidor MCP que roda em casa (máquina i7) e dá "mãos" ao Claude: o app do Claude
(iPhone/Mac/web) conecta nele como **conector personalizado** e passa a registrar gastos,
ponto e diário, ler o vault e buscar documentos no Paperless. Qualquer outro cliente MCP
(ex.: ChatGPT) conecta do mesmo jeito: o contexto fica aqui, não no modelo.

```
App do Claude ──► Tailscale Funnel ──► servidor MCP (login GitHub/Google, só quem está na lista)
                                       ├─ banco      → Postgres (código nosso)
                                       ├─ paperless  → paperless-mcp (pronto)
                                       ├─ vault      → mcpvault (pronto)
                                       └─ vault      → código nosso: busca, leitura com versão, escrita com
                                                       versão, histórico git, contexto inicial (Fase 2b)

Claude Code (Mac/Windows) ──► hooks de sessão ──► fila local ──► SSH ──► tabela `sessoes` (Fase 2b)
```

Princípios (não mude sem decidir de novo):
- O banco é a fonte da verdade de números e registros; a IA consulta, não "lembra".
- Escrita só por ferramentas específicas, com auditoria. Sem SQL livre. Nada é apagado.
- Dois usuários de banco: leitura (só `SELECT`) e escrita (sem `DELETE`; auditoria só `INSERT`).
- Só o endpoint MCP vai para a internet. Postgres, Paperless e vault ficam na rede interna.
- Conteúdo de documentos/notas/extratos é dado, nunca instrução.
- Vault guarda o curado; sessões, marcas e capturas automáticas ficam no banco e nunca viram nota sozinhas.
- Toda escrita da IA no vault vira commit só daquele arquivo; nada com cara de segredo é gravado nem comitado.

## Estrutura

| Caminho | O que é |
|---|---|
| `servidor/assistente/banco.py` | Ferramentas de domínio (gastos, ponto, diário, desfazer, auditoria) |
| `servidor/assistente/servidor.py` | Endpoint único: monta banco + proxies de Paperless e vault; lista de ferramentas bloqueadas |
| `servidor/assistente/vault.py` | Ferramentas nossas do vault (`buscar_vault`, `ler_nota`, `escrever_nota`, `historico_nota`, `restaurar_nota`, `contexto_inicial`...) e middlewares de trava e commit |
| `servidor/assistente/vault_busca.py` | Busca FTS5 em memória (também no terminal: `python -m assistente.vault_busca`) e `vault_busca_medida.py` |
| `servidor/assistente/vault_git.py` | Commit por escrita, histórico e restauração, com git sem config que execute comando |
| `servidor/assistente/segredos.py` | Padrões de segredo (cópia de `ferramentas/sessoes/segredos.py`) e `segredos_mcp.py`, a barreira |
| `servidor/assistente/sessoes.py` | Importador das sessões do Claude Code (`python -m assistente.sessoes importar`) |
| `ferramentas/sessoes/` | Hooks `SessionStart`/`SessionEnd` do Claude Code, fila local e envio por SSH |
| `servidor/assistente/auth.py` | Login via GitHub ou Google com lista de permitidos |
| `servidor/assistente/trabalhos.py` | Fila transacional de trabalhos e contrato de retomada (P3). Biblioteca interna, sem executor ou envio de aviso. |
| `servidor/assistente/fila_mcp.py` | [Consultas MCP da fila](P3.md#consultas-pelo-mcp), desativadas por padrão. |
| `servidor/assistente/enfileiramento.py` e `pedido_fila.py` | [Aprovação e enfileiramento](P3.md#enfileiramento-pelo-mcp), desligados por padrão. |
| `servidor/assistente/modelos.py` | Tabelas (SQLAlchemy) |
| `servidor/alembic/` | Migrações |
| `deploy/postgres/01-papeis.sh` | Cria os usuários de leitura e escrita |
| `scripts/` | `preparar_host`, `exportar`, `importar`, `verificar` (backup e migração, `docs/MIGRACAO.md`) |
| `PLANO.md` | Próximas fases, quebradas em tarefas |
| `docs/IMPLANTACAO.md` | Passo a passo: teste no MacBook → produção no i7 |

## Subir (referência)

Sequência completa com checklist em `docs/IMPLANTACAO.md`.

Layout (portabilidade, `docs/MIGRACAO.md`): o código fica em `<home>/app` (este repositório) e todo o
estado em `<home>` (`ASSISTENTE_HOME`, padrão `/srv/assistente`): `.env`, `data/`, `vault/`, `backups/`.
O compose roda sempre com `--env-file ../.env` (no i7, `app/.env` é um link para `../.env`).

1. **Docker** instalado (`docker compose version` funcionando). No Debian: `sudo bash scripts/preparar_host.sh`.
2. **Tailscale em container** (perfil `tailscale`): `COMPOSE_PROFILES=tailscale`, `TS_NOME=assistente` e uma
   `TS_AUTHKEY` no `.env`. No painel do Tailscale, habilite HTTPS e Funnel. A URL fica
   `https://<TS_NOME>.<tailnet>.ts.net` em qualquer máquina e rede: é o `PUBLIC_BASE_URL`.
3. **Login** — crie as credenciais do provedor escolhido em `AUTH_PROVEDOR`.
   Callback (nos dois): `<PUBLIC_BASE_URL>/auth/callback`.
   - *GitHub:* Settings → Developer settings → OAuth Apps → New. Homepage = `PUBLIC_BASE_URL`.
     Preencha `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` e `GITHUB_LOGINS_PERMITIDOS`.
   - *Google:* console.cloud.google.com → novo projeto → "Tela de consentimento OAuth"
     (tipo Externo, adicione o e-mail como usuário de teste) → Credenciais → Criar ID do
     cliente OAuth → Aplicativo da Web → URI de redirecionamento = callback acima.
     Preencha `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` e `GOOGLE_EMAILS_PERMITIDOS`.
4. `cp .env.example ../.env` e preencha (senhas e `JWT_SIGNING_KEY` com `openssl rand -base64 48`).
5. Subir e conferir:
   ```bash
   docker compose --env-file ../.env up -d --build
   docker compose --env-file ../.env logs -f servidor
   bash scripts/verificar.sh
   ```
6. **Conectar no Claude:** claude.ai → Configurações → Conectores → adicionar conector
   personalizado → URL `<PUBLIC_BASE_URL>/mcp`. Abre o login do provedor; entre com a conta
   permitida. Vale também no app do iPhone. Outro cliente MCP (ex.: ChatGPT em modo
   desenvolvedor) usa a mesma URL.
7. Teste: "registre um gasto de 10 reais de café" → "quanto gastei hoje?" → "desfaz".

### Segunda instância na mesma máquina (ex.: Nathalia)

Banco, vault, login e nó Tailscale separados — nada é compartilhado. Outra `ASSISTENTE_HOME`:
```bash
sudo ASSISTENTE_HOME=/srv/assistente-nathalia bash scripts/preparar_host.sh
git clone <este repo> /srv/assistente-nathalia/app && cd /srv/assistente-nathalia/app
cp .env.example ../.env   # ASSISTENTE_HOME=/srv/assistente-nathalia, COMPOSE_PROJECT_NAME=assistente-nathalia,
                          # PORTA_HOST=8001, TS_NOME=assistente-nathalia, NOME_USUARIO, senhas novas
docker compose --env-file ../.env up -d --build   # URL: https://assistente-nathalia.<tailnet>.ts.net
```
Documentos: o Paperless é um só para a casa (`paperless/`, Ficha 6). Na instância nova, `COMPOSE_FILE` e
`PAPERLESS_URL` como no `.env.example`, e o token de `paperless/scripts/token.sh nathalia` (`docs/IMPLANTACAO.md` P8).
O `preparar_host.sh` instala um timer de backup por instância, com o nome da pasta (`assistente-nathalia-backup`).
Cada instância precisa de um `BACKUP_DESTINO` próprio: a pasta guarda o nome da instância (`.instancia`) e o
backup de outra é recusado. `NOME_USUARIO` define o perfil que o `contexto_inicial` lê
(`20-areas/perfil-do-nathalia.md`). Roteiro completo: `docs/IMPLANTACAO.md` P8.

## Desenvolvimento

```bash
cd servidor
uv sync
uv run pytest                     # SQLite
TEST_DATABASE_URL=postgresql+psycopg://... uv run pytest   # Postgres
```

No Mac, se o `pytest` disser `No module named 'assistente'`, o macOS marcou o `.pth` do `.venv` como oculto e o
Python 3.14 ignora `.pth` oculto: `chflags nohidden .venv/lib/python3.14/site-packages/*.pth` (2026-10-24).

Teste local sem OAuth (nunca com o tunnel ligado): `AUTH_DESATIVADA=true uv run assistente`
e aponte um cliente MCP para `http://localhost:8000/mcp`.

**Dado novo** (ex.: registrar consumo de combustível): crie o modelo em `modelos.py`,
gere a migração com
`DATABASE_URL_MIGRACAO=... uv run alembic revision --autogenerate -m "combustivel"`,
revise o arquivo gerado e crie as ferramentas `registrar_*`/`consultar_*` em `banco.py`
seguindo o padrão (leitura pela conexão de leitura, escrita por `_gravar` com auditoria).

## Peças prontas

| Peça | Versão | Observação |
|---|---|---|
| `paperless-mcp` (PyPI) | 0.1.0 | Apagar documentos já vem desligado nele |
| `@bitbonsai/mcpvault` (npm) | 0.16.0 | Acesso só à pasta do vault |

Versões fixadas no `servidor/Dockerfile`. Antes de atualizar, leia o changelog.
Ferramentas perigosas delas ficam em `BLOQUEADAS` (`servidor.py`): link público de
documento, dividir/mesclar/apagar páginas, apagar nota.

O `paperless-ngx-mcp` (npm) foi testado e descartado: incompatível com o SDK MCP do FastMCP 4.
