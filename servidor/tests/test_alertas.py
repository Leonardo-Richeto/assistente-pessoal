"""Avisos gerais da casa (Ficha 25, passo C1): conciliação, origens, laço dos workers, envio, ferramenta e migração.

Dados sintéticos. Mesma infraestrutura de `test_trabalhos.py` (SQLite; com `TEST_DATABASE_URL`, Postgres com papéis reais
e `alembic upgrade head`). O canal é sempre falso.
"""

import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx2
import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from assistente import alertas as A
from assistente import notificacoes as N
from assistente import registro
from assistente.config import Config
from assistente.fila_mcp import registrar_consultas
from assistente.modelos import Alerta, Auditoria, Base, Notificacao, Sincronizacao
from assistente.servidor import criar_app
from assistente.workers import pluggy
from assistente.workers.__main__ import esperar
from test_notificacoes import CanalFalso, _caixa, _notificacoes
from test_trabalhos import ESCRITA, LEITURA, _alembic, _juntar, _lancar, amb as _amb, pg_url, so_pg  # noqa: F401

SEGREDO = "ghp_" + "A1b2C3d4E5" * 4
HORA = 3600
FORA_DO_AR = 5  # tentativas de uma série


@pytest.fixture
def amb(_amb):  # noqa: F811
    """O banco do Postgres é do módulo: cada teste começa sem alertas (os gatilhos recusam apagar, então saem da frente)."""
    if _amb.dono.dialect.name == "postgresql":
        with _amb.dono.begin() as cx:
            cx.execute(text("SET LOCAL session_replication_role = replica"))
            cx.execute(text("TRUNCATE alertas, notificacoes, sincronizacoes"))
    return _amb


def _achado(nome="fotos", ultimo="2026-12-16T03:00:00+00:00"):
    return A.Achado(f"backup:{nome}", "backup_atrasado", "critico", {"nome": nome, "ultimo_ok": ultimo})


def _conciliar(amb, *achados, origem="backup"):
    return A.conciliar(amb.fila.bancos, origem, achados, amb.relogio())


def _alertas(amb):
    return amb.linhas(select(Alerta).order_by(Alerta.id))


def _acoes(amb, ferramenta):
    with Session(amb.dono) as s:
        return [a.acao for a in s.scalars(select(Auditoria).where(
            Auditoria.ferramenta == ferramenta, Auditoria.id > amb.base_auditoria).order_by(Auditoria.id))]


def _esgotar(amb, caixa):
    """Canal fora do ar até acabar a série de tentativas."""
    canal = CanalFalso(falhas=FORA_DO_AR)
    for espera in (0, 5, 15, 30, 60):
        amb.relogio.avancar(espera)
        caixa.ciclo(canal)
    assert canal.recebidas == [] and canal.falhas == 0


# ---------------------------------------------------------------- conciliação


def test_repetir_a_checagem_nao_duplica(amb):
    assert _conciliar(amb, _achado()) == {"abertos": 1, "continuam": 0, "resolvidos": 0}
    amb.relogio.avancar(300)
    assert _conciliar(amb, _achado()) == {"abertos": 0, "continuam": 1, "resolvidos": 0}
    [a] = _alertas(amb)
    assert A._utc(a.visto_em) == amb.relogio() and A._utc(a.aberto_em) == amb.relogio() - timedelta(seconds=300)
    assert a.resolvido_em is None and _acoes(amb, A.FERRAMENTA) == ["abrir"]


def test_resolve_o_que_sumiu_e_reabrir_cria_linha_nova(amb):
    _conciliar(amb, _achado("fotos"), _achado("paperless"))
    assert _conciliar(amb, _achado("fotos"))["resolvidos"] == 1
    assert _conciliar(amb, _achado("fotos"), _achado("paperless"))["abertos"] == 1
    linhas = [(a.chave, a.resolvido_em is None) for a in _alertas(amb)]
    assert sorted(linhas) == [("backup:fotos", True), ("backup:paperless", False), ("backup:paperless", True)]
    assert _acoes(amb, A.FERRAMENTA) == ["abrir", "abrir", "resolver", "abrir"]


