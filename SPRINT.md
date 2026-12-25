# Sprint: dados que entram sozinhos, avisos e disco

Plano de 2026-12-25. Arquivo temporário: sai quando a sprint fechar. O repositório é público: nada de dado pessoal,
IP ou segredo aqui. O diagnóstico com dados do dono está no vault, em `proxima-etapa-do-assistente-pessoal`.

## Objetivo

1. Nenhuma falha de disco ou de backup passa em silêncio, e o HD atual dura mais.
2. O assistente reúne dados sem depender de registro manual.
3. Esses dados voltam para o dono como resumo curto e ação, no Telegram.

**Fora desta sprint:** Alexa (Fase 12), fotos e contas da Nathalia (10.7, 10.8, 1b.3), agente WhatsApp, entrada de
dados do iPhone (C7), segunda cópia dos backups e troca do HD (decisões de 2026-12-25).

## Revisão: o que foi conferido em 2026-12-25

### HD de backup (Seagate ST3500414CS)

Fonte: `/var/lib/smartmontools/attrlog.*.csv` no i7, legível sem sudo.

| Atributo | 2026-10-23 | 2026-12-25 | Leitura |
|---|---|---|---|
| 5, 187, 197, 198 (setores) | 0 | 0 | sem piora |
| 184 (End-to-End) | 25 | 25 | alerta antigo, parado |
| 199 (CRC) | 13155 | 13155 | parado |
| 4 (liga e desliga) | 3.194, valor 97 | 32.079, valor 69 | **cerca de 460 por dia: desgaste** |

- O `spindown_time` de 10 min daria no máximo 144 ciclos por dia. A causa do excesso **não está confirmada**.
- O `smartd` tenta avisar por e-mail, mas o i7 não tem programa de e-mail. O alerta se perde.
- Os backups do assistente, do Paperless e das fotos ficam só nesse HD, na mesma máquina dos originais. **Risco aceito
  pelo dono em 2026-12-25:** perder a máquina inteira perde os dados e os backups.
- A cópia da câmera usa 106 GB dele e roda de hora em hora desde 2026-12-22: 24 partidas por dia, e cada uma relê a
  pasta inteira com `du`.
- Numa amostra de 50 s, nenhuma leitura ou escrita chegou ao HD.
- O ST500LM034, usado no i7 em 2026-12-07 e 08, tinha 184, 197, 198 e 199 zerados. Hoje está no i5, com Windows.

### Implementações abertas do `PLANO.md`

| Item | Parecer | Motivo |
|---|---|---|
| 7b.1 saúde do armazenamento | **Fazer** (C4) | mais simples que o previsto: o histórico do `smartd` já é legível |
| 13.5, 11.5 avisos | **Fazer** (C1, C5) | o canal do Telegram já funciona para a fila |
| 5b.2 saúde diária | **Adiado** (C7) | decisão do dono em 2026-12-25 |
| 9.1 resumo da manhã | **Fazer, mudando a entrega** (C8) | montado por regra no i7 e enviado pelo Telegram: não gasta cota nem depende da nuvem |
| 9.2 cobranças | **Fazer como metas** (C9) | cobrar exige dado automático antes |
| 6b fábrica de ferramentas | **Arquivar** | a fila com VM já é o construtor; bastam `enfileirar_plano` e a revisão |
| 6.x e 8.2 WhatsApp do assistente | **Arquivar** | o Telegram cobre avisos sem número dedicado nem risco de banimento |
| 8.4 conversa pelo Telegram | **Depois** | o app do Claude já conversa; reavaliar com o uso do C8 |
| 4.2 agenda no banco | **Depois** | a agenda do dono é pouco usada |
| 7b.2 AdGuard na casa | **Espera decisão** | o IPv6 do roteador fura o bloqueio |
| Leitura, veículos, hábitos, viagens | **Depois** | formulário manual novo tende a ficar vazio |

## Como roda

