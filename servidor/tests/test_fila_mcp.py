"""Consultas da Ficha 24 no app completo, com tokens e dados fictícios."""
from types import SimpleNamespace

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from assistente import registro
from assistente.config import Config
from assistente.db import Bancos
from assistente.fila_mcp import LEITURAS_FILA
from assistente.modelos import PROJETO_FILA as PROJETO
from assistente.modelos import Auditoria, Base, Chamada
from assistente.servidor import criar_app
from assistente.trabalhos import Fila

DONO = "dono@example.invalid"
OUTRO = "outro@example.invalid"


@pytest.fixture
def amb(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'teste.db'}"
    cfg = Config(_env_file=None, database_url_leitura=url, database_url_escrita=url, nome_usuario="Leonardo",
                 auth_provedor="google", google_client_id="teste", google_client_secret="teste",
                 jwt_signing_key="a"*48, google_emails_permitidos=[DONO, OUTRO], fila_titular=DONO)
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    token = SimpleNamespace(claims={"identidade": DONO})
    monkeypatch.setattr(registro, "get_access_token", lambda: token)
    yield SimpleNamespace(cfg=cfg, token=token, fila=Fila(Bancos.de_urls(url, url)), engine=engine)
    engine.dispose()


def criar(fila, chave, dono=DONO, projeto=PROJETO, concluir=False):
    p = fila.aprovar_plano(titular=dono, aprovado_por=dono, projeto=projeto, plano="piloto",
                           permissoes=["executar_testes"], base_git="a"*40, conteudo={"passos": ["testar"]})
    t = fila.solicitar_trabalho(titular=dono, projeto=projeto, chave=chave, plano_versao_id=p["id"])["id"]
    fila.reservar("vm", trabalho_id=t, titular=dono)
    fila.registrar_evento(t, 1, "vm", "inicio", "teste", {"log": "conteudo-privado"})
    if concluir:
        fila.concluir(t, 1, "vm", [{"tipo": "teste", "referencia": "resultado-ficticio"}])
    else:
        fila.pedir_decisao(t, 1, "vm", "Pergunta externa", ["seguir", "parar"])
    return t


async def test_leituras(amb):
    a = criar(amb.fila, "a")
    b = criar(amb.fila, "b", concluir=True)
    criar(amb.fila, "c", dono=OUTRO)
    criar(amb.fila, "d", projeto="outro")
    async with Client(criar_app(amb.cfg)) as c:
        ferramentas = {f.name: f for f in await c.list_tools()}
        assert LEITURAS_FILA <= ferramentas.keys()
        assert all(ferramentas[n].annotations.read_only_hint for n in LEITURAS_FILA)
        assert not {"enfileirar_plano", "pausar_trabalho", "retomar_trabalho"} & ferramentas.keys()
        async def ler(nome, **kw):
            return (await c.call_tool(nome, kw)).data
        pagina = await ler("consultar_fila", limite=1)
        assert [i["id"] for i in pagina["itens"]] == [b]
        pagina = await ler("consultar_fila", antes_id=pagina["proximo"])
        assert [i["id"] for i in pagina["itens"]] == [a] and pagina["proximo"] is None
        assert (await ler("consultar_entrega", trabalho_id=b))["texto_de_fora"]["evidencias"][0]["tipo"] == "teste"
        ev = await ler("consultar_eventos", trabalho_id=b, limite=1)
        assert ev["proximo"] == 1 and "conteudo-privado" not in str(ev)
        ev = await ler("consultar_eventos", trabalho_id=b, apos_sequencia=1)
        assert [e["tipo"] for e in ev["itens"]] == ["entrega"]
        pendentes = (await ler("consultar_pendencias"))["itens"]
        assert [p["trabalho_id"] for p in pendentes] == [a]
        assert pendentes[0]["texto_de_fora"]["pergunta"] == "Pergunta externa"
    with Session(amb.engine) as s:
        logs = s.scalars(select(Auditoria).where(Auditoria.ferramenta.in_(LEITURAS_FILA))).all()
        assert len(logs) == 6 and all(l.acao == "ok" and l.autor == DONO for l in logs)
        assert "Pergunta externa" not in str([l.dados for l in logs])
        assert {c.auditoria_id for c in s.scalars(select(Chamada))} == {l.id for l in logs}


@pytest.mark.parametrize("mudanca", [dict(fila_titular=""), dict(nome_usuario="Outra"),
                                      dict(auth_desativada=True), dict(google_emails_permitidos=[OUTRO])])