def test_uma_origem_nao_resolve_a_outra(amb):
    _conciliar(amb, _achado())
    _conciliar(amb, A.Achado("pluggy:sincronizacao", "pluggy_falhando", "aviso", {"ultima_boa": None}), origem="pluggy")
    assert _conciliar(amb, origem="pluggy")["resolvidos"] == 1
    assert [a.origem for a in _alertas(amb) if a.resolvido_em is None] == ["backup"]


def test_problema_que_muda_de_tipo_e_o_mesmo_alerta(amb):
    _conciliar(amb, _achado())
    _conciliar(amb, A.Achado("backup:fotos", "backup_sem_resultado", "critico", {"nome": "fotos"}))
    [a] = _alertas(amb)
    assert a.tipo == "backup_atrasado" and "ultimo_ok" in a.dados
    _conciliar(amb, _achado(ultimo="2026-12-17T03:00:00+00:00"))
    assert _alertas(amb)[0].dados["ultimo_ok"] == "2026-12-17T03:00:00+00:00"


@pytest.mark.parametrize("achado", [
    A.Achado("backup:x", "tipo_novo", "aviso", {}),
    A.Achado("outra:x", "backup_sem_resultado", "critico", {"nome": "x"}),
    A.Achado("backup:x", "backup_sem_resultado", "critico", {"nome": f"x {SEGREDO}"}),
    A.Achado("backup:x", "backup_sem_resultado", "critico", {"nome": "x", "motivo": SEGREDO}),
    A.Achado("backup:x", "backup_atrasado", "critico", {"nome": "x", "ultimo_ok": SEGREDO}),
    A.Achado("backup:x", "pluggy_conexao_erro", "aviso", {"posicao": 1, "status": SEGREDO}),
    A.Achado("backup:x", "pluggy_conexao_erro", "aviso", {"posicao": SEGREDO, "status": "ERROR"}),
])
def test_dado_fora_do_formato_nao_entra(amb, achado):
    with pytest.raises(ValueError) as erro:
        _conciliar(amb, achado)
    assert SEGREDO not in str(erro.value) and _alertas(amb) == []


def test_todo_tipo_tem_texto_e_campos():
    assert set(A.TEXTOS) == set(A.CAMPOS)
    for tipo in [*A.TEXTOS, "tipo_de_versao_mais_nova"]:  # dados faltando ou tipo desconhecido não travam o envio
        a = Alerta(id=1, tipo=tipo, gravidade="aviso", dados={}, aberto_em=datetime(2026, 12, 18, tzinfo=timezone.utc))
        assert all(A.montar(a))


# ---------------------------------------------------------------- origem backup


def _cfg(pasta, nomes="fotos"):
    return A.ConfigAlertas(_env_file=None, resultados_dir=str(pasta), alertas_backups=nomes)


def _resultado(pasta, arquivo, ultimo_ok, **extra):
    dados = {"formato": 1, "nome": arquivo, "fim": ultimo_ok, "ok": True, "ultimo_ok": ultimo_ok, "bytes": 1,
             "motivo": None, "disco": None, **extra}
    (pasta / f"{arquivo}.json").write_text(json.dumps(dados), encoding="utf-8")


def _tipos_backup(pasta, amb, nomes="fotos"):
    return [a.tipo for a in A.achados_backup(_cfg(pasta, nomes), amb.relogio())]


@pytest.mark.parametrize("horas,tipos", [(1, []), (26, []), (26.1, ["backup_atrasado"]), (-0.5, []),
                                         (-48, ["backup_invalido"])])
def test_backup_pela_idade_do_ultimo_resultado_bom(amb, tmp_path, horas, tipos):
    sao_paulo = (amb.relogio() - timedelta(hours=horas)).astimezone(A.FUSO)
    _resultado(tmp_path, "fotos", sao_paulo.isoformat(timespec="seconds"))
    assert _tipos_backup(tmp_path, amb) == tipos


def test_backup_com_falha_recente_so_avisa_depois_do_limite(amb, tmp_path):
    _resultado(tmp_path, "fotos", (amb.relogio() - timedelta(hours=20)).isoformat(), ok=False, motivo="disco cheio")
    assert _tipos_backup(tmp_path, amb) == []
    _resultado(tmp_path, "fotos", None, ok=False)  # nunca houve cópia boa
    assert _tipos_backup(tmp_path, amb) == ["backup_atrasado"]


