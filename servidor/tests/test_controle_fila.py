"""Controles do titular pela MCP (controle_fila.py) no app completo, com cliente FastMCP em memória.

Sem formulário MCP (Leonardo, 2026-12-20): todos os testes usam cliente sem `elicitation_handler`. Forma dos
esquemas (só inteiros e textos). Isto NÃO valida o aplicativo do celular nem o Duet reais.
"""
from types import SimpleNamespace

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from assistente import registro
from assistente.config import Config
from assistente.db import Bancos
from assistente.fila_mcp import CONTROLES_FILA
from assistente.modelos import PROJETO_FILA as PROJETO
from assistente.modelos import Auditoria, Base, Trabalho
from assistente.servidor import criar_app
from assistente.trabalhos import Fila

DONO = "dono@example.invalid"
OUTRO = "outro@example.invalid"
TODAS = ["ler_repositorio", "escrever_repositorio", "executar_testes"]


@pytest.fixture
def amb(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'teste.db'}"
    cfg = Config(_env_file=None, database_url_leitura=url, database_url_escrita=url, nome_usuario="Leonardo",
                 auth_provedor="google", google_client_id="teste", google_client_secret="teste",
                 jwt_signing_key="a" * 48, google_emails_permitidos=[DONO, OUTRO], fila_titular=DONO,
                 fila_controlar=True)
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    token = SimpleNamespace(claims={"identidade": DONO})
    monkeypatch.setattr(registro, "get_access_token", lambda: token)
    yield SimpleNamespace(cfg=cfg, token=token, fila=Fila(Bancos.de_urls(url, url)), engine=engine)
    engine.dispose()


def trabalho(fila, chave, dono=DONO, projeto=PROJETO, reservar=False):
    p = fila.aprovar_plano(titular=dono, aprovado_por=dono, projeto=projeto, plano=f"p-{chave}", permissoes=TODAS,
                           base_git="a" * 40, conteudo={"escopo": "teste", "ambiente": "copia_isolada"})
    t = fila.solicitar_trabalho(titular=dono, projeto=projeto, chave=chave, plano_versao_id=p["id"])["id"]
    if reservar:
        fila.reservar("vm-dev", trabalho_id=t)
    return t


def estado(amb, tid):
    with Session(amb.engine) as s:
        return s.get(Trabalho, tid).estado


def auditoria(amb, ferramenta):
    with Session(amb.engine) as s:
        return [(a.acao, a.dados.get("motivo")) for a in s.scalars(
            select(Auditoria).where(Auditoria.ferramenta == ferramenta).order_by(Auditoria.id))]


async def test_desligado_por_padrao_e_so_para_o_titular(amb):
    async with Client(criar_app(amb.cfg.model_copy(update={"fila_controlar": False}))) as c:
        assert not CONTROLES_FILA & {t.name for t in await c.list_tools()}
    amb.token.claims["identidade"] = OUTRO
    tid = trabalho(amb.fila, "a")
    async with Client(criar_app(amb.cfg)) as c:
        assert not CONTROLES_FILA & {t.name for t in await c.list_tools()}
        with pytest.raises(ToolError):
            await c.call_tool("pausar_trabalho", {"trabalho_id": tid})
    assert auditoria(amb, "pausar_trabalho") == [("negado", "identidade")]
    for mudanca in ({"nome_usuario": "Outra"}, {"auth_desativada": True}, {"fila_titular": ""}):
        amb.token.claims["identidade"] = DONO
        async with Client(criar_app(amb.cfg.model_copy(update=mudanca))) as c:
            assert not CONTROLES_FILA & {t.name for t in await c.list_tools()}


async def test_esquemas_simples_para_cliente_movel(amb):
    async with Client(criar_app(amb.cfg)) as c:
        ferramentas = {t.name: t for t in await c.list_tools() if t.name in CONTROLES_FILA}
    assert set(ferramentas) == CONTROLES_FILA
    for nome, t in ferramentas.items():
        esquema = t.input_schema
        tipos = {p.get("type") for p in esquema["properties"].values()}
        assert tipos <= {"integer", "string", "boolean"}, (nome, tipos)
        assert set(esquema.get("required", [])) == set(esquema["properties"]), nome
    assert ferramentas["cancelar_trabalho"].annotations.destructive_hint
    assert not ferramentas["pausar_trabalho"].annotations.destructive_hint


async def pendencia_da_pausa(c, amb):
    tid = trabalho(amb.fila, f"pz{len(amb.fila.decisoes_pendentes(DONO))}", reservar=True)
    p = (await c.call_tool("pausar_trabalho", {"trabalho_id": tid})).data
    amb.fila.aplicar_pausa(tid, 1, "vm-dev", p["id"])
    pend = next(i for i in (await c.call_tool("consultar_pendencias", {})).data["itens"] if i["trabalho_id"] == tid)
    assert pend["texto_de_fora"]["opcoes"] == ["retomar", "cancelar"]
    return tid, {"decisao_id": pend["decisao_id"], "trabalho_id": tid, "plano_versao_id": pend["plano_versao_id"],
                 "geracao": pend["geracao"]}


async def test_cliente_sem_formulario_pausa_retoma_e_responde(amb):
    na_fila = trabalho(amb.fila, "fila")
    async with Client(criar_app(amb.cfg)) as c:  # sem elicitation_handler
        r = (await c.call_tool("pausar_trabalho", {"trabalho_id": na_fila})).data
        assert r["estado"] == "aplicada" and r["confirmacao"].endswith("Desfazer?")
        assert (await c.call_tool("pausar_trabalho", {"trabalho_id": na_fila})).data["repetido"]
        assert (await c.call_tool("retomar_trabalho", {"trabalho_id": na_fila})).data["estado_trabalho"] == "pendente"
        tid, base = await pendencia_da_pausa(c, amb)
        resposta = (await c.call_tool("responder_pendencia", {**base, "escolha": "retomar"})).data
        assert resposta["estado_trabalho"] == "reservado"
        with pytest.raises(ToolError):  # uso único
            await c.call_tool("responder_pendencia", {**base, "escolha": "retomar"})
    assert ("ok", "autorizado") in auditoria(amb, "responder_pendencia")


