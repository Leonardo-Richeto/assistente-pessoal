"""Metas e revisão da semana (Ficha 25, passo C9): medida, ferramentas, envio de domingo e migração 0015.

Dados sintéticos. A medida e as ferramentas rodam em SQLite; o envio usa o `amb` de `test_trabalhos.py` (com
`TEST_DATABASE_URL`, Postgres com os papéis reais). O canal é sempre falso.
"""

import uuid
from datetime import datetime, timedelta, timezone
from functools import partial

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from assistente import metas as T
from assistente import notificacoes as N
from assistente.banco import criar_servidor_banco
from assistente.db import Bancos
from assistente.modelos import Auditoria, Base, Meta, Sessao
from test_notificacoes import CanalFalso, _notificacoes
from test_saude_consulta import CORE, PASSOS, SONO, amostra, treino
from test_trabalhos import ESCRITA, LEITURA, _alembic, _engine, amb as _amb, pg_url, so_pg  # noqa: F401

TZ = T.FUSO
DOMINGO = datetime(2026, 12, 20, 19, 0, tzinfo=TZ)  # semana de 14 a 20/12, a 51 do ano
MUSCULACAO = "HKWorkoutActivityTypeTraditionalStrengthTraining"


def _dia(dia, hora=12, mes=12):
    """Em UTC, como as tabelas gravam (o SQLite compara o texto)."""
    return datetime(2026, mes, dia, hora, tzinfo=TZ).astimezone(timezone.utc)


def _sessao(fim, ativo, projeto="projeto-a", sessao=None, parcial=False):
    return Sessao(sessao=sessao or uuid.uuid4().hex, projeto=projeto, raiz="/x", maquina="m", fim=fim, duracao_min=999,
                  titulo="t", arquivos=[], comandos=[], commits=[], motivo_fim="other", versao_resumo=3,
                  ativo_min=ativo, parcial=parcial)


def _noite(acordou, horas):
    return amostra(SONO, acordou - timedelta(hours=horas), acordou, texto=CORE)


@pytest.fixture
def url(tmp_path):
    url = f"sqlite:///{tmp_path / 'metas.db'}"
    Base.metadata.create_all(create_engine(url))
    return url


@pytest.fixture
def bancos(url):
    return Bancos.de_urls(url, url)


@pytest.fixture
def gravar(url):
    def _gravar(*linhas):
        with Session(create_engine(url)) as s, s.begin():
            s.add_all(linhas)
    return _gravar


def _medir(bancos, tipo, projeto=None, agora=DOMINGO):
    with bancos.leitura() as s:
        m = T.medir(s, Meta(id=1, tipo=tipo, projeto=projeto), agora, TZ)
    return m["feito"], m["nota"], m["mediana_4_semanas"], m["semanas_com_dado"]


# ---------------------------------------------------------------- medida


@pytest.mark.parametrize("tipo,projeto", [("horas_projeto", "projeto-a"), ("treinos_semana", None), ("sono_medio", None)])
def test_sem_dado_nao_e_zero(bancos, tipo, projeto):
    assert _medir(bancos, tipo, projeto) == (None, None, None, 0)


def test_horas_da_semana_e_mediana_so_das_semanas_com_dado(bancos, gravar):
    gravar(_sessao(_dia(14, 0), 60), _sessao(_dia(20, 18), 90, "Projeto-A"),  # segunda 00:00 já é desta semana
           _sessao(_dia(16), 600, "outro"),
           _sessao(_dia(13, 23), 120), _sessao(_dia(1), 240),  # semanas de 7/12 e de 30/11
           _sessao(_dia(24, mes=11), 300, "outro"),  # semana de 23/11: mediu outro projeto, então 0 h neste
           _sessao(_dia(10, mes=11), 6000))  # antes das 4 semanas
    assert _medir(bancos, "horas_projeto", "projeto-a") == (2.5, None, 2.0, 3)


