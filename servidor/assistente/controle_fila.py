"""Controles do titular pela MCP (Ficha 24, "Pausar, decidir, retomar e cancelar"). Desligados por padrão.

- Só aparecem com FILA_CONTROLAR=true, na instância pessoal, para a conta de FILA_TITULAR (o middleware AcessoFila
  esconde e recusa para qualquer outra identidade e audita sucesso e recusa, sem copiar argumentos).
- Projeto fixo (agente-whatsapp). Um ID fora do titular ou do projeto recebe a mesma resposta de um inexistente.
- Pausar vale no próximo ponto seguro do executor e é reversível (retomar). Retomar responde à pergunta da pausa.
- Responder pendência: uso único, preso a trabalho, versão do plano e geração mostrados em `consultar_pendencias`.
- Cancelar é irreversível (o histórico fica): exige o formulário do cliente. Cliente sem formulário (ex.: móvel) é
  recusado e orientado a pausar, que tem o mesmo efeito imediato e pode ser desfeito.
Nenhum controle inicia execução, envia mensagem ou muda permissões.
"""

from dataclasses import dataclass
from typing import Annotated

import anyio
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from mcp_types import InputRequiredResult
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy import select

from .db import Bancos
from .enfileiramento import Confirmacoes
from .fila_mcp import RecusaFila, conta_da_sessao
from .modelos import PROJETO_FILA as PROJETO
from .modelos import Trabalho, TrabalhoDecisao, TrabalhoPausa
from .trabalhos import ErroFila, Fila, _sha

REVERSIVEL = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
# Uso único: repetir a mesma resposta é recusado, não devolve o mesmo resultado.
USO_UNICO = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
IRREVERSIVEL = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
Id = Annotated[int, Field(ge=1, le=2147483647, strict=True, description="ID do trabalho na fila.")]


class ConfirmarCancelamento(BaseModel):
    cancelar: StrictBool = Field(title="Confirmo o cancelamento (o histórico fica)")


@dataclass(frozen=True)
class _Cancelamento:
    titular: str
    trabalho_id: int
    geracao: int
    estado: str
    motivo: str

    @property
    def assinatura(self) -> str:
        return _sha(["cancelar", PROJETO, self.titular, self.trabalho_id, self.geracao, self.estado, self.motivo])


