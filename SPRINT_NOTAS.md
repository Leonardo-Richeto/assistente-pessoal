# Notas da sprint

Passagem entre sessões. Sem dado pessoal, IP ou segredo: o repositório é público.

## Estado em 2026-12-25

- Plano escrito em `SPRINT.md`. Nenhum código mudou e nada foi enfileirado.
- Suíte no Mac: 1.217 passaram e 66 foram pulados. Comando: `cd servidor && PYTHONPATH=. uv run pytest -q`.
  Sem `PYTHONPATH=.`, a coleta falha neste Mac.
- `smartctl` no i7 pede sudo; os CSV do `smartd` são legíveis e bastam para o histórico.
- A fila só aceita o agente WhatsApp até o B3.

- Decisões respondidas e execução autorizada pelo Leonardo; ver "Decisões" e "Autorização" no `SPRINT.md`.
- Execução **não iniciada**. Roda num chat próprio, com o prompt abaixo.
- Só o Leonardo consegue: digitar a senha do sudo no i7 (A1 e o que mais pedir) e usar a chave do age (A3).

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