def test_horas_sessao_sem_medida_e_retomada(bancos, gravar):
    gravar(_sessao(_dia(15), None))
    assert _medir(bancos, "horas_projeto", "projeto-a")[0] is None
    gravar(_sessao(_dia(15), 60, sessao="retomada-1"), _sessao(_dia(16), 90, sessao="retomada-1"))
    feito, nota, *_ = _medir(bancos, "horas_projeto", "projeto-a")
    assert feito == 1.5 and nota == "no mínimo: há sessão sem medida completa"


def test_treinos_zero_so_com_dado_de_saude_da_semana(bancos, gravar):
    gravar(treino(MUSCULACAO, _dia(8), 40), treino(MUSCULACAO, _dia(9), 40))  # semana anterior
    assert _medir(bancos, "treinos_semana") == (None, None, 2.0, 1)
    gravar(amostra(PASSOS, _dia(16), valor=100))
    assert _medir(bancos, "treinos_semana")[:2] == (0.0, "dados até 16/12")  # a importação parou na quarta
    gravar(treino(MUSCULACAO, _dia(20, 9), 40))
    assert _medir(bancos, "treinos_semana")[:2] == (1.0, None)


def test_sono_e_a_media_das_noites_com_dado(bancos, gravar):
    gravar(_noite(_dia(14, 7), 6), _noite(_dia(15, 7), 7.5), _noite(_dia(13, 7), 5))
    assert _medir(bancos, "sono_medio") == (6.75, "média de 2 noites", 5.0, 1)


def _m(**mudar):
    return {"tipo": "horas_projeto", "projeto": "projeto-a", "alvo": 10.0, "feito": 8.5, "nota": None,
            "mediana_4_semanas": 7.0, "semanas_com_dado": 4, **mudar}


@pytest.mark.parametrize("mudar,esperado", [
    ({}, "Horas em projeto-a: 8,5 h de 10 h (mediana das 4 semanas anteriores: 7 h)"),
    ({"alvo": None, "semanas_com_dado": 0}, "Horas em projeto-a: 8,5 h"),
    ({"feito": None, "semanas_com_dado": 0}, "Horas em projeto-a: sem dado"),
    ({"tipo": "treinos_semana", "feito": 0.0, "alvo": 4.0, "nota": "dados até 16/12", "semanas_com_dado": 1,
      "mediana_4_semanas": 2.5},
     "Treinos na semana: 0 de 4 (dados até 16/12; mediana de 1 semana anterior com dado: 2,5)"),
    ({"tipo": "sono_medio", "feito": None, "alvo": 7.0, "semanas_com_dado": 2, "mediana_4_semanas": 6.96},
     "Sono médio: sem dado (mediana de 2 semanas anteriores com dado: 6,96 h)"),
])
def test_linha_da_mensagem(mudar, esperado):
    assert T.linha(_m(**mudar)) == esperado


# ---------------------------------------------------------------- ferramentas


@pytest.fixture
def servidor(bancos):
    return criar_servidor_banco(bancos, TZ)


async def _chamar(c, ferramenta, **args):
    return (await c.call_tool(ferramenta, args)).data


def _metas(url):
    with Session(create_engine(url)) as s:
        return [(m.tipo, m.projeto, None if m.alvo is None else float(m.alvo), m.desfeito)
                for m in s.scalars(select(Meta).order_by(Meta.id))]


