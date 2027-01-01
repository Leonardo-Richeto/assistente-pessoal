# Ferramentas locais

Ferramentas que moram só na máquina do dono, fora deste repositório. Quem carrega é `servidor/assistente/locais.py`.

1. Ponha o módulo numa pasta do i7. Ele define `LEITURAS`, `ESCRITAS` e `criar(bancos, env)` (contrato no topo de `locais.py`).
2. Num arquivo Compose fora do repo, incluído pelo `COMPOSE_FILE`, monte a pasta só para leitura no `servidor` e defina
   `FERRAMENTAS_LOCAIS` com o caminho dentro do contêiner, mais as variáveis do módulo.
3. Recrie o `servidor`. Módulo com erro fica de fora, com a causa no log, e não derruba o assistente.

As regras do `AGENTS.md` valem para elas: sem comando livre, e toda escrita grava uma linha em `auditoria`.
Desligar: tire o arquivo do `COMPOSE_FILE` e recrie o `servidor`.
