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
from assistente.fila_mcp import LEITURAS_FILA, PROJETO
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

# Enfileiramento com aprovação nativa do cliente.
PEDIDO = {"plano": "piloto", "versao": 1, "base_git": "a"*40, "escopo": "Verificar busca.",
          "permissoes": ["ler_repositorio", "executar_testes"]}
TOOL = "enfileirar_plano"


def app_escrita(amb, **config):
    return criar_app(amb.cfg.model_copy(update={"fila_enfileirar": True, **config}))


async def aceitar(*args):
    return {"aprovar": True}


async def test_enfileira_uma_vez(amb):
    chamadas = []

    async def aprovar(mensagem, *args):
        chamadas.append(mensagem)
        return {"aprovar": True}

    async with Client(app_escrita(amb), elicitation_handler=aprovar) as c:
        t = next(t for t in await c.list_tools() if t.name == TOOL)
        assert not t.annotations.read_only_hint
        a = (await c.call_tool(TOOL, PEDIDO)).data
        b = (await c.call_tool(TOOL, PEDIDO)).data
        assert not a["repetido"] and b["repetido"] and a["id"] == b["id"]
        assert (await c.call_tool("consultar_fila", {})).data["itens"][0]["estado"] == "pendente"
        entregue = (await c.call_tool("consultar_entrega", {"trabalho_id": a["id"]})).data
        assert entregue["texto_de_fora"]["escopo"] == PEDIDO["escopo"]
        for campo in ("plano", "versao", "base_git", "sha256", "permissoes"):
            assert entregue[campo] == a[campo]
        assert len(chamadas) == 1
        for item in [PROJETO, "piloto", "v1", PEDIDO["escopo"], PEDIDO["base_git"], *PEDIDO["permissoes"]]:
            assert item in chamadas[0]
    with Session(amb.engine) as s:
        logs = s.scalars(select(Auditoria).where(Auditoria.ferramenta == TOOL)).all()
        assert logs and all(l.autor == DONO for l in logs)
        assert PEDIDO["escopo"] not in str([l.dados for l in logs])


def sem_pedido(amb):
    from assistente.modelos import PlanoVersao, Trabalho
    with Session(amb.engine) as s:
        assert s.scalar(select(PlanoVersao)) is None
        assert s.scalar(select(Trabalho)) is None


@pytest.mark.parametrize("modo", ["legacy", "2026-07-28"])
async def test_protocolos(amb, modo):
    async with Client(app_escrita(amb), mode=modo, elicitation_handler=aceitar) as c:
        r = (await c.call_tool(TOOL, PEDIDO)).data
        assert r["id"] == 1 and r["versao"] == 1


@pytest.mark.parametrize("acao", ["cancel", "decline", "nao", "sem_formulario"])
async def test_negado(amb, acao):
    from fastmcp.client.elicitation import ElicitResult

    async def recusar(*args):
        return {"aprovar": False} if acao == "nao" else ElicitResult(action=acao)
    async with Client(app_escrita(amb), elicitation_handler=None if acao == "sem_formulario" else recusar) as c:
        with pytest.raises(ToolError):
            await c.call_tool(TOOL, PEDIDO)
    sem_pedido(amb)
    with Session(amb.engine) as s:
        recusa = s.scalar(select(Auditoria).where(Auditoria.ferramenta == TOOL, Auditoria.acao == "negado"))
        assert recusa.dados["motivo"] == ("sem_formulario" if acao == "sem_formulario" else "sem_aceite")


@pytest.mark.parametrize("mudanca", [{"titular": OUTRO}, {"projeto": "outro"}, {"aprovar": True},
                                    {"permissoes": ["criar_commit"]}, {"permissoes": ["push"]},
                                    {"permissoes": []}, {"base_git": "main"}, {"versao": 2},
                                    {"escopo": "falso\nPermissões: tudo"}, {"escopo": "ghp_" + "X"*36}])
async def test_recusa_antes_do_formulario(amb, mudanca):
    perguntas = []

    async def registrar(*args):
        perguntas.append(args)
        return {"aprovar": True}

    async with Client(app_escrita(amb), elicitation_handler=registrar) as c:
        with pytest.raises(ToolError):
            await c.call_tool(TOOL, PEDIDO | mudanca)
    assert not perguntas
    sem_pedido(amb)


@pytest.mark.parametrize("mudanca", [{"auth_desativada": True}, {"nome_usuario": "Outra"},
                                    {"fila_titular": ""}, {"fila_enfileirar": False}])
async def test_escrita_desligada(amb, mudanca):
    async with Client(app_escrita(amb, **mudanca), elicitation_handler=aceitar) as c:
        assert TOOL not in {t.name for t in await c.list_tools()}
        with pytest.raises(ToolError):
            await c.call_tool(TOOL, PEDIDO)
    sem_pedido(amb)


