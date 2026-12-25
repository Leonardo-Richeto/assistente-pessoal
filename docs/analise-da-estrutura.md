# Análise da estrutura do assistente

Feita em 2026-12-25 pelo Opus 5.6, a pedido do Leonardo, com leitura do código e medidas no i7 (só leitura). Os números
de uso pessoal ficam no vault.

## Conclusão

A base é boa e segura: vale continuar nela, sem reescrever. O problema não está na arquitetura. Está em três pontos:

1. **O sistema falhava em silêncio.** Duas tarefas do i7 falhavam toda madrugada e ninguém soube. Os avisos gerais (C1),
   no ar desde 2026-12-25, são o passo que mais muda isso.
2. **A maior parte do código cuida de desenvolver o assistente, não de usá-lo.** A fila é a maior área do servidor.
3. **A cópia de segurança tem um só lugar**, num disco com alerta de SMART. O ensaio de 2026-12-25 mostrou que o
   pacote restaura inteiro.

## Como está montado

| Área | Linhas em `servidor/assistente` | O que faz |
|---|---|---|
| Fila de desenvolvimento | 3.226 (mais 2.283 em `vm-dev` e `ferramentas/fila`) | pedidos pelo celular, executor na VM, integrador |
| Vault | 2.216 | busca, leitura com versão, escrita com commit, barreira de segredo |
| Vida: gastos, ponto, diário, saúde, sessões | 2.012 (mais 819 do Pluggy) | dados e consultas pessoais |
| Base: login, limites, registro, modelos | 1.963 | entrada única e auditoria |
| Casa: DNS, Alexa, controle do i7 | 1.048 | ações fixas em outros serviços |
| Scripts de shell do repositório | 5.323 | backup, restauração, instalação, conferências |

O caminho de uma chamada é um só: Funnel → login com lista de contas → registro → barreira de segredo → trava do vault →
ferramenta → banco ou peça pronta.

## O que está certo e não deve mudar

- **Dois usuários de banco.** A leitura não consegue escrever, e a escrita não consegue apagar.
- **Falha fechada.** Ferramenta fora das listas conta como escrita e é auditada antes de rodar. Ferramenta nova de peça
  pronta fica escondida até ser revista.
- **Ações fixas** no controle do i7 e na fila. Nenhum comando livre chega ao servidor.
- **Um processo por responsabilidade:** servidor, workers, controle, porta da fila e avisos caem e voltam sozinhos.
- **Resposta rápida:** metade das chamadas em até 48 ms e 95% em até 214 ms, nos últimos 14 dias.
- **Testes:** mais linhas de teste (14 mil) que de código do servidor (11 mil).

## Problemas achados e corrigidos nesta sprint

| Problema | Efeito | Correção |
|---|---|---|
| `FILA_PROJETOS` com vírgula derrubava o servidor | segundo projeto impossível em produção | leitura do ambiente e teste que usa o ambiente |
| Porta da fila auditava consulta vazia | cerca de 35 mil linhas por dia, 98% da tabela `auditoria` | só audita recusa e o que muda a fila |
| Lista de notas desatualizadas falhava toda madrugada | a marca de nota velha não chegava ao lint | Compose roda de dentro da pasta |
| Backup sem a configuração da fila e dos avisos | restauração parava num arquivo ausente | pacote leva `config.tar` |
| Erro num projeto da fila travava o outro | fila parada sem aviso | 11 achados da revisão independente, com teste |
| Testes dependiam do fuso da máquina | falha em máquina fora do fuso de São Paulo | fuso fixo nos testes |
| Imagens base sem digest | build de amanhã diferente do de hoje | digest nos dois Dockerfiles |

## Problemas que ficam, por importância

1. **Uma cópia só dos backups.** O pacote já é cifrado, então um segundo lugar não precisa ser de confiança. A decisão atual
   é não ter segunda cópia. A chave que abre o pacote também precisa de uma cópia fora do Mac: sem ela, nenhum backup abre.
2. **O aceite do integrador roda código da entrega ao lado do token da porta.** O código vem de um modelo que lê texto do
   repositório. Hoje o contêiner não tem rede e a entrega nunca entra sozinha. O certo é rodar o aceite em outro contêiner,
   sem o token e sem o estado dos outros projetos.
3. **O contêiner `controle` vê o disco inteiro do i7**, só leitura, inclusive os `.env`. Ele precisa de três coisas: uso dos
   discos, histórico de quedas e `/proc`. Dá para montar só essas três.
4. **Deploy à mão e sem conferência automática no GitHub.** Um workflow que roda a suíte SQLite a cada push custa zero em
   repositório público e avisaria antes do deploy.
5. **As duas instâncias andam em versões diferentes.** A da Nathalia está cerca de três semanas atrás. Correção de
   segurança precisa chegar às duas.
6. **Configuração fora do repositório.** `compose.fila.yml` só existe no i7. Desde 2026-12-25 o backup o leva, e
   `docs/fila-execucao.md` 3.4 tem o modelo atual.
7. **`banco.py` (853 linhas) e `trabalhos.py` (1.378) concentram muito.** Não vale parar para dividir. Cada assunto novo entra
   em módulo próprio, como o C3 faz com `recorrentes.py`.
8. **`revisao_fila.py` e `metricas_fila.py` (543 linhas) não rodam em produção.** Se a medição das cinco entregas (P10) não
   começar até o fim de janeiro de 2027, o melhor é arquivar os dois.
9. **Estados antigos no i7.** Há 11 cópias velhas do `.env` ao lado do atual, todas com segredos.

## Direção recomendada

- **Próximas semanas:** nada novo na fila. O esforço vai para o que chega sem pedir: avisos, resumo da manhã e metas.
- **Regra para ideia nova:** só entra se o dado chega sozinho. O que depende de digitar foi pouco usado até aqui.
- **Medida em 2027-01-31:** quantos dias o resumo da manhã saiu com dado útil e quantos avisos levaram a uma ação.