async def test_mudar_o_alvo_cria_linha_nova_e_desfaz_a_anterior(servidor, url, gravar):
    gravar(_sessao(_dia(15), 60))
    async with Client(servidor) as c:
        a = await _chamar(c, "definir_meta", tipo="horas_projeto", projeto=" projeto-a ", alvo=10)
        assert a == {"id": a["id"], "confirmacao": "Meta: Horas em projeto-a, alvo 10 h. Desfazer?"}
        b = await _chamar(c, "definir_meta", tipo="horas_projeto", alvo=12.5)  # mantém o projeto
        assert b["confirmacao"] == ("Meta: Horas em projeto-a, alvo 12,5 h (antes: Horas em projeto-a, alvo 10 h). "
                                    "Desfazer?")
        repetida = await _chamar(c, "definir_meta", tipo="horas_projeto", alvo=12.5)
        assert repetida["id"] == b["id"] and "Nada mudou" in repetida["confirmacao"]
        assert _metas(url) == [("horas_projeto", "projeto-a", 10.0, True), ("horas_projeto", "projeto-a", 12.5, False)]
        assert await _chamar(c, "desfazer_registro", tipo="meta", id=b["id"]) == (
            f"Desfeito: meta {b['id']}. A anterior (Horas em projeto-a, alvo 10 h) não volta sozinha: para voltar a "
            "ela, use definir_meta.")
        assert await _chamar(c, "desfazer_registro", tipo="meta", id=b["id"]) == f"A meta {b['id']} já estava desfeita."
        assert (await _chamar(c, "consultar_metas"))["metas"] == []
        aud = await _chamar(c, "consultar_auditoria", tabela="metas")
    assert [(x["ferramenta"], x["registro_id"], x["acao"]) for x in reversed(aud)] == [
        ("definir_meta", a["id"], "criar"), ("definir_meta", a["id"], "desfazer"), ("definir_meta", b["id"], "criar"),
        ("desfazer_registro", b["id"], "desfazer")]


async def test_tres_metas_uma_por_tipo_e_consulta(servidor, gravar):
    agora = datetime.now(timezone.utc)
    gravar(_sessao(agora, 90))
    async with Client(servidor) as c:
        await _chamar(c, "definir_meta", tipo="horas_projeto", projeto="projeto-a")
        for alvo in (3, 4):
            await _chamar(c, "definir_meta", tipo="treinos_semana", alvo=alvo)
        r = await _chamar(c, "definir_meta", tipo="sono_medio", alvo=7)
        assert r["confirmacao"] == "Meta: Sono médio, alvo 7 h. Desfazer?"
        r = await _chamar(c, "consultar_metas")
    assert set(r["semana"]) == {"inicio", "fim"}
    assert [(m["tipo"], m["alvo"], m["feito"], m["mediana_4_semanas"]) for m in r["metas"]] == [
        ("horas_projeto", None, 1.5, "sem dado"), ("sono_medio", 7.0, "sem dado", "sem dado"),
        ("treinos_semana", 4.0, "sem dado", "sem dado")]


async def test_projeto_sem_sessao_avisa_mas_grava(servidor, url):
    async with Client(servidor) as c:
        r = await _chamar(c, "definir_meta", tipo="horas_projeto", projeto="projeto-z", alvo=5)
    assert "Nenhuma sessão" in r["aviso"] and len(_metas(url)) == 1


@pytest.mark.parametrize("args", [
    {"tipo": "horas_projeto", "alvo": 5}, {"tipo": "horas_projeto", "projeto": "  "}, {"tipo": "outra"},
    {"tipo": "sono_medio", "projeto": "projeto-a"}, {"tipo": "sono_medio", "alvo": 25}, {"tipo": "sono_medio", "alvo": 0},
    {"tipo": "sono_medio", "alvo": 0.001}, {"tipo": "treinos_semana", "alvo": 2.5}, {"tipo": "treinos_semana", "alvo": 51},
])
async def test_meta_invalida_nao_grava(servidor, url, args):
    async with Client(servidor) as c:
        with pytest.raises(ToolError):
            await _chamar(c, "definir_meta", **args)
    assert _metas(url) == []
    with Session(create_engine(url)) as s:
        assert s.scalars(select(Auditoria)).all() == []


# ---------------------------------------------------------------- envio de domingo