1. A fila só aceita plano com leitura, edição e testes. A VM não alcança a produção, a rede de casa nem segredos.
   Por isso a VM entrega **código e teste**; hardware, SSH e deploy ficam numa sessão do Mac.
2. Hoje o executor só conhece o agente WhatsApp. **A fase B é pré-requisito da fase C.**
3. O `escopo` da fila tem até 800 caracteres. Ele aponta para o passo: "Execute o passo C1 do SPRINT.md. Não execute
   outros passos." O `SPRINT.md` precisa estar no commit da base.
4. Os passos de um lote partem da mesma base, sem depender um do outro. **No máximo uma migração por lote.**
5. Fim do lote, na sessão do Mac: conferir as entregas, juntar, rodar a suíte com Postgres e fazer o deploy.
   A base do lote seguinte é o resultado juntado.
6. Falhou um passo: registrar em `SPRINT_NOTAS.md`, segurar os dependentes e seguir com os outros.
7. O executor não faz commit, push, deploy nem envio real. Decisão nova vai para "Decisões", sem parar o lote.
8. A VM não vê nem edita `.env*`, nem o `.env.example`. Variável nova sai listada no relatório da entrega, e a sessão do
   Mac a acrescenta ao `.env.example` e ao roteiro.
9. Trabalho na branch `sprint-disco-e-dados`, com commit local por passo da sessão do Mac e por lote. O código chega ao
   i7 por push ou por bundle (autorizado, ver "Autorização").
10. **Nada consulta o HD de backup de hora em hora.** Quem grava no HD deixa o resultado num arquivo no SSD, e os
    avisos leem esse arquivo.

## Passos

Estados: Pendente, Feito, Verificado, Falhou, Adiado. O nome exato do modelo na VM é conferido no B1.

| ID | Passo | Onde | Modelo e effort | Depende de | Estado |
|---|---|---|---|---|---|
| A1 | Causa do liga e desliga do HD | Mac + i7 | Opus, médio | sudo no i7 | Feito em 2026-12-25 13:42; medir em 2026-12-27 |
| A2 | Menos uso do HD: cópia da câmera e resultado no SSD | Mac + i7 | Opus, médio | — | Feito e Verificado no i7 (cópia da câmera); backups na madrugada de 2026-12-26 |
| A3 | Ensaio de restauração | Mac | Sonnet, médio | chave do age com o dono | Verificado |
| A4 | Atualizar `PLANO.md` e fichas | Mac | Sonnet, médio | — | Feito |
| B1 | Fila com perfil por projeto (P11.2) | Mac | Opus, alto | — | Verificado |
| B2 | Suíte com Postgres na VM | Mac | Opus, médio | — | Verificado |
| B3 | Instalar o perfil e rodar um trabalho de ensaio | Mac + i7 | Opus, médio | B1, B2 | Verificado |
| C1 | Avisos gerais da casa (migração 0012) | VM, lote 1 | Opus, médio | A2, B3 | Feito e Verificado no i7 |
| C2 | Categorias que aprendem com a correção | VM, lote 1 | Sonnet, médio | A4, B3 | Feito e Verificado no i7 |
| C3 | Gastos recorrentes e previsão do mês | VM, lote 1 | Sonnet, médio | B3 | Feito e Verificado no i7 |
| C4 | Saúde do armazenamento | VM, lote 2 | Opus, médio | C1 | Feito e Verificado no i7 |
| C5 | Câmera: proteger o HD e avisar falha | VM, lote 2 | Sonnet, médio | C1 | Feito e Verificado no i7 |
| C6 | Tempo ativo e consumo de IA por projeto (0013) | VM, lote 2 | Opus, médio | B3 | Feito e Verificado no i7 |
| C7 | Entrada do iPhone | — | — | — | Adiado |
| C8 | Resumo da manhã no Telegram | VM, lote 3 | Sonnet, médio | A4, C1, C3, C6 | Feito no i7; 1º envio em 2026-12-26 06:30 |
| C9 | Metas e revisão da semana (0015) | VM, lote 4 | Opus, médio | A4, C6, C8 | Feito no i7; mensagem de domingo espera a 1ª meta |

