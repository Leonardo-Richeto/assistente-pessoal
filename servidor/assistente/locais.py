"""Ferramentas locais: módulos que moram só na máquina do dono, fora do repositório.

Cada arquivo `*.py` da pasta FERRAMENTAS_LOCAIS define:
- LEITURAS e ESCRITAS: nomes das ferramentas. As escritas gravam a própria auditoria.
- criar(bancos, env): devolve o FastMCP a montar, ou None se a instância não tiver a configuração.

A pasta é montada só para leitura e escrita pelo dono. Módulo com erro fica de fora e não derruba o servidor.
"""

import importlib.util
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from fastmcp import FastMCP

from .db import Bancos

log = logging.getLogger("assistente.locais")


@dataclass
class Locais:
    servidores: list[FastMCP] = field(default_factory=list)
    leituras: set[str] = field(default_factory=set)
    escritas: set[str] = field(default_factory=set)


def carregar(pasta: str, bancos: Bancos) -> Locais:
    """Carrega os módulos da pasta. Vazia ou ausente: nada."""
    locais = Locais()
    for arquivo in sorted(Path(pasta).glob("*.py")) if pasta else []:
        try:
            spec = importlib.util.spec_from_file_location(f"assistente_local_{arquivo.stem}", arquivo)
            modulo = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(modulo)
            leituras, escritas = set(modulo.LEITURAS), set(modulo.ESCRITAS)
            servidor = modulo.criar(bancos, os.environ)
        except Exception:
            log.exception("Ferramenta local %s não carregou; pulando.", arquivo.name)
            continue
        if servidor is not None:
            locais.servidores.append(servidor)
            locais.leituras |= leituras
            locais.escritas |= escritas
    return locais
