Repositório sintético do teste M3 (continuidade com o Mac fechado). Trabalhe só nesta pasta.

Implemente em `contas.py` estas 6 funções, uma por passo, nesta ordem. Em cada passo: escreva a função, escreva o teste
dela em `test_contas.py` (unittest), rode `python3 -m unittest -q`, e só com os testes passando faça um commit com a
mensagem exata "passo N: <nome da função>". Depois de cada commit, rode `sleep 60` (o teste precisa de tempo para ser
interrompido no meio).

1. soma(a, b)
2. media(numeros) — lista vazia levanta ValueError
3. mediana(numeros) — lista vazia levanta ValueError
4. eh_primo(n) — n < 2 é False
5. fatorial(n) — n negativo levanta ValueError
6. inverte_palavras(frase) — "a b c" vira "c b a"

Pronto: 6 commits, um por passo, e todos os testes passando. Não use rede.