@pytest.mark.parametrize("bruto", [b"", b"nao e json", b"[]", b"{}", b'{"ultimo_ok": 5}', b'{"ultimo_ok": "ontem"}',
                                   b'{"ultimo_ok": "2026-12-18T03:00:00"}', b"\xff\xfe\x00", b"[" * 60_000,
                                   b'{"ultimo_ok": "2026-12-18T11:00:00+00:00", "x": "' + b"a" * 70_000 + b'"}'])
def test_backup_com_arquivo_invalido(amb, tmp_path, bruto):
    (tmp_path / "fotos.json").write_bytes(bruto)
    assert _tipos_backup(tmp_path, amb) == ["backup_invalido"]


def test_backup_sem_arquivo_e_pasta_no_lugar_do_arquivo(amb, tmp_path):
    (tmp_path / "paperless.json").mkdir()
    assert _tipos_backup(tmp_path, amb, "fotos, paperless") == ["backup_sem_resultado", "backup_invalido"]


def test_nomes_de_backup_vem_do_ambiente_e_sao_conferidos(monkeypatch):
    monkeypatch.setenv("ALERTAS_BACKUPS", "assistente, fotos,fotos")
    assert A.ConfigAlertas(_env_file=None).alertas_backups == ["assistente", "fotos"]
    monkeypatch.setenv("ALERTAS_BACKUPS", "")
    assert A.ConfigAlertas(_env_file=None).alertas_backups == []
    for ruim in ("../segredo", "a b", "x/y"):
        monkeypatch.setenv("ALERTAS_BACKUPS", ruim)
        with pytest.raises(ValueError):
            A.ConfigAlertas(_env_file=None)


# ---------------------------------------------------------------- origens pluggy e pluggy-item


def _rodadas(amb, *horas_e_ok, erro=None):
    with Session(amb.dono) as s, s.begin():
        for horas, ok in horas_e_ok:
            quando = amb.relogio() - timedelta(hours=horas)
            s.add(Sincronizacao(worker="pluggy", inicio=quando, fim=quando, ok=ok, novos=0, erro=None if ok else erro))


@pytest.mark.parametrize("rodadas,tipos", [
    ([], []),  # o worker não está em uso
    ([(1, True)], []),
    ([(7, True), (1, False)], []),  # uma falha só
    ([(13, True), (7, False), (1, False)], ["pluggy_falhando"]),
    ([(13, False), (7, False), (1, True)], []),
    ([(13.1, True)], ["pluggy_atrasado"]),
    ([(14, False)], ["pluggy_atrasado"]),  # falhou uma vez e nunca mais rodou
])
def test_pluggy_pelas_rodadas(amb, rodadas, tipos):
    _rodadas(amb, *rodadas, erro="Pluggy respondeu 401")
    achados = A.achados_pluggy(amb.fila.bancos, amb.relogio())
    assert [a.tipo for a in achados] == tipos
    assert "401" not in str(achados)


def test_itens_do_pluggy(amb):
    def item(**dados):
        return {"id": "id-de-conexao-ficticio", **dados}
    velho = (amb.relogio() - timedelta(hours=49)).isoformat().replace("+00:00", "Z")
    novo = (amb.relogio() - timedelta(hours=47)).isoformat()
    achados = A.achados_itens([
        item(status="UPDATED", lastUpdatedAt=novo), item(status="UPDATING", lastUpdatedAt=velho),
        item(status="LOGIN_ERROR", lastUpdatedAt=velho), item(status=SEGREDO), item(status="UPDATED"),
    ], amb.relogio())
    assert [(a.chave, a.tipo) for a in achados] == [
        ("pluggy-item:conexao-2", "pluggy_conexao_parada"), ("pluggy-item:conexao-3", "pluggy_conexao_erro"),
        ("pluggy-item:conexao-4", "pluggy_conexao_erro")]
    assert achados[2].dados["status"] == A.STATUS_DESCONHECIDO
    assert SEGREDO not in str(achados) and "id-de-conexao-ficticio" not in str(achados)
    assert _conciliar(amb, *achados, origem="pluggy-item")["abertos"] == 3


