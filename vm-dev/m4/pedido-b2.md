# Entrega M4-b2: oferecer o combo quando o cliente pede o avulso

Continuação da M4-b (commit `5f370f0`). Hoje, com o nome do avulso dito inteiro ("2 x salada bacon, s/ maionese"),
a busca vai direto ao avulso e o combo que o contém (Combo X Salada Bacon, R$ 43,90: X Salada Bacon + Batata + Refri)
nunca aparece. Decisão do Leonardo (2026-12-16): oferecer como um bom vendedor, sem ficha nova. Escreva a regra
abaixo como acréscimo aprovado na RN-17 (Oferta complementar) de `docs/regras-de-negocio.md`, com status
"aprovada 2026-12-16 (Leonardo delegou: 'como um bom vendedor')", e implemente.

**Regra:**
- O agente anota o avulso, que é o que o cliente pediu. Nunca troca pelo combo sozinho.
- Se existir combo ativo da loja que contém esse item, o agente cita o combo uma vez no pedido, numa frase curta,
  com o que vem a mais e a diferença de preço por unidade. Exemplo: "Anotei 2 X Salada Bacon sem maionese. Se
  quiser, por mais R$ 16 cada vira combo com batata e refri." Não é pergunta que espera resposta.
- Essa menção vale como a sugestão do pedido (RN-17): depois dela, não sai também a sugestão de bebida.
- Não cita quando: o pedido já tem batata ou bebida; o cliente pediu o resumo ou para fechar; junto do resumo;
  depois de recusa, reclamação ou alergia com item do combo; o combo custa menos que o avulso ou está inativo.
- Se o cliente aceitar ("pode ser o combo"), troca a mesma linha pelo combo, mantendo quantidade e observações
  ("sem maionese"), sem duplicar.

Prefira a solução mais simples que use o que já existe (bloco da sugestão da RN-17, resultado da busca). O servidor
entrega o fato (combo, o que vem a mais, diferença); o modelo escreve a frase. Teste sintético, sem modelo.

Prefixo do commit: `M4-b2 combo:`. Relatório: `~/entregas/m4b2.md`, curto, escrito para o Leonardo ler no chat
(antes/depois com um exemplo de conversa, sem caminhos de código no começo).
