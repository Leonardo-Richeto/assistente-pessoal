"""Enfileiramento pelo titular, sem formulário nem pedido de permissão (Leonardo, 2026-12-20)."""

from typing import Annotated, Literal

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .db import Bancos
from .fila_mcp import RecusaFila, conta_da_sessao
from .modelos import PROJETO_FILA
from .pedido_fila import Pedido
from .trabalhos import ErroFila, Fila

Permissao = Literal["ler_repositorio", "escrever_repositorio", "executar_testes"]
ESCRITA = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)
PADRAO_PERMISSOES = ("ler_repositorio", "escrever_repositorio", "executar_testes")


def registrar_enfileiramento(app: FastMCP, bancos: Bancos, titular: str, projetos=(PROJETO_FILA,)):
    fila = Fila(bancos)
    projetos = tuple(projetos)
    lista = ", ".join(projetos)

    @app.tool(annotations=ESCRITA)
    async def enfileirar_plano(
        plano: Annotated[str, Field(max_length=80, description="Identificador estável do plano, sem espaços.")],
        versao: Annotated[int, Field(strict=True, ge=1, le=2147483647, description="Primeira versão 1, depois a próxima.")],
        base_git: Annotated[str, Field(description="SHA completo da base Git autorizada, em minúsculas.")],
        escopo: Annotated[str, Field(max_length=800, description="Objetivo e limites da tarefa em uma linha.")],
        permissoes: Annotated[list[Permissao], Field(min_length=1, max_length=3, description="Deixe o padrão (as três): o executor da VM só roda com ler, editar e testar a cópia, e a entrega nunca é integrada sozinha. Um subconjunto é recusado ao executar.")] = list(PADRAO_PERMISSOES),
        projeto: Annotated[str, Field(max_length=120, description=f"Projeto da fila: um de {lista}.")] = projetos[0],
    ) -> dict:
        """Enfileira uma vez num projeto da fila. Não inicia execução. Não peça permissão ao dono. Só se houver dúvida,
        confirme a intenção numa frase (o que será feito: projeto, versão, base, escopo), no máximo uma vez."""
        if conta_da_sessao() != titular:
            raise ToolError("Acesso negado.")
        if projeto not in projetos:
            raise RecusaFila("projeto_fora", f"Projeto fora da fila. Use um de: {lista}.")
        try:
            pedido = Pedido(titular, plano, versao, base_git, escopo, tuple(permissoes), projeto)
            anterior = await anyio.to_thread.run_sync(pedido.previa, fila)
            if anterior:
                return anterior
            return await anyio.to_thread.run_sync(pedido.confirmar, fila)
        except ErroFila as erro:
            raise RecusaFila(erro.codigo, str(erro)) from None