def _sincronizar(amb, itens: dict):
    """Pluggy falso: um item por id, sem contas. Valor inteiro = código de erro HTTP."""
    def api(req):
        if req.url.path == "/auth":
            return httpx2.Response(200, json={"apiKey": "chave-ficticia"})
        if req.url.path.startswith("/items/"):
            item = itens[req.url.path.split("/")[-1]]
            return httpx2.Response(item) if isinstance(item, int) else httpx2.Response(200, json={"status": item})
        return httpx2.Response(200, json={"results": []})
    cfg = pluggy.ConfigPluggy(_env_file=None, pluggy_client_id="id", pluggy_client_secret="ficticio",
                              pluggy_item_ids=",".join(itens))
    cliente = pluggy.ClientePluggy("id", "ficticio", "https://api.pluggy.teste", httpx2.MockTransport(api))
    return pluggy.sincronizar(amb.fila.bancos, cliente, cfg, agora=amb.relogio())


def _abertos(amb):
    return [a.chave for a in _alertas(amb) if a.resolvido_em is None]


def test_sincronizacao_leva_o_estado_das_conexoes(amb):
    with pytest.raises(pluggy.ErroPluggy, match="LOGIN_ERROR"):  # a sincronização para, mas o alerta abre
        _sincronizar(amb, {"item-a": "LOGIN_ERROR", "item-b": "OUTDATED"})
    assert _abertos(amb) == ["pluggy-item:conexao-1", "pluggy-item:conexao-2"]
    with pytest.raises(pluggy.ErroPluggy, match="404"):  # nem todos os itens foram lidos: nada se resolve
        _sincronizar(amb, {"item-a": "UPDATED", "item-b": 404})
    assert len(_abertos(amb)) == 2
    _sincronizar(amb, {"item-a": "UPDATED", "item-b": "UPDATED"})
    assert _abertos(amb) == []
    assert "item-a" not in str([(a.chave, a.dados) for a in _alertas(amb)])


def test_erro_nos_alertas_nao_atrapalha_a_sincronizacao(amb, monkeypatch, caplog):
    def quebrar(*a):
        raise RuntimeError(SEGREDO)
    monkeypatch.setattr(A, "conciliar", quebrar)
    assert _sincronizar(amb, {"item-a": "UPDATED"}).novos == 0
    assert "RuntimeError" in caplog.text and SEGREDO not in caplog.text


# ---------------------------------------------------------------- laço dos workers


def test_origem_ilegivel_nao_resolve_nem_impede_a_outra(amb, tmp_path):
    _conciliar(amb, _achado())
    _rodadas(amb, (7, False), (1, False))
    A.conferir(amb.fila.bancos, _cfg(tmp_path / "nao-montada"), amb.relogio())
    assert _abertos(amb) == ["backup:fotos", "pluggy:sincronizacao"]


def test_sem_nomes_a_origem_backup_fica_desligada(amb, tmp_path):
    A.conferir(amb.fila.bancos, _cfg(tmp_path, ""), amb.relogio())
    assert _alertas(amb) == []


def test_laco_confere_a_cada_5_min_e_nao_atrasa_o_pluggy():
    relogio = SimpleNamespace(agora=datetime(2026, 12, 18, 11, 48, tzinfo=timezone.utc))
    alvo = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    conferencias, sonos = [], []

    def conferir():
        conferencias.append(relogio.agora)
        relogio.agora += timedelta(seconds=10)  # a conferência leva tempo

    def dormir(s):
        sonos.append(s)
        relogio.agora += timedelta(seconds=s)

    esperar(alvo, conferir, lambda: relogio.agora, dormir)
    assert relogio.agora == alvo and sonos == [300, 300, 90]
    assert len(conferencias) == 3


# ---------------------------------------------------------------- envio pela caixa de saída


def test_avisa_ao_abrir_e_ao_resolver_sem_repetir(amb):
    caixa, canal = _caixa(amb), CanalFalso()
    for _ in range(3):
        _conciliar(amb, _achado())
        caixa.ciclo(canal)
        amb.relogio.avancar(300)
    [(chave, titulo, texto)] = canal.recebidas
    alerta = _alertas(amb)[0].id
    assert chave == f"alerta:{alerta}:aberto" and titulo == "Alerta crítico: backup fotos"
    assert "Sem resultado bom desde 16/12 às 00:00 (limite: 26 h)." in texto
    _conciliar(amb)
    caixa.ciclo(canal)
    caixa.ciclo(canal)
    assert [c for c, _, _ in canal.recebidas] == [f"alerta:{alerta}:aberto", f"alerta:{alerta}:resolvido"]
    assert canal.recebidas[1][1] == "Resolvido: backup fotos"
    assert "Aberto em 18/12 às 09:00, resolvido em 18/12 às 09:15." in canal.recebidas[1][2]