@pytest.fixture
def amb(_amb):  # noqa: F811
    """O relógio vai para domingo, 20/12, às 19:00. No Postgres, as tabelas do módulo começam vazias."""
    if _amb.dono.dialect.name == "postgresql":
        with _amb.dono.begin() as cx:
            cx.execute(text("SET LOCAL session_replication_role = replica"))
            cx.execute(text("TRUNCATE metas, alertas, notificacoes, sessoes, saude_amostras, saude_treinos"))
    _amb.relogio.agora = DOMINGO.astimezone(timezone.utc)
    return _amb


def _caixa(amb):
    # Sem o resumo da fila (20 h): aqui interessa só a revisão da semana.
    return N.CaixaDeSaida(amb.fila.bancos, amb.titular, agora=amb.relogio, resumo_hora=24,
                          resumo_semana=partial(T.montar, amb.fila.bancos))


def _por(amb, *linhas):
    with Session(amb.dono) as s, s.begin():
        s.add_all(linhas)


class Fora(CanalFalso):
    def enviar(self, *a, **k):
        raise ConnectionError


def test_mensagem_de_domingo_uma_por_semana(amb):
    _por(amb, Meta(tipo="horas_projeto", projeto="projeto-a", alvo=10), Meta(tipo="treinos_semana", alvo=4),
         Meta(tipo="sono_medio"), Meta(tipo="sono_medio", alvo=9, desfeito=True), _sessao(_dia(15), 510),
         _noite(_dia(16, 7), 7))
    canal = CanalFalso()
    for _ in range(4):  # reinício do serviço não repete
        _caixa(amb).ciclo(canal)
        amb.relogio.avancar(3600)
    [(chave, titulo, texto)] = canal.recebidas
    assert chave == f"semana:{amb.titular}:2026-51" and titulo == "Revisão da semana de 14/12 a 20/12"
    assert texto.split("\n") == ["Horas em projeto-a: 8,5 h de 10 h", "Sono médio: 7 h (média de 1 noite)",
                                 "Treinos na semana: sem dado", "", "O que muda na próxima?"]
    assert _notificacoes(amb)[0].conteudo == {"data": "2026-12-20"}
    amb.relogio.agora = (DOMINGO + timedelta(weeks=1)).astimezone(timezone.utc)
    _caixa(amb).ciclo(canal)
    assert [c[0] for c in canal.recebidas[1:]] == [f"semana:{amb.titular}:2026-52"]


def test_semana_da_virada_usa_o_ano_da_semana_iso(amb):
    _por(amb, Meta(tipo="sono_medio"))
    amb.relogio.agora = datetime(2027, 1, 3, 19, tzinfo=TZ).astimezone(timezone.utc)
    _caixa(amb).gerar()
    assert [n.chave for n in _notificacoes(amb)] == [f"semana:{amb.titular}:2026-53"]


@pytest.mark.parametrize("dia,hora,minuto,sai", [(20, 18, 59, False), (20, 19, 0, True), (20, 22, 59, True),
                                                 (20, 23, 0, False), (19, 19, 0, False), (21, 19, 0, False)])
def test_horario_de_geracao(amb, dia, hora, minuto, sai):
    _por(amb, Meta(tipo="sono_medio"))
    amb.relogio.agora = datetime(2026, 12, dia, hora, minuto, tzinfo=TZ).astimezone(timezone.utc)
    assert _caixa(amb).gerar() == int(sai)


def test_sem_meta_em_vigor_nao_ha_mensagem(amb):
    _por(amb, Meta(tipo="sono_medio", desfeito=True))
    assert _caixa(amb).gerar() == 0
    _por(amb, Meta(tipo="sono_medio"))
    assert _caixa(amb).gerar() == 1
    with amb.dono.begin() as cx:  # desfeita entre a fila e o envio
        cx.execute(text("UPDATE metas SET desfeito = true"))
    canal = CanalFalso()
    _caixa(amb).enviar(canal)
    [n] = _notificacoes(amb)
    assert canal.recebidas == [] and (n.estado, n.ultimo_erro) == ("falhou", "sem meta em vigor")


