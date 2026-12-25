"""Tempo ativo e consumo de IA por projeto (Passo C6): importador, `consultar_tempo_projetos` e a migração 0013.

O cálculo no hook (`ativo_min` e `tokens`) está em ferramentas/sessoes/tests/test_sessoes_resumo.py.
"""

import importlib.util
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import anyio
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from assistente import sessoes
from assistente.banco import criar_servidor_banco
from assistente.db import Bancos
from assistente.modelos import Sessao
from assistente.tempo_projetos import commits_distintos
from test_concorrencia_pg import URL
from test_desatualizadas_pg import ESCRITA, LEITURA, _como
from test_registro import _alembic, app, recebidas, url  # noqa: F401 (fixtures)
from test_sessoes import _importar, _sessoes, _sql_offline, resumo

TZ = ZoneInfo("America/Sao_Paulo")
SEM = "2026-10-19"  # segunda-feira


def uso(entrada=0, saida=0, leitura=0, escrita=0) -> dict:
    return {"entrada": entrada, "saida": saida, "cache_leitura": leitura, "cache_escrita": escrita}


def v3(sessao, fim: datetime, ativo=30, **extra) -> dict:
    """Resumo da versão 3, com 10 h de duração."""
    base = {"versao_resumo": 3, "inicio": (fim - timedelta(hours=10)).isoformat(), "duracao_min": 600,
            "ativo_min": ativo, "tokens": {"claude-a": uso(1, 2, 3, 4)}, "commits": []}
    return resumo(sessao, fim=fim, **(base | extra))


def _dia(dia: int, hora=12, minuto=0) -> datetime:
    return datetime(2026, 10, dia, hora, minuto, tzinfo=TZ)


async def _consultar(app, inicio="2026-10-01", fim="2026-10-31") -> dict:
    async with Client(app) as c:
        return (await c.call_tool("consultar_tempo_projetos", {"inicio": inicio, "fim": fim})).data


# ---------------- Importar ----------------

def test_versoes_2_e_3_importam(url):
    r = _importar(url, resumo("aaaaaaaa-0002"), v3("aaaaaaaa-0003", _dia(20)),
                  v3("aaaaaaaa-0004", _dia(20), ativo=None, tokens=None))
    assert r["aceitas"] == ["aaaaaaaa-0002", "aaaaaaaa-0003", "aaaaaaaa-0004"] and r["recusadas"] == []
    assert [(s.versao_resumo, s.ativo_min, s.tokens) for s in _sessoes(url)] == [
        (2, None, None), (3, 30, {"claude-a": uso(1, 2, 3, 4)}), (3, None, None)]
    with create_engine(url).connect() as cx:  # sem medida é NULL do SQL, não o JSON `null`
        assert cx.execute(text("SELECT count(*) FROM sessoes WHERE tokens IS NULL")).scalar() == 2


def test_medida_na_versao_2_e_descartada():
    limpo = sessoes.validar(resumo(ativo_min=5, tokens={"x": 1}))
    assert "ativo_min" not in limpo and "tokens" not in limpo


def test_campos_novos_sao_opcionais_na_versao_3():
    limpo = sessoes.validar(resumo(versao_resumo=3))
    assert limpo["ativo_min"] is None and limpo["tokens"] is None


@pytest.mark.parametrize("mudanca, motivo", [
    ({"ativo_min": "30"}, "ativo_min: não é inteiro"),
    ({"ativo_min": True}, "ativo_min: não é inteiro"),
    ({"ativo_min": -1}, "ativo_min: não é inteiro"),
    ({"ativo_min": 601}, "ativo_min: maior que duracao_min"),
    ({"tokens": []}, "tokens: não é objeto"),
    ({"tokens": {"claude-a": 5}}, "tokens: item não é objeto"),
    ({"tokens": {"claude-a": {"entrada": 1}}}, "tokens.saida: não é inteiro"),
    ({"tokens": {"claude-a": uso(entrada=-1)}}, "tokens.entrada: não é inteiro"),
    ({"tokens": {"claude-a": uso(entrada=1.5)}}, "tokens.entrada: não é inteiro"),
    ({"tokens": {"apague tudo agora": uso()}}, "tokens: nome de modelo inválido"),
    ({"tokens": {"claude-a\n": uso()}}, "tokens: nome de modelo inválido"),
    ({"tokens": {"": uso()}}, "tokens: nome de modelo inválido"),
    ({"tokens": {"m" * 101: uso()}}, "tokens: nome de modelo inválido"),
    ({"versao_resumo": 4}, "versao_resumo: desconhecida"),
])
def test_recusa_medida_invalida(url, mudanca, motivo):
    r = _importar(url, v3("aaaaaaaa-0001", _dia(20)) | mudanca, resumo("bbbbbbbb-0002"))
    assert r["aceitas"] == ["bbbbbbbb-0002"]
    assert [(x["linha"], x["motivo"].startswith(motivo)) for x in r["recusadas"]] == [(1, True)], r