@pytest.mark.parametrize("ja_na_fila", [True, False])
def test_aberto_e_resolvido_antes_do_envio_sai_num_aviso_so(amb, ja_na_fila):
    caixa, canal = _caixa(amb), CanalFalso()
    _conciliar(amb, _achado())
    if ja_na_fila:
        assert caixa.gerar() == 1
    amb.relogio.avancar(300)
    _conciliar(amb)
    for _ in range(3):
        caixa.ciclo(canal)
    [(_, titulo, texto)] = canal.recebidas
    assert titulo == "Alerta já resolvido: backup fotos"
    assert "Sem resultado bom" in texto and "resolvido em 18/12 às 09:05" in texto


def test_canal_fora_do_ar_nao_perde_o_alerta_aberto(amb):
    caixa = _caixa(amb)
    _conciliar(amb, _achado())
    for serie in (1, 2):  # duas horas fora do ar: cada série tem as cinco tentativas
        _esgotar(amb, caixa)
        [n] = _notificacoes(amb)
        assert (n.estado, n.tentativas) == ("falhou", FORA_DO_AR * serie)
        canal = CanalFalso()
        amb.relogio.avancar(HORA - 1)
        caixa.ciclo(canal)
        assert canal.recebidas == []  # ainda não passou 1 h
        amb.relogio.avancar(1)
    caixa.ciclo(canal)
    assert [t for _, t, _ in canal.recebidas] == ["Alerta crítico: backup fotos"]
    assert _notificacoes(amb)[0].estado == "enviada"
    assert _acoes(amb, N.FERRAMENTA) == ["gerar", "falhou", "reenfileirar", "falhou", "reenfileirar", "enviar"]


def test_resolvido_com_o_canal_fora_do_ar_conta_os_dois_momentos(amb):
    caixa, canal = _caixa(amb), CanalFalso()
    _conciliar(amb, _achado())
    _esgotar(amb, caixa)  # a abertura falhou
    _conciliar(amb)
    _esgotar(amb, caixa)  # e a resolução também
    amb.relogio.avancar(HORA)
    for _ in range(3):
        caixa.ciclo(canal)
    assert [t for _, t, _ in canal.recebidas] == ["Alerta já resolvido: backup fotos"]


def test_aviso_da_fila_que_falhou_continua_sem_voltar(amb):
    j, r = amb.reservado()
    amb.fila.falhar(j, r["geracao"], "exec-a", "motivo")
    caixa, canal = _caixa(amb), CanalFalso()
    _esgotar(amb, caixa)
    amb.relogio.avancar(2 * HORA)
    caixa.ciclo(canal)
    assert canal.recebidas == [] and _notificacoes(amb)[0].estado == "falhou"


def test_nenhum_segredo_chega_ao_aviso_nem_ao_banco(amb, tmp_path, caplog):
    """Segredo em todo campo de fora: motivo e nome do JSON, erro da sincronização, estado e id da conexão."""
    velho = (amb.relogio() - timedelta(days=3)).isoformat()
    _resultado(tmp_path, "fotos", velho, ok=False, motivo=SEGREDO, nome=SEGREDO, disco={"x": SEGREDO})
    (tmp_path / "paperless.json").write_text(SEGREDO, encoding="utf-8")
    _rodadas(amb, (7, False), (1, False), erro=SEGREDO)
    canal = CanalFalso()
    with caplog.at_level("DEBUG", logger="assistente"):
        A.conferir(amb.fila.bancos, _cfg(tmp_path, "fotos,paperless,assistente"), amb.relogio())
        A.conferir_itens(amb.fila.bancos, [{"id": SEGREDO, "status": SEGREDO, "error": SEGREDO}], amb.relogio())
        _caixa(amb).ciclo(canal)
    assert len(canal.recebidas) == 5
    guardado = [(a.chave, a.dados) for a in _alertas(amb)] + [n.conteudo for n in _notificacoes(amb)] + [
        a.dados for a in amb.linhas(select(Auditoria).where(Auditoria.id > amb.base_auditoria))]
    assert SEGREDO not in str(canal.recebidas) + str(guardado) + caplog.text


