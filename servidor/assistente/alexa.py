"""Alexa como saída do assistente (Ficha 21): falar um aviso, tocar música e parar, pelo Home Assistant.

Regras:
- Só a instância do Leonardo monta isto (HA_URL no .env dela).
- Valores e saúde podem sair em voz alta (Leonardo, 2026-12-04; a Ficha 21 não filtra mais).
- Horário de silêncio (22:00–07:00): falar e tocar recusam. Parar vale a qualquer hora.
- Cada chamada grava uma linha na auditoria ANTES de chamar o Home Assistant (o som pode sair mesmo com timeout) e,
  se falhar, uma linha `erro` apontando para ela. Não há desfazer.
"""

from collections.abc import Callable
from datetime import datetime, time
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

import httpx2
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .db import Bancos
from .modelos import Auditoria
from .registro import anotar_auditoria, identidade

# Mexe num aparelho de fora (o alto-falante); não apaga nada.
ACAO = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)

ESCRITAS_ALEXA = {"falar_na_alexa", "tocar_na_alexa", "parar_alexa"}  # gravam a própria auditoria

TABELA = "alexa"
MAX_TEXTO = 300
MAX_PEDIDO = 100
SILENCIO_INICIO = time(22, 0)
SILENCIO_FIM = time(7, 0)
TIPOS_MIDIA = {"amazon_music": "AMAZON_MUSIC", "spotify": "SPOTIFY"}


class ErroHomeAssistant(Exception):
    pass


class ClienteHomeAssistant:
    """API REST do Home Assistant, com token de acesso de longa duração."""

    def __init__(self, url: str, token: str, servico_aviso: str, player: str,
                 transporte: httpx2.BaseTransport | None = None):
        self._http = httpx2.Client(base_url=url.rstrip("/") + "/api/", timeout=15, transport=transporte,
                                   headers={"Authorization": f"Bearer {token}"})
        self.servico_aviso = servico_aviso  # ex.: alexa_media_echo_dot (serviço notify.<isto>)
        self.player = player  # ex.: media_player.echo_dot

    def _servico(self, dominio: str, servico: str, dados: dict) -> None:
        try:
            r = self._http.post(f"services/{dominio}/{servico}", json=dados)
            r.raise_for_status()
        except httpx2.HTTPStatusError as e:
            # Só o status: a URL interna do Home Assistant não vai para o chat nem para `chamadas`.
            raise ErroHomeAssistant(f"O Home Assistant recusou {dominio}.{servico} (HTTP {e.response.status_code})") from e
        except httpx2.TimeoutException as e:
            raise ErroHomeAssistant(f"O Home Assistant demorou demais em {dominio}.{servico}; o som pode ter saído "
                                    "mesmo assim, não repita sem perguntar ao dono") from e
        except httpx2.HTTPError as e:
            raise ErroHomeAssistant(f"O Home Assistant não respondeu ({dominio}.{servico}, {type(e).__name__})") from e

    def anunciar(self, texto: str) -> None:
        self._servico("notify", self.servico_aviso, {"message": texto, "data": {"type": "announce"}})

    def tocar(self, pedido: str, tipo: str) -> None:
        self._servico("media_player", "play_media",
                      {"entity_id": self.player, "media_content_id": pedido, "media_content_type": tipo})

    def parar(self) -> None:
        self._servico("media_player", "media_pause", {"entity_id": self.player})


def em_silencio(momento: datetime) -> bool:
    h = momento.timetz().replace(tzinfo=None)
    return h >= SILENCIO_INICIO or h < SILENCIO_FIM


def criar_servidor_alexa(cliente: ClienteHomeAssistant, bancos: Bancos, tz: ZoneInfo,
                         agora: Callable[[], datetime] | None = None) -> FastMCP:
    agora = agora or (lambda: datetime.now(tz))
    mcp = FastMCP(
        "alexa",
        instructions=(
            "Alexa da casa (Echo Dot): fala em voz alta para quem estiver perto. Das 22:00 às 07:00 ela fica em "
            "silêncio: responda no chat."
        ),
    )

    def _silencio() -> None:
        if em_silencio(agora().astimezone(tz)):
            raise ToolError("Horário de silêncio da Alexa (22:00–07:00): não falo nem toco agora. Responda no chat.")

    def _executar(ferramenta: str, acao: str, dados: dict, chamada: Callable[[], None], feito: str) -> dict:
        # Antes da chamada e em transação própria: com timeout, o som pode ter saído e a linha tem de ficar.
        autor = identidade()
        with bancos.escrita.begin() as s:
            auditoria = Auditoria(ferramenta=ferramenta, tabela=TABELA, registro_id=None, acao=acao, dados=dados,
                                  autor=autor)
            s.add(auditoria)
            s.flush()
            aid = auditoria.id
        anotar_auditoria(aid)
        try:
            chamada()
        except ErroHomeAssistant as e:
            with bancos.escrita.begin() as s:
                s.add(Auditoria(ferramenta=ferramenta, tabela=TABELA, registro_id=aid, acao="erro",
                                dados={"erro": str(e)[:300]}, autor=autor))
            raise ToolError(f"{e}. Se o login da Amazon venceu, entre de novo pelo painel do Home Assistant.") from e
        return {"id": aid, "confirmacao": feito}

    @mcp.tool(annotations=ACAO)
    def falar_na_alexa(
        texto: Annotated[str, Field(min_length=1, max_length=MAX_TEXTO,
                                    description="O que a Alexa vai anunciar, em português")],
    ) -> dict:
        """Faz a Alexa da casa anunciar um aviso em voz alta, para quem estiver perto."""
        texto = " ".join(texto.split())
        if not texto:
            raise ToolError("Texto vazio.")
        _silencio()
        return _executar("falar_na_alexa", "falar", {"texto": texto}, lambda: cliente.anunciar(texto),
                         "Falei na Alexa.")

    @mcp.tool(annotations=ACAO)
    def tocar_na_alexa(
        pedido: Annotated[str, Field(min_length=1, max_length=MAX_PEDIDO,
                                     description="Música, artista, playlist, gênero ou rádio, ex.: jazz para estudar")],
        servico: Annotated[Literal["amazon_music", "spotify"],
                           Field(description="Onde buscar; spotify só se a conta estiver ligada na Alexa")] = "amazon_music",
    ) -> dict:
        """Toca música na Alexa da casa."""
        pedido = " ".join(pedido.split())
        if not pedido:
            raise ToolError("Pedido vazio.")
        _silencio()
        return _executar("tocar_na_alexa", "tocar", {"pedido": pedido, "servico": servico},
                         lambda: cliente.tocar(pedido, TIPOS_MIDIA[servico]), f"Tocando na Alexa: {pedido}.")

    @mcp.tool(annotations=ACAO)
    def parar_alexa() -> dict:
        """Para a música ou o que estiver tocando na Alexa da casa."""
        return _executar("parar_alexa", "parar", {}, cliente.parar, "Parei a Alexa.")

    return mcp
