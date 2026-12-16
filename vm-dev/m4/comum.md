## Regras desta entrega (valem para as 3 do M4)

- Repositório: `~/agente-whatsapp`, branch `sprint-final`. Leia antes `AGENTS.md`, `ACOMPANHAMENTO.md` § 1 e
  `docs/retomada-2026-12-16.md`. Não mexa em `SPRINT*.md`.
- Você está numa VM isolada, sem ninguém olhando. Não pergunte nada: decida o técnico sozinho e registre no relatório.
- **Norte:** resolva cada caso como um bom atendente: claro para o cliente, sem gravar errado, sem bug. Detalhe de
  atendimento e caso de borda você decide sozinho, da forma mais simples, com teste; registre em uma linha em
  "Decidi sozinho". Não multiplique exceções. Só pare e deixe para o Leonardo o que mudar escopo, dinheiro cobrado
  ou algo irreversível: aí escreva a ficha como "proposta", sem código dela, e diga no relatório.
- **Testes:** só com Docker Compose em projeto próprio e `--build`, por exemplo
  `docker compose -p m4 --profile test run --rm --build tests pytest -q tests/...` (o hook `guarda_docker.py` exige).
  Rode os testes do que mudou e, antes do commit, a suíte inteira uma vez. Um processo de teste por vez.
  No fim, `docker compose -p m4 --profile test down`.
- **Proibido:** push, WAHA, mensagem real, rodada paga ou chamada a modelo (OpenAI, Jev ou outro), stack viva,
  ler ou mostrar `.env`, `secrets/` ou sessões do WAHA, stash, reset, limpeza global. Prefira mudar o mínimo.
- **Commit:** um commit local por entrega, no fim, só com os arquivos da entrega, mensagem em português começando
  com o prefixo indicado abaixo e terminando com a linha
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Se a suíte falhar por causa sua, corrija antes.
  Se falhar por algo que já falhava antes, registre e faça o commit mesmo assim.
- **Relatório:** escreva `~/entregas/<entrega>.md` (fora do repo), curto, em português, para ler no celular:
  Resultado (1 frase), Antes/depois (o que o cliente ou a loja vê), Mudou (`arquivo:linha`), Verificado (teste e
  resultado real), Não verificado, Decidi sozinho, Decisão do Leonardo (ou "nenhuma"), commit.
- Se for interrompido e retomado: confira `git log`, `git status` e os testes antes de mudar algo; não refaça o que
  já está em commit.