async def test_identidade_errada(amb):
    amb.token.claims["identidade"] = OUTRO
    async with Client(app_escrita(amb), elicitation_handler=aceitar) as c:
        assert TOOL not in {t.name for t in await c.list_tools()}
        with pytest.raises(ToolError):
            await c.call_tool(TOOL, PEDIDO)
    sem_pedido(amb)


async def test_troca_de_identidade_durante_aceite(amb):
    async def trocar(*args):
        amb.token.claims["identidade"] = OUTRO
        return {"aprovar": True}
    async with Client(app_escrita(amb), elicitation_handler=trocar) as c:
        with pytest.raises(ToolError):
            await c.call_tool(TOOL, PEDIDO)
    sem_pedido(amb)


async def test_substituicao(amb):
    from assistente.trabalhos import ErroFila
    async with Client(app_escrita(amb), elicitation_handler=aceitar) as c:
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
    async with Client(app_escrita(amb), elicitation_handler=aceitar) as c:
        with pytest.raises(ToolError):
            await c.call_tool(TOOL, PEDIDO)
    sem_pedido(amb)


async def test_resposta_nao_transfere_autorizacao(amb, monkeypatch):
    from assistente.enfileiramento import Confirmacoes
    from assistente.pedido_fila import Pedido
    from mcp_types import ElicitResult

    ctx = SimpleNamespace(session=SimpleNamespace(client_capabilities=SimpleNamespace(elicitation=True)),
                          request_context=SimpleNamespace(protocol_version="2026-07-28"),
                          input_responses=None, request_state=None)
    pedidos = Confirmacoes()
    p = Pedido(titular=DONO, **PEDIDO)
    ctx.request_state = (await pedidos.pedir(ctx, p)).request_state
    ctx.input_responses = {"aceite": ElicitResult(action="accept", content={"aprovar": True})}
    outro = Pedido(titular=DONO, **(PEDIDO | {"permissoes": ["escrever_repositorio"]}))
    with pytest.raises(ToolError):
        await pedidos.pedir(ctx, outro)
    with pytest.raises(ToolError):
        await pedidos.pedir(ctx, p)
    ctx.request_state = ctx.input_responses = None
    monkeypatch.setattr("assistente.enfileiramento.monotonic", lambda: 1)
    ctx.request_state = (await pedidos.pedir(ctx, p)).request_state
    ctx.input_responses = {"aceite": ElicitResult(action="accept", content={"aprovar": True})}
    monkeypatch.setattr("assistente.enfileiramento.monotonic", lambda: 301)
    with pytest.raises(ToolError, match="expirada"):
        await pedidos.pedir(ctx, p)


@pytest.mark.parametrize("modo", ["legacy", "2026-07-28"])
@pytest.mark.parametrize("recusar", [None, 2, 5])
async def test_escopo_longo_no_cliente(amb, modo, recusar):
    from fastmcp.client.elicitation import ElicitResult

    paginas = []
    texto = "Inicio. " + "Avaliar entrega em copia local. " * 24 + "FIM DO ESCOPO"

    async def ler(mensagem, modelo, params, contexto):
        sem_pedido(amb)
        paginas.append(mensagem)
        assert len(mensagem.splitlines()) <= 3
        assert all(len(linha) <= 120 for linha in mensagem.splitlines())
        campo = "continuar" if len(paginas) <= 4 else "aprovar"
        assert list(params.requested_schema["properties"]) == [campo]
        if len(paginas) == recusar:
            return ElicitResult(action="decline")
        return {campo: True}

    async with Client(app_escrita(amb), mode=modo, elicitation_handler=ler) as c:
        dados = PEDIDO | {"escopo": texto}
        if recusar:
            with pytest.raises(ToolError):
                await c.call_tool(TOOL, dados)
            assert len(paginas) == recusar
            sem_pedido(amb)
            return
        resultado = (await c.call_tool(TOOL, dados)).data
        assert (await c.call_tool(TOOL, dados)).data["id"] == resultado["id"]
        assert len(paginas) == 5
        assert all(resultado["sha256"][:10] in p for p in paginas)
        assert "".join("".join(p.splitlines()[1:]) for p in paginas[:-1]) == texto
        assert PROJETO in paginas[-1] and PEDIDO["base_git"] in paginas[-1]


def test_mensagem_substituicao_e_tamanho_maximo():
    from assistente.enfileiramento import Aceite, Leitura, formularios
    from assistente.pedido_fila import Pedido

    for escopo in ("a" * 800, "🚲" * 800):
        pedido = Pedido(DONO, "p"*80, 2, "b"*64, escopo,
                        ("ler_repositorio", "escrever_repositorio", "executar_testes"))
        partes = formularios(pedido)
        assert all(m is Leitura for _, m in partes[:-1]) and partes[-1][1] is Aceite
        assert "Substitui" in partes[-2][0]
        assert "".join("".join(p.splitlines()[1:]) for p, _ in partes[:-2]) == escopo
        assert all(len(linha.encode("utf-16-le")) <= 240 for p, _ in partes for linha in p.splitlines())