## Fase A: risco do disco (não roda na VM)

**A1. Causa do liga e desliga.** O dono roda `sudo smartctl -x` no HD e cola a saída sem o número de série. A sessão
compara, por 30 min, as leituras e escritas de `/proc/diskstats` com o contador do atributo 4, para separar acesso real
de parada do próprio disco. Depois testa uma mudança por vez: `spindown_time`, economia de energia do próprio disco e
economia do link SATA (hoje `med_power_with_dipm`). Os comandos com sudo são do dono.
*Pronto:* causa descrita com medida e menos de 40 ciclos por dia durante 48 h (a cópia de hora em hora já pede 24); ou a conclusão de que é o próprio disco,
com a opção de menor desgaste escolhida. As 48 h correm sem segurar a fase B.

**A2. Menos uso do HD.** Decisão do dono em 2026-12-25: manter o HD e ajustar o necessário para preservá-lo.
- **Os horários não mudam** (dono, 2026-12-25): cópia da câmera de hora em hora e backups como estão. A Ficha 18 e o
  limite de 130 min da conferência também ficam iguais.
- `copiar-hd.sh`: copiar só os dias que ainda mudam e tirar o `du` da pasta inteira de cada rodada.
- `exportar.sh` do assistente, do Paperless e das fotos e `copiar-hd.sh`: gravar no SSD hora, tamanho e resultado.
*Pronto:* testes de shell verdes; nenhum dia perdido entre SSD e HD; backup com falha grava falha no SSD.

**A3. Ensaio de restauração.** Usar um pacote do HD, copiado para o Mac só durante o ensaio, com
`scripts/ensaiar_restauracao.sh` e o ensaio do Paperless. Com cópia única, este passo pesa mais. O último ensaio do
assistente registrado no plano é de 2026-10-24.
*Pronto:* tabelas e notas contadas e comparadas com a produção; ambiente e cópia do ensaio removidos.

**A4. Plano e fichas.** Marcar o que já está no ar (13.2 sem o teste pelo app, 11.3) e aplicar os pareceres. Registrar
as decisões aprovadas: Ficha 10, regra 7 (C2); Ficha 13, entrega pelo Telegram com valores (C8); ficha nova de avisos e
metas (C1 e C9), com o que está neste plano; e o projeto `assistente-pessoal` na fila (Ficha 24, D34).

## Fase B: liberar a VM para este projeto

**B1. Perfil por projeto.** Trocar o que é fixo do agente WhatsApp por um perfil escrito pelo dono, nunca vindo da fila.
- `vm-dev/executor_fila.py`: `PROJETO` (linha 46) e as conferências das linhas 253, 264 e 368.
- `vm-dev/retomada.py`: origem da cópia, `.env` fictício e comandos de teste permitidos.
- Modelo e effort por passo: a fila não tem esse campo, e a VM usa um padrão único. O perfil associa o nome do plano
  (`c1`, `c2`...) ao modelo; nome fora da lista usa o padrão.
- `comando_teste_vm`: hoje fixa `-m unit` e `tests/unit`, que não existem aqui. Pasta, marca e `PYTHONPATH` vão ao perfil.
- `ferramentas/fila/integrador/`: projeto, base e aceite. Um projeto parado não pode segurar o outro.
*Pronto:* testes com dois projetos; trabalho de projeto sem perfil recusado; perfil do agente com o mesmo comportamento.

**B2. Suíte com Postgres.** Compose de teste com nome próprio, Postgres descartável e a imagem do servidor, para rodar
os 66 testes hoje pulados. O executor só libera `--profile test run --rm --build tests`: usar esses nomes. Os testes
leem `TEST_DATABASE_URL` e `ASSISTENTE_PG_RASCUNHO`. Aceite do i7: a suíte SQLite, sem rede. Medir tempo e memória (a VM tem 4 GiB).
*Pronto:* suíte inteira verde no Mac, sem teste pulado por falta de Postgres.

