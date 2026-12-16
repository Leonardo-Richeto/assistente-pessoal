# Entrega M4-a: RN-92 (escolha sem acréscimo que o cliente não disse)

Implemente a RN-92 de `docs/regras-de-negocio.md`, aprovada pelo Leonardo em 2026-12-16 (o agente pergunta uma vez).
Hoje uma escolha obrigatória sem acréscimo de preço fica pendente e segura o resumo e a confirmação
(`app/services/draft_service.py`, perto das linhas 819-835 e 1806-1814). Com a RN-92: o agente anota o item e pergunta
a escolha uma vez; se o cliente seguir sem dizer, a linha vai com "a cozinha escolhe", o resumo e o aviso da equipe
mostram isso e o pedido pode ser confirmado. Escolha que muda o preço continua segurando. Meio a meio, alergia e preço
não mudam. O agente nunca escolhe a opção pelo cliente.

Ponto de partida: `tests/integration/test_m1_opcional_obrigatorio.py` descreve o comportamento atual; ajuste os
casos que a RN-92 muda e acrescente os que faltarem (pergunta uma vez só; resumo com "a cozinha escolhe";
confirmação sem a escolha; o cliente ainda pode escolher depois; a escolha com preço continua segurando).
Atualize as fichas ou o prompt que citarem o bloqueio antigo (RN-46, P48) só no necessário.

Prefixo do commit: `M4-a RN-92:`. Relatório: `~/entregas/m4a.md`.
