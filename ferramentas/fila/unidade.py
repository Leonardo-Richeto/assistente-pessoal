"""Unidade verificável da fila (P7): artefato privado com manifesto, base Git e integridade. Só biblioteca padrão.

Ida (Mac → VM): o commit base bruto e os arquivos da árvore dele. Quem recebe recalcula o SHA-1 do commit a partir do
objeto bruto e a árvore a partir dos arquivos, no formato de objetos do próprio Git; se algum byte mudou, não confere.
Arquivos privados (.env, chaves, sessions, secrets, eval/runs) e links não viajam: vão só o modo e o hash do blob, o
bastante para a árvore conferir.
Volta (VM → Mac): só as mudanças da cópia isolada em relação à base, a árvore Git do resultado e as evidências.
O executor nunca cria commit: se a cópia tiver HEAD diferente da base, a volta é recusada.

O artefato é JSON canônico comprimido (gzip sem data); o hash sha256 dos bytes é o que a fila guarda e o destino
confere antes de abrir. Compatível com Python 3.9 (Mac).
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
import re
import stat
import zlib
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Tuple

FORMATO = "unidade-fila/1"
MAX_ARQUIVOS = 20_000
MAX_DESCOMPACTADO = 128 * 1024 * 1024
MODOS_ARQUIVO = ("100644", "100755")
MODOS_OMITIDOS = ("100644", "100755", "120000", "160000")
_SHA1 = re.compile(r"[0-9a-f]{40}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_RAMO = re.compile(r"[a-z0-9][a-z0-9._-]{0,60}")

Arquivos = Dict[str, Tuple[str, bytes]]  # caminho → (modo, conteúdo)
Omitidos = Dict[str, Tuple[str, str]]  # caminho → (modo, sha1 do blob)


class UnidadeInvalida(ValueError):
    """Artefato ou cópia que não confere. A mensagem não traz conteúdo de arquivo."""


def exigir(condicao, motivo: str) -> None:
    if not condicao:
        raise UnidadeInvalida(motivo)


# ---------------------------------------------------------------- caminhos


def privado(caminho: str) -> bool:
    """Mesmas exclusões da cópia do retomada.py: segredos e registros nunca viajam."""
    p = PurePosixPath(caminho)
    return (any(n.startswith(".env") or n in ("sessions", "secrets", ".ssh") for n in p.parts)
            or caminho.startswith("eval/runs/") or p.suffix in (".pem", ".key", ".p12"))


def eh_git(nome: str) -> bool:
    """`.git` em qualquer caixa e com ponto ou espaço no fim: no APFS do Mac, `.GIT` e `.git.` abrem a mesma pasta."""
    return nome.casefold().rstrip(". ") == ".git"


def conferir_caminho(caminho) -> str:
    exigir(isinstance(caminho, str) and 0 < len(caminho) <= 4096 and "\0" not in caminho, "caminho inválido")
    partes = caminho.split("/")
    exigir(not caminho.startswith("/") and all(p not in ("", ".", "..") for p in partes), "caminho fora da cópia")
    exigir(not any(eh_git(p) for p in partes), "caminho dentro de .git")
    exigir(all(c.isprintable() for c in caminho), "caminho com caractere de controle")
    return caminho


# ---------------------------------------------------------------- objetos do Git


def objeto(tipo: str, dados: bytes) -> Tuple[str, bytes]:
    bruto = f"{tipo} {len(dados)}".encode() + b"\0" + dados
    return hashlib.sha1(bruto).hexdigest(), bruto


def sha_blob(conteudo: bytes) -> str:
    return objeto("blob", conteudo)[0]


def arvore(entradas: Dict[str, Tuple[str, str]]) -> Tuple[str, Dict[str, bytes]]:
    """Árvore Git de {caminho: (modo, sha1)}. Devolve o SHA da raiz e os objetos de árvore brutos."""
    raiz: dict = {}
    for caminho, (modo, sha) in entradas.items():
        *pastas, nome = caminho.split("/")
        no = raiz
        for p in pastas:
            no = no.setdefault(p, {})
            exigir(isinstance(no, dict), "arquivo e pasta com o mesmo nome")
        exigir(nome not in no, "caminho repetido")
        no[nome] = (modo, sha)
    objetos: Dict[str, bytes] = {}

    def montar(no: dict) -> str:
        itens = []
        for nome, valor in no.items():
            if isinstance(valor, dict):
                itens.append((nome + "/", nome, "40000", montar(valor)))
            else:
                itens.append((nome, nome, valor[0], valor[1]))
        itens.sort(key=lambda i: i[0].encode())
        dados = b"".join(f"{modo} {nome}".encode() + b"\0" + bytes.fromhex(sha) for _, nome, modo, sha in itens)
        sha, bruto = objeto("tree", dados)
        objetos[sha] = bruto
        return sha

    return montar(raiz), objetos


def arvore_do_commit(commit: bytes) -> str:
    primeira = commit.split(b"\n", 1)[0]
    exigir(primeira.startswith(b"tree ") and _SHA1.fullmatch(primeira[5:].decode("ascii", "replace")),
           "commit sem árvore")
    return primeira[5:].decode()


def commit_sintetico(arquivos: Arquivos, mensagem: str = "base sintética", pai: Optional[str] = None) -> bytes:
    """Objeto de commit fictício e determinístico (testes e ensaios). Só o roteiro de teste o usa."""
    raiz, _ = arvore({c: (m, sha_blob(d)) for c, (m, d) in arquivos.items()})
    linhas = [f"tree {raiz}"] + ([f"parent {pai}"] if pai else []) + [
        "author Ensaio <teste@example.invalid> 1766080800 -0300",
        "committer Ensaio <teste@example.invalid> 1766080800 -0300", "", mensagem, ""]
    return "\n".join(linhas).encode()


# ---------------------------------------------------------------- empacotar e abrir


def _canonico(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def empacotar(manifesto: dict) -> Tuple[bytes, str]:
    dados = io.BytesIO()
    with gzip.GzipFile(fileobj=dados, mode="wb", mtime=0) as f:
        f.write(_canonico(manifesto))
    bruto = dados.getvalue()
    return bruto, hashlib.sha256(bruto).hexdigest()


def abrir(bruto: bytes, sha256: str) -> dict:
    exigir(_SHA256.fullmatch(sha256 or ""), "hash esperado inválido")
    exigir(hashlib.sha256(bruto).hexdigest() == sha256, "artefato alterado: o hash não confere")
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(bruto)) as f:
            texto = f.read(MAX_DESCOMPACTADO + 1)
        exigir(len(texto) <= MAX_DESCOMPACTADO, "artefato grande demais")
        manifesto = json.loads(texto)
    except (OSError, EOFError, ValueError):
        raise UnidadeInvalida("artefato ilegível") from None
    exigir(isinstance(manifesto, dict) and manifesto.get("formato") == FORMATO, "formato desconhecido")
    return manifesto


def _b64(dados: bytes) -> str:
    return base64.b64encode(dados).decode()


def _de_b64(texto) -> bytes:
    exigir(isinstance(texto, str), "conteúdo inválido")
    try:
        return base64.b64decode(texto, validate=True)
    except ValueError:
        raise UnidadeInvalida("conteúdo não é base64") from None


# ---------------------------------------------------------------- ida


def criar_ida(*, trabalho_id: int, geracao: int, projeto: str, plano_sha256: str, base_git: str, commit: bytes,
              arquivos: Arquivos, omitidos: Optional[Omitidos] = None) -> Tuple[bytes, str]:
    """Empacota a base. Arquivos privados vão para `omitidos` (só modo e hash). Confere antes de devolver."""
    omitidos = dict(omitidos or {})
    publicos: Arquivos = {}
    for caminho, (modo, dados) in arquivos.items():
        if privado(caminho) or modo not in MODOS_ARQUIVO:
            omitidos[caminho] = (modo, sha_blob(dados))
        else:
            publicos[caminho] = (modo, dados)
    manifesto = {
        "formato": FORMATO, "direcao": "ida", "trabalho_id": trabalho_id, "geracao": geracao, "projeto": projeto,
        "plano_sha256": plano_sha256, "base_git": base_git, "commit_b64": _b64(commit),
        "arquivos": [{"caminho": c, "modo": m, "conteudo_b64": _b64(d)} for c, (m, d) in sorted(publicos.items())],
        "omitidos": [{"caminho": c, "modo": m, "blob": s} for c, (m, s) in sorted(omitidos.items())],
    }
    bruto, sha = empacotar(manifesto)
    conferir_ida(abrir(bruto, sha), trabalho_id=trabalho_id, projeto=projeto, base_git=base_git,
                 plano_sha256=plano_sha256)
    return bruto, sha


class Base:
    """Base conferida: arquivos com conteúdo, omitidos e o commit bruto."""

    def __init__(self, base_git: str, commit: bytes, arquivos: Arquivos, omitidos: Omitidos):
        self.base_git, self.commit, self.arquivos, self.omitidos = base_git, commit, arquivos, omitidos

    def entradas(self) -> Dict[str, Tuple[str, str]]:
        e = {c: (m, sha_blob(d)) for c, (m, d) in self.arquivos.items()}
        e.update(self.omitidos)
        return e


def conferir_ida(m: dict, *, trabalho_id: int, projeto: str, base_git: str, plano_sha256: str) -> Base:
    """Confere identidade (trabalho, projeto, plano, base) e integridade (commit → árvore → arquivos)."""
    exigir(m.get("direcao") == "ida", "não é uma ida")
    exigir(m.get("trabalho_id") == trabalho_id and m.get("projeto") == projeto, "trabalho ou projeto divergente")
    exigir(m.get("plano_sha256") == plano_sha256, "plano divergente")
    exigir(m.get("base_git") == base_git and _SHA1.fullmatch(base_git or ""), "base Git divergente")
    commit = _de_b64(m.get("commit_b64"))
    exigir(objeto("commit", commit)[0] == base_git, "o commit não gera o SHA da base")
    exigir(isinstance(m.get("arquivos"), list) and isinstance(m.get("omitidos"), list), "manifesto incompleto")
    exigir(len(m["arquivos"]) + len(m["omitidos"]) <= MAX_ARQUIVOS, "arquivos demais")
    arquivos: Arquivos = {}
    for item in m["arquivos"]:
        exigir(isinstance(item, dict), "item inválido")
        caminho = conferir_caminho(item.get("caminho"))
        exigir(item.get("modo") in MODOS_ARQUIVO and not privado(caminho), "arquivo privado ou modo proibido")
        exigir(caminho not in arquivos, "caminho repetido")
        arquivos[caminho] = (item["modo"], _de_b64(item.get("conteudo_b64")))
    omitidos: Omitidos = {}
    for item in m["omitidos"]:
        exigir(isinstance(item, dict), "item inválido")
        caminho = conferir_caminho(item.get("caminho"))
        exigir(item.get("modo") in MODOS_OMITIDOS and _SHA1.fullmatch(item.get("blob") or ""), "omitido inválido")
        exigir(caminho not in arquivos and caminho not in omitidos, "caminho repetido")
        omitidos[caminho] = (item["modo"], item["blob"])
    base = Base(base_git, commit, arquivos, omitidos)
    exigir(arvore(base.entradas())[0] == arvore_do_commit(commit), "a árvore não confere com o commit base")
    return base


# ---------------------------------------------------------------- cópia isolada


ENV_FICTICIO = ("DB_USER=test\nDB_NAME=test\nDB_PASSWORD=test\nWAHA_API_KEY=fake\nWAHA_DASHBOARD_PASSWORD=fake\n"
                "WHATSAPP_SWAGGER_PASSWORD=fake\n")  # o mesmo do retomada.copiar: o Compose de teste exige


def _gravar_objeto(git: Path, sha: str, bruto: bytes) -> None:
    caminho = git / "objects" / sha[:2] / sha[2:]
    if not caminho.exists():
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_bytes(zlib.compress(bruto))


def materializar(base: Base, destino: Path, ramo: str, env_ficticio: Optional[str] = ENV_FICTICIO) -> Path:
    """Cria a cópia isolada exatamente na base: arquivos, objetos Git, HEAD no ramo local e `shallow` na base.
    Nenhum commit novo: o HEAD é o próprio commit aprovado. Sem remoto. Pasta nova (nunca sobrescreve)."""
    exigir(_RAMO.fullmatch(ramo), "ramo inválido")
    destino.mkdir(mode=0o700, parents=False)
    for caminho, (modo, dados) in base.arquivos.items():
        alvo = destino / caminho
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_bytes(dados)
        alvo.chmod(0o755 if modo == "100755" else 0o644)
    git = destino / ".git"
    for sub in ("objects", "refs/heads", "info"):
        (git / sub).mkdir(parents=True, exist_ok=True)
    for _, dados in base.arquivos.values():
        _gravar_objeto(git, *objeto("blob", dados))
    _, arvores = arvore(base.entradas())
    for sha, bruto in arvores.items():
        _gravar_objeto(git, sha, bruto)
    _gravar_objeto(git, *objeto("commit", base.commit))
    (git / "HEAD").write_text(f"ref: refs/heads/{ramo}\n")
    (git / "refs" / "heads" / ramo).write_text(base.base_git + "\n")
    (git / "shallow").write_text(base.base_git + "\n")
    (git / "config").write_text("[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n")
    (git / "info" / "exclude").write_text(".env\n")
    if env_ficticio:
        (destino / ".env").write_text(env_ficticio)
    return destino


def inicializar_indice_git(repo: Path, omitidos: Omitidos) -> None:
    """Usa a árvore de HEAD como índice e preserva a ausência de arquivos privados."""
    import subprocess

    git = ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null"]
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "LC_ALL": "C"}
    try:
        subprocess.run([*git, "read-tree", "HEAD"], env=env, check=True, capture_output=True, timeout=30)
        if omitidos:
            caminhos = b"".join(caminho.encode() + b"\0" for caminho in omitidos)
            subprocess.run([*git, "update-index", "--skip-worktree", "-z", "--stdin"],
                           input=caminhos, env=env, check=True, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        raise UnidadeInvalida("Não foi possível preparar o índice Git da cópia isolada") from None


def head(repo: Path) -> str:
    """SHA do HEAD lido do disco (sem o binário git). Recusa HEAD solto fora de refs/heads."""
    texto = (repo / ".git" / "HEAD").read_text().strip()
    if texto.startswith("ref: "):
        ref = texto[5:]
        exigir(re.fullmatch(r"refs/heads/[A-Za-z0-9._/-]{1,200}", ref) and ".." not in ref, "ref fora de refs/heads")
        arquivo = repo / ".git" / ref
        texto = arquivo.read_text().strip() if arquivo.is_file() else ""
    exigir(_SHA1.fullmatch(texto), "HEAD ilegível")
    return texto


def ler_copia(repo: Path) -> Tuple[Arquivos, int]:
    """Arquivos da cópia (sem .git e sem privados). Recusa link e arquivo especial. Devolve (arquivos, ignorados)."""
    arquivos: Arquivos = {}
    ignorados = total = 0
    for raiz, pastas, nomes in os.walk(repo):
        rel = Path(raiz).relative_to(repo)
        if rel == Path("."):
            pastas[:] = [p for p in pastas if not eh_git(p)]
        for p in pastas:
            exigir(not (Path(raiz) / p).is_symlink(), "link de pasta na cópia")
        for nome in nomes:
            caminho = (rel / nome).as_posix()
            info = os.lstat(Path(raiz) / nome)
            exigir(stat.S_ISREG(info.st_mode), "link ou arquivo especial na cópia")
            if privado(caminho):
                ignorados += 1
                continue
            conferir_caminho(caminho)
            total += info.st_size
            exigir(total <= MAX_DESCOMPACTADO and len(arquivos) < MAX_ARQUIVOS, "cópia grande demais")
            arquivos[caminho] = ("100755" if info.st_mode & 0o111 else "100644", (Path(raiz) / nome).read_bytes())
    return arquivos, ignorados


# ---------------------------------------------------------------- volta


def mudancas(base: Base, atuais: Arquivos) -> List[dict]:
    lista = []
    for caminho in sorted(set(base.arquivos) | set(atuais)):
        if caminho in base.omitidos:
            exigir(caminho not in atuais, "a cópia criou um arquivo num caminho privado da base")
            continue
        antes, depois = base.arquivos.get(caminho), atuais.get(caminho)
        if depois is None:
            lista.append({"caminho": caminho, "removido": True})
        elif antes != depois:
            lista.append({"caminho": caminho, "modo": depois[0], "conteudo_b64": _b64(depois[1])})
    return lista


def resultado(base: Base, lista: Iterable[dict]) -> Tuple[Arquivos, str]:
    """Aplica as mudanças sobre a base (em memória) e devolve (arquivos, árvore Git do resultado)."""
    arquivos = dict(base.arquivos)
    for item in lista:
        exigir(isinstance(item, dict), "mudança inválida")
        caminho = conferir_caminho(item.get("caminho"))
        exigir(not privado(caminho) and caminho not in base.omitidos, "mudança em caminho privado")
        if item.get("removido") is True:
            exigir(caminho in arquivos and set(item) == {"caminho", "removido"}, "remoção inválida")
            del arquivos[caminho]
        else:
            exigir(item.get("modo") in MODOS_ARQUIVO and set(item) == {"caminho", "modo", "conteudo_b64"},
                   "mudança inválida")
            arquivos[caminho] = (item["modo"], _de_b64(item["conteudo_b64"]))
    entradas = {c: (m, sha_blob(d)) for c, (m, d) in arquivos.items()}
    entradas.update(base.omitidos)
    return arquivos, arvore(entradas)[0]


def criar_volta(*, base: Base, ida: dict, ida_sha256: str, repo: Path, geracao: int,
                evidencias: List[dict]) -> Tuple[bytes, str, str]:
    """Empacota as mudanças da cópia. Recusa se o HEAD saiu da base (commit feito na cópia). Devolve
    (bruto, sha256, árvore do resultado)."""
    exigir(head(repo) == base.base_git, "a cópia tem commit novo ou HEAD fora da base: o executor não comita")
    atuais, ignorados = ler_copia(repo)
    lista = mudancas(base, atuais)
    _, arvore_final = resultado(base, lista)
    manifesto = {
        "formato": FORMATO, "direcao": "volta", "trabalho_id": ida["trabalho_id"], "geracao": geracao,
        "projeto": ida["projeto"], "plano_sha256": ida["plano_sha256"], "base_git": base.base_git,
        "ida_sha256": ida_sha256, "mudancas": lista, "arvore_resultado": arvore_final,
        "evidencias": evidencias, "privados_ignorados": ignorados,
    }
    bruto, sha = empacotar(manifesto)
    return bruto, sha, arvore_final


def conferir_volta(m: dict, *, base: Base, ida: dict, ida_sha256: str) -> Tuple[Arquivos, str]:
    exigir(m.get("direcao") == "volta", "não é uma volta")
    for campo in ("trabalho_id", "projeto", "plano_sha256", "base_git"):
        exigir(m.get(campo) == ida.get(campo), f"{campo} divergente da ida")
    exigir(m.get("ida_sha256") == ida_sha256, "a volta não é desta ida")
    exigir(isinstance(m.get("mudancas"), list) and len(m["mudancas"]) <= MAX_ARQUIVOS, "mudanças inválidas")
    arquivos, arvore_final = resultado(base, m["mudancas"])
    exigir(arvore_final == m.get("arvore_resultado"), "a árvore do resultado não confere")
    return arquivos, arvore_final


def aplicar(arquivos: Arquivos, destino: Path) -> Path:
    """Escreve o resultado conferido numa pasta nova, para revisão. Não cria commit nem toca o repositório real."""
    destino.mkdir(mode=0o700, parents=False)
    for caminho, (modo, dados) in arquivos.items():
        alvo = destino / caminho
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_bytes(dados)
        alvo.chmod(0o755 if modo == "100755" else 0o644)
    return destino


# ---------------------------------------------------------------- Mac real (git verdadeiro; não roda sem git)


def instantaneo_git(repo: Path, base_git: str) -> Tuple[bytes, Arquivos, Omitidos]:  # pragma: no cover
    """Lê o commit base e a árvore dele pelo git do Mac (não pela pasta de trabalho: mudança local não viaja)."""
    import subprocess

    def git(*args) -> bytes:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "LC_ALL": "C"}
        # safe.directory: no i7 o repo base é do usuário de operação e o integrador roda como `fila` (só leitura).
        return subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "safe.directory=*", *args],
                              env=env,
                              check=True, stdout=subprocess.PIPE, timeout=60).stdout

    exigir(_SHA1.fullmatch(base_git), "base inválida")
    commit = git("cat-file", "commit", base_git)
    arquivos: Arquivos = {}
    omitidos: Omitidos = {}
    for linha in git("ls-tree", "-r", "-z", "--full-tree", base_git).split(b"\0"):
        if not linha:
            continue
        info, caminho = linha.split(b"\t", 1)
        modo, tipo, sha = info.decode().split()
        nome = caminho.decode()
        if tipo == "blob" and modo in MODOS_ARQUIVO and not privado(nome):
            arquivos[nome] = (modo, git("cat-file", "blob", sha))
        else:
            omitidos[nome] = (modo, sha)
    return commit, arquivos, omitidos
