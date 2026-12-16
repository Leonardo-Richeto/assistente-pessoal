# Entrega M4-a2: correções do revisor independente na RN-92

O revisor independente leu o commit `7f93f9f` (M4-a, RN-92). Nenhum defeito sério; corrija estes dois, cada um
com teste sintético que falhe antes e passe depois:

1. **Alteração de pedido confirmado, `app/services/order_modifications.py:74` (`_line_view`).** Só lista `choices`;
   ignora "a cozinha escolhe" (`kitchen_pending`) e `choice_text`. Mostre os dois, como o resumo e o aviso da equipe.
2. **Escolha em texto livre com preço no texto, `draft_service.py:1818` e `catalog_choices.py:574`.** Quando o texto
   da escolha cita acréscimo ("+R$ 10", "R$"), `parse_choice_groups` devolve None e a escolha deixa de segurar; o
   pedido fecharia pelo preço base. Correção: texto livre que cita preço continua segurando. Anote na RN-92.

**Fora do escopo (Leonardo, 2026-12-16):** grupo sem acréscimo com opção alcoólica e cliente menor que não escolhe. A loja decide o que manda; não mude a trava de álcool (P30b) nem a RN-92 por isso.

Acrescente também os testes que o revisor sentiu falta: grupo misto (uma opção com acréscimo e outra sem) e linha
antiga sem a marca `priced`.

Prefixo do commit: `M4-a2 RN-92:`. Relatório: `~/entregas/m4a2.md`, curto, para o Leonardo ler no chat.
