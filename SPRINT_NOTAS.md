# Notas da sprint

Passagem entre sessões. Sem dado pessoal, IP ou segredo: o repositório é público.

## Estado em 2026-12-25, 15:47

- Todos os passos estão no ar no i7, com o banco na 0015. Falta medir o que depende de data (prompt abaixo).
- O push está bloqueado no modo automático: fica para o Leonardo.
- Os três arquivos `SPRINT*.md` só saem com o ok do Leonardo, depois das conferências.

## Prompt das conferências (2026-12-26 e 2026-12-27)

```text
Feche a sprint do assistente-pessoal, branch sprint-disco-e-dados. Leia AGENTS.md, SPRINT.md e SPRINT_NOTAS.md.
Objetivo: conferir o que dependia de data. O acesso ao i7 é por SSH.
1. Em 2026-12-26: confira em /srv/assistente/resultados os JSON dos backups da madrugada (assistente, paperless, fotos).
   Se estiverem bons, acrescente os três nomes em ALERTAS_BACKUPS no .env do i7 (copie o .env antes) e recrie workers.
2. Em 2026-12-26: confira na tabela notificacoes se o aviso do tipo manha saiu às 06:30. Se saiu, marque a 9.1 no PLANO.md.
3. Em 2026-12-27: leia no CSV do smartd as partidas do HD (atributo 4). Eram 32295 em 2026-12-25 às 14:39; antes, cerca
   de 500 por dia. O alerta disco_partidas deve se resolver sozinho.
4. Confira se as sessões novas chegam com ativo_min preenchido.
5. Com os itens 1 a 4 bons (Leonardo aprovou em 2026-12-25): atualize a instância da Nathalia até o commit atual, com
   backup antes. Só banco, vault, arquivos e o uso comum: sem fila, VM, avisos ou controle. Faça o merge na main.
6. Limpeza aprovada: no i7, as cópias .env.antes-* e .env.bak-* e as imagens assistente-*:antes-* (menos a do último
   lote) e fila-integrador:1; na VM, os contêineres parados tarefa-att-*. Antes de apagar contêiner ou volume, veja o
   que há dentro; se houver algo fora do esperado, pergunte.
Pronto: tabela do SPRINT.md, PLANO.md e vault atualizados. Depois peça o ok para apagar os SPRINT*.md.
Restrições: sem push pelo Claude; não mude horários; fora do item 6, nada apagado sem o ok. Modelo: Sonnet, effort médio.
```

## Prompt da execução (já rodado em 2026-12-25)

```text
Execute a sprint do assistente-pessoal, na branch sprint-disco-e-dados. Leia AGENTS.md, SPRINT.md e SPRINT_NOTAS.md.
Eu autorizo tudo o que está no plano: commits, push, merge na main, deploy no i7 e na VM, pedidos na fila, mensagens ao
meu Telegram e uma revisão independente do B1. As decisões já foram respondidas: não pergunte de novo.
Ordem: A1, A2 e B1; depois A4, B2 e B3; depois os lotes 1 a 4 da fase C pela fila, na VM. O A3 entra quando eu puder
usar a chave do age. Se um passo travar, registre e siga com os independentes.
Não mude os horários: a cópia da câmera continua de hora em hora e os backups como estão.
Faça backup antes de cada migração. Depois de cada deploy, rode scripts/verificar.sh; se falhar, volte à versão anterior
e registre. Reinicie o servidor sempre junto com o tailscale.
Junte os comandos que precisam da minha senha de sudo num só pedido, prontos para colar.
Fora: gastos, apagar backup ou gravação além da retenção atual, formatar ou trocar disco, agente WhatsApp (só o trabalho
de ensaio do B3), Alexa, fotos da Nathalia e entrada do iPhone. Nenhum segredo ou dado pessoal no repositório, que é
público. Ao terminar cada passo, atualize a tabela do SPRINT.md, o SPRINT_HISTORICO.md, estas notas e o vault.
```

Modelo da sessão: Opus, effort alto.