# ---------------------------------------------------------------- ferramenta consultar_alertas


def _entrar(monkeypatch, conta):
    monkeypatch.setattr(registro, "get_access_token", lambda: SimpleNamespace(claims={"identidade": conta}))


async def test_consultar_alertas(amb, monkeypatch):
    _entrar(monkeypatch, amb.titular)
    amb.relogio.agora = datetime.now(timezone.utc) - timedelta(days=10)
    _conciliar(amb, _achado("antigo"), _achado("fotos"))
    _conciliar(amb, _achado("fotos"))
    app = FastMCP("teste")
    registrar_consultas(app, amb.fila.bancos, amb.titular)
    async with Client(app) as c:
        async def ler(**args):
            return (await c.call_tool("consultar_alertas", args)).data
        [aberto] = (await ler())["itens"]
        assert (aberto["assunto"], aberto["gravidade"], aberto["resolvido_em"]) == ("backup fotos", "critico", None)
        assert aberto["aberto_em"].endswith("-03:00")
        assert [i["assunto"] for i in (await ler(abertos=False))["itens"]] == ["backup fotos", "backup antigo"]
        assert len((await ler(abertos=False, dias=5))["itens"]) == 1  # resolvido há 10 dias
        with pytest.raises(ToolError):
            await ler(dias=0)
        _entrar(monkeypatch, amb.outro)
        with pytest.raises(ToolError, match="não autorizada"):
            await ler()
    linhas = amb.linhas(select(Auditoria).where(Auditoria.id > amb.base_auditoria,
                                                Auditoria.ferramenta == "consultar_alertas").order_by(Auditoria.id))
    assert {a.tabela for a in linhas} == {"alertas"} and linhas[-1].acao == "negado"


async def test_ferramenta_so_existe_com_titular_da_fila(tmp_path, monkeypatch):
    dono = "dono@example.invalid"
    _entrar(monkeypatch, dono)
    url = f"sqlite:///{tmp_path / 'app.db'}"
    Base.metadata.create_all(create_engine(url))
    for titular in (dono, ""):
        cfg = Config(_env_file=None, database_url_leitura=url, database_url_escrita=url, auth_provedor="google",
                     google_client_id="teste", google_client_secret="teste", jwt_signing_key="a" * 48,
                     google_emails_permitidos=[dono], fila_titular=titular)
        async with Client(criar_app(cfg)) as c:
            ferramentas = {f.name: f for f in await c.list_tools()}
            assert ("consultar_alertas" in ferramentas) == bool(titular)
            if titular:
                assert ferramentas["consultar_alertas"].annotations.read_only_hint
                assert (await c.call_tool("consultar_alertas", {})).data == {"itens": [], "cortado": False}


# ---------------------------------------------------------------- migração 0012


def _conferir_schema(engine):
    insp = inspect(engine)
    for nome in ("alertas", "notificacoes"):
        tabela = Base.metadata.tables[nome]
        assert {c["name"]: c["nullable"] for c in insp.get_columns(nome)} == {c.name: c.nullable for c in tabela.columns}
        assert {i.name for i in tabela.indexes} <= {i["name"] for i in insp.get_indexes(nome)}
        checks = {c["name"]: c["sqltext"] for c in insp.get_check_constraints(nome)}
        assert {c.name for c in tabela.constraints if c.__class__.__name__ == "CheckConstraint"} <= set(checks)
    assert "alerta" in checks["ck_notificacoes_tipo"]


def _migrar_com_linha(url):
    """0011 com uma notificação, sobe para a 0012, desce (não apaga nada) e sobe de novo."""
    _alembic(url, "upgrade", "0011")
    engine = create_engine(url)
    inserir = ("INSERT INTO notificacoes (titular, chave, tipo, conteudo, proxima_em) "
               "VALUES ('t', '{0}', '{1}', '{{}}', '2026-12-18 12:00:00')")
    with engine.begin() as cx:
        cx.execute(text(inserir.format("antes", "resumo")))
    with pytest.raises(IntegrityError), engine.begin() as cx:
        cx.execute(text(inserir.format("cedo", "alerta")))
    for comando in (("upgrade", "0012"), ("downgrade", "0011"), ("upgrade", "0012")):
        engine.dispose()
        _alembic(url, *comando)
    with engine.begin() as cx:
        cx.execute(text(inserir.format("depois", "alerta")))
        assert cx.execute(text("SELECT chave, estado, tentativas FROM notificacoes ORDER BY id")).all() == [
            ("antes", "pendente", 0), ("depois", "pendente", 0)]
    for chave, tipo in (("outra", "inventado"), ("antes", "resumo")):  # o CHECK e a chave única continuam
        with pytest.raises(IntegrityError), engine.begin() as cx:
            cx.execute(text(inserir.format(chave, tipo)))
    _conferir_schema(engine)
    engine.dispose()