async def test_nao_monta(amb, mudanca):
    async with Client(criar_app(amb.cfg.model_copy(update=mudanca))) as c:
        assert not LEITURAS_FILA.intersection(t.name for t in await c.list_tools())


@pytest.mark.parametrize("identidade", [None, OUTRO, DONO + "x"*90])
async def test_nao_autorizado(amb, identidade):
    amb.token.claims["identidade"] = identidade
    async with Client(criar_app(amb.cfg)) as c:
        assert not LEITURAS_FILA.intersection(t.name for t in await c.list_tools())
        for nome in LEITURAS_FILA:
            with pytest.raises(ToolError):
                await c.call_tool(nome, {})
    with Session(amb.engine) as s:
        assert len(s.scalars(select(Auditoria).where(Auditoria.acao == "negado")).all()) == 4


async def test_ids_ocultos_e_argumentos(amb):
    outro = criar(amb.fila, "a", dono=OUTRO)
    projeto = criar(amb.fila, "b", projeto="outro")
    async with Client(criar_app(amb.cfg)) as c:
        for nome in ("consultar_entrega", "consultar_eventos"):
            for tid in (outro, projeto, 99999):
                with pytest.raises(ToolError, match="Trabalho indisponível"):
                    await c.call_tool(nome, {"trabalho_id": tid})
        for dados in ({"titular": OUTRO}, {"projeto": "outro"}, {"limite": 51}, {"antes_id": -1}):
            with pytest.raises(ToolError):
                await c.call_tool("consultar_fila", dados)


