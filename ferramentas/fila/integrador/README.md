# Integrador da fila no i7

Faz, nos trabalhos remotos (pedidos pelo celular), o papel que era do Mac: reserva o trabalho, empacota a base do
projeto, passa à `vm-dev`, recebe a volta, roda o aceite e conclui. Decisão do Leonardo em 2026-12-20: nada da fila
roda no Mac.

Montagem (fora do repo, no i7): copie para uma pasta de build este `Dockerfile`, `integrador.sh`, `aceite-*.sh`,
`../cliente_mac.py`, `../unidade.py`, `../canal.py`, os `requirements*.lock` do agente e, em `assistente/`, o
`pyproject.toml` e o `uv.lock` de `servidor/`; `docker build -t fila-integrador:2 .`. Dependência nova num projeto pede
imagem nova.

- Contêiner sem rede (`network_mode: none`), só leitura, usuário `fila` (dono do socket da porta).
- **Um projeto por entrada em `integrador.sh`**, com a base em `/base/<nome>` e o aceite em `aceite-<nome>.sh`. Um
  projeto parado (pausa, pergunta ou erro) não segura o outro: cada um tem a própria reserva.
- Base do agente: repo git montado só leitura em `/base/agente-whatsapp` (árvore do agente sem `eval/runs`, que passa
  do limite de 128 MB). Base do assistente: clone só dos commits, em `/base/assistente-pessoal`. A base Git dos planos
  é um commit desse repo.
- Estado e pastas de revisão: volume `fila-integrador` (`/estado`).
- Segredos: `FILA_TITULAR` e `FILA_TOKEN` (máquina `i7`, papel `integrador`) num env file com modo 600.
- Aceite: suíte do projeto numa cópia, sem rede. No agente, o teste deselecionado falha na base por buscar o
  catálogo na rede.
