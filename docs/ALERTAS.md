# Alertas da casa (Ficha 25)

O serviço `workers` confere as origens a cada 5 min e grava em `alertas`. A caixa de saída (`assistente.notificacoes`)
manda um aviso ao abrir e um ao resolver. A consulta é `consultar_alertas`, só para a conta de `FILA_TITULAR`.

| Origem | Abre quando | Lê |
|---|---|---|
| `backup` | último resultado bom há mais de 26 h, arquivo ausente ou inválido | `<RESULTADOS_DIR>/<nome>.json`, no SSD |
| `pluggy` | duas rodadas seguidas com falha, ou nenhuma boa há mais de 13 h | `sincronizacoes` |
| `pluggy-item` | conexão com estado de erro, ou sem dado novo há mais de 48 h | o item, a cada sincronização (6 h) |

## Configuração (`.env`)

| Variável | Valor |
|---|---|
| `ALERTAS_BACKUPS` | nomes dos arquivos de resultado, sem `.json`, com vírgula: `assistente,paperless,fotos,cameras`. Vazio desliga a origem |
| `RESULTADOS_DIR` | pasta no host; vazio = `${ASSISTENTE_HOME}/resultados`. Entra no contêiner só para leitura |

O nome do backup do assistente é o `COMPOSE_PROJECT_NAME` da instância. Um nome inválido impede o `workers` de subir.
A pasta precisa existir antes de subir o serviço: se faltar, o Docker a cria como root e os scripts de cópia não gravam.

## Comportamento

- Origem que não pôde ser lida (pasta não montada, banco fora do ar) não abre nem resolve alerta: só vai para o log.
- Canal fora do ar: depois de 5 tentativas, o aviso de alerta volta à fila a cada 1 h. Os avisos da fila de trabalhos não.
- Alerta resolvido antes de o aviso de abertura sair vira um aviso só, com os dois momentos.
- Tirar um nome de `ALERTAS_BACKUPS` resolve o alerta dele na checagem seguinte. Esvaziar a variável desliga a origem e
  deixa abertos os alertas que já estavam.

## Origem nova

Em `servidor/assistente/alertas.py`: campos aceitos em `CAMPOS`, texto fixo em `TEXTOS`, uma função que devolve a lista
completa de `Achado` e a chamada em `conferir`. A chave começa pelo nome da origem.