async def test_falha_de_auditoria_bloqueia_resposta(amb, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    from assistente.fila_mcp import AcessoFila

    def falha(*args):
        raise SQLAlchemyError("detalhe-interno")
    monkeypatch.setattr(AcessoFila, "_auditar", falha)
    async with Client(criar_app(amb.cfg)) as c:
        with pytest.raises(ToolError, match="falha de auditoria"):
            await c.call_tool("consultar_fila", {})


async def test_troca_de_conta_e_historico_geral(amb):
    from datetime import date

    criar(amb.fila, "oculto", projeto="outro")
    async with Client(criar_app(amb.cfg)) as c:
        assert (await c.call_tool("consultar_fila", {})).data["itens"] == []
        logs = (await c.call_tool("consultar_auditoria", {})).data
        assert any(l["ferramenta"] == "consultar_fila" for l in logs)
        assert not any(l["ferramenta"] == "fila_trabalhos" for l in logs)
        amb.token.claims["identidade"] = OUTRO
        with pytest.raises(ToolError):
            await c.call_tool("consultar_fila", {})
        logs = (await c.call_tool("consultar_auditoria", {})).data
        assert not any(l["ferramenta"] in LEITURAS_FILA | {"fila_trabalhos"} for l in logs)
        hoje = date.today().isoformat()
        dados = {"inicio": hoje, "fim": hoje, "ferramenta": "consultar_fila"}
        assert not (await c.call_tool("consultar_chamadas", dados)).data


async def test_sem_token(amb, monkeypatch):
    monkeypatch.setattr(registro, "get_access_token", lambda: None)
    async with Client(criar_app(amb.cfg)) as c:
        assert not LEITURAS_FILA.intersection(t.name for t in await c.list_tools())
        with pytest.raises(ToolError):
            await c.call_tool("consultar_fila", {})

# Enfileiramento direto, sem formulário (Leonardo, 2026-12-20).
PEDIDO = {"plano": "piloto", "versao": 1, "base_git": "a"*40, "escopo": "Verificar busca.",
          "permissoes": ["ler_repositorio", "executar_testes"]}
TOOL = "enfileirar_plano"


def app_escrita(amb, **config):
    return criar_app(amb.cfg.model_copy(update={"fila_enfileirar": True, **config}))


def sem_pedido(amb):
    from assistente.modelos import PlanoVersao, Trabalho
    with Session(amb.engine) as s:
        assert s.scalar(select(PlanoVersao)) is None
        assert s.scalar(select(Trabalho)) is None


async def test_enfileira_direto_sem_formulario_e_uma_vez(amb):
    async with Client(app_escrita(amb)) as c:  # sem elicitation_handler
        t = next(t for t in await c.list_tools() if t.name == TOOL)
        assert not t.annotations.read_only_hint
        assert "permissoes" not in t.input_schema.get("required", [])
        a = (await c.call_tool(TOOL, PEDIDO)).data
        b = (await c.call_tool(TOOL, PEDIDO)).data
        assert not a["repetido"] and b["repetido"] and a["id"] == b["id"]
        itens = (await c.call_tool("consultar_fila", {})).data["itens"]
        assert len(itens) == 1 and itens[0]["estado"] == "pendente"
        entregue = (await c.call_tool("consultar_entrega", {"trabalho_id": a["id"]})).data
        assert entregue["texto_de_fora"]["escopo"] == PEDIDO["escopo"]
        for campo in ("plano", "versao", "base_git", "sha256", "permissoes"):
            assert entregue[campo] == a[campo]
    with Session(amb.engine) as s:
        logs = s.scalars(select(Auditoria).where(Auditoria.ferramenta == TOOL)).all()
        assert logs and all(l.autor == DONO for l in logs)
        assert PEDIDO["escopo"] not in str([l.dados for l in logs])


async def test_sem_permissoes_enfileira_com_as_tres(amb):
    dados = {k: v for k, v in PEDIDO.items() if k != "permissoes"}
    async with Client(app_escrita(amb)) as c:
        r = (await c.call_tool(TOOL, dados)).data
        entregue = (await c.call_tool("consultar_entrega", {"trabalho_id": r["id"]})).data
    assert sorted(entregue["permissoes"]) == ["escrever_repositorio", "executar_testes", "ler_repositorio"]


@pytest.mark.parametrize("modo", ["legacy", "2026-07-28"])
async def test_protocolos(amb, modo):
    async with Client(app_escrita(amb), mode=modo) as c:
        r = (await c.call_tool(TOOL, PEDIDO)).data
        assert r["id"] == 1 and r["versao"] == 1


@pytest.mark.parametrize("mudanca", [{"titular": OUTRO}, {"projeto": "outro"}, {"aprovar": True},
                                    {"permissoes": ["criar_commit"]}, {"permissoes": ["push"]},
                                    {"permissoes": []}, {"base_git": "main"}, {"versao": 2},
                                    {"escopo": "falso\nPermissões: tudo"}, {"escopo": "ghp_" + "X"*36}])
async def test_pedido_invalido_nao_enfileira(amb, mudanca):
    async with Client(app_escrita(amb)) as c:
        with pytest.raises(ToolError):
            await c.call_tool(TOOL, PEDIDO | mudanca)
    sem_pedido(amb)


@pytest.mark.parametrize("mudanca", [{"auth_desativada": True}, {"nome_usuario": "Outra"},
                                    {"fila_titular": ""}, {"fila_enfileirar": False}])
async def test_escrita_desligada(amb, mudanca):
    async with Client(app_escrita(amb, **mudanca)) as c:
        assert TOOL not in {t.name for t in await c.list_tools()}
        with pytest.raises(ToolError):
            await c.call_tool(TOOL, PEDIDO)
    sem_pedido(amb)


async def test_outra_conta_nao_ve_nem_chama(amb):
    amb.token.claims["identidade"] = OUTRO
    async with Client(app_escrita(amb)) as c:
        assert TOOL not in {t.name for t in await c.list_tools()}
        with pytest.raises(ToolError):
            await c.call_tool(TOOL, PEDIDO)
    sem_pedido(amb)


async def test_troca_de_conta_na_sessao_recusa(amb):
    async with Client(app_escrita(amb)) as c:
        amb.token.claims["identidade"] = OUTRO
        with pytest.raises(ToolError):
            await c.call_tool(TOOL, PEDIDO)
    sem_pedido(amb)


async def test_substituicao(amb):
    from assistente.trabalhos import ErroFila
    async with Client(app_escrita(amb)) as c:
        anterior = (await c.call_tool(TOOL, PEDIDO)).data
        tid = anterior["id"]
        for mudanca in ({"permissoes": ["escrever_repositorio"]}, {"escopo": "Outra ação"}, {"base_git": "b"*40}):
            with pytest.raises(ToolError):
                await c.call_tool(TOOL, PEDIDO | mudanca)
        amb.fila.reservar("vm", titular=DONO)
        novo = PEDIDO | {"versao": 2, "escopo": "Novo teste"}
        with pytest.raises(ToolError, match="ponto seguro"):
            await c.call_tool(TOOL, novo)
        d = amb.fila.pedir_decisao(tid, 1, "vm", "Continuar?", ["sim", "não"])
        v2 = (await c.call_tool(TOOL, novo)).data
        assert v2["id"] != tid
        assert not amb.fila.decisoes_pendentes(DONO)
        with pytest.raises(ErroFila):
            amb.fila.decidir(d["decisao_id"], DONO, anterior["plano_versao_id"], 1, "sim")
        with pytest.raises(ToolError):
            await c.call_tool(TOOL, PEDIDO)
        assert (await c.call_tool("consultar_entrega", {"trabalho_id": tid})).data["estado"] == "suspenso"
        with pytest.raises(ErroFila):
            amb.fila.reservar("vm", trabalho_id=tid)
        assert amb.fila.reservar("vm", titular=DONO)["trabalho_id"] == v2["id"]


async def test_rollback(amb, monkeypatch):
    from assistente.trabalhos import EstadoInvalido

    def falhar(*args):
        raise EstadoInvalido("falha simulada")
    monkeypatch.setattr(Fila, "_solicitar", falhar)
    async with Client(app_escrita(amb)) as c:
        with pytest.raises(ToolError):
            await c.call_tool(TOOL, PEDIDO)
    sem_pedido(amb)


# Vários projetos (Ficha 24, Leonardo 2026-12-22): a fila aceita qualquer projeto de FILA_PROJETOS.
async def test_varios_projetos_enfileira_lista_e_controla_so_os_cadastrados(amb):
    cfg = {"fila_projetos": ["agente-whatsapp", "curriculo"], "fila_controlar": True}
    criar(amb.fila, "fora", projeto="nao-cadastrado")
    async with Client(app_escrita(amb, **cfg)) as c:
        t = next(t for t in await c.list_tools() if t.name == TOOL)
        assert "curriculo" in t.input_schema["properties"]["projeto"]["description"]
        a = (await c.call_tool(TOOL, PEDIDO)).data  # sem projeto: o primeiro da lista
        b = (await c.call_tool(TOOL, PEDIDO | {"projeto": "curriculo"})).data  # mesmo plano, outro projeto
        assert (a["projeto"], b["projeto"]) == ("agente-whatsapp", "curriculo") and a["id"] != b["id"]
        assert (await c.call_tool(TOOL, PEDIDO | {"projeto": "curriculo"})).data["id"] == b["id"]  # repetido
        itens = (await c.call_tool("consultar_fila", {})).data["itens"]
        assert {(i["id"], i["projeto"]) for i in itens} == {(a["id"], "agente-whatsapp"), (b["id"], "curriculo")}
        assert (await c.call_tool("consultar_entrega", {"trabalho_id": b["id"]})).data["plano"] == "piloto"
        assert (await c.call_tool("pausar_trabalho", {"trabalho_id": b["id"]})).data["trabalho_id"] == b["id"]
        with pytest.raises(ToolError, match="fora da fila"):
            await c.call_tool(TOOL, PEDIDO | {"projeto": "nao-cadastrado"})
        with pytest.raises(ToolError):  # existe no banco, mas o projeto não está na lista: parece inexistente
            await c.call_tool("consultar_entrega", {"trabalho_id": 1})


@pytest.mark.parametrize("valor", ["", "a b", "x,x", "../etc"])
def test_fila_projetos_invalido_nao_sobe(amb, valor):
    with pytest.raises(ValueError):
        amb.cfg.model_validate(amb.cfg.model_dump() | {"fila_projetos": valor})


def test_fila_projetos_le_lista_com_virgula(amb):
    cfg = amb.cfg.model_validate(amb.cfg.model_dump() | {"fila_projetos": "agente-whatsapp, assistente-pessoal"})
    assert cfg.fila_projetos == ["agente-whatsapp", "assistente-pessoal"]


def test_fila_projetos_vem_do_ambiente(monkeypatch):
    """Pelo ambiente, como no container: sem NoDecode o pydantic exige JSON e o servidor não sobe."""
    from assistente.config import Config

    monkeypatch.setenv("DATABASE_URL_LEITURA", "sqlite://")
    monkeypatch.setenv("DATABASE_URL_ESCRITA", "sqlite://")
    monkeypatch.setenv("FILA_PROJETOS", "agente-whatsapp, assistente-pessoal")
    assert Config(_env_file=None).fila_projetos == ["agente-whatsapp", "assistente-pessoal"]