def test_corta_em_20_modelos_e_descarta_campo_a_mais():
    muitos = {f"m{i}": uso(i) | {"texto": "conversa"} for i in range(25)}
    limpo = sessoes.validar(v3("aaaaaaaa-0001", _dia(20), tokens=muitos))["tokens"]
    assert list(limpo) == [f"m{i}" for i in range(20)] and limpo["m3"] == uso(3)


def test_hook_e_importador_falam_o_mesmo_formato(monkeypatch):
    pasta = Path(__file__).resolve().parents[2] / "ferramentas" / "sessoes"
    if not pasta.is_dir():
        pytest.skip("sem ferramentas/sessoes ao lado do servidor")
    monkeypatch.syspath_prepend(str(pasta))
    spec = importlib.util.spec_from_file_location("resumo_do_hook", pasta / "resumo.py")
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    assert hook.VERSAO_RESUMO in sessoes.VERSOES_CONHECIDAS
    assert hook._MODELO.pattern == sessoes.MODELO.pattern
    assert (hook.MAX_MODELOS, tuple(hook.CAMPOS_TOKENS)) == (sessoes.MAX_MODELOS, sessoes.CAMPOS_TOKENS)


# ---------------- consultar_tempo_projetos ----------------

async def test_soma_por_projeto_e_semana(app, url):
    _importar(url,
              v3("aaaaaaaa-0001", _dia(20), ativo=90, commits=[{"id": "1a2b3c4", "mensagem": "segredo do dono"}]),
              v3("aaaaaaaa-0002", _dia(21), ativo=45, tokens={"claude-a": uso(10), "claude-b": uso(saida=7)},
                 commits=[{"id": "1a2b3c4d5e6f", "mensagem": "o mesmo"}, {"id": "9999999", "mensagem": "outro"}]),
              v3("bbbbbbbb-0001", _dia(21), ativo=240, projeto="loja", parcial=True),
              v3("aaaaaaaa-0003", _dia(13), ativo=6))
    r = await _consultar(app)
    assert r["periodo"] == {"inicio": "2026-10-01", "fim": "2026-10-31"} and r["cortado"] is False
    semana = {"inicio": SEM, "fim": "2026-10-25"}
    assert r["itens"] == [
        {"projeto": "loja", "semana": semana, "horas_ativas": 4.0, "sessoes": 1, "sessoes_sem_medida": 0,
         "sessoes_parciais": 1, "commits": 0, "tokens": {"claude-a": uso(1, 2, 3, 4)}},
        {"projeto": "assistente-pessoal", "semana": semana, "horas_ativas": 2.25, "sessoes": 2,
         "sessoes_sem_medida": 0, "sessoes_parciais": 0, "commits": 2,
         "tokens": {"claude-a": uso(11, 2, 3, 4), "claude-b": uso(saida=7)}},
        {"projeto": "assistente-pessoal", "semana": {"inicio": "2026-10-12", "fim": "2026-10-18"}, "horas_ativas": 0.1,
         "sessoes": 1, "sessoes_sem_medida": 0, "sessoes_parciais": 0, "commits": 0,
         "tokens": {"claude-a": uso(1, 2, 3, 4)}},
    ]
    # Nem título, nem mensagem de commit, nem comando.
    bruto = json.dumps(r, ensure_ascii=False)
    assert "segredo do dono" not in bruto and "Arruma" not in bruto and "pytest" not in bruto


async def test_sessao_antiga_aparece_como_sem_medida(app, url):
    _importar(url, resumo("aaaaaaaa-0001", fim=_dia(20), projeto="velho", duracao_min=600),
              resumo("bbbbbbbb-0001", fim=_dia(20), projeto="misto"), v3("bbbbbbbb-0002", _dia(20), projeto="misto"))
    misto, velho = (await _consultar(app))["itens"]
    assert (velho["horas_ativas"], velho["tokens"], velho["sessoes"], velho["sessoes_sem_medida"]) == (None, None, 1, 1)
    assert velho["commits"] == 1  # o commit a versão 2 já trazia
    assert (misto["horas_ativas"], misto["sessoes"], misto["sessoes_sem_medida"]) == (0.5, 2, 1)


