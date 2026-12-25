#!/usr/bin/env python3
"""Execução durável do Claude Code na VM. Cada tarefa tem sua própria unidade de usuário."""
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid

HOME = Path.home()
ROOT = HOME / "tarefas"
CLAUDE = HOME / ".local/bin/claude"
MAX_RETORNOS = 3
RETRY = 75
FIM = {"concluida", "cancelada", "pausada", "bloqueada"}
RETOMAR = (
    "Retome o pedido original da mesma sessão, com o mesmo escopo e permissões. "
    "Confira git status, log, diff, resultados dos testes e trabalho parcial antes de editar. "
    "Continue da primeira pendência. Não refaça o que já foi entregue. "
    "Se uma operação puder ter produzido efeito externo, não a repita. "
    "Verifique o estado, isole a incerteza e prossiga no restante autorizado."
)


def data():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def gravar(p, valor):
    texto = valor if isinstance(valor, str) else json.dumps(valor, ensure_ascii=False, indent=2)
    with tempfile.NamedTemporaryFile(mode="w", dir=p.parent, delete=False) as f:
        f.write(texto)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, p)
    fd = os.open(p.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def log(d, motivo):
    with (d / "tentativas.log").open("a") as f:
        print(data(), motivo, file=f, flush=True)
        os.fsync(f.fileno())


def pasta(nome):
    if not re.fullmatch("[a-z0-9][a-z0-9_-]{0,47}", nome):
        raise ValueError("Nome inválido. Use minúsculas, números, hífen ou sublinhado.")
    d = ROOT / nome
    if d.is_symlink():
        raise ValueError("Diretório de tarefa inválido.")
    return d


def unidade(d):
    return f"tarefa@{d.name}.service"


def ctl(d, *args, exigir=True):
    return subprocess.run(["systemctl", "--user", *args, unidade(d)], check=exigir)


def ler(d):
    return json.loads((d / "execucao.json").read_text())


def salvar(d, m, fase, motivo):
    m.update(fase=fase, motivo=motivo, atualizado=data())
    gravar(d / "execucao.json", m)
    log(d, motivo)


@contextlib.contextmanager
def trava(p, op=fcntl.LOCK_EX):
    with p.open("a") as f:
        fcntl.flock(f, op)
        yield f


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True, timeout=10).strip()


def identidade(repo):
    if repo.resolve() != Path(git(repo, "rev-parse", "--show-toplevel")).resolve():
        raise ValueError("Indique a raiz da cópia Git.")
    return [repo.stat().st_ino, git(repo, "rev-parse", "--abbrev-ref", "HEAD")]


def copiar(d):
    """Snapshot privado dos arquivos versionados no disco, sem histórico Git ou credenciais."""
    if d.exists():
        raise FileExistsError("Nome já usado")
    origem = HOME / "agente-whatsapp"
    raiz = HOME / "trabalhos" / d.name
    raiz.mkdir(parents=True, mode=0o700)
    repo = raiz / "repo"
    repo.mkdir()
    base = git(origem, "rev-parse", "HEAD")
    nomes = subprocess.check_output(["git", "-C", origem, "ls-files", "-z"]).split(b"\0")
    for nome in filter(None, nomes):
        p = Path(os.fsdecode(nome))
        if (any(n.startswith(".env") or n in ("sessions", "secrets", ".ssh") for n in p.parts)
                or p.is_relative_to("eval/runs") or p.suffix in (".pem", ".key", ".p12")):
            continue
        src = origem / p
        if src.resolve() != src or not src.is_relative_to(origem):
            raise ValueError("Link na cópia de origem")
        if not src.exists():
            continue
        dest = repo / p
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(src.read_bytes())
        dest.chmod(0o755 if src.stat().st_mode & 0o111 else 0o644)
    if git(origem, "rev-parse", "HEAD") != base:
        raise ValueError("A origem mudou durante a cópia")
    for sub in repo.rglob("*"):
        if sub.is_dir():
            sub.chmod(0o755)
    gravar(raiz / "origem.txt", base + "\n")
    git(repo, "init", "-q", "-b", "tarefa-" + d.name)
    git(repo, "add", "-f", ".")
    git(repo, "-c", "user.name=VM dev", "-c", "user.email=vm@localhost",
        "-c", "commit.gpgSign=false", "commit", "-qm", "Base isolada " + base)
    # O Compose exige estas variáveis até para carregar a configuração do perfil de teste.
    with (repo/".git/info/exclude").open("a") as f:
        f.write("\n.env\n")
    gravar(repo / ".env", "DB_USER=test\nDB_NAME=test\nDB_PASSWORD=test\nWAHA_API_KEY=fake\n"
           "WAHA_DASHBOARD_PASSWORD=fake\nWHATSAPP_SWAGGER_PASSWORD=fake\n")
    return repo