def test_canal_fora_do_ar_tenta_ate_voltar(amb):
    _por(amb, Meta(tipo="sono_medio"))
    caixa, canal = _caixa(amb), CanalFalso()
    caixa.gerar()
    for _ in range(100):  # 3 h 20 min
        caixa.enviar(Fora())
        amb.relogio.avancar(120)
    assert _notificacoes(amb)[0].estado == "pendente"
    amb.relogio.avancar(600)  # 22:30
    caixa.enviar(canal)
    assert len(canal.recebidas) == 1 and _notificacoes(amb)[0].estado == "enviada"


def test_canal_fora_do_ar_ate_as_23_nao_sai_depois(amb):
    _por(amb, Meta(tipo="sono_medio"))
    caixa, canal = _caixa(amb), CanalFalso()
    caixa.gerar()
    caixa.enviar(Fora())
    amb.relogio.avancar(4 * 3600)
    caixa.ciclo(canal)
    [n] = _notificacoes(amb)
    assert canal.recebidas == [] and (n.estado, n.ultimo_erro) == ("falhou", "fora do horário")


def test_leitura_que_falha_nao_derruba_as_outras_nem_vaza_no_log(amb, monkeypatch, caplog):
    def quebrar(*a):
        raise RuntimeError("valor de saúde 6,5")
    _por(amb, Meta(tipo="horas_projeto", projeto="projeto-a"), Meta(tipo="sono_medio"), _sessao(_dia(15), 60))
    monkeypatch.setitem(T._MEDIR, "sono_medio", quebrar)
    linhas = T.montar(amb.fila.bancos, amb.relogio())[1].split("\n")
    assert linhas[:2] == ["Horas em projeto-a: 1 h", "Sono médio: não consegui ler."]
    assert "RuntimeError" in caplog.text and "6,5" not in caplog.text
    monkeypatch.setattr(T, "em_vigor", quebrar)
    assert T.montar(amb.fila.bancos, amb.relogio())[1] == "Não consegui ler as metas."


def test_servico_liga_a_revisao_da_semana(tmp_path, monkeypatch):
    ligadas = []
    monkeypatch.setattr(N, "_canal_do_ambiente", CanalFalso)
    monkeypatch.setattr(N.CaixaDeSaida, "vigiar", lambda self, canal: ligadas.append(self))
    monkeypatch.setattr(N.logging, "basicConfig", lambda **kw: None)
    url = f"sqlite:///{tmp_path / 'app.db'}"
    for nome, valor in (("FILA_TITULAR", "dono@example.invalid"), ("DATABASE_URL_LEITURA", url),
                        ("DATABASE_URL_ESCRITA", url)):
        monkeypatch.setenv(nome, valor)
    assert N.main(["vigiar"]) == 0
    assert ligadas[0].resumo_semana.func is T.montar


# ---------------------------------------------------------------- Postgres: GRANTs e ferramentas com os papéis


@so_pg
def test_grants_so_deixam_inserir_e_mudar_desfeito(amb):
    _por(amb, Meta(tipo="sono_medio", alvo=7))
    url = amb.dono.url.render_as_string(hide_password=False)
    escrita, leitura = _engine(url, ESCRITA), _engine(url, LEITURA)
    try:
        for engine, sql in ((escrita, "UPDATE metas SET alvo = 1"), (escrita, "UPDATE metas SET tipo = 'x'"),
                            (escrita, "DELETE FROM metas"), (escrita, "TRUNCATE metas"),
                            (leitura, "INSERT INTO metas (tipo) VALUES ('treinos_semana')"),
                            (leitura, "UPDATE metas SET desfeito = true")):
            with pytest.raises(DBAPIError, match="permission denied"), engine.begin() as cx:
                cx.execute(text(sql))
        with escrita.begin() as cx:
            cx.execute(text("UPDATE metas SET desfeito = true"))
        with leitura.connect() as cx:
            assert cx.execute(text("SELECT desfeito FROM metas")).scalars().all() == [True]
    finally:
        escrita.dispose()
        leitura.dispose()


