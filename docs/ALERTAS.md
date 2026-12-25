# Alertas da casa (Ficha 25)

O serviço `workers` confere as origens a cada 5 min e grava em `alertas`. A caixa de saída (`assistente.notificacoes`)
manda um aviso ao abrir e um ao resolver. A consulta é `consultar_alertas`, só para a conta de `FILA_TITULAR`.

| Origem | Abre quando | Lê |
|---|---|---|
| `backup` | último resultado bom há mais de 26 h, arquivo ausente ou inválido | `<RESULTADOS_DIR>/<nome>.json`, no SSD |
| `pluggy` | duas rodadas seguidas com falha, ou nenhuma boa há mais de 13 h | `sincronizacoes` |
| `pluggy-item` | conexão com estado de erro, ou sem dado novo há mais de 48 h | o item, a cada sincronização (6 h) |
| `disco` | ver "Saúde do armazenamento" | os CSV do `smartd` e `<RESULTADOS_DIR>/<nome>.json`, no SSD |

## Configuração (`.env`)

| Variável | Valor |
|---|---|
| `ALERTAS_BACKUPS` | nomes dos arquivos de resultado, sem `.json`, com vírgula: `assistente,paperless,fotos,cameras`. Vazio desliga a origem |
| `RESULTADOS_DIR` | pasta no host; vazio = `${ASSISTENTE_HOME}/resultados`. Entra no contêiner só para leitura |
| `DISCOS_PAPEIS` | `<modelo>=<papel>`, com vírgula. Papéis: `SSD` e `HD de backup`, um modelo para cada. Vazio desliga a origem `disco` |
| `SMARTD_DIR` | pasta no host com os `attrlog.*.ata.csv` (no Debian, `/var/lib/smartmontools`). Só leitura. Vazio = não monta |
| `HD_ALERTA_ARQUIVO` | caminho no host de `<RESULTADOS_DIR>/hd-alerta.json`. Vazio = não grava, e a consulta fica sem medição |

O nome do backup do assistente é o `COMPOSE_PROJECT_NAME` da instância. Um nome inválido impede o `workers` de subir.
A pasta precisa existir antes de subir o serviço: se faltar, o Docker a cria como root e os scripts de cópia não gravam.

## Saúde do armazenamento

Código em `servidor/assistente/armazenamento.py`. A consulta é `consultar_armazenamento`, com o mesmo acesso de
`consultar_alertas`. A pasta do HD nunca é aberta: o uso e a montagem dele vêm do campo `disco` do resultado de cópia mais
novo entre os nomes de `ALERTAS_BACKUPS`. O resultado `camera-conferencia` não conta, porque não grava no HD.

| Alerta | Abre quando | Vale para |
|---|---|---|
| setores (crítico) | aumento em 7 dias em 5, 187, 197 ou 198 | SSD e HD |
| erros | aumento em 7 dias em 184 ou 199 | SSD e HD |
| liga e desliga | mais de 100 partidas por dia (atributo 4), no último dia medido | SSD e HD |
| leitura | nenhuma linha do `smartd` há mais de 3 dias, ou nenhum arquivo | HD |
| espaço | SSD acima de 85%, HD acima de 90% | SSD e HD |
| montagem (crítico) | a última cópia não achou o HD montado | HD |

- Conta o aumento, não o valor. Valor alto e parado não alerta, e o alerta de aumento se resolve após 7 dias sem subir.
- Disco trocado por outro do mesmo modelo: vale o arquivo com a leitura mais nova, sem comparar com o antigo. Modelo
  diferente: troque-o em `DISCOS_PAPEIS`. Dois discos do mesmo modelo em uso ao mesmo tempo não são atendidos.
- Parte que não pôde ser lida não abre nem resolve o alerta dela; as outras seguem.
- As datas do CSV são a hora local do i7 (conferido em 2026-12-25 pela hora do arquivo).
- O nome do CSV tem o número de série. Ele não vai para o banco, os avisos, o log nem a consulta. Em `DISCOS_PAPEIS`, use só o
  trecho entre `attrlog.` e o primeiro hífen; com hífen, o `workers` não sobe.

### `hd-alerta.json`

O `workers` grava a cada 5 min `setores` (há alerta de setor aberto no HD de backup?), `atualizado_em` e a medição. A cópia da
câmera lê `setores`; `consultar_armazenamento` lê o resto. O arquivo é montado sozinho, com escrita só no `workers`: a
pasta de resultados continua só leitura.

Para ligar, crie o arquivo como o usuário de uid 1000, preencha as três variáveis no `.env` e suba os serviços:

```bash
touch /srv/assistente/resultados/hd-alerta.json
# .env:
#   DISCOS_PAPEIS=<modelo do HD>=HD de backup,<modelo do SSD>=SSD
#   SMARTD_DIR=/var/lib/smartmontools
#   HD_ALERTA_ARQUIVO=/srv/assistente/resultados/hd-alerta.json
```

- Se o arquivo faltar, o Docker cria uma pasta com esse nome, como root: apague-a, crie o arquivo e recrie os serviços.
- Não troque o arquivo por outro (`mv`) com os serviços no ar: o contêiner continuaria ligado ao antigo.
- Ao desligar a origem, esvazie o arquivo (`: > hd-alerta.json`). Senão, um `setores: true` antigo segue parando a câmera.

## Comportamento

- Origem que não pôde ser lida (pasta não montada, banco fora do ar) não abre nem resolve alerta: só vai para o log.
- Canal fora do ar: depois de 5 tentativas, o aviso de alerta volta à fila a cada 1 h. Os avisos da fila de trabalhos não.
- Alerta resolvido antes de o aviso de abertura sair vira um aviso só, com os dois momentos.
- Tirar um nome de `ALERTAS_BACKUPS` resolve o alerta dele na checagem seguinte. Esvaziar a variável desliga a origem e
  deixa abertos os alertas que já estavam.

## Origem nova

Em `servidor/assistente/alertas.py`: campos aceitos em `CAMPOS`, texto fixo em `TEXTOS`, uma função que devolve a lista
completa de `Achado` e a chamada em `conferir`. A chave começa pelo nome da origem.

## Resumo da manhã (Ficha 13)

Às 06:30 (America/Sao_Paulo), a caixa de saída (`assistente.notificacoes vigiar`) manda uma mensagem de até 12 linhas,
montada por regra e sem IA (`servidor/assistente/manha.py`): alertas abertos, trabalhos encerrados desde as 20:00 de
ontem, decisões esperando, gastos de ontem, gastos a conferir, horas de ontem por projeto e próximas ações. Saúde não
entra. O texto não é gravado no banco.

- Um por dia. Se o serviço subir depois das 12:00, o do dia não sai.
- Sem nada em nenhum bloco: "Sem novidade.". Fonte que falhou: "Não consegui ler ...".
- Mais de 12 linhas: cada bloco mantém ao menos uma, e a sobra dele vira "(e mais N)".
- Canal fora do ar: 5 tentativas em 2 min, e depois outras a cada 10 min, até as 12:00.
- Próximas ações: itens da seção "Trabalho em andamento" de `00-inbox/onde-parei.md` que têm "Próximo:" (até 120
  caracteres, sem segredos).

### Montagem do vault

O serviço de avisos é definido fora deste repositório. Para o resumo ler o vault, acrescente a ele:

- um volume **só leitura** com a pasta da nota, e não com o vault inteiro, porque este serviço fala com a internet:
  `<pasta do vault no host>/00-inbox:/vault/00-inbox:ro`;
- a variável `VAULT_PATH=/vault` (o caminho dentro do contêiner).

O usuário do contêiner precisa conseguir ler a pasta. Sem a variável, ou sem a pasta, o resumo sai com "Não consegui
ler as próximas ações.". Antes de subir o serviço com este código, aplique a migração 0014.

## Metas e revisão da semana (Ficha 25)

Domingo às 19:00 (America/Sao_Paulo), a caixa de saída manda uma mensagem montada por regra
(`servidor/assistente/metas.py`): uma linha por meta em vigor, com o feito, o alvo e a mediana das 4 semanas anteriores, e a
pergunta "O que muda na próxima?". Sem meta em vigor, não há mensagem. O texto não é gravado no banco.

- As metas se criam e mudam pelo chat (`definir_meta`), se consultam por `consultar_metas` e se tiram por
  `desfazer_registro`. Uma por tipo: horas num projeto, treinos na semana e sono médio.
- A semana vai de segunda a domingo. As horas seguem `consultar_tempo_projetos`: a sessão entra inteira na semana em que
  terminou.
- "sem dado" não é zero: aparece sem o alvo. Treinos e sono dependem da importação do `export.zip`; se ela parou no meio
  da semana, os treinos trazem "dados até dd/mm". Horas ficam sem dado quando nenhuma sessão da semana tem medida.
- Uma por semana. Canal fora do ar: 5 tentativas em 2 min, e depois outras a cada 10 min, até as 23:00 do domingo.
- As ferramentas existem em toda instância; a mensagem sai só onde roda a caixa de saída.
- Antes de subir os serviços com este código, aplique a migração 0015: sem a tabela `metas`, no domingo à noite a caixa de
  saída não gera nenhum aviso.