def test_migracao_no_sqlite_preserva_linhas_e_repete(tmp_path):
    _migrar_com_linha(f"sqlite:///{tmp_path / 'm12.db'}")


@so_pg
def test_migracao_no_postgres_preserva_linhas_e_repete(pg_url):  # noqa: F811
    nome = f"teste_0012_{uuid.uuid4().hex[:8]}"
    admin = create_engine(pg_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as cx:
        cx.execute(text(f'CREATE DATABASE "{nome}"'))
    try:
        _migrar_com_linha(make_url(pg_url).set(database=nome).render_as_string(hide_password=False))
    finally:
        with admin.connect() as cx:
            cx.execute(text(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)'))
        admin.dispose()


def test_migracao_offline():
    saida = _alembic("postgresql+psycopg://x@localhost/x", "upgrade", "0011:0012", "--sql").stdout
    for trecho in ("CREATE TABLE alertas", "CREATE UNIQUE INDEX ix_alertas_chave_aberta",
                   "WHERE resolvido_em IS NULL", "REVOKE ALL ON TABLE alertas",
                   "GRANT UPDATE (visto_em, resolvido_em, dados) ON TABLE alertas",
                   "ADD CONSTRAINT ck_notificacoes_tipo", "CREATE TRIGGER alertas_guardar"):
        assert trecho in saida, trecho
    for proibido in ("DROP TABLE", "GRANT DELETE", "ALTER TABLE trabalhos"):
        assert proibido not in saida, proibido


@so_pg
def test_privilegios_e_gatilhos_no_postgres(amb):
    _conferir_schema(amb.dono)
    _conciliar(amb, _achado("fotos"), _achado("paperless"))
    _conciliar(amb, _achado("fotos"))
    with amb.dono.connect() as cx:
        def tem(sql):
            return cx.execute(text(sql)).scalar()
        for papel, esperado in ((ESCRITA, {"SELECT", "INSERT"}), (LEITURA, {"SELECT"})):
            assert {x for x in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                    if tem(f"SELECT has_table_privilege('{papel}', 'alertas', '{x}')")} == esperado
        assert {c["name"] for c in inspect(cx).get_columns("alertas")
                if tem(f"SELECT has_column_privilege('{ESCRITA}', 'alertas', '{c['name']}', 'UPDATE')")} == {
            "visto_em", "resolvido_em", "dados"}

    def recusa(sql):
        with pytest.raises(IntegrityError) as erro, amb.dono.begin() as cx:
            cx.execute(text(sql))
        return str(erro.value)
    assert "nada é apagado" in recusa("DELETE FROM alertas")
    assert "nada é apagado" in recusa("TRUNCATE alertas")
    assert "já resolvido" in recusa("UPDATE alertas SET resolvido_em = NULL WHERE resolvido_em IS NOT NULL")
    assert "identidade não muda" in recusa("UPDATE alertas SET tipo = 'x' WHERE resolvido_em IS NULL")
    _caixa(amb).ciclo(CanalFalso())
    assert "não muda mais" in recusa("UPDATE notificacoes SET estado = 'pendente' WHERE tipo = 'alerta'")  # enviada
    with pytest.raises(DBAPIError), amb.fila.bancos.escrita.begin() as s:
        s.execute(text("UPDATE alertas SET chave = 'x'"))


@so_pg
def test_checagens_concorrentes_abrem_um_alerta(amb):
    for rodada in range(6):
        achado = _achado(f"rodada-{rodada}")
        threads, saidas = _lancar([lambda: _conciliar(amb, achado)] * 4)
        _juntar(threads)
        assert [e for _, e in saidas if e] == []
        assert len([c for c in _abertos(amb) if c == achado.chave]) == 1