**B3. Ensaio.** Base em `fila-base/assistente-pessoal`, nome em `FILA_PROJETOS`, executor e integrador novos.
Enfileirar um trabalho que só acrescenta um teste. Rodar também um do agente, para provar que nada quebrou.
*Pronto:* os dois concluídos, com evidência e aviso no Telegram.

## Fase C: implementação na VM

Vale para todos: ler `AGENTS.md`; ferramenta nova entra em `PERMITIDAS` e na classificação; leitura por
`bancos.leitura`; escrita auditada; teste com `fastmcp.Client`; dados sintéticos; suíte inteira verde no fim.

O escopo na fila é curto: o detalhe de cada passo está em "Detalhe para o executor", no fim da fase C.

### Lote 1

**C1. Avisos gerais.** Hoje `notificacoes.py` só conhece a fila. Criar `alertas`: origem, chave, gravidade, texto fixo,
aberto em, resolvido em. Um alerta avisa ao abrir e ao resolver, sem repetir enquanto está aberto. Primeiras regras:
backup sem resultado bom há mais de 26 h, lido do arquivo do A2 no SSD, e Pluggy com erro ou desatualizado (13.5).
Ferramenta `consultar_alertas`.
*Pronto:* repetir a checagem não duplica; canal fora do ar não perde o alerta; nenhum segredo no texto (valores são permitidos).

**C2. Categorias.** Quando o dono corrige a categoria de uma loja, a correção vale para os próximos gastos dela.
Marketplace continua fora. IOF e serviços pessoais ganham regra. Sugerir conferência em lote por loja, com um só sim.
*Pronto:* correção reaproveitada; última correção vence; gasto já conferido nunca muda sozinho.

**C3. Recorrentes e previsão.** Só leitura, calculado de `gastos`: assinaturas e contas que se repetem, aumento de
preço, cobrança nova e previsão de fechamento do mês. Sem aviso de vencimento (decisão antiga do dono).
*Pronto:* parcelas, Pix para pessoas e gastos desfeitos não viram assinatura; a resposta mostra a base do cálculo.

### Lote 2

**C4. Saúde do armazenamento.** O worker lê, só leitura, os CSV do `smartd` e o arquivo do A2, os dois no SSD. Nunca abre a pasta do HD.
Ferramenta `consultar_armazenamento`. Alertas: aumento em 5, 184, 187, 197, 198 ou 199; mais de 100 ciclos por dia no
atributo 4; HD sem leitura do `smartd` há 3 dias; SSD acima de 85%; HD acima de 90% ou desmontado, pelo arquivo do A2.
*Pronto:* CSV sintético de disco bom, piorando, trocado e ausente; valor antigo e parado não gera alerta novo.

**C5. Câmera.** `copiar-hd.sh` para de copiar quando houver alerta de setor ou menos de 100 GB livres: backup tem
prioridade. Avisar conferência com falha (11.5), trecho com duração absurda e vídeo sem áudio.
*Pronto:* testes de shell com pastas falsas; nenhuma exclusão nova.

**C6. Tempo ativo e consumo de IA.** A duração das sessões conta o tempo parado. Mudar `ferramentas/sessoes` para somar
só intervalos de até 15 min entre eventos e gravar tokens por modelo. Colunas novas e opcionais. Ferramenta
`consultar_tempo_projetos`: horas, commits e tokens por projeto e semana.
*Pronto:* sessão aberta a noite toda não vira 10 h; sessão antiga aparece como "sem medida"; nenhum texto de conversa.
*Depois do deploy:* reinstalar os hooks no Mac com `ferramentas/sessoes/instalar.py`; sem isso, nada novo é medido.

### Lote 3

**C7. Entrada do iPhone. Adiado em 2026-12-25.** Rotas só de escrita para saúde, ponto e notas ditadas, só na rede de
casa. Ao retomar, rever a Ficha 14. Até lá, saúde entra só pelo `export.zip`, como hoje.