async def test_pendencia_da_pausa_aceita_cancelar_uma_vez(amb):
    async with Client(criar_app(amb.cfg)) as c:
        tid, base = await pendencia_da_pausa(c, amb)
        r = (await c.call_tool("responder_pendencia", {**base, "escolha": "cancelar"})).data
        assert r["estado_trabalho"] == "cancelado" and estado(amb, tid) == "cancelado"
        with pytest.raises(ToolError):
            await c.call_tool("responder_pendencia", {**base, "escolha": "cancelar"})


@pytest.mark.parametrize("modo", ["legacy", "2026-07-28"])
async def test_cancelar_com_intencao_confirmada(amb, modo):
    tid = trabalho(amb.fila, "c", reservar=True)
    async with Client(criar_app(amb.cfg), mode=modo) as c:  # sem formulário
        r = (await c.call_tool("cancelar_trabalho", {"trabalho_id": tid, "motivo": " Não precisa mais ",
                                                     "intencao_confirmada": True})).data
        assert r["estado"] == "cancelado"
        with pytest.raises(ToolError):
            await c.call_tool("retomar_trabalho", {"trabalho_id": tid})
    assert estado(amb, tid) == "cancelado"
    assert ("ok", "autorizado") in auditoria(amb, "cancelar_trabalho")
    with Session(amb.engine) as s:  # nada é apagado: o trabalho e o histórico continuam
        assert s.get(Trabalho, tid) is not None
    with pytest.raises(Exception):
        amb.fila.renovar(tid, 1, "vm-dev")  # o executor é recusado no próximo contato


async def test_cancelar_sem_confirmar_recusa_e_nao_muda_nada(amb):
    tid = trabalho(amb.fila, "r", reservar=True)
    async with Client(criar_app(amb.cfg)) as c:
        with pytest.raises(ToolError, match="intencao_confirmada"):
            await c.call_tool("cancelar_trabalho", {"trabalho_id": tid, "motivo": "teste", "intencao_confirmada": False})
        with pytest.raises(ToolError):
            await c.call_tool("cancelar_trabalho", {"trabalho_id": tid, "motivo": "teste"})
        with pytest.raises(ToolError):
            await c.call_tool("cancelar_trabalho", {"trabalho_id": tid, "motivo": "teste", "intencao_confirmada": "true"})
    assert estado(amb, tid) == "reservado"
    assert auditoria(amb, "cancelar_trabalho")[0] == ("negado", "sem_confirmacao")


async def test_cancelar_com_troca_de_conta_recusa(amb):
    tid = trabalho(amb.fila, "t")
    async with Client(criar_app(amb.cfg)) as c:
        amb.token.claims["identidade"] = OUTRO
        with pytest.raises(ToolError):
            await c.call_tool("cancelar_trabalho", {"trabalho_id": tid, "motivo": "teste", "intencao_confirmada": True})
    assert estado(amb, tid) == "pendente"


async def test_ids_fora_do_escopo_parecem_inexistentes(amb):
    alheio = trabalho(amb.fila, "x", dono=OUTRO, reservar=True)
    outro_projeto = trabalho(amb.fila, "y", projeto="outro", reservar=True)
    d = amb.fila.pedir_decisao(alheio, 1, "vm-dev", "Pergunta?", ["sim", "não"])
    meu = trabalho(amb.fila, "z", reservar=True)
    async with Client(criar_app(amb.cfg)) as c:
        for tid in (alheio, outro_projeto, 999999):
            for nome, args in (("pausar_trabalho", {}), ("retomar_trabalho", {}),
                               ("cancelar_trabalho", {"motivo": "x", "intencao_confirmada": True})):
                with pytest.raises(ToolError, match="indisponível"):
                    await c.call_tool(nome, {"trabalho_id": tid, **args})
        with pytest.raises(ToolError, match="indisponível"):
            await c.call_tool("responder_pendencia", {"decisao_id": d["decisao_id"], "trabalho_id": meu,
                                                      "plano_versao_id": 1, "geracao": 1, "escolha": "sim"})
    assert estado(amb, alheio) == "aguardando_decisao" and estado(amb, outro_projeto) == "reservado"


async def test_resposta_atrasada_ou_repetida_e_recusada(amb):
    tid = trabalho(amb.fila, "w", reservar=True)
    d = amb.fila.pedir_decisao(tid, 1, "vm-dev", "Seguir?", ["sim", "não"])
    base = {"decisao_id": d["decisao_id"], "trabalho_id": tid, "plano_versao_id": d["plano_versao_id"],
            "escolha": "sim"}
    async with Client(criar_app(amb.cfg)) as c:
        with pytest.raises(ToolError):
            await c.call_tool("responder_pendencia", {**base, "geracao": 2})
        with pytest.raises(ToolError):
            await c.call_tool("responder_pendencia", {**base, "geracao": 1, "escolha": "talvez"})
        assert (await c.call_tool("responder_pendencia", {**base, "geracao": 1})).data["escolha"] == "sim"
        with pytest.raises(ToolError):
            await c.call_tool("responder_pendencia", {**base, "geracao": 1})
    motivos = [m for _, m in auditoria(amb, "responder_pendencia")]
    assert "decisao_ja_usada" in motivos and "geracao_antiga" in motivos
