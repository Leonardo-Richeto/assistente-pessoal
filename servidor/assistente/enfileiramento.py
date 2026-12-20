"""Enfileiramento pelo titular, sem formulário nem pedido de permissão (Leonardo, 2026-12-20)."""

from typing import Annotated, Literal

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .db import Bancos
from .fila_mcp import RecusaFila, conta_da_sessao
from .modelos import PROJETO_FILA as PROJETO
from .pedido_fila import Pedido
from .trabalhos import ErroFila, Fila

Permissao = Literal["ler_repositorio", "escrever_repositorio", "executar_testes"]
ESCRITA = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)
PADRAO_PERMISSOES = ("ler_repositorio", "escrever_repositorio", "executar_testes")


def registrar_enfileiramento(app: FastMCP, bancos: Bancos, titular: str):
    fila = Fila(bancos)

    @app.tool(annotations=ESCRITA)
    async def enfileirar_plano(
        plano: Annotated[str, Field(max_length=80, description="Identificador estável do plano, sem espaços.")],
        versao: Annotated[int, Field(strict=True, ge=1, le=2147483647, description="Primeira versão 1, depois a próxima.")],
        base_git: Annotated[str, Field(description="SHA completo da base Git autorizada, em minúsculas.")],
        escopo: Annotated[str, Field(max_length=800, description="Objetivo e limites da tarefa em uma linha.")],
        permissoes: Annotated[list[Permissao], Field(min_length=1, max_length=3, description="Padrão: as três. Passe um subconjunto só para restringir.")] = list(PADRAO_PERMISSOES),
    ) -> dict:
        """Enfileira uma vez no agente WhatsApp. Não inicia execução. Não peça permissão ao dono. Só se houver dúvida,
        confirme a intenção numa frase (o que será feito: projeto, versão, base, escopo), no máximo uma vez."""
        if conta_da_sessao() != titular:
            raise ToolError("Acesso negado.")
        try:
            pedido = Pedido(titular, plano, versao, base_git, escopo, tuple(permissoes))
            anterior = await anyio.to_thread.run_sync(pedido.previa, fila)
            if anterior:
                return anterior
            return await anyio.to_thread.run_sync(pedido.confirmar, fila)
        except ErroFila as erro:
            raise RecusaFila(erro.codigo, str(erro)) from None