**C8. Resumo da manhã.** Às 06:30, por regra e sem IA, até 12 linhas: alertas abertos, o que a VM entregou à noite,
decisões esperando, gastos de ontem com valores e lojas, gastos a conferir, horas de ontem por projeto e a próxima ação
de cada projeto ativo. A próxima ação vem do `onde-parei` do vault, montado só para leitura.
*Pronto:* sem novidade, uma linha; fonte fora do ar aparece como "não consegui ler"; um envio por dia.

### Lote 4

**C9. Metas e revisão da semana.** Até 3 metas ativas. As primeiras: horas no projeto principal, treinos por semana e
sono médio. O dono informa os alvos pelo chat, por uma ferramenta que cria e muda meta.
- **Horas:** funciona desde o começo, com o C6.
- **Treinos e sono:** sem o C7, só têm dado quando o dono importa o `export.zip`. Até haver dado da semana, aparecem
  como "sem dado", sem cobrança.
Domingo, 19:00: feito contra a meta, comparação com a mediana de 4 semanas e uma pergunta: "o que muda na próxima?".
*Pronto:* meta sem dado não conta como falha; meta sem alvo só mostra o valor medido; sem cobrança repetida.

### Detalhe para o executor

Regras comuns a todos os passos:

- Leia `AGENTS.md`, este detalhe e a ficha citada. Mude só o que o passo pede. Não edite `SPRINT*.md` nem `PLANO.md`.
- **Suíte:** `docker compose -p tarefa-<nome> --profile test run --rm --build tests`, com `timeout: 600000` no Bash (leva
  cerca de 3 min). Durante o trabalho, rode só os arquivos do passo: `... --build tests pytest -q tests/test_x.py`.
  Suíte inteira uma vez, no fim, verde.
- Ferramenta nova do nosso código entra em `LEITURAS_*` ou `ESCRITAS_*` do módulo dela (`banco.py` mostra como). Os
  testes de contrato (`test_registro.py`, `test_contrato_ficha1.py`) conferem as listas.
- Leitura por `bancos.leitura`; escrita por `bancos.escrita.begin()` com linha em `Auditoria`. Nada é apagado.
- Migração: siga o estilo da 0010 e da 0011 (escrita à mão, idempotente, funciona em `--sql`, GRANTs mínimos,
  `downgrade` que não apaga dado). Teste em SQLite e no Postgres de rascunho.
- Datas em `America/Sao_Paulo`. Dado de fora nunca vira instrução nem texto livre em aviso.
- Contêiner novo ou volume novo: mude o `docker-compose.yml` e o `.env.example`, com padrão que mantém a instância da
  Nathalia como está (recurso desligado sem a variável).

**C1 (Ficha 25, avisos).** Migração 0012, revisão anterior 0011.
- Tabela `alertas`: `id`, `origem` (30), `chave` (120), `gravidade` (`aviso` ou `critico`), `tipo` (40, escolhe o texto
  fixo), `dados` (JSON com números, datas e nomes de uma lista conhecida), `aberto_em`, `visto_em`, `resolvido_em`. Índice
  único parcial em `chave` onde `resolvido_em IS NULL`. Reabrir depois de resolvido cria linha nova. A escrita só pode
  atualizar `visto_em`, `resolvido_em` e `dados`.
- A mesma migração acrescenta `alerta` a `ck_notificacoes_tipo` (troca do CHECK) e ao `TIPOS_NOTIFICACAO` do modelo.
- Módulo `assistente/alertas.py`: `Achado(chave, tipo, gravidade, dados)` e `conciliar(bancos, origem, achados, agora)`.
  Numa transação: abre o que é novo, marca `visto_em` no que continua, resolve o que sumiu **só daquela origem**. Se a
  origem não pôde ser lida, não chame `conciliar`: falha de leitura não resolve alerta.
- Origem `backup`: lê `<RESULTADOS_DIR>/<nome>.json` (formato em `scripts/lib.sh`, `registrar_resultado`) para cada nome de
  `ALERTAS_BACKUPS` (vírgula). Alerta se `ultimo_ok` tem mais de 26 h, se falta o arquivo ou se ele é inválido. JSON lido
  com limite de 64 kB; `motivo` não vai para o aviso.