def cadastrar(d, repo, pedido, modelo=None, effort=None):
    repo = Path(repo).resolve(strict=True)
    if not repo.is_relative_to(HOME.resolve()) or repo == HOME or repo.is_relative_to(ROOT):
        raise ValueError("Use uma cópia Git de desenvolvimento no diretório do usuário.")
    if repo.is_relative_to((HOME / "agente-whatsapp").resolve()):
        raise ValueError("Cópia reservada ao Remote Control. Use uma cópia Git separada.")
    texto = (sys.stdin.read(96001) if pedido == "-" else Path(pedido).read_text()).strip()
    if not texto or len(texto.encode()) > 96000:
        raise ValueError("Pedido vazio ou maior que 96 kB.")
    m = dict(repo=str(repo), identidade=identidade(repo), base=git(repo, "rev-parse", "HEAD"),
             sessao=str(uuid.uuid4()), hash=hashlib.sha256(texto.encode()).hexdigest(),
             modelo=modelo or os.environ.get("TAREFA_MODELO", "claude-sonnet-5-5"),
             effort=effort or os.environ.get("TAREFA_ESFORCO", "medium"), tentativas=0, retornos=0)
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,79}", m["modelo"]) or m["effort"] not in ("low", "medium", "high"):
        raise ValueError("Modelo ou esforço inválido.")
    # mkdir exclusivo: nem uma segunda solicitação nem um diretório legado viram tarefa nova.
    d.mkdir(mode=0o700)
    gravar(d / "pedido.md", texto)
    gravar(d / "sessao.txt", m["sessao"] + "\n")
    salvar(d, m, "pronta", "Pedido registrado")


def eventos(d):
    p = d / "eventos.jsonl"
    if p.exists():
        with p.open(encoding="utf-8", errors="replace") as f:
            for linha in f:
                try:
                    e = json.loads(linha)
                except ValueError:
                    continue  # um corte de energia pode deixar a última linha parcial
                if isinstance(e, dict):
                    yield e


def resumo(d):
    total, ultima, fim, sessoes = 0, "-", None, set()
    for e in eventos(d):
        if e.get("session_id"):
            sessoes.add(e["session_id"])
        if e.get("type") == "result":
            fim = e
        if e.get("type") == "assistant":
            for bloco in e.get("message", {}).get("content", []):
                if isinstance(bloco, dict) and bloco.get("type") == "tool_use":
                    total += 1
                    ultima = bloco.get("name")
    return total, ultima, fim, sessoes


def estado(d):
    m = ler(d) if (d / "execucao.json").is_file() else {}
    total, ultima, fim, _ = resumo(d)
    p = d / "eventos.jsonl"
    idade = int(time.time() - p.stat().st_mtime) if p.exists() else "-"
    fase = m.get("fase", "legado")
    print(f"tarefa={d.name} estado={fase} ferramentas={total} ultima={ultima} sem_novidade_ha={idade}s")
    if m:
        print(f"{m['motivo']} | tentativas={m['tentativas']} | {m['atualizado']}")
        print(f"cópia={m['repo']}")
    if fim:
        print(f"resultado={'erro' if fim.get('is_error') else 'ok'} turnos={fim.get('num_turns')}")
        print((fim.get("result") or "")[-600:])
    elif not p.exists() and not m:
        print("Sem registros.")
    return fase


