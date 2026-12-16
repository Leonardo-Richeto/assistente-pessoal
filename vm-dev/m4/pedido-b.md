# Entrega M4-b: busca com "s/ maionese"

Na bateria paga de 2026-12-15, linhas 75-77 de
`eval/runs/20261215-184203-paid-626553/results.gpt-6.1-terra.jsonl` (numeração começa em 1; campos `exchanges`,
`search_trace`, `tools`, `problems`), o cliente pediu X Salada Bacon "s/ maionese". A busca tratou "s/ maionese" como
exclusão e só voltou o combo de R$ 43,90; o avulso ativo de R$ 27,90 sumiu. Não repita a rodada.

1. Ache a causa no código da busca com os dados dessas linhas (e confira o cadastro exportado na pasta do run).
2. "Sem maionese" é preparo do item (observação para a cozinha), não filtro de produto. Restrição alimentar e alergia
   seguem as fichas atuais (alergia continua exigindo aceite). Confira se uma ficha aprovada já diz isso.
3. Corrija com teste sintético (sem modelo): o avulso e o combo aparecem; a observação "sem maionese" é preservada.
   Veja também, só para o relatório, se a berinjela omitida (linha 65) tem a mesma causa; não corrija outra coisa.

Prefixo do commit: `M4-b busca:`. Relatório: `~/entregas/m4b.md`.
