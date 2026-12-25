# Notas da sprint

Passagem entre sessões. Sem dado pessoal, IP ou segredo: o repositório é público.

> **Sessão nova, comece aqui.** Se o Leonardo pedir para continuar, fechar a sprint ou fazer o que falta, execute o
> "Prompt da próxima sessão", no fim deste arquivo, sem pedir que ele o cole. Antes de 2026-12-26 07:25 não há nada
> liberado. Até 2026-12-27 14:45, só F1 e F2. Depois disso, de F1 a F7.

## Estado em 2026-12-25, 16:40

- Todos os passos estão no ar no i7, com o banco na 0015. O push está em dia e os testes do GitHub passaram.
- F0 feito. O próximo é o F1, em 2026-12-26, depois das 07:15.
- Falta o fechamento, abaixo. O prompt da execução já rodado está no histórico do Git.

## Plano do fechamento

| Passo | O quê | Quando | Depende de |
|---|---|---|---|
| F0 | Corrigir os 9 erros da conferência do vault | Feito em 2026-12-25; conferir o relatório de 2026-12-26 | — |
| F1 | Conferir backups, resumo da manhã e tempo das sessões | 2026-12-26, depois das 07:15 | — |
| F2 | Ligar os avisos dos outros backups | 2026-12-26 | F1 |
| F3 | Medir o HD | 2026-12-27, depois das 14:00 | — |
| F4 | Juntar a branch na `main` | 2026-12-27 | F1, F3 |
| F5 | Atualizar a instância da Nathalia | 2026-12-27 | F4 |
| F6 | Limpar as sobras | 2026-12-27 | F5 |
| F7 | Fechar a sprint | 2026-12-27 | todos |

### Conferências automáticas no i7
O `cron` do i7 roda `/srv/assistente/conferencias/conferir.py` em 2026-12-26 07:25 e 2026-12-27 14:45. Ele só lê e grava um
JSON por rodada na mesma pasta (`ultimo.json` é o mais novo; `cron.log`, a saída). Cobre o "Pronto" do F0, o F1, os alertas
do F2 e o F3. Leia os JSON antes de conferir à mão. `FALHOU` e `NÃO LI` pedem investigação; `SEM DADO` em sessões
quer dizer que nenhuma sessão encerrada chegou ainda. As ações (F2 e F4 a F7) continuam com o Claude, na sessão.

### F0 · Vault, só pelo conector
O relatório está no i7, em `/srv/assistente/logs/vault-lint/ultimo.md`. Corrija campo faltando, frontmatter quebrado e tag
fora do registro (registre a tag, se ela fizer sentido). Para o nome repetido, confira os links antes de renomear.
**Feito:** os 9 erros; `_vida.md` do projeto virou `_vida-pmesp.md`, com o ok do Leonardo, e os 4 links foram trocados.
**Pronto:** o relatório da madrugada seguinte com 0 erros e sem o aviso "não consegui consultar as marcas".

### F1 · Conferências de 2026-12-26
1. `/srv/assistente/resultados/`: `assistente.json`, `paperless.json` e `fotos.json` da madrugada, com resultado bom. Só o
   backup agendado grava esses arquivos. Falhou: veja o `journalctl` do serviço e corrija antes de seguir.
2. Tabela `notificacoes`: aviso do tipo `manha` como `enviada` às 06:30. Saiu: marque a 9.1 no `PLANO.md`.
3. Tabela `sessoes`: sessões encerradas depois de 2026-12-25 14:51 com `ativo_min` preenchido. Vazio: veja os hooks em
   `ferramentas/sessoes`. A sessão só chega depois de encerrada, pelo envio de hora em hora.
4. Backup da instância da Nathalia feito às 03:26.

### F2 · Avisos dos backups
Copie o `.env` do i7. Ponha `ALERTAS_BACKUPS=cameras,camera-conferencia,assistente,paperless,fotos` e recrie `workers`.
**Pronto:** nenhum alerta `backup_sem_resultado` aberto depois de 10 min.

### F3 · HD
Atributo 4 no `attrlog` do `smartd` (hora local). Referência: 32295 em 2026-12-25 às 14:39, com o ajuste desde as 13:42.
Antes eram cerca de 500 por dia. Parcial: 32295 também às 16:09, nenhuma partida em 2 h. **Pronto:** menos de 100 em 24 h, e o alerta `disco_partidas` resolvido sozinho.
Se continuar alto, o ajuste não era a causa: registre e investigue, sem trocar disco nem horário.