def comando(d, m, texto, retomar):
    op = "--resume" if retomar else "--session-id"
    projeto = "tarefa-" + d.name
    if not retomar:
        texto += (f"\n\nUse o projeto Compose {projeto} para testes isolados. "
                  "Trabalhe localmente na cópia indicada. Preserve alterações existentes. "
                  "Não publique, envie mensagens ou modifique produção.")
    # Mesmas permissões nas tentativas. Nunca copiar o modo sem confirmações do piloto.
    return [str(CLAUDE), "-p", RETOMAR if retomar else texto, op, m["sessao"],
            "--model", m["modelo"], "--effort", m["effort"],
            "--output-format", "stream-json", "--verbose", "--permission-mode", "dontAsk",
            "--tools", "Read,Glob,Grep,Edit,Write,TodoWrite,Bash",
            "--allowedTools", "Read", "Glob", "Grep", "Edit", "Write", "TodoWrite",
            "Bash(git status *)", "Bash(git diff *)", "Bash(git log *)", "Bash(git ls-files *)",
            f"Bash(docker compose -p {projeto} --profile test run --rm --build tests)",
            f"Bash(docker compose -p {projeto} --profile test run --rm --build tests pytest *)",
            f"Bash(docker compose -p {projeto} --profile test rm -sf db-test redis-test)",
            f"Bash(docker compose -p {projeto} --profile test rm -sf db-test)",
            "--disallowedTools", "Read(~/agente-whatsapp/**)", "Edit(~/agente-whatsapp/**)", "Agent", "WebFetch", "WebSearch", "Read(./.env*)",
            "Edit(./.env*)", "Read(./secrets/**)", "Edit(./secrets/**)", "Read(./sessions/**)",
            "Edit(./sessions/**)", "Read(~/.claude-token)", "Edit(~/.claude-token)", "Read(~/.claude/**)", "Edit(~/.claude/**)", "Read(~/.ssh/**)", "Edit(~/.ssh/**)",
            "Read(~/.config/**)", "Edit(~/.config/**)", "Edit(./.claude/**)", "Edit(./.git/**)",
            "Read(~/tarefas/**)", "Edit(~/bin/**)", "Edit(~/tarefas/**)"]


def ambiente(d):
    env = {k: os.environ[k] for k in ("HOME", "USER", "LANG", "PATH", "XDG_RUNTIME_DIR") if k in os.environ}
    token = "".join((HOME / ".claude-token").read_text().split())
    if not token:
        raise ValueError("Login indisponível")
    env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    env["COMPOSE_PROJECT_NAME"] = "tarefa-" + d.name
    return env


def encerrada(d, m):
    _, _, fim, sessoes = resumo(d)
    if sessoes - {m["sessao"]}:
        salvar(d, m, "bloqueada", "Eventos de outra sessão")
    elif fim is not None:
        if (fim.get("session_id") == m["sessao"] and fim.get("subtype") == "success"
                and fim.get("is_error") is False):
            salvar(d, m, "concluida", "Claude encerrou a sessão com sucesso")
        else:
            salvar(d, m, "bloqueada", "Resultado com erro ou incompleto. Confira o relatório")
    else:
        return False
    return True


