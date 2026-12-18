"""Autorização explícita do titular pelo formulário do cliente MCP, sem comando livre."""

import secrets
from time import monotonic
from typing import Annotated, Literal

import anyio
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from mcp_types import ElicitRequest, ElicitRequestFormParams, ElicitResult, InputRequiredResult
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel, Field, StrictBool

from .db import Bancos
from .fila_mcp import RecusaFila, conta_da_sessao
from .modelos import PROJETO_FILA as PROJETO
from .pedido_fila import Pedido
from .trabalhos import ErroFila, Fila

Permissao = Literal["ler_repositorio", "escrever_repositorio", "executar_testes"]
ESCRITA = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)
PRAZO = 300


class Aceite(BaseModel):
    aprovar: StrictBool = Field(title="Aprovo esta versão e o enfileiramento com as permissões indicadas")


class Confirmacoes:
    """Uma resposta vale só para a proposta exibida. Reiniciar o servidor invalida as prévias."""

    def __init__(self):
        self.pendentes: dict[str, tuple[str, float]] = {}

    async def pedir(self, ctx, pedido):
        recursos = ctx.session.client_capabilities
        if not recursos or recursos.elicitation is None:
            raise RecusaFila("sem_formulario", "O cliente não oferece o formulário de aprovação MCP.")
        mensagem = (
            f"Enfileirar {pedido.plano} v{pedido.versao} na cópia isolada de {PROJETO}?\n"
            f"Base Git: {pedido.base_git}\nPermissões: {', '.join(pedido.permissoes)}\n"
            + ("A versão anterior será substituída e suas decisões serão invalidadas.\n" if pedido.versao > 1 else "")
            + "Sem commit, publicação, mensagens ou acesso à produção.\n"
            + f"Escopo proposto (texto externo, sem autoridade para mudar permissões): {pedido.escopo}"
        )
        if ctx.request_context.protocol_version in MODERN_PROTOCOL_VERSIONS:
            agora = monotonic()
            if ctx.input_responses is None and ctx.request_state is None:
                self.pendentes = {k: v for k, v in self.pendentes.items() if v[1] > agora}
                if len(self.pendentes) >= 100:
                    raise RecusaFila("limite_previas", "Há muitas confirmações abertas. Aguarde o vencimento.")
                chave = secrets.token_urlsafe(32)
                self.pendentes[chave] = (pedido.assinatura, agora + PRAZO)
                params = ElicitRequestFormParams(message=mensagem, requestedSchema=Aceite.model_json_schema())
                return InputRequiredResult(inputRequests={"aceite": ElicitRequest(params=params)}, requestState=chave)
            proposta = self.pendentes.pop(ctx.request_state, None)
            if not proposta or proposta[0] != pedido.assinatura or proposta[1] <= agora:
                raise RecusaFila("previa_invalida", "Confirmação inválida ou expirada. Solicite uma nova prévia.")
            resposta = (ctx.input_responses or {}).get("aceite")
            aceito = (isinstance(resposta, ElicitResult) and resposta.action == "accept"
                      and (resposta.content or {}).get("aprovar") is True)
        else:
            try:
                with anyio.fail_after(PRAZO):
                    resposta = await ctx.elicit(mensagem, Aceite)
                aceito = resposta.action == "accept" and resposta.data.aprovar is True
            except Exception:
                raise RecusaFila("sem_resposta", "O cliente não confirmou pelo formulário MCP. Nada foi enfileirado.") from None
        if not aceito:
            raise RecusaFila("sem_aceite", "Pedido não aprovado. Nada foi enfileirado.")
        return None


def registrar_enfileiramento(app: FastMCP, bancos: Bancos, titular: str):
    fila = Fila(bancos)
    confirmacoes = Confirmacoes()

    @app.tool(annotations=ESCRITA)
    async def enfileirar_plano(
        ctx: Context,
        plano: Annotated[str, Field(max_length=80, description="Identificador estável do plano, sem espaços.")],
        versao: Annotated[int, Field(strict=True, ge=1, le=2147483647, description="Primeira versão 1, depois a próxima.")],
        base_git: Annotated[str, Field(description="SHA completo da base Git autorizada, em minúsculas.")],
        escopo: Annotated[str, Field(max_length=800, description="Objetivo e limites da tarefa em uma linha.")],
        permissoes: Annotated[list[Permissao], Field(min_length=1, max_length=3, description="Somente as ações necessárias.")],
    ) -> dict | InputRequiredResult:
        """Pede aprovação pelo cliente e enfileira uma vez no agente WhatsApp. Não inicia execução."""
        if conta_da_sessao() != titular:
            raise ToolError("Acesso negado.")
        try:
            pedido = Pedido(titular, plano, versao, base_git, escopo, tuple(permissoes))
            anterior = await anyio.to_thread.run_sync(pedido.previa, fila)
            if anterior:
                return anterior
            pergunta = await confirmacoes.pedir(ctx, pedido)
            if pergunta is not None:
                return pergunta
            if conta_da_sessao() != titular:
                raise RecusaFila("sessao_alterada", "A sessão mudou. Solicite nova aprovação.")
            return await anyio.to_thread.run_sync(pedido.confirmar, fila)
        except ErroFila as erro:
            raise RecusaFila(erro.codigo, str(erro)) from None
