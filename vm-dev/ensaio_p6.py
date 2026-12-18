"""P6. Ensaio manual em pastas temporárias, sem credenciais ou código do projeto.

Uso: python3 vm-dev/ensaio_p6.py [opções SSH] usuario@vm
Sem argumentos simula a VM em subprocessos locais. Não há executor nem push.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile


def exigir(condicao, motivo):
    if not condicao:
        raise ValueError(motivo)


def git(repo, *args):
    env = dict(PATH=os.environ["PATH"], HOME=str(repo.parent), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never",
                           *args], cwd=repo, env=env, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True).stdout.strip()


def novo(repo):
    repo.mkdir()
    git(repo, "init", "-q", "-b", "ensaio")


def etapa(repo, valor):
    # Só o roteiro do ensaio produz commits artificiais nos repositórios descartáveis.
    (repo / "contador").write_text(str(valor))
    git(repo, "add", "contador")
    git(repo, "-c", "user.name=Ensaio", "-c", "user.email=teste@example.invalid",
        "commit", "-qm", f"contador {valor}")
    return git(repo, "rev-parse", "HEAD")


def conferir(repo, sha, valor):
    exigir(git(repo, "rev-parse", "HEAD") == sha, "SHA divergente")
    exigir(git(repo, "ls-tree", "-r", "HEAD") == "100644 blob " +
           git(repo, "rev-parse", "HEAD:contador") + "\tcontador", "árvore inesperada")
    exigir((repo / "contador").read_text() == str(valor), "teste do contador falhou")
    exigir(not git(repo, "status", "--porcelain"), "destino com alterações")


def pacote(repo, nome, base=None):
    arquivo = repo.parent / nome
    git(repo, "bundle", "create", str(arquivo), "refs/heads/ensaio", *(["^" + base] if base else []))
    dados = arquivo.read_bytes()
    return dict(sha=git(repo, "rev-parse", "HEAD"), base=base, projeto="contador-p6",
                digest=hashlib.sha256(dados).hexdigest(), dados=base64.b64encode(dados).decode())


def aplicar(repo, item, base, valor):
    exigir(item["projeto"] == "contador-p6" and item["base"] == base, "projeto ou base incorreta")
    sha = item["sha"]
    exigir(re.fullmatch("[a-f0-9]{40}", sha), "SHA inválido")
    dados = base64.b64decode(item["dados"], validate=True)
    exigir(hashlib.sha256(dados).hexdigest() == item["digest"], "pacote alterado")
    arquivo = repo.parent / "entrada.bundle"
    arquivo.write_bytes(dados)
    git(repo, "bundle", "verify", str(arquivo))
    exigir(git(repo, "bundle", "list-heads", str(arquivo)) == sha + " refs/heads/ensaio",
           "referência inesperada")
    if base:
        exigir(git(repo, "rev-parse", "HEAD") == base, "destino fora da base")
    git(repo, "bundle", "unbundle", str(arquivo))
    exigir(git(repo, "show", "-s", "--format=%P", sha) == (base or ""), "ancestralidade inválida")
    git(repo, "checkout", "-q", "--detach", sha)
    conferir(repo, sha, valor)


def receber(pasta, pedido):
    repo = pasta / "vm"
    base, ida = pedido["base"], pedido["ida"]
    recibo = pasta / "confirmado.json"
    if recibo.exists():
        salvo = json.loads(recibo.read_text())
        exigir(salvo["confirmado"] == ida["sha"], "pedido divergente")
        conferir(repo, salvo["volta"]["sha"], 2)
        return salvo
    novo(repo)
    aplicar(repo, base, None, 0)
    aplicar(repo, ida, base["sha"], 1)
    git(repo, "branch", "-f", "ensaio", "HEAD")
    git(repo, "switch", "-q", "ensaio")
    final = etapa(repo, 2)
    conferir(repo, final, 2)
    resposta = dict(confirmado=ida["sha"], volta=pacote(repo, "volta.bundle", ida["sha"]))
    temporario = pasta / "parcial"
    temporario.write_text(json.dumps(resposta))
    temporario.replace(recibo)
    return resposta


def destino(pedido):
    if pedido["acao"] == "abrir":
        return Path(tempfile.mkdtemp(prefix="p6-", dir="/tmp")).name
    nome = pedido["pasta"]
    exigir(re.fullmatch("p6-[a-z0-9_]{8}", nome), "pasta inválida")
    pasta = Path("/tmp") / nome
    exigir(pasta.is_dir() and not pasta.is_symlink() and pasta.stat().st_uid == os.getuid(), "pasta alheia")
    if pedido["acao"] == "enviar":
        with (pasta / "pendente.json").open("x") as f:
            json.dump(pedido, f)
        return "recebido"
    if pedido["acao"] == "confirmar":
        return receber(pasta, json.loads((pasta / "pendente.json").read_text()))
    raise ValueError("ação desconhecida")


def sessao(ssh, **pedido):
    codigo = Path(__file__).read_text()
    cmd = (["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", *ssh,
            "python3 -I -B -c " + shlex.quote(codigo) + " destino"] if ssh
           else [sys.executable, "-I", "-B", "-c", codigo, "destino"])
    r = subprocess.run(cmd, input=json.dumps(pedido), text=True, stdout=subprocess.PIPE,
                       timeout=40, check=True)
    return json.loads(r.stdout)


def ensaio(ssh):
    with tempfile.TemporaryDirectory(prefix="mac-p6-") as d:
        pasta = Path(d)
        origem = pasta / "mac"
        novo(origem)
        raiz = etapa(origem, 0)
        base = pacote(origem, "base.bundle")
        (origem / "contador").write_text("incompleto")
        (origem / "rascunho").write_text("privado-ficticio")
        # Simular queda antes do commit. Uma sessão limpa só recupera a base.
        novo(pasta / "retomada")
        aplicar(pasta / "retomada", pacote(origem, "interrompido.bundle"), None, 0)
        print("Antes do commit: só a base confirmada", raiz)
        ida_sha = etapa(origem, 1)
        ida = pacote(origem, "ida.bundle", raiz)
        novo(pasta / "sem-base")
        try:
            aplicar(pasta / "sem-base", ida, raiz, 1)
        except subprocess.CalledProcessError as erro:
            exigir("prerequisite commits" in erro.stderr and raiz in erro.stderr, erro.stderr)
        else:
            raise ValueError("incremental aceito sem a base")
        nome = sessao(ssh, acao="abrir")
        print("Destino temporário", nome, flush=True)
        exigir(sessao(ssh, acao="enviar", pasta=nome, base=base, ida=ida) == "recebido", "envio")
        # A conexão de envio terminou. Nenhuma confirmação de aplicação foi recebida.
        sessao(ssh, acao="confirmar", pasta=nome)  # descartar a resposta como numa perda de conexão
        resposta = sessao(ssh, acao="confirmar", pasta=nome)
        exigir(resposta["confirmado"] == ida_sha, "confirmação divergente")
        print("Após envio e perda da confirmação: SHA recuperado", ida_sha)
        volta = pasta / "volta"
        novo(volta)
        aplicar(volta, base, None, 0)
        aplicar(volta, ida, raiz, 1)
        aplicar(volta, resposta["volta"], ida_sha, 2)
        exigir(git(volta, "rev-list", "--count", "HEAD") == "3", "passo duplicado")
        print("Retorno limpo, 3 commits, contador 2", resposta["volta"]["sha"])


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["destino"]:
            print(json.dumps(destino(json.load(sys.stdin))))
        else:
            ensaio(sys.argv[1:])
    except subprocess.CalledProcessError as e:
        sys.exit(e.stderr or "Sessão interrompida")
