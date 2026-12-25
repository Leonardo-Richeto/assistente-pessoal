# Notas da sprint

Passagem entre sessões. Sem dado pessoal, IP ou segredo: o repositório é público.

## Estado em 2026-12-25

- Plano escrito em `SPRINT.md`. Nenhum código mudou e nada foi enfileirado.
- Suíte no Mac: 1.217 passaram e 66 foram pulados. Comando: `cd servidor && PYTHONPATH=. uv run pytest -q`.
  Sem `PYTHONPATH=.`, a coleta falha neste Mac.
- `smartctl` no i7 pede sudo; os CSV do `smartd` são legíveis e bastam para o histórico.
- A fila só aceita o agente WhatsApp até o B3.

- Decisões 1 a 8 respondidas pelo Leonardo; a tabela está no fim do `SPRINT.md`. Execução **não iniciada**.
- Precisa do Leonardo: sudo no i7 (A1), chave do age (A3), ok de cada push e deploy (A2, B3 e fim de lote).

## Prompt do próximo passo (A1, A2 e B1)

```text
Projeto assistente-pessoal, branch sprint-disco-e-dados. Leia AGENTS.md, SPRINT.md e SPRINT_NOTAS.md. As decisões 1 a 8
já foram respondidas: não pergunte de novo. Comece perguntando só a decisão 9 e siga sem esperar por ela.
Ordem: A1, A2 e B1. Depois A4, B2 e B3; o A3 entra quando o Leonardo puder usar a chave do age.
A1: peça a ele a saída de `sudo smartctl -x` do HD de backup, sem o número de série. Meça por 30 min o /proc/diskstats
contra o atributo 4 e teste uma mudança por vez. Enquanto a medição corre, faça A2 e B1.
A2: cópia da câmera 4 vezes por dia e resultado dos backups num arquivo do SSD. Pronto: testes de shell verdes.
B1: perfil por projeto no executor da VM, no retomada.py e no integrador, com modelo por passo. Pronto: testes com dois
projetos, projeto sem perfil recusado e o agente WhatsApp com o mesmo comportamento.
Junte os pedidos de sudo, push e deploy num só momento. Commit local por passo já está autorizado.
Restrições: nada apagado no HD fora da retenção atual; sem push nem deploy sem ok; não mexer no agente WhatsApp, na
Alexa, nas fotos da Nathalia nem na entrada do iPhone; nenhum segredo ou dado pessoal no repositório, que é público.
Ao terminar cada passo, atualize a tabela do SPRINT.md, o SPRINT_HISTORICO.md e o prompt seguinte nestas notas.
Modelo: Opus, effort alto.
```