async def test_ferramentas_com_os_bancos_da_fila(amb):
    """No Postgres, com os papéis reais: a escrita troca a meta sem outro UPDATE além de `desfeito`."""
    async with Client(criar_servidor_banco(amb.fila.bancos, TZ)) as c:
        for alvo in (6, 7.5):
            r = await _chamar(c, "definir_meta", tipo="sono_medio", alvo=alvo)
        [m] = (await _chamar(c, "consultar_metas"))["metas"]
        assert (m["id"], m["alvo"], m["feito"]) == (r["id"], 7.5, "sem dado")
        assert "alvo 6 h" in await _chamar(c, "desfazer_registro", tipo="meta", id=r["id"])


# ---------------------------------------------------------------- migração 0015


def _migrar_com_linha(url):
    _alembic(url, "upgrade", "0014")
    engine = create_engine(url)
    aviso = ("INSERT INTO notificacoes (titular, chave, tipo, conteudo, proxima_em) "
             "VALUES ('t', '{0}', '{1}', '{{}}', '2026-12-18 12:00:00')")
    with engine.begin() as cx:
        cx.execute(text(aviso.format("antes", "manha")))
    with pytest.raises(IntegrityError), engine.begin() as cx:
        cx.execute(text(aviso.format("cedo", "semana")))
    engine.dispose()
    _alembic(url, "upgrade", "0015")
    with Session(engine) as s, s.begin():
        s.add(Meta(tipo="sono_medio", alvo=7))
    for comando in (("downgrade", "0014"), ("upgrade", "0015")):
        engine.dispose()
        _alembic(url, *comando)
    with engine.begin() as cx:
        cx.execute(text(aviso.format("depois", "semana")))
        assert cx.execute(text("SELECT chave FROM notificacoes ORDER BY id")).scalars().all() == ["antes", "depois"]
        assert cx.execute(text("SELECT tipo FROM metas")).scalars().all() == ["sono_medio"]
    for invalida in (dict(tipo="sono_medio"), dict(tipo="outra"), dict(tipo="horas_projeto"),
                     dict(tipo="treinos_semana", projeto="x"), dict(tipo="treinos_semana", alvo=0)):
        with pytest.raises(IntegrityError), Session(engine) as s, s.begin():
            s.add(Meta(**invalida))
    with Session(engine) as s, s.begin():  # desfeita não ocupa o lugar da que está em vigor
        s.add(Meta(tipo="sono_medio", desfeito=True))
    engine.dispose()


def test_migracao_no_sqlite_preserva_linhas_e_repete(tmp_path):
    _migrar_com_linha(f"sqlite:///{tmp_path / 'm15.db'}")


@so_pg
def test_migracao_no_postgres_preserva_linhas_e_repete(pg_url):  # noqa: F811
    nome = f"teste_0015_{uuid.uuid4().hex[:8]}"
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
    saida = _alembic("postgresql+psycopg://x@localhost/x", "upgrade", "0014:0015", "--sql").stdout
    assert "CREATE TABLE metas" in saida and "'semana'" in saida
    assert [x.strip().rstrip(";") for x in saida.splitlines() if x.startswith("GRANT")] == [
        "GRANT SELECT, INSERT ON TABLE metas TO assistente_escrita",
        "GRANT UPDATE (desfeito) ON TABLE metas TO assistente_escrita",
        "GRANT USAGE, SELECT ON SEQUENCE metas_id_seq TO assistente_escrita",
        "GRANT SELECT ON TABLE metas TO assistente_leitura"]
    assert "DROP TABLE" not in saida
