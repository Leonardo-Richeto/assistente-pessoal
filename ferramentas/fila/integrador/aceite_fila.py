"""Aceite num contêiner próprio: o código da entrega não roda ao lado do token da porta nem do estado da fila.

    aceite_fila.py pedir <projeto>    no integrador, dentro da pasta de revisão: envia a cópia e espera o resultado
    aceite_fila.py atender            no `aceite-fila`: faz UM pedido e termina; o Docker o religa limpo para o próximo

Dois volumes, cada um com um só lado escrevendo:
- /pedidos (integrador escreve): `<id>.<projeto>.tar`, com id sorteado a cada pedido.
- /respostas (aceite escreve): `<id>.inicio-N` quando começa e `<id>.saida` com o código de saída.

A resposta vem de um contêiner que rodou código de fora: o integrador só aceita um arquivo comum e curto com um número.
O código testado ainda pode mentir sobre o próprio resultado (já podia); por isso a entrega nunca entra sozinha.
O comando do teste é fixo (/app/aceite-<projeto>.sh), nunca vem da fila. Só biblioteca padrão.
"""
from __future__ import annotations

import os
import re
import secrets
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Callable, List, Optional

PEDIDOS, RESPOSTAS, SCRIPTS = Path("/pedidos"), Path("/respostas"), Path("/app")
_PROJETO = re.compile(r"[a-z0-9][a-z0-9-]{0,60}")
_PEDIDO = re.compile(r"([0-9a-f]{32})\.([a-z0-9][a-z0-9-]{0,60})\.tar")
_SAIDA = re.compile(rb"[0-9]{1,3}\n?")
ESPERA_INICIO_S = 180  # sem ninguém atendendo: 125, e o integrador tenta de novo no próximo passo
ESPERA_FIM_S = 1700  # abaixo dos 1800 s do cliente
TESTE_S = 1500
TENTATIVAS = 2  # queda no meio (reinício do i7, memória) ganha outra tentativa; depois, falha
INDISPONIVEL, TEMPO, INTERROMPIDO = 125, 124, 70


# ---------------------------------------------------------------- lado do integrador


def _ler_saida(caminho: Path) -> Optional[int]:
    """O código de saída, ou None se ainda não há. Link, FIFO, arquivo grande ou texto estranho contam como falha."""
    try:
        fd = os.open(caminho, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        return 1
    try:
        dados = os.read(fd, 16) if stat.S_ISREG(os.fstat(fd).st_mode) else b""
    except OSError:
        return 1
    finally:
        os.close(fd)
    return min(int(dados), 255) if _SAIDA.fullmatch(dados) else 1


def pedir(projeto: str, copia: Path, *, pedidos: Path = PEDIDOS, respostas: Path = RESPOSTAS,
          dormir: Callable[[float], None] = time.sleep, relogio: Callable[[], float] = time.monotonic) -> int:
    if not _PROJETO.fullmatch(projeto):
        return 2
    for sobra in pedidos.iterdir():  # de um passo que caiu: só existe um integrador (trava do cliente)
        sobra.unlink()
    ident = secrets.token_hex(16)
    tmp, pedido = pedidos / f"{ident}.tmp", pedidos / f"{ident}.{projeto}.tar"
    try:
        with tarfile.open(tmp, "w") as t:
            t.add(copia, arcname=".")
        tmp.chmod(0o644)  # o aceite roda com outro usuário
        tmp.rename(pedido)
        comeco = relogio()
        while True:
            saida = _ler_saida(respostas / f"{ident}.saida")
            if saida is not None:
                return saida
            passou = relogio() - comeco
            if passou > ESPERA_FIM_S:
                return TEMPO
            if passou > ESPERA_INICIO_S and not os.path.lexists(respostas / f"{ident}.inicio-1"):
                return INDISPONIVEL
            dormir(1)
    finally:
        tmp.unlink(missing_ok=True)
        pedido.unlink(missing_ok=True)


# ---------------------------------------------------------------- lado do aceite


def _responder(respostas: Path, ident: str, saida: int) -> None:
    tmp = respostas / f"{ident}.tmp"
    tmp.write_text(f"{saida}\n")
    tmp.chmod(0o644)
    tmp.rename(respostas / f"{ident}.saida")


def _proximo(pedidos: Path, respostas: Path) -> Optional[re.Match]:
    achados = [m for p in sorted(pedidos.iterdir()) if (m := _PEDIDO.fullmatch(p.name))]
    vivos = {m[1] for m in achados}
    for r in respostas.iterdir():  # resposta de pedido que o integrador já recolheu
        if r.name.split(".")[0] not in vivos:
            r.unlink(missing_ok=True)
    return next((m for m in achados if not os.path.lexists(respostas / f"{m[1]}.saida")), None)


def atender_um(*, pedidos: Path = PEDIDOS, respostas: Path = RESPOSTAS, scripts: Path = SCRIPTS,
               limite_s: float = TESTE_S) -> bool:
    """Faz o próximo pedido, se houver. True: fez um."""
    m = _proximo(pedidos, respostas)
    if m is None:
        return False
    ident, projeto = m[1], m[2]
    tentativa = 1 + sum(os.path.lexists(respostas / f"{ident}.inicio-{n}") for n in range(1, TENTATIVAS + 1))
    if tentativa > TENTATIVAS:
        _responder(respostas, ident, INTERROMPIDO)
        return True
    (respostas / f"{ident}.inicio-{tentativa}").touch()
    script = scripts / f"aceite-{projeto}.sh"
    if not script.is_file():
        _responder(respostas, ident, 2)
        return True
    with tempfile.TemporaryDirectory(prefix="entrega.") as pasta:
        with tarfile.open(pedidos / m[0]) as t:
            t.extractall(pasta, filter="data")
        try:
            saida = subprocess.run(["/bin/sh", str(script)], cwd=pasta, timeout=limite_s).returncode
        except subprocess.TimeoutExpired:
            saida = TEMPO
        # 125 é do integrador (ninguém atendeu); morte por sinal vem negativa.
        _responder(respostas, ident, saida if 0 <= saida <= 255 and saida != INDISPONIVEL else 1)
    return True


def main(argv: List[str]) -> int:
    if len(argv) == 2 and argv[0] == "pedir":
        return pedir(argv[1], Path.cwd())
    if argv == ["atender"]:
        while not atender_um():
            time.sleep(2)
        return 0  # o Docker religa: processos e /tmp da entrega somem
    print("uso: aceite_fila.py pedir <projeto> | atender", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv[1:]))
