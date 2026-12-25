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

## A1, A3 e lote 1 (2026-12-25, tarde)

- **A1:** o dono pôs `spindown_time = 0` às 13:42 (cópia em `/etc/hdparm.conf.antes-a1`); o HD respondeu `standby 0 (off)`.
  Medir em 2026-12-27 pelo atributo 4 do CSV do `smartd` (32079 em 2026-12-25 04:10).
- **A3:** ensaio do pacote de 2026-12-25 03:19 no Mac: 27 tabelas com as linhas iguais, vault com git íntegro, 25 s.
- **C1, C2 e C3:** trabalhos 12, 13 e 14 da fila, revisados e juntados. Deploy às 13:50 com a migração 0012;
  `verificar.sh` tudo ok. Backup antes: 13:49.
- **C1:** `ALERTAS_BACKUPS=cameras` hoje. `assistente`, `paperless` e `fotos` entram em 2026-12-26, quando o backup da
  madrugada gravar o resultado de cada um (pacote avulso não grava).
- **C3, corrigido depois de medir com dado real:** a mediana diária deixava a previsão 30% abaixo do real; a média com teto
  no percentil 95 ficou com viés de 0,7% e erro médio de 17%. Assinatura que mudou de preço mais de 20% sumia da lista.
- **Voltar:** imagens `assistente-*:antes-lote1`, `.env.antes-lote1`. A 0012 só acrescenta.

## Lote 2 (2026-12-25, 14:50)

- **C4, C5 e C6:** trabalhos 15, 16 e 17, revisados e juntados; banco na 0013; `verificar.sh` tudo ok. Backup antes: 14:50.
- **C4, corrigido na revisão:** o CSV do `smartd` está em hora local, não em UTC. Primeiro alerta real: 542 partidas do HD no
  último dia medido, enviado ao Telegram. É o efeito antigo do A1 e deve se resolver sozinho.
- **A1, primeiro sinal:** partidas em 32295 às 14:09 e às 14:39 (antes, cerca de 21 por hora).
- **C5:** conferência manual ok às 14:52, com 3 trechos lidos pelo `ffprobe`; `camera-conferencia` já em `ALERTAS_BACKUPS`.
- **C6:** os hooks do Mac apontam para esta pasta e já usam o resumo 3, sem reinstalar.
- **Voltar:** imagens `assistente-*:antes-lote2` e `.env.antes-lote2`.

## Lote 3 (2026-12-25, 15:15)

- **C8:** trabalho 18, revisado; banco na 0014; `verificar.sh` tudo ok. Backup antes: 15:15.
- **Mudado na revisão:** com o canal fora do ar, tenta de novo a cada 10 min até as 12:00 (antes, desistia em 2 min). O
  contêiner de avisos recebe só `vault/00-inbox`, só leitura. Entregas e horas numa linha cada; uma próxima ação por projeto.
- **Fora do repo:** `compose.fila.yml` ganhou `VAULT_PATH` e o volume (cópia `.antes-lote3`).
- **Voltar:** imagens `assistente-*:antes-lote3`.

## Lote 4 (2026-12-25, 15:44)

- **C9:** trabalho 19, revisado sem mudança; banco na 0015; `verificar.sh` tudo ok. Backup antes: 15:44. Subiu junto a versão
  curta do resumo da manhã.
- **Verificado:** SQLite 1.480 passaram, Postgres 1.534. No i7, só leitura: as três metas medem sem erro e dizem "sem dado".
- **Não verificado:** a mensagem real de domingo. Ela só sai com uma meta criada.
- **Horas por projeto:** só as sessões encerradas depois das 14:51 de 2026-12-25 têm tempo ativo.
- **Voltar:** imagens `assistente-*:antes-lote4`.

## Segurança e testes automáticos (2026-12-25, 16:06)

- **Feito:** aceite das entregas no contêiner `aceite-fila` (`fila-integrador:3`); `controle` sem o disco do host; workflow
  `testes.yml` com a suíte e Postgres.
- **Verificado no i7:** aceite pelo caminho novo com o assistente (1.477 passaram, 179 s) e o agente (1.419, 67 s); o
  contêiner recomeçou limpo entre os dois; `controle` ainda mede o disco e lê as quedas; `verificar.sh` tudo ok.
- **Não verificado:** um pedido inteiro pela fila com o aceite novo; o workflow, que só roda depois do push.
- **Voltar:** `compose.fila.yml.antes-aceite` e `fila-integrador:2`.

## F0 · vault (2026-12-25, 16:40)

- **Feito:** os 9 erros da conferência; `_vida.md` do projeto virou `_vida-pmesp.md` (por SSH, com o ok do dono); tags `rede` e `carro` registradas.
- **Verificado:** conferência repetida no i7 com 0 erros.
- **Marcas desatualizadas:** a falha das 03:35 era da versão antiga do script; à mão, a atual rodou sem erro.
- **HD, parcial:** nenhuma partida das 14:09 às 16:09.

## Conferências automáticas (2026-12-25, 16:50)

- **Feito:** `conferir.py` no i7, só leitura, com duas rodadas no `cron` (2026-12-26 07:25 e 2026-12-27 14:45).
- **Verificado:** rodada manual às 16:45 no ambiente do `cron`; todas as fontes foram lidas.
- **Não verificado:** as rodadas agendadas.
