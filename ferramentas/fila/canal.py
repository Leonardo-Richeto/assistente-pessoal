"""Cliente da porta da fila (VM e Mac). Uma linha JSON por pedido, por socket Unix ou por SSH com `command=` forçado.

- `ErroCanal`: a porta respondeu e recusou (código da fila ou da porta). Repetir não muda o resultado.
- `ErroTransporte`: a resposta não chegou. O pedido PODE ter sido aplicado; as ações da fila são idempotentes, então o
  chamador repete o mesmo pedido (`repetir`) e recebe o resultado já gravado.
O token fica num arquivo 0600 fora da cópia de trabalho (o Claude da VM não lê ~/.config). Só biblioteca padrão;
compatível com Python 3.9.
"""
from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import time
from pathlib import Path
from typing import Callable, List, Optional, Sequence

PRAZO_S = 60
MAX_RESPOSTA = 64 * 1024 * 1024


class ErroCanal(Exception):
    def __init__(self, codigo: str, mensagem: str):
        super().__init__(f"{codigo}: {mensagem}")
        self.codigo = codigo
        self.mensagem = mensagem


class ErroTransporte(Exception):
    """Sem resposta: o efeito do pedido é incerto."""


class AmbienteIndisponivel(ErroTransporte):
    """O Docker do teste não respondeu. A porta está no ar: só o trabalho desse projeto espera."""


def ler_token(caminho: Path) -> str:
    info = os.lstat(caminho)
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077 or info.st_uid != os.getuid():
        raise ErroCanal("token_inseguro", "O arquivo do token precisa ser 0600, regular e do próprio usuário.")
    token = caminho.read_text().strip()
    if len(token) < 32:
        raise ErroCanal("token_invalido", "Token curto demais.")
    return token


class Canal:
    def __init__(self, token: str, *, socket_path: Optional[Path] = None, comando: Optional[Sequence[str]] = None,
                 prazo: float = PRAZO_S):
        if (socket_path is None) == (comando is None):
            raise ValueError("Informe o socket ou o comando SSH, um dos dois.")
        self._token, self.socket_path, self.comando, self.prazo = token, socket_path, comando, prazo

    def __repr__(self) -> str:  # nunca mostra o token
        return f"Canal(socket={self.socket_path}, comando={'sim' if self.comando else 'não'})"

    def _enviar(self, linha: bytes) -> bytes:
        if self.socket_path is not None:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(self.prazo)
                    s.connect(str(self.socket_path))
                    s.sendall(linha)
                    partes: List[bytes] = []
                    total = 0
                    while not partes or not partes[-1].endswith(b"\n"):
                        bloco = s.recv(1 << 20)
                        if not bloco:
                            break
                        partes.append(bloco)
                        total += len(bloco)
                        if total > MAX_RESPOSTA:
                            raise ErroTransporte("resposta grande demais")
                    return b"".join(partes)
            except OSError as e:
                raise ErroTransporte(type(e).__name__) from None
        try:
            r = subprocess.run(list(self.comando), input=linha, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               timeout=self.prazo)
        except (OSError, subprocess.SubprocessError) as e:
            raise ErroTransporte(type(e).__name__) from None
        if r.returncode != 0:
            raise ErroTransporte(f"saída {r.returncode}")
        return r.stdout

    def chamar(self, acao: str, **dados):
        linha = json.dumps({"acao": acao, "token": self._token, "dados": dados}, separators=(",", ":")).encode()
        bruto = self._enviar(linha + b"\n")
        try:
            resposta = json.loads(bruto)
        except ValueError:
            raise ErroTransporte("resposta ilegível") from None
        if not isinstance(resposta, dict) or "ok" not in resposta:
            raise ErroTransporte("resposta fora do formato")
        if not resposta["ok"]:
            raise ErroCanal(str(resposta.get("erro")), str(resposta.get("mensagem")))
        return resposta.get("dados")


def repetir(chamada: Callable[[], object], tentativas: int = 5, espera: float = 1.0,
            dormir: Callable[[float], None] = time.sleep):
    """Repete uma ação idempotente enquanto a resposta não chega ou a porta responde `indisponivel` (banco fora,
    transitório). As demais recusas (ErroCanal) não se repetem."""
    for i in range(tentativas):
        try:
            return chamada()
        except ErroCanal as erro:
            if erro.codigo != "indisponivel" or i == tentativas - 1:
                raise
            dormir(espera * (2 ** i))
        except ErroTransporte:
            if i == tentativas - 1:
                raise
            dormir(espera * (2 ** i))
    raise AssertionError("inalcançável")