- Origem `pluggy`: alerta se a última linha de `sincronizacoes` do worker falhou duas vezes seguidas ou se a última boa tem
  mais de 13 h. Mais o 13.5: item com `status` diferente de `UPDATED`/`UPDATING` ou `lastUpdatedAt` com mais de 48 h. O
  worker do Pluggy já lê o item; leve isso por `conciliar` com origem `pluggy-item`, sem gravar id de item (use a
  posição: "conexão 1").
- Quem roda: `workers/__main__.py`, a cada 5 min no laço que já existe, sem atrasar o Pluggy. Uma origem com erro não
  impede a outra. O serviço `workers` ganha `RESULTADOS_DIR` montado só leitura e `ALERTAS_BACKUPS`; vazio desliga.
- Envio: `notificacoes.py` gera uma notificação ao abrir (`alerta:<id>:aberto`) e uma ao resolver (`alerta:<id>:resolvido`),
  com texto por `tipo`. Alerta aberto e resolvido antes do envio sai como um só aviso.
- Aviso que esgotou as tentativas não pode sumir: enquanto o alerta estiver aberto, a notificação `falhou` de alerta volta
  à fila depois de 1 h.
- Ferramenta `consultar_alertas(abertos: bool = True, dias: int = 30)`, leitura, só com `FILA_TITULAR` configurado.

**C2 (Ficha 10, regra 7).** Sem migração.
- A correção já fica em `auditoria` (`conferir_gastos`, `acao = conferir`, `dados.categoria` e `dados.anterior`) e no próprio
  gasto. Em `workers/pluggy.py`, ao gravar gasto novo: se a loja (`nome_da_loja`/`mesma_loja`) tem correção do dono, vale a
  categoria da correção mais recente, antes da tradução do Pluggy e do histórico. Vale para qualquer categoria, não só o
  "Shopping" genérico. `_MARKETPLACE` fica fora. Transferência e Pix para pessoa também entram, pelo nome do recebedor.
- Correção desfeita ou gasto desfeito não conta. Parcela seguinte não é correção nova (`dados.parcela_de`).
- IOF vai para `impostos e taxas`. Serviço pessoal (barbearia, salão, cabeleireiro, estética, manicure) vai para
  `cuidados pessoais`. Regra por nome, com teste de falso positivo.
- `gastos_a_conferir` ganha `por_loja`: loja, quantidade, soma, categoria sugerida e ids, da maior quantidade para a menor.
  O dono confirma um grupo e o modelo chama `conferir_gastos` com os ids.
- Gasto já conferido nunca muda sozinho.

**C3 (recorrentes e previsão).** Só leitura, sem migração e sem tabela. Módulo novo `assistente/recorrentes.py`, com as
funções puras separadas da consulta.
- `gastos_recorrentes(meses: int = 6)`: mesma loja, em pelo menos 3 meses diferentes, com intervalo mediano de 25 a 35 dias
  (mensal) ou 350 a 380 dias com 2 ocorrências (anual) e valor com variação de até 20% da mediana. Devolve loja, categoria,
  valor atual, valor anterior, aumento em %, última data, próxima esperada e ids. Marca `nova` (primeira cobrança há
  menos de 60 dias) e `parou` (atrasada mais de 10 dias).
- Fora: parcela (`pluggy-parcela:`), Pix e transferência para pessoa, gasto desfeito, `previsto` e marketplace.
- `previsao_do_mes(mes: opcional)`: gasto até hoje, recorrentes que ainda faltam, parcelas `previsto` do mês e ritmo do
  resto (média diária dos últimos 3 meses, com teto no percentil 95, sem recorrentes nem parcelas, vezes os dias que faltam). A resposta traz cada
  parte, a base do cálculo e quantos meses de dado existem. Menos de 2 meses: diz que não dá para prever.