### F4 · `main`
Confira a rodada do GitHub da branch. Faça o merge por avanço rápido e peça o push ao Leonardo.

### F5 · Instância da Nathalia (hoje em `926fbf2`, banco 0008)
Só banco, vault, arquivos e o uso comum. Sem fila, VM, avisos nem controle: o Compose já deixa tudo isso desligado.
1. **Antes do código:** backup com `ASSISTENTE_HOME=/srv/assistente-nathalia`, cópia do `.env` e a imagem atual com a tag
   `:antes-atualizacao`.
2. **Antes do código:** acrescente ao `.env` dela as 10 variáveis novas, vazias: `HA_URL`, `HA_TOKEN`, `HA_ALEXA_PLAYER`,
   `HA_ALEXA_AVISO`, `CASA_CONFIG`, `CONTROLE_URL`, `CONTROLE_TOKEN`, `CONTROLE_PROJETO_NATHALIA`, `FILA_TITULAR`, e
   `FILA_ENFILEIRAR=false`. Sem elas, o `conferir_env` recusa e o backup dela para.
3. O `atualizar.sh` pediria a senha do sudo, porque `deploy/vault` mudou. Não é preciso: a mudança é só da conferência do
   vault do dono. Faça à mão, na pasta dela: `git pull --ff-only`, `docker compose build`, `up -d servidor tailscale`,
   `verificar.sh`, e grave o commit em `.atualizado`. O Funnel pode levar 20 min para voltar: espere, não recrie de novo.
4. **Pronto:** `verificar.sh` ok, banco na 0015, um backup avulso bom, nenhuma ferramenta de fila ou controle na lista e
   as contagens de gastos, ponto e atividades iguais às de antes. Compare só os números; não leia o conteúdo dela.
5. Falhou: volte o código e a imagem. As migrações só acrescentam, mas teste o código antigo antes de liberar.

### F6 · Limpeza (aprovada em 2026-12-25)
- **i7:** `.env.antes-*`, `.env.bak-*`, `fila.env.antes-*` e `compose.fila.yml.antes-*`; imagens `assistente-*:antes-*`, menos
  `antes-lote4`; `fila-integrador:1`; a pasta `/srv/assistente/conferencias` e as linhas dela no `crontab`.
- **VM:** contêineres parados `tarefa-att-*`. Veja antes o que há dentro. Algo inesperado: pergunte.
- Não toque em volumes, backups, gravações nem no que não está nesta lista.

### F7 · Fechamento
Atualize `PLANO.md`, `docs/analise-da-estrutura.md` e o vault. Peça o ok para apagar os três `SPRINT*.md`.

### Do Leonardo, sem travar o plano
- Guardar a chave dos backups no app Senhas: `pbcopy < ~/identidade-assistente.txt`. Lembre no fim de cada sessão.
- Colar o texto novo no Projeto do Claude: `pbcopy < docs/projeto-assistente.txt`.

### Depois do fechamento (precisa do ok do Leonardo)
Recomendação: nada novo na fila até 2027-01-31. Nessa data, medir quantos resumos e avisos levaram a uma ação.
Candidatos: P11.3 (projetos do PC do trabalho), arquivar `revisao_fila.py` e `metricas_fila.py`, metas e segunda cópia.

## Prompt da próxima sessão

```text
Feche a sprint do assistente-pessoal, branch sprint-disco-e-dados. Leia AGENTS.md e SPRINT_NOTAS.md e siga o
"Plano do fechamento", de F1 a F7. Confira também o "Pronto" do F0. Comece pelos resultados
em /srv/assistente/conferencias no i7. Veja a data de hoje e faça todos os passos já liberados por ela. Se faltar
data para um passo, registre e diga quando voltar.
Está aprovado: F0 a F6, com deploy no i7, atualização da instância da Nathalia, merge na main e a limpeza listada.
Acesso ao i7: ssh -i ~/.ssh/i7_claude -o BatchMode=yes leonardo@i7.
Restrições: o push é meu; não mude horários; fora da F6, nada apagado sem o meu ok; faça backup antes de cada
migração; reinicie o servidor sempre junto com o tailscale; vault só pelo conector; nenhum segredo no chat ou no
repositório, que é público. Corrija sozinho o que for simples e traga as perguntas só no final.
Ao terminar, atualize SPRINT_NOTAS.md, SPRINT_HISTORICO.md e o vault, e lembre a chave dos backups.
```

Modelo da sessão: Opus, effort médio.
