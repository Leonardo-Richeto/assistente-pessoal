# Notas da sprint

Passagem entre sessões. Sem dado pessoal, IP ou segredo: o repositório é público.

## Estado em 2026-12-25

- Execução em andamento. O estado de cada passo está na tabela do `SPRINT.md`; o que foi feito, no `SPRINT_HISTORICO.md`.
- O código chega ao i7 e à base da fila por `git bundle`. O push está bloqueado no modo automático: fica para o Leonardo.
- `git archive` e o `tar` do Mac: use `git archive`. O `tar` cria arquivos `._*`, que quebram o Alembic no Linux.
- Suíte: `cd servidor && PYTHONPATH=. uv run pytest -q -n 6` (SQLite, 1 min) e o Compose de teste (Postgres, 75 s).
- Na VM há 12 contêineres antigos do agente WhatsApp (`tarefa-att-*`), que ocupam perto de 1,9 GB. Não são desta sprint.
- Só o Leonardo consegue: a senha do sudo no i7 (A1) e a chave do age (A3).

## Prompt para o chat de execução

```text
Execute a sprint do assistente-pessoal, na branch sprint-disco-e-dados. Leia AGENTS.md, SPRINT.md e SPRINT_NOTAS.md.
Eu autorizo tudo o que está no plano: commits, push, merge na main, deploy no i7 e na VM, pedidos na fila, mensagens ao
meu Telegram e uma revisão independente do B1. As decisões já foram respondidas: não pergunte de novo.
Ordem: A1, A2 e B1; depois A4, B2 e B3; depois os lotes 1 a 4 da fase C pela fila, na VM. O A3 entra quando eu puder
usar a chave do age. Se um passo travar, registre e siga com os independentes.
Não mude os horários: a cópia da câmera continua de hora em hora e os backups como estão.
Faça backup antes de cada migração. Depois de cada deploy, rode scripts/verificar.sh; se falhar, volte à versão anterior
e registre. Reinicie o servidor sempre junto com o tailscale.
Junte os comandos que precisam da minha senha de sudo num só pedido, prontos para colar.
Fora: gastos, apagar backup ou gravação além da retenção atual, formatar ou trocar disco, agente WhatsApp (só o trabalho
de ensaio do B3), Alexa, fotos da Nathalia e entrada do iPhone. Nenhum segredo ou dado pessoal no repositório, que é
público. Ao terminar cada passo, atualize a tabela do SPRINT.md, o SPRINT_HISTORICO.md, estas notas e o vault.
```

Modelo da sessão: Opus, effort alto.
