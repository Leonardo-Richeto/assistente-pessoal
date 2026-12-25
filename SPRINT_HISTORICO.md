# Histórico da sprint

Um bloco por passo feito, do mais novo para o mais antigo.

## B3 · instalar o perfil e ensaiar (2026-12-25)

- **Feito:** i7 com o código da branch por bundle, `FILA_PROJETOS` com os dois projetos, base em `fila-base/assistente-pessoal`,
  `fila-integrador:2`; VM com executor novo, `perfis` e a imagem `fila-teste-assistente:1`.
- **Verificado:** `verificar.sh` tudo ok; aceite dentro da imagem do integrador: 1.239 passaram em 153 s, sem rede; teste do
  supervisor na VM: 1.239 passaram em 154 s.
- **Ensaios:** trabalho 10 (assistente: suíte com Postgres na VM, 1.287 passaram) e 11 (agente: 1.419 passaram), concluídos
  entre 12:46 e 12:57, com aviso no Telegram. Um trabalho pequeno leva perto de 9 min, quase tudo teste.
- **Voltar:** `.env.antes-b3`, `fila.env.antes-b3`, `compose.fila.yml.antes-b3`, imagens `:antes-sprint`, `fila-integrador:1` no i7;
  `~/bin/antes-b3` na VM.

## B1 · fila com perfil por projeto (2026-12-25)

- **Feito:** perfil no executor (teste, `.env`, modelo por plano), integrador com vários projetos, limite de reservas por
  projeto.
- **Revisão independente (uma rodada), 11 achados:** todos corrigidos com teste. Os maiores: erro persistente num projeto
  travava o outro; teste vermelho e lento se repetia sem fim; base Git ausente travava o integrador; a imagem de teste
  não rodava por causa do `ENTRYPOINT`.
- **Achado meu:** `FILA_PROJETOS` com vírgula derrubava o servidor, porque o campo exigia JSON, e a variável não chegava ao
  contêiner. Os testes não viam: não liam do ambiente.
- **Risco aceito por ora:** o aceite do integrador roda o código da entrega com o mesmo usuário que lê o token da porta.

## B2 · suíte com Postgres em contêiner (2026-12-25)

- **Verificado no Mac:** 1.272 passaram e 19 foram pulados (só os que pedem um Paperless de verdade), em 75 s, com pico de
  cerca de 400 MB no Postgres.
- Os testes fixam o fuso: em SQLite, o resultado dependia do fuso da máquina.

## A4 · plano e fichas (2026-12-25)

- Fichas 10, 13 e 24 mudadas, Ficha 25 nova, WhatsApp e fábrica de ferramentas arquivados.

## A2 · menos uso do HD (2026-12-25)

- **Verificado no i7:** a primeira rodada copiou 12 dias; a segunda, 2, com 10 pulados. O resultado sai em
  `resultados/cameras.json`, no SSD. Os três backups só gravam o resultado na próxima madrugada.
- **Voltar:** `.env.antes-a2` em cada pasta.

## A1 · causa do liga e desliga (2026-12-25, diagnóstico)

- **Medido:** cerca de 21 partidas por hora desde 2026-10-23, sem leitura nem escrita no disco. Começou quando
  `spindown_time = 120` entrou no `/etc/hdparm.conf`, muito antes da cópia da câmera.
- **Leitura:** relação forte no tempo, não provada. A prova é desligar a parada automática e medir 48 h.
- **Pendente:** precisa do sudo do dono.