def registrar_controles(app: FastMCP, bancos: Bancos, titular: str) -> None:
    fila = Fila(bancos)
    confirmacoes = Confirmacoes()

    def sessao():
        if conta_da_sessao() != titular:
            raise ToolError("Operação não autorizada.")

    def do_escopo(trabalho_id: int) -> Trabalho:
        with bancos.leitura() as s:
            t = s.scalar(select(Trabalho).where(Trabalho.id == trabalho_id, Trabalho.titular == titular,
                                                Trabalho.projeto == PROJETO))
        if t is None:
            raise RecusaFila("fora_do_escopo", "Trabalho indisponível.")
        return t

    async def rodar(funcao, *args):
        try:
            return await anyio.to_thread.run_sync(funcao, *args)
        except ErroFila as erro:
            raise RecusaFila(erro.codigo, str(erro)) from None

    @app.tool(annotations=REVERSIVEL)
    async def pausar_trabalho(trabalho_id: Id) -> dict:
        """Pausa um trabalho seu do agente WhatsApp no próximo ponto seguro. Desfaz com retomar_trabalho."""
        sessao()
        await anyio.to_thread.run_sync(do_escopo, trabalho_id)
        r = await rodar(fila.pedir_pausa, trabalho_id, titular)
        quando = "já vale" if r["estado"] == "aplicada" else "vale no próximo ponto seguro do executor"
        return {"id": r["pausa_id"], "trabalho_id": trabalho_id, "estado": r["estado"], "repetido": r["repetido"],
                "confirmacao": f"Pausa do trabalho {trabalho_id} {quando}. Desfazer?"}

    @app.tool(annotations=REVERSIVEL)
    async def retomar_trabalho(trabalho_id: Id) -> dict:
        """Retoma um trabalho seu pausado. A resposta à pergunta da pausa é de uso único."""
        sessao()
        await anyio.to_thread.run_sync(do_escopo, trabalho_id)
        r = await rodar(fila.retomar, trabalho_id, titular)
        return {"id": r["pausa_id"], "trabalho_id": trabalho_id, "estado_trabalho": r["estado_trabalho"],
                "confirmacao": f"Trabalho {trabalho_id} retomado. Para parar de novo, use pausar_trabalho."}

    @app.tool(annotations=USO_UNICO)
    async def responder_pendencia(
        decisao_id: Annotated[int, Field(ge=1, le=2147483647, strict=True, description="decisao_id da pendência.")],
        trabalho_id: Id,
        plano_versao_id: Annotated[int, Field(ge=1, le=2147483647, strict=True, description="Como na pendência.")],
        geracao: Annotated[int, Field(ge=0, le=2147483647, strict=True, description="Como na pendência.")],
        escolha: Annotated[str, Field(min_length=1, max_length=80, description="Uma das opções da pendência.")],
    ) -> dict:
        """Responde uma vez a uma pendência de consultar_pendencias, com os mesmos ids e geração mostrados lá."""
        sessao()

        def conferir():
            do_escopo(trabalho_id)
            with bancos.leitura() as s:
                d = s.get(TrabalhoDecisao, decisao_id)
                if d is None or d.trabalho_id != trabalho_id or d.titular != titular:
                    raise RecusaFila("fora_do_escopo", "Pendência indisponível.")
                # Cancelar pela pergunta da pausa pularia o formulário de cancelar_trabalho (irreversível).
                da_pausa = s.scalars(select(TrabalhoPausa.id).where(TrabalhoPausa.decisao_id == d.id)).first()
                if da_pausa is not None and escolha.strip() == "cancelar":
                    raise RecusaFila("sem_formulario", "Para cancelar, use cancelar_trabalho, que pede confirmação "
                                                       "no formulário. Para seguir, responda retomar.")
        await anyio.to_thread.run_sync(conferir)
        r = await rodar(fila.decidir, decisao_id, titular, plano_versao_id, geracao, escolha)
        return {"id": r["decisao_id"], "trabalho_id": trabalho_id, "escolha": r["escolha"],
                "estado_trabalho": r["estado_trabalho"],
                "confirmacao": f"Resposta registrada no trabalho {trabalho_id}. Uso único: não dá para trocar."}

    @app.tool(annotations=IRREVERSIVEL)
    async def cancelar_trabalho(
        ctx: Context, trabalho_id: Id,
        motivo: Annotated[str, Field(min_length=1, max_length=300, description="Motivo curto, guardado no histórico.")],
    ) -> dict | InputRequiredResult:
        """Cancela um trabalho seu, com confirmação no formulário do cliente. Sem formulário, use pausar_trabalho."""
        sessao()
        t = await anyio.to_thread.run_sync(do_escopo, trabalho_id)
        recursos = ctx.session.client_capabilities
        if not recursos or recursos.elicitation is None:
            raise RecusaFila("sem_formulario", "Cancelar exige o formulário de confirmação do cliente. "
                                               "Sem ele, use pausar_trabalho (mesmo efeito imediato e reversível).")
        pedido = _Cancelamento(titular, trabalho_id, t.geracao, t.estado, motivo.strip())
        texto = (f"{PROJETO} · cancelar o trabalho {trabalho_id} (estado {t.estado}, geração {t.geracao}).\n"
                 f"Motivo: {pedido.motivo[:180]}\nIrreversível; o histórico fica.")
        pergunta = await confirmacoes.pedir(ctx, pedido, paginas=[(texto, ConfirmarCancelamento)])
        if pergunta is not None:
            return pergunta
        sessao()
        atual = await anyio.to_thread.run_sync(do_escopo, trabalho_id)
        if (atual.geracao, atual.estado) != (pedido.geracao, pedido.estado):
            raise RecusaFila("previa_desatualizada", "O trabalho mudou durante a confirmação. Peça de novo.")
        r = await rodar(fila.cancelar, trabalho_id, titular, pedido.motivo)
        return {"id": trabalho_id, "estado": r["estado"], "geracao": r["geracao"],
                "confirmacao": f"Trabalho {trabalho_id} cancelado. O histórico continua em consultar_eventos."}