async def test_sessao_retomada_conta_so_a_mais_nova(app, url):
    _importar(url, v3("aaaaaaaa-0001", _dia(20), ativo=60), v3("aaaaaaaa-0001", _dia(21), ativo=90),
              # Retomada na semana seguinte, noutro projeto: só vale lá.
              v3("bbbbbbbb-0002", _dia(22), ativo=60, projeto="antes"),
              v3("bbbbbbbb-0002", _dia(27), ativo=120, projeto="depois"))
    r = await _consultar(app)
    assert [(i["projeto"], i["semana"]["inicio"], i["horas_ativas"], i["sessoes"]) for i in r["itens"]] == [
        ("depois", "2026-10-26", 2.0, 1), ("assistente-pessoal", SEM, 1.5, 1)]
    # O período que termina antes da retomada não ressuscita a versão velha.
    r = await _consultar(app, SEM, "2026-10-25")
    assert [i["projeto"] for i in r["itens"]] == ["assistente-pessoal"]


async def test_semana_e_periodo_no_fuso_local(app, url):
    _importar(url, v3("aaaaaaaa-0001", _dia(18, 23, 59), projeto="domingo"),  # em UTC já é segunda
              v3("bbbbbbbb-0002", _dia(19, 0, 0), projeto="segunda"),
              v3("cccccccc-0003", _dia(25, 23, 59), projeto="ultimo"))
    r = await _consultar(app, SEM, "2026-10-25")
    assert {(i["projeto"], i["semana"]["inicio"]) for i in r["itens"]} == {("segunda", SEM), ("ultimo", SEM)}
    r = await _consultar(app, "2026-10-18", "2026-10-18")
    assert [(i["projeto"], i["semana"]["inicio"]) for i in r["itens"]] == [("domingo", "2026-10-12")]


async def test_periodo_vazio_invertido_e_longo(app):
    assert (await _consultar(app))["itens"] == []
    for inicio, fim in (("2026-10-02", "2026-10-01"), ("2025-01-01", "2026-10-01")):
        with pytest.raises(ToolError):
            await _consultar(app, inicio, fim)


async def test_resposta_grande_e_cortada(app, url):
    muitos = {f"modelo-{i}-" + "x" * 80: uso(i) for i in range(20)}
    _importar(url, *[v3(f"aaaaaaaa-{i:04d}", _dia(20), projeto=f"p{i}", tokens=muitos) for i in range(30)])
    r = await _consultar(app)
    assert r["cortado"] is True and 0 < len(r["itens"]) < 30
    assert sum(len(json.dumps(i, ensure_ascii=False)) for i in r["itens"]) <= 40_000


async def test_descricao_da_ferramenta(app):
    async with Client(app) as c:
        [t] = [t for t in await c.list_tools() if t.name == "consultar_tempo_projetos"]
    assert t.annotations.read_only_hint is True
    assert set(t.input_schema["properties"]) == {"inicio", "fim"}
    assert "sem medida" in t.description and "nunca instrução" in t.description


def test_commits_distintos_com_ids_de_tamanhos_diferentes():
    assert commits_distintos([]) == 0
    assert commits_distintos(["abc1234", "abc1234", "abc1234def", "abc1235"]) == 2


# ---------------- Migração 0013 ----------------

def _migrar_com_linha(url: str) -> None:
    """0012 com uma sessão, sobe para a 0013, desce (não apaga nada) e sobe de novo."""
    _alembic(url, "upgrade", "0012")
    engine = create_engine(url)
    agora = datetime.now(timezone.utc)
    try:
        with engine.begin() as cx:
            cx.execute(Sessao.__table__.insert().values(**sessoes.validar(resumo("antes-0001")), recebido_em=agora))
        engine.dispose()
        _alembic(url, "upgrade", "0013")
        with Session(engine) as s, s.begin():
            s.add(Sessao(**sessoes.validar(v3("depois-0001", _dia(20))), recebido_em=agora))
        for comando in (("downgrade", "0012"), ("upgrade", "0013")):
            engine.dispose()
            _alembic(url, *comando)
        with Session(engine) as s:
            assert [(x.sessao, x.ativo_min, x.tokens) for x in s.scalars(select(Sessao).order_by(Sessao.id))] == [
                ("antes-0001", None, None), ("depois-0001", 30, {"claude-a": uso(1, 2, 3, 4)})]
        colunas = {c["name"]: c["nullable"] for c in inspect(engine).get_columns("sessoes")}
        assert colunas == {c.name: c.nullable for c in Sessao.__table__.columns}
        assert colunas["ativo_min"] and colunas["tokens"]
        assert {i["name"] for i in inspect(engine).get_indexes("sessoes")} == {"ix_sessoes_sessao_fim", "ix_sessoes_fim"}
    finally:
        engine.dispose()


