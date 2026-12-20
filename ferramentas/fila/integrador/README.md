# Integrador da fila no i7

Faz, nos trabalhos remotos (pedidos pelo celular), o papel que era do Mac: reserva o trabalho, empacota a base do
agente, passa à `vm-dev`, recebe a volta, roda o aceite e conclui. Decisão do Leonardo em 2026-12-20: nada da fila
roda no Mac.

Montagem (fora do repo, no i7): copie para uma pasta de build este `Dockerfile`, `integrador.sh`, `aceite.sh`,
`../cliente_mac.py`, `../unidade.py`, `../canal.py` e os `requirements*.lock` do agente; `docker build -t fila-integrador:1 .`.

- Contêiner sem rede (`network_mode: none`), só leitura, usuário `fila` (dono do socket da porta).
- Base do agente: repo git montado só leitura em `/base/agente-whatsapp` (árvore do agente sem `eval/runs`, que passa
  do limite de 128 MB). A base Git dos planos é um commit desse repo.
- Estado e pastas de revisão: volume `fila-integrador` (`/estado`).
- Segredos: `FILA_TITULAR` e `FILA_TOKEN` (máquina `i7`, papel `integrador`) num env file com modo 600.
- Aceite: `aceite.sh`, unitários do agente numa cópia, sem rede. O teste deselecionado falha na base por buscar o
  catálogo na rede.
