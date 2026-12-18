# P6 — Passagem entre o Mac e a VM

Em 18/12/2026 o coordenador executou o roteiro em sessões locais e depois por SSH na VM de desenvolvimento. O teste usa um contador fictício e três commits descartáveis criados pelo próprio roteiro. Nenhum executor da fila recebe permissão de commit.

| Ponto de interrupção | Resultado observado |
|---|---|
| Antes do commit | O destino recuperou o contador em zero. A edição incompleta e o arquivo solto ficaram fora do pacote. |
| Após o envio | Outra sessão abriu o pacote armazenado, verificou a base, o projeto, a integridade e a sequência de commits. O contador passou de um para dois na VM. |
| Após a confirmação | O Mac descartou a primeira resposta. A nova sessão recuperou o recibo existente. A volta terminou com três commits e contador dois, sem repetição. |

Um repositório sem a base rejeitou o pacote incremental. O teste confere o SHA e a árvore em cada destino. Os dados do ensaio ficam em uma pasta temporária no destino, com prefixo `p6-`. A pasta de origem é temporária e fecha ao fim do processo.

Para repetir localmente, execute `python3 vm-dev/ensaio_p6.py`. Para testar a VM, acrescente os argumentos de SSH e o destino de desenvolvimento ao comando. Use somente uma máquina de teste confiável. O roteiro transmite seu próprio código e os dados sintéticos. Não recebe caminhos de projetos nem usa os repositórios de trabalho.

O ensaio cobre a passagem Git em sessões separadas. Não simula uma queda durante a gravação do recibo, uma perda de disco ou a troca automática da reserva de uma tarefa real. A fila continua desligada.
