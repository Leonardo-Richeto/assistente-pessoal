# Entrega M4-c: preço por peso do Chorizo Angus

Na bateria paga de 2026-12-15, linhas 295, 296 e 298 de
`eval/runs/20261215-184203-paid-626553/results.gpt-6.1-terra.jsonl` (numeração começa em 1), o Chorizo Angus tem
"200g" no nome e unidade kg no cadastro. O agente voltou a perguntar e chegou a atribuir o preço à porção.
Não repita a rodada.

1. Antes de mudar a lógica de preço, confira o cadastro (export na pasta do run) e o que o servidor entrega ao
   modelo para esse item (texto da ferramenta, preço, unidade).
2. Se o defeito for de dado do cadastro de teste, diga no relatório e não mude o código de preço.
3. Se for do servidor (por exemplo, o texto entregue ao modelo deixa ambíguo se o preço é por kg ou da porção),
   corrija o mínimo, com teste sintético, sem modelo. O preço cobrado nunca pode mudar sem ficha aprovada: se a
   correção mudar o valor que o cliente paga, escreva a ficha como proposta e pare na ficha.

Prefixo do commit: `M4-c peso:`. Relatório: `~/entregas/m4c.md`.
