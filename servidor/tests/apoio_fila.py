"""Apoio dos testes da execução da fila: caminhos, CLI substituta do Claude, git substituto e repositório sintético.

Tudo aqui é SIMULAÇÃO e só existe nos testes:
- `CLAUDE_FALSO` faz o papel do Claude Code: não chama modelo nem rede; escreve eventos stream-json, conta seis passos
  num arquivo de controle fora da cópia e muda um único arquivo da cópia (`contador`: 1 → 2). Modos: `direto`,
  `cair` (SIGKILL no passo 3 da primeira tentativa), `erro` (resultado com erro) e `commit` (move o ramo, como um
  commit feito na cópia: a entrega tem de recusar).
- `GIT_FALSO` responde os subcomandos de leitura usados pelo retomada.py e registra a inicialização do índice.
  O teste com Git real valida o conteúdo do índice.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

SERVIDOR = Path(__file__).resolve().parent.parent


def _dir(local: Path, conteiner: str) -> Path:
    return local if local.is_dir() else Path(conteiner)


VM_DEV = _dir(SERVIDOR.parent / "vm-dev", "/vm-dev")
FERRAMENTAS_FILA = _dir(SERVIDOR.parent / "ferramentas" / "fila", "/ferramentas/fila")
for _p in (VM_DEV, FERRAMENTAS_FILA):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

@pytest.fixture
def pasta_socket():
    """Pasta 0700 com caminho curto: o macOS limita o caminho do socket Unix a 104 bytes e o tmp_path passa disso."""
    pasta = Path(tempfile.mkdtemp(prefix="fila-", dir="/tmp"))
    os.chmod(pasta, 0o700)
    try:
        yield pasta
    finally:
        shutil.rmtree(pasta, ignore_errors=True)


CLAUDE_FALSO = """#!{python}
import json, os, signal, sys
from pathlib import Path
args = sys.argv
resume = "--resume" in args
sid = args[args.index("--resume" if resume else "--session-id") + 1]
assert args[args.index("--permission-mode") + 1] == "dontAsk"
assert os.environ["CLAUDE_CODE_OAUTH_TOKEN"] == "ficticio"
if not resume:
    pedido = args[args.index("-p") + 1]
    projeto = os.environ["COMPOSE_PROJECT_NAME"]
    teste = f"docker compose -p {{projeto}} --profile test run --rm --build tests"
    assert teste in pedido or "O supervisor executa os testes automaticamente." in pedido
    assert f"Bash({{teste}})" in args
ctl = Path(os.environ["HOME"]) / "falso"
modo = (ctl / "modo").read_text().strip()
def evento(**d):
    print(json.dumps(dict(session_id=sid, **d)), flush=True)
evento(type="system", subtype="init")
if modo == "erro":
    evento(type="result", subtype="error", is_error=True)
    sys.exit(1)
passos = ctl / ("passos-" + sid)
feitos = len(passos.read_text().splitlines()) if passos.exists() else 0
for passo in range(feitos + 1, 7):
    with passos.open("a") as f:
        print(passo, file=f)
    evento(type="assistant", message={{"content": [{{"type": "tool_use", "name": "Edit"}}]}})
    if passo == 2:
        Path("contador").write_text("2")
    if passo == 3 and not resume and modo in ("cair", "commit"):
        os.kill(os.getpid(), signal.SIGKILL)
if modo == "commit":
    ref = Path(".git/HEAD").read_text().split()[1]
    Path(".git", ref).write_text("f" * 40 + "\\n")
evento(type="result", subtype="success", is_error=False, result="6 passos")
"""

GIT_FALSO = """#!{python}
import sys, zlib
from pathlib import Path
args = sys.argv[1:]
cwd = Path.cwd()
if args[:1] == ["-C"]:
    cwd, args = Path(args[1]), args[2:]
if args[:2] == ["-c", "core.hooksPath=/dev/null"]:
    args = args[2:]
topo = next((c for c in [cwd.resolve(), *cwd.resolve().parents] if (c / ".git").is_dir()), None)
if topo is None:
    sys.exit(128)
def head():
    texto = (topo / ".git/HEAD").read_text().strip()
    if texto.startswith("ref: "):
        return texto[5:], (topo / ".git" / texto[5:]).read_text().strip()
    return None, texto
def pais(sha):
    bruto = zlib.decompress((topo / ".git/objects" / sha[:2] / sha[2:]).read_bytes())
    cabeca = bruto.split(b"\\0", 1)[1].split(b"\\n\\n")[0]
    return [l[7:].decode() for l in cabeca.split(b"\\n") if l.startswith(b"parent ")]
if args == ["rev-parse", "--show-toplevel"]:
    print(topo)
elif args == ["rev-parse", "--abbrev-ref", "HEAD"]:
    ref = head()[0]
    print(ref.split("/", 2)[2] if ref else "HEAD")
elif args == ["rev-parse", "HEAD"]:
    print(head()[1])
elif args == ["read-tree", "HEAD"]:
    (topo / ".git/index").touch()
elif args == ["update-index", "--skip-worktree", "-z", "--stdin"]:
    assert (topo / ".git/index").exists()
    assert sys.stdin.buffer.read().endswith(bytes([0]))
elif args[:2] == ["merge-base", "--is-ancestor"]:
    alvo = args[2]
    raso = set((topo / ".git/shallow").read_text().split()) if (topo / ".git/shallow").exists() else set()
    fila, vistos = [head()[1] if args[3] == "HEAD" else args[3]], set()
    while fila:
        x = fila.pop()
        if x == alvo:
            sys.exit(0)
        if x in vistos or x in raso or not (topo / ".git/objects" / x[:2] / x[2:]).exists():
            continue
        vistos.add(x)
        fila += pais(x)
    sys.exit(1)
else:
    sys.stderr.write("git substituto: subcomando fora do ensaio\\n")
    sys.exit(2)
"""


def instalar_executaveis(home: Path, bin_dir: Path) -> None:
    """CLI substituta em ~/.local/bin/claude (o caminho do retomada.py) e git substituto num bin do PATH."""
    claude = home / ".local" / "bin" / "claude"
    claude.parent.mkdir(parents=True, exist_ok=True)
    claude.write_text(CLAUDE_FALSO.format(python=sys.executable))
    claude.chmod(0o700)
    bin_dir.mkdir(parents=True, exist_ok=True)
    git = bin_dir / "git"
    git.write_text(GIT_FALSO.format(python=sys.executable))
    git.chmod(0o700)
    (home / ".claude-token").write_text("ficticio")
    (home / "falso").mkdir(exist_ok=True)
    (home / "falso" / "modo").write_text("direto")


def projeto_sintetico():
    """Arquivos fictícios do piloto: um contador, código, um executável e dois privados que não podem viajar."""
    return {
        "contador": ("100644", b"1"),
        "app/main.py": ("100644", b"print('agente ficticio')\n"),
        "scripts/rodar.sh": ("100755", b"#!/bin/sh\necho ok\n"),
        ".env": ("100644", b"SENHA_FICTICIA=nao-viaja\n"),
        "secrets/chave": ("100644", b"privado-ficticio\n"),
    }


def sem_git_real() -> bool:
    return not any((Path(p) / "git").exists() for p in os.environ.get("PATH", "").split(os.pathsep)
                   if "falso" not in p)