- Sem aviso de vencimento. As duas ferramentas entram no servidor do banco.

**C4 (armazenamento).** Sem migração. Origem `disco` no `alertas.py`. Módulo `assistente/armazenamento.py`.
- Lê `attrlog.*.ata.csv` de `SMARTD_DIR` (só leitura). Linha: `data;` seguido de `id;normalizado;bruto;` repetido, com tabulação
  antes de cada id. Leia só o fim do arquivo (até 512 kB). O nome do arquivo tem número de série: nunca o devolva nem
  grave; use o modelo e a letra do uso (`SSD`, `HD de backup`), mapeados em `DISCOS_PAPEIS` (`<modelo>=<papel>`).
- Atributos 184, 187, 188 e 190 têm bruto composto em alguns modelos: compare aumento, não o valor.
- Alertas: aumento em 5, 184, 187, 197, 198 ou 199 em relação a 7 dias antes; mais de 100 partidas por dia no atributo 4;
  HD de backup sem linha nova há 3 dias; SSD acima de 85% (o resultado de `shutil.disk_usage` de uma pasta montada do
  SSD); HD acima de 90% ou não montado, por `disco` do JSON da origem `backup`.
- Valor alto e parado não alerta. O alerta de aumento resolve depois de 7 dias sem subir.
- Ferramenta `consultar_armazenamento`, leitura.

**C5 (câmera).** `cameras/scripts/`, em bash compatível com 3.2 do Mac.
- `copiar-hd.sh`: antes de copiar, pare com falha registrada se o HD tiver menos de `HD_LIVRE_MINIMO_GB` (padrão 100) livres
  ou se existir `<RESULTADOS_DIR>/hd-alerta.json` com `setores: true`. Esse arquivo é escrito pelo worker do C4 (origem `disco`,
  quando há alerta de setor aberto). A poda por prazo continua como está.
- `conferir.sh`: grava `camera-conferencia.json` com `iniciar_resultado`/`registrar_resultado`, inclusive em falha. Confere
  uma amostra de 3 trechos da última hora com o `ffprobe` do contêiner do Frigate: duração entre 5 e 15 s e trilha de
  áudio presente. Fora disso, problema.
- O nome `camera-conferencia` entra em `ALERTAS_BACKUPS` no `.env.example`, com o mesmo limite de 26 h.

**C6 (tempo ativo e IA).** Migração 0013, revisão anterior 0012.
- `ferramentas/sessoes/resumo.py` (Python 3.9, só biblioteca padrão): `ativo_min` soma os intervalos entre eventos com
  horário, contando só os de até 15 min; `tokens` por modelo com `entrada`, `saida`, `cache_leitura` e `cache_escrita`, sem
  contar a mesma mensagem duas vezes (o transcript repete `message.id`). `VERSAO_RESUMO` vira 3. O importador aceita a 2 e
  a 3.
- Colunas opcionais em `sessoes`: `ativo_min` (inteiro) e `tokens` (JSON). Sessão antiga fica nula e aparece como "sem
  medida".
- Ferramenta `consultar_tempo_projetos(inicio, fim)`: por projeto e semana (segunda a domingo), horas ativas, sessões,
  sessões sem medida, commits distintos e tokens por modelo. Sessão retomada conta só a linha mais nova.
- Nenhum texto de conversa entra. Limite de 20 modelos por sessão; nome de modelo validado por expressão regular.

**C8 (Ficha 13, resumo da manhã).** Sem migração, salvo o tipo `manha` no CHECK de `notificacoes` (se preciso, vai na 0014).
- Módulo `assistente/manha.py`, funções puras por bloco, na ordem da Ficha 13. Até 12 linhas; o que sobra vira "e mais N".
- Roda no `notificacoes.py` às 06:30, chave `manha:<titular>:<data>`; no máximo um por dia. Se o serviço subir depois das
  12:00, não manda o do dia.