def executar(d, m, lock):
    repo = Path(m["repo"])
    texto = (d / "pedido.md").read_text()
    if hashlib.sha256(texto.encode()).hexdigest() != m["hash"]:
        raise ValueError("O pedido mudou")
    if (d / "sessao.txt").read_text().strip() != str(uuid.UUID(m["sessao"])):
        raise ValueError("Identificador de sessão divergente")
    if identidade(repo) != m["identidade"] or subprocess.run(
            ["git", "-C", repo, "merge-base", "--is-ancestor", m["base"], "HEAD"]).returncode:
        raise ValueError("A cópia, a branch ou o histórico mudou")
    if m["fase"] in ("rodando", "retentativa"):
        if m["retornos"] >= MAX_RETORNOS:
            raise ValueError("Limite de retomadas atingido")
        m["retornos"] += 1
    env = ambiente(d)
    retomar = m["tentativas"] > 0
    cmd = comando(d, m, texto, retomar)
    m["tentativas"] += 1
    with (d / "eventos.jsonl").open("ab") as out, (d / "erros.log").open("ab") as err:
        if retomar:
            out.write(b"\n")
            out.flush()
        salvar(d, m, "rodando", "Retomando a sessão" if retomar else "Iniciando a sessão")
        proc = subprocess.run(cmd, cwd=repo, env=env, pass_fds=(lock.fileno(),),
                              stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        os.fsync(out.fileno())
    if encerrada(d, m):
        return 0
    if proc.returncode == 0:
        raise ValueError("Saída normal sem resultado verificável")
    if m["retornos"] >= MAX_RETORNOS:
        raise ValueError("Limite de retomadas atingido")
    if proc.returncode > 0 and proc.returncode not in (137, 143):
        raise ValueError(f"Claude saiu com erro {proc.returncode}. Confira erros.log")
    salvar(d, m, "retentativa", f"Interrupção ({proc.returncode}). Aguardando o serviço")
    return RETRY


def worker(d):
    with trava(d / ".worker", fcntl.LOCK_EX | fcntl.LOCK_NB):
        m = ler(d)
        if m["fase"] in FIM or encerrada(d, m):
            return 0
        if m["fase"] not in ("pronta", "rodando", "retentativa"):
            raise ValueError("Estado desconhecido")
        chave = hashlib.sha256(m["repo"].encode()).hexdigest()
        try:
            with trava(ROOT / (".repo-" + chave), fcntl.LOCK_EX | fcntl.LOCK_NB) as lock:
                # A VM do piloto comporta um executor por vez, inclusive após boot.
                with trava(ROOT / ".executor"):
                    return executar(d, m, lock)
        except BlockingIOError:
            salvar(d, m, "bloqueada", "Outra tarefa usa esta cópia")
        except (ValueError, OSError, subprocess.SubprocessError) as e:
            salvar(d, m, "bloqueada", str(e) if isinstance(e, ValueError) else type(e).__name__)
        return 0


def ativar(d):
    if ctl(d, "is-failed", "--quiet", exigir=False).returncode == 0:
        ctl(d, "reset-failed")
    ctl(d, "enable", "--now", "--quiet")


def controlar(d, acao):
    m = ler(d)
    if m["fase"] in ("concluida", "cancelada"):
        raise ValueError("Esta tarefa já terminou")
    if acao == "--retomar":
        if m["fase"] not in ("pausada", "bloqueada", "pronta"):
            raise ValueError("Tarefa já agendada. Consulte --estado")
        with trava(d / ".worker", fcntl.LOCK_EX | fcntl.LOCK_NB):
            if encerrada(d, m):
                raise ValueError("Sessão encerrada ou inconsistente. Confira --estado")
            m["retornos"] = 0
            salvar(d, m, "pronta", "Retomada manual solicitada")
        ativar(d)
    else:
        ctl(d, "disable", "--now", "--quiet")
        with trava(d / ".worker"):
            m = ler(d)
            if not encerrada(d, m) or acao == "--cancelar" and m["fase"] == "bloqueada":
                salvar(d, m, "pausada" if acao == "--pausar" else "cancelada", "Por solicitação do usuário")


def main(args):
    os.umask(0o077)
    ROOT.mkdir(exist_ok=True)
    if args == ["--listar"]:
        for d in sorted(ROOT.glob("*/execucao.json")):
            if not d.parent.is_symlink():
                print(d.parent.name, ler(d.parent)["fase"])
        return 0
    if len(args) < 2:
        raise ValueError("Uso: tarefa.sh nome --delegar pedido | nome [--iniciar] repo pedido | nome --estado/--pausar/--retomar/--cancelar | --listar")
    d = pasta(args[0])
    acao = args[1]
    if len(args) == 2 and acao == "--worker":
        if not os.environ.get("INVOCATION_ID"):
            raise ValueError("A execução exige a unidade de usuário")
        rc = worker(d)
        if rc == 0:
            ctl(d, "disable", "--no-reload", "--quiet", exigir=False)
        return rc
    if len(args) == 2 and acao == "--estado":
        estado(d)
        return 0
    with trava(ROOT / (".controle-" + d.name)):
        if len(args) == 2 and acao in ("--pausar", "--retomar", "--cancelar"):
            controlar(d, acao)
        elif len(args) == 3 and acao == "--delegar":
            cadastrar(d, copiar(d), args[2])
            ativar(d)
        elif (len(args) == 4 and acao == "--iniciar") or (len(args) == 3 and not acao.startswith("-")):
            cadastrar(d, *args[-2:])
            ativar(d)
        else:
            raise ValueError("Argumentos inválidos")
    if len(args) == 3 and acao != "--delegar":  # compatibilidade com quem espera a entrega em primeiro plano
        while ler(d)["fase"] not in FIM:
            time.sleep(3)
            state = subprocess.check_output(["systemctl", "--user", "show", unidade(d),
                                             "-p", "ActiveState", "--value"], text=True).strip()
            if state in ("inactive", "failed") and ler(d)["fase"] not in FIM:
                raise ValueError("Unidade inativa. Consulte --estado e o diário da unidade")
        return 0 if estado(d) == "concluida" else 1
    estado(d)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        sys.exit(f"Tarefa: {e}")

