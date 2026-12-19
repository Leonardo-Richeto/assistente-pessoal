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
    aprovar: StrictBool = Field(title="Aprovo enfileirar com estas permissões")


class Leitura(BaseModel):
    continuar: StrictBool = Field(title="Li esta parte e quero continuar")


def formularios(pedido):
    """Mensagens curtas. O Claude Code abrevia texto longo e esconde a quarta linha."""
    cabecalho = f"{PROJETO} (cópia isolada) · {pedido.plano} v{pedido.versao}"
    base = f"Base Git: {pedido.base_git}"
    acesso = f"Permissões: {', '.join(pedido.permissoes)}"
    troca = "Substitui a versão anterior e invalida decisões abertas. " if pedido.versao > 1 else ""
    texto = f"{cabecalho}\n{base} · {acesso}\n{troca}Escopo proposto: {pedido.escopo}"
    if all(len(linha.encode("utf-16-le")) <= 240 for linha in texto.splitlines()):
        return [(texto, Aceite)]
    # Preservar todos os caracteres, inclusive os espaços nas quebras.
    linhas = []
    resto = pedido.escopo
    while resto:
        fim = min(110, len(resto))
        while len(resto[:fim].encode("utf-16-le")) > 220:
            fim -= 1
        if fim < len(resto):
            espaco = resto.rfind(" ", fim - 8, fim)
            if espaco >= 0:
                fim = espaco + 1
        linhas.append(resto[:fim])
        resto = resto[fim:]
    partes = ["\n".join(linhas[i:i+2]) for i in range(0, len(linhas), 2)]
    referencia = pedido.assinatura[:10]
    paginas = [(f"Escopo {i}/{len(partes)} · {referencia}\n{parte}", Leitura)
               for i, parte in enumerate(partes, 1)]
    if troca:
        paginas.append((f"{cabecalho}\n{troca}Escopo {referencia}", Leitura))
    paginas.append((f"{cabecalho}\n{base}\n{acesso} · Escopo {referencia}", Aceite))
    return paginas


class Confirmacoes:
    """Uma resposta vale só para a página exibida. O prazo é único por pedido."""

    def __init__(self):
        self.pendentes: dict[str, tuple[str, float, int]] = {}

    async def pedir(self, ctx, pedido, paginas=None):
        """`pedido` precisa de `assinatura`; `paginas` padrão: o formulário do enfileiramento."""
        recursos = ctx.session.client_capabilities
        if not recursos or recursos.elicitation is None:
            raise RecusaFila("sem_formulario", "O cliente não oferece o formulário de aprovação MCP.")
        paginas = paginas or formularios(pedido)
        if ctx.request_context.protocol_version in MODERN_PROTOCOL_VERSIONS:
            return self._proxima(ctx, pedido, paginas)
        try:
            with anyio.fail_after(PRAZO):
                for mensagem, modelo in paginas:
                    resposta = await ctx.elicit(mensagem, modelo)
                    campo = next(iter(modelo.model_fields))
                    if resposta.action != "accept" or getattr(resposta.data, campo) is not True:
                        raise RecusaFila("sem_aceite", "Pedido não aprovado. Nada foi enfileirado.")
        except RecusaFila:
            raise
        except Exception:
            raise RecusaFila("sem_resposta", "O cliente não confirmou pelo formulário MCP. Nada foi enfileirado.") from None
        return None

    def _proxima(self, ctx, pedido, paginas):
        agora = monotonic()
        if ctx.input_responses is None and ctx.request_state is None:
            self.pendentes = {k: v for k, v in self.pendentes.items() if v[1] > agora}
            if len(self.pendentes) >= 100:
                raise RecusaFila("limite_previas", "Há muitas confirmações abertas. Aguarde o vencimento.")
            indice, prazo = 0, agora + PRAZO
        else:
            proposta = self.pendentes.pop(ctx.request_state, None)
            if not proposta or proposta[0] != pedido.assinatura or proposta[1] <= agora:
                raise RecusaFila("previa_invalida", "Confirmação inválida ou expirada. Solicite uma nova prévia.")
            _, prazo, indice = proposta
            campo = next(iter(paginas[indice][1].model_fields))
            resposta = (ctx.input_responses or {}).get("aceite")
            if not (isinstance(resposta, ElicitResult) and resposta.action == "accept"
                    and (resposta.content or {}).get(campo) is True):
                raise RecusaFila("sem_aceite", "Pedido não aprovado. Nada foi enfileirado.")
            indice += 1
            if indice == len(paginas):
                return None
        chave = secrets.token_urlsafe(32)
        self.pendentes[chave] = (pedido.assinatura, prazo, indice)
        mensagem, modelo = paginas[indice]
        params = ElicitRequestFormParams(message=mensagem, requestedSchema=modelo.model_json_schema())
        return InputRequiredResult(inputRequests={"aceite": ElicitRequest(params=params)}, requestState=chave)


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