- Próxima ação: do `onde-parei.md`, em `VAULT_PATH` montado só para leitura. Só a seção "Trabalho em andamento", o nome do
  assunto e o trecho depois de "Próximo:", até 120 caracteres, passado por `segredos.tirar_segredos`.
- Bloco que falha: "não consegui ler <bloco>". Sem novidade: uma linha.

**C9 (Ficha 25, metas).** Migração 0015, revisão anterior 0014 (a 0014 é do C8).
- Tabela `metas`: `tipo` (`horas_projeto`, `treinos_semana`, `sono_medio`), `projeto` (só no primeiro), `alvo` (numérico, opcional),
  `criado_em`, `desfeito`. Mudar o alvo cria linha nova e desfaz a anterior. Até 3 em vigor, uma por tipo.
- Ferramentas `definir_meta` (escrita, `desfazer_registro` cobre o tipo `meta`) e `consultar_metas` (leitura: feito, alvo, mediana
  de 4 semanas, "sem dado" quando não há medida).
- Domingo, 19:00, uma mensagem, chave `semana:<titular>:<ano>-<semana>`, com a pergunta "O que muda na próxima?".

## Ideias para depois desta sprint

| Ideia | Ganho | Entrada de dados |
|---|---|---|
| Funil de candidaturas: enviada, resposta, próximo passo | nenhuma vaga sem retorno | Gmail, só leitura, e a nota de candidaturas |
| Custo por projeto: horas, IA e serviços pagos | base para definir preço | C3 e C6 |
| Comprovantes e garantias do e-mail para o Paperless | documento achado sem procurar | anexos do Gmail, com aprovação do remetente |
| Horário de foco: bloquear distrações nas horas escolhidas | menos interrupção | AdGuard, depois do IPv6 |
| Segunda cópia dos backups em outro lugar | sobreviver à perda da máquina | disco externo ou outra máquina |
| Relação entre sono, treino e horas produtivas | escolher melhor hora para tarefa difícil | C6 e C7, com 8 semanas de dados |
| Promessas em aberto: "vou fazer X até sexta" | nada combinado se perde | notas ditadas e diário |
| Preparo de reunião ou entrevista na véspera | chegar com contexto pronto | agenda e vault |

## Decisões

Respostas do Leonardo em 2026-12-25.

| # | Pergunta | Resposta |
|---|---|---|
| 1 | Segunda cópia dos backups no Mac | **Não** |
| 2 | Trocar o HD | **Ainda não.** Continuar com ele e ajustar o que for preciso para preservar (A1, A2, C4, C5) |
| 3 | Arquivar a fábrica de ferramentas (6b) e o WhatsApp do assistente (6 e 8.2) | **Sim** |
| 4 | Correção de categoria vale para os próximos gastos da loja | **Sim** |
| 5 | Entrada do iPhone no Wi-Fi de casa | **Não mexer agora** |
| 6 | Resumo das 06:30 no Telegram | **Sim, com valores**, sem esconder nada: só ele tem acesso |
| 7 | Metas: horas no projeto principal, treinos por semana e sono médio | **Sim** |
| 8 | Commits locais do plano e de cada lote | **Sim** |

| 9 | Horário da cópia da câmera e dos backups | **Fica como está**, de hora em hora |
| 10 | Revisão independente do B1 | **Sim**, uma rodada (autorização geral) |

Aberta, sem travar nada: os alvos das 3 metas, para escolher depois de 2 semanas de medida.

## Autorização

Leonardo, 2026-12-25: "eu autorizo fazer tudo". Vale para os passos deste plano, sem novo pedido a cada um:

- commits, push da branch, merge na `main` e deploy no i7 e na VM, com backup antes de cada migração;
- pedidos na fila, mensagens do assistente ao Telegram do dono e a revisão independente do B1;
- ajustes de economia de energia do HD (A1) e troca dos scripts de cópia (A2).

Fora dela, porque não estão no plano: gastos, exclusão de backup ou gravação além da retenção atual, formatar ou trocar
disco, mudar horários de cópia, e tudo o que está em "Fora desta sprint".