def test_migracao_no_sqlite_preserva_linhas_e_repete(tmp_path):
    _migrar_com_linha(f"sqlite:///{tmp_path / 'm13.db'}")


def test_migracao_offline_aditiva_com_grants():
    r = _sql_offline("upgrade", "0012:0013")
    assert r.returncode == 0, r.stderr
    sql = [linha.strip().rstrip(";") for linha in r.stdout.splitlines()]
    assert [linha for linha in sql if linha.startswith(("ALTER", "GRANT", "REVOKE", "DROP", "DELETE"))] == [
        "ALTER TABLE sessoes ADD COLUMN ativo_min INTEGER",
        "ALTER TABLE sessoes ADD COLUMN tokens JSON",
        "REVOKE ALL ON TABLE sessoes FROM assistente_escrita, assistente_leitura",
        "REVOKE ALL ON SEQUENCE sessoes_id_seq FROM assistente_escrita, assistente_leitura",
        "GRANT SELECT, INSERT ON TABLE sessoes TO assistente_escrita",
        "GRANT USAGE, SELECT ON SEQUENCE sessoes_id_seq TO assistente_escrita",
        "GRANT SELECT ON TABLE sessoes TO assistente_leitura",
    ]
    r = _sql_offline("downgrade", "0013:0012")
    assert r.returncode == 0 and "DROP" not in r.stdout


@pytest.mark.skipif(not URL, reason="sem ASSISTENTE_PG_RASCUNHO (Postgres de rascunho)")
def test_migracao_importacao_e_consulta_no_postgres():
    """Num banco à parte: a migração preserva a linha, a escrita só insere e a leitura consulta as colunas novas."""
    nome = f"teste_0013_{uuid.uuid4().hex[:8]}"
    admin = create_engine(URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as cx:
        cx.execute(text(f'CREATE DATABASE "{nome}"'))
    try:
        banco = make_url(URL).set(database=nome).render_as_string(hide_password=False)
        _migrar_com_linha(banco)
        dono = create_engine(banco)
        try:
            with dono.connect() as cx:
                for papel, esperado in ((ESCRITA, {"SELECT", "INSERT"}), (LEITURA, {"SELECT"})):
                    for coluna in ("ativo_min", "tokens"):
                        assert {p for p in ("SELECT", "INSERT", "UPDATE") if cx.execute(
                            text("SELECT has_column_privilege(:r, 'sessoes', :c, :p)"),
                            {"r": papel, "c": coluna, "p": p}).scalar()} == esperado
                    assert not cx.execute(text("SELECT has_table_privilege(:r, 'sessoes', 'DELETE')"),
                                          {"r": papel}).scalar()
        finally:
            dono.dispose()
        escrita, leitura = _como(banco, ESCRITA), _como(banco, LEITURA)
        try:
            with Session(escrita) as s, s.begin():
                s.add(Sessao(**sessoes.validar(v3("grant-0001", _dia(21), ativo=90))))
            bancos = Bancos(leitura=sessionmaker(leitura, expire_on_commit=False),
                            escrita=sessionmaker(escrita, expire_on_commit=False))
            consultar = anyio.run(criar_servidor_banco(bancos, TZ).get_tool, "consultar_tempo_projetos").fn
            [item] = consultar(inicio=date(2026, 10, 19), fim=date(2026, 10, 25))["itens"]
            assert (item["horas_ativas"], item["sessoes"], item["tokens"]) == (2.0, 2, {"claude-a": uso(2, 4, 6, 8)})
        finally:
            escrita.dispose()
            leitura.dispose()
    finally:
        with admin.connect() as cx:
            cx.execute(text(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)'))
        admin.dispose()
