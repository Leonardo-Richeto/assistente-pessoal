"""Contrato da execução (migração 0010): passagem de reserva, pausa no ponto seguro, sessões e artefatos.

Mesma infraestrutura de `test_trabalhos.py` (SQLite sem `TEST_DATABASE_URL`; com Postgres, banco próprio do módulo,
papéis reais e `alembic upgrade head`). Dados fictícios.
"""

import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from assistente import trabalhos as T
from assistente.modelos import Base, TrabalhoPassagem, TrabalhoPausa
from test_trabalhos import (BASE, ESCRITA, EVIDENCIAS, LEITURA, _alembic, _engine, _juntar, _lancar, amb, pg_url,  # noqa: F401
                            so_pg)

SHA = "ab" * 32
SHA2 = "cd" * 32
SESSAO = "0f8fad5b-d9cb-469f-a165-70867728950e"
TODAS = ["ler_repositorio", "escrever_repositorio", "executar_testes"]
NOVAS = ("trabalho_passagens", "trabalho_pausas", "trabalho_sessoes", "trabalho_artefatos", "notificacoes",
         "metricas_entregas")


def _reservado_com_artefato(amb, executor="mac", **mudar):
    plano = amb.plano(permissoes=TODAS)
    j = amb.pedido(plano, **mudar)["id"]
    r = amb.fila.reservar(executor, trabalho_id=j)
    amb.fila.registrar_artefato(j, r["geracao"], executor, "ida", SHA, 100)
    return j, r


# ---------------------------------------------------------------- passagem segura de reserva


def test_passagem_so_o_destino_reserva_e_a_geracao_antiga_e_recusada(amb):
    j, r = _reservado_com_artefato(amb)
    p = amb.fila.transferir(j, r["geracao"], "mac", "vm-dev", SHA)
    assert p["estado"] == "aberta" and not p["repetido"]
    assert amb.estado(j) == "pendente"
    assert amb.fila.reservar("outra", titular=amb.titular) is None
    assert amb.fila.reservar("mac", titular=amb.titular) is None
    with pytest.raises(T.ReservaIndisponivel):
        amb.fila.reservar("outra", trabalho_id=j)
    with pytest.raises(T.GeracaoAntiga):
        amb.fila.registrar_evento(j, r["geracao"], "mac", "tardio", "passo")
    v = amb.fila.reservar("vm-dev", titular=amb.titular, apenas_passagem=True)
    assert v["trabalho_id"] == j and v["geracao"] == r["geracao"] + 2
    assert v["passagem"] == {"id": p["passagem_id"], "origem": "mac", "artefato_sha256": SHA}
    assert v["retomada"]["ultimo"]["tipo"] == "passagem"
    assert v["plano"]["permissoes"] == sorted(TODAS) and len(v["plano"]["sha256"]) == 64
    linha = amb.linhas(select(TrabalhoPassagem).where(TrabalhoPassagem.trabalho_id == j))[0]
    assert (linha.estado, linha.geracao_destino) == ("aceita", v["geracao"])


def test_passagem_repetida_depois_da_confirmacao_devolve_a_mesma(amb):
    j, r = _reservado_com_artefato(amb)
    a = amb.fila.transferir(j, r["geracao"], "mac", "vm-dev", SHA)
    b = amb.fila.transferir(j, r["geracao"], "mac", "vm-dev", SHA)  # a resposta da primeira se perdeu
    assert b["repetido"] and b["passagem_id"] == a["passagem_id"]
    with pytest.raises(T.ConflitoDeEvento):
        amb.fila.transferir(j, r["geracao"], "mac", "vm-dev", SHA2)
    assert amb.auditoria().count(("trabalho_passagens", "transferir")) == 1


def test_passagem_exige_artefato_registrado_ponto_seguro_e_outro_destino(amb):
    plano = amb.plano(permissoes=TODAS)
    j = amb.pedido(plano)["id"]
    r = amb.fila.reservar("mac", trabalho_id=j)
    with pytest.raises(T.DadoInvalido):
        amb.fila.transferir(j, r["geracao"], "mac", "vm-dev", SHA)  # sem artefato registrado
    amb.fila.registrar_artefato(j, r["geracao"], "mac", "ida", SHA, 10)
    with pytest.raises(T.DadoInvalido):
        amb.fila.transferir(j, r["geracao"], "mac", "mac", SHA)
    amb.fila.pedir_decisao(j, r["geracao"], "mac", "Seguir?", ["sim", "não"])
    with pytest.raises(T.EstadoInvalido):
        amb.fila.transferir(j, r["geracao"], "mac", "vm-dev", SHA)
    with pytest.raises(T.ExecutorErrado):
        amb.fila.transferir(j, r["geracao"], "vm-dev", "outra", SHA)
    assert amb.estado(j) == "aguardando_decisao"


def test_passagem_cancelada_pelo_titular_volta_a_fila_comum(amb):
    j, r = _reservado_com_artefato(amb)
    amb.fila.transferir(j, r["geracao"], "mac", "vm-dev", SHA)
    with pytest.raises(T.NaoEncontrado):
        amb.fila.cancelar_passagem(j, amb.outro, "intruso")
    amb.fila.cancelar_passagem(j, amb.titular, "a VM não respondeu")
    assert amb.fila.reservar("vm-dev", titular=amb.titular, apenas_passagem=True) is None
    assert amb.fila.reservar("mac", titular=amb.titular)["trabalho_id"] == j


def test_evento_de_passagem_nao_e_forjado_pelo_executor(amb):
    j, r = amb.reservado()
    for tipo in T.EVENTOS_DA_EXECUCAO:
        with pytest.raises(T.DadoInvalido):
            amb.fila.registrar_evento(j, r["geracao"], "exec-a", "x", tipo)


def test_reserva_respeita_teto_piso_projeto_e_so_passagem(amb):
    so_ler = amb.pedido(amb.plano(permissoes=["ler_repositorio"]))["id"]
    todas = amb.pedido(amb.plano(plano="plano-b", permissoes=TODAS))["id"]
    commit = amb.pedido(amb.plano(plano="plano-c", permissoes=["criar_commit", "ler_repositorio"]))["id"]
    vm = dict(titular=amb.titular, permitidas=TODAS, obrigatorias=TODAS)
    assert amb.fila.reservar("vm-dev", apenas_passagem=True, **vm) is None
    assert amb.fila.reservar("vm-dev", projeto="outro", titular=amb.titular, permitidas=TODAS) is None
    assert amb.fila.reservar("vm-dev", **vm)["trabalho_id"] == todas
    with pytest.raises(T.ReservaIndisponivel):
        amb.fila.reservar("vm-dev", trabalho_id=so_ler, **vm)  # a VM não desliga a escrita: recusa
    with pytest.raises(T.ReservaIndisponivel):
        amb.fila.reservar("mac", trabalho_id=commit, titular=amb.titular, permitidas=TODAS)
    assert amb.fila.reservar("mac", titular=amb.titular, permitidas=TODAS)["trabalho_id"] == so_ler
    assert amb.estado(commit) == "pendente"


def test_trabalhos_que_nao_cabem_no_topo_nao_escondem_os_de_baixo(amb, monkeypatch):
    monkeypatch.setattr(T, "MAX_CANDIDATOS", 2)  # o lote pequeno força mais de uma volta
    for i in range(5):  # prioridade alta, mas criar_commit não cabe em máquina nenhuma
        amb.pedido(amb.plano(plano=f"commit-{i}", permissoes=["criar_commit", "ler_repositorio"]), prioridade=9)
    cabe = amb.pedido(amb.plano(plano="baixo", permissoes=TODAS))["id"]
    vm = dict(titular=amb.titular, permitidas=TODAS, obrigatorias=TODAS)
    assert amb.fila.reservar("vm-dev", **vm)["trabalho_id"] == cabe
    assert amb.fila.reservar("vm-dev", **vm) is None


# ---------------------------------------------------------------- pausa, retomada e cancelamento


def test_pausa_de_trabalho_na_fila_vale_na_hora_e_retomar_libera(amb):
    j = amb.trabalho()["id"]
    p = amb.fila.pedir_pausa(j, amb.titular)
    assert p["estado"] == "aplicada" and p["decisao_id"] is None
    assert amb.fila.pedir_pausa(j, amb.titular)["repetido"]
    assert amb.fila.reservar("exec-a", titular=amb.titular) is None
    with pytest.raises(T.ReservaIndisponivel):
        amb.fila.reservar("exec-a", trabalho_id=j)
    assert amb.fila.retomar(j, amb.titular)["desfecho"] == "retomada"
    with pytest.raises(T.EstadoInvalido):
        amb.fila.retomar(j, amb.titular)
    assert amb.fila.reservar("exec-a", titular=amb.titular)["trabalho_id"] == j


def test_pausa_no_ponto_seguro_bloqueia_conclusao_e_retomada_e_uso_unico(amb):
    j, r = amb.reservado()
    g = r["geracao"]
    p = amb.fila.pedir_pausa(j, amb.titular)
    assert p["estado"] == "pedida"
    assert amb.fila.renovar(j, g, "exec-a")["pausa"]["pausa_id"] == p["pausa_id"]
    with pytest.raises(T.EstadoInvalido):
        amb.fila.concluir(j, g, "exec-a", EVIDENCIAS)  # pausa pedida: aplique antes
    aplicada = amb.fila.aplicar_pausa(j, g, "exec-a", p["pausa_id"])
    assert aplicada["estado"] == "aplicada" and aplicada["decisao_id"]
    assert amb.fila.aplicar_pausa(j, g, "exec-a", p["pausa_id"])["repetido"]
    assert amb.estado(j) == "aguardando_decisao"
    pendentes = amb.fila.decisoes_pendentes(amb.titular)
    assert [d["decisao_id"] for d in pendentes] == [aplicada["decisao_id"]]
    for _ in range(6):  # a reserva continua viva durante a pausa
        amb.relogio.avancar(30)
        amb.fila.renovar(j, g, "exec-a")
    with pytest.raises(T.EstadoInvalido):
        amb.fila.concluir(j, g, "exec-a", EVIDENCIAS)
    with pytest.raises(T.NaoEncontrado):
        amb.fila.retomar(j, amb.outro)
    assert amb.fila.retomar(j, amb.titular)["estado_trabalho"] == "reservado"
    with pytest.raises(T.DecisaoJaUsada):
        amb.fila.decidir(aplicada["decisao_id"], amb.titular, r["plano_versao_id"], g, "retomar")
    assert amb.fila.concluir(j, g, "exec-a", EVIDENCIAS)["estado"] == "concluido"


def test_ramo_independente_avanca_durante_a_pausa(amb):
    j, r = amb.reservado()
    p = amb.fila.pedir_pausa(j, amb.titular)
    amb.fila.aplicar_pausa(j, r["geracao"], "exec-a", p["pausa_id"])
    dependente = amb.pedido(amb.plano(), dependencias=[j])["id"]
    livre = amb.trabalho()["id"]
    outra = amb.fila.reservar("exec-b", titular=amb.titular)
    assert outra["trabalho_id"] == livre
    assert amb.fila.concluir(livre, outra["geracao"], "exec-b", EVIDENCIAS)["estado"] == "concluido"
    assert amb.fila.reservar("exec-b", titular=amb.titular) is None
    assert amb.estado(dependente) == "pendente"


def test_pausa_espera_a_pergunta_aberta_e_cancelar_pela_pausa_encerra(amb):
    j, r, d = amb.com_decisao()
    p = amb.fila.pedir_pausa(j, amb.titular)
    with pytest.raises(T.EstadoInvalido):
        amb.fila.aplicar_pausa(j, r["geracao"], "exec-a", p["pausa_id"])
    amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], r["geracao"], "sim")
    aplicada = amb.fila.aplicar_pausa(j, r["geracao"], "exec-a", p["pausa_id"])
    amb.fila.decidir(aplicada["decisao_id"], amb.titular, d["plano_versao_id"], r["geracao"], "cancelar")
    assert amb.estado(j) == "cancelado"
    pausa = amb.linhas(select(TrabalhoPausa).where(TrabalhoPausa.id == p["pausa_id"]))[0]
    assert (pausa.estado, pausa.desfecho) == ("encerrada", "cancelada")
    with pytest.raises(T.ErroFila):
        amb.fila.renovar(j, r["geracao"], "exec-a")


def test_cancelar_encerra_pausa_e_passagem(amb):
    j, r = _reservado_com_artefato(amb)
    amb.fila.transferir(j, r["geracao"], "mac", "vm-dev", SHA)
    amb.fila.pedir_pausa(j, amb.titular)
    amb.fila.cancelar(j, amb.titular, "não precisa mais")
    assert amb.linhas(select(TrabalhoPassagem.estado).where(TrabalhoPassagem.trabalho_id == j)) == ["cancelada"]
    assert amb.linhas(select(TrabalhoPausa.estado).where(TrabalhoPausa.trabalho_id == j)) == ["encerrada"]
    assert amb.fila.reservar("vm-dev", titular=amb.titular, apenas_passagem=True) is None


def test_pausa_de_outro_titular_parece_inexistente(amb):
    j = amb.trabalho()["id"]
    with pytest.raises(T.NaoEncontrado):
        amb.fila.pedir_pausa(j, amb.outro)
    with pytest.raises(T.NaoEncontrado):
        amb.fila.pedir_pausa(999999, amb.titular)


# ---------------------------------------------------------------- sessões e artefatos


def test_sessao_ligada_ao_trabalho_sem_duplicar(amb):
    j, r = amb.reservado()
    a = amb.fila.associar_sessao(j, r["geracao"], "exec-a", SESSAO)
    assert not a["repetido"] and amb.fila.associar_sessao(j, r["geracao"], "exec-a", SESSAO)["repetido"]
    with pytest.raises(T.ExecutorErrado):
        amb.fila.associar_sessao(j, r["geracao"], "exec-b", SESSAO)
    with pytest.raises(T.DadoInvalido):
        amb.fila.associar_sessao(j, r["geracao"], "exec-a", "../x")


def test_artefato_registrado_com_base_do_plano_e_acesso_restrito(amb):
    j, r = _reservado_com_artefato(amb)
    assert amb.fila.registrar_artefato(j, r["geracao"], "mac", "ida", SHA, 100)["repetido"]
    with pytest.raises(T.ConflitoDeEvento):
        amb.fila.registrar_artefato(j, r["geracao"], "mac", "volta", SHA, 100)
    autorizado = amb.fila.artefato_autorizado(j, SHA, "mac")
    assert autorizado["sha256"] == SHA and autorizado["base_git"] == BASE
    assert amb.fila.artefato_autorizado(j, SHA, "vm-dev") is None
    amb.fila.transferir(j, r["geracao"], "mac", "vm-dev", SHA)
    assert amb.fila.artefato_autorizado(j, SHA, "mac") is None
    assert amb.fila.artefato_autorizado(j, SHA, "vm-dev") is not None
    assert amb.fila.artefato_autorizado(j, SHA2, "vm-dev") is None


# ---------------------------------------------------------------- migração, GRANTs e gatilhos


def test_migracao_0010_no_sqlite_confere_com_os_modelos(tmp_path):
    url = f"sqlite:///{tmp_path / 'migra.db'}"
    _alembic(url, "upgrade", "head")
    _paridade(create_engine(url))


def test_migracao_0010_offline_e_aditiva():
    r = _alembic("postgresql+psycopg://x@localhost/x", "upgrade", "0009:0010", "--sql")
    for trecho in ("CREATE TABLE trabalho_passagens", "CREATE TABLE notificacoes", "CREATE TABLE metricas_entregas",
                   "REVOKE ALL ON TABLE notificacoes", "GRANT UPDATE (estado, tentativas",
                   "CREATE TRIGGER notificacoes_guardar", "CREATE TRIGGER metricas_entregas_imutavel"):
        assert trecho in r.stdout, trecho
    for proibido in ("DROP TABLE", "ALTER TABLE trabalhos", "GRANT DELETE", "ALTER TABLE trabalho_avisos"):
        assert proibido not in r.stdout, proibido


def test_migracao_0011_offline_e_aditiva():
    r = _alembic("postgresql+psycopg://x@localhost/x", "upgrade", "0010:0011", "--sql")
    for trecho in ("ALTER TABLE metricas_entregas ADD COLUMN decisoes_dispensaveis INTEGER NOT NULL DEFAULT 0",
                   "ALTER TABLE metricas_entregas ADD COLUMN decisoes_necessarias INTEGER NOT NULL DEFAULT 0",
                   "CHECK (decisoes_dispensaveis >= 0)", "CHECK (decisoes_necessarias >= 0)"):
        assert trecho in r.stdout, trecho
    for proibido in ("DROP ", "GRANT", "REVOKE", "TRIGGER", "DELETE"):
        assert proibido not in r.stdout, proibido


def test_migracao_0011_no_sqlite_e_idempotente(tmp_path):
    url = f"sqlite:///{tmp_path / 'm11.db'}"
    _alembic(url, "upgrade", "0010")
    _alembic(url, "upgrade", "0011")
    colunas = {c["name"]: c for c in inspect(create_engine(url)).get_columns("metricas_entregas")}
    assert {"decisoes_dispensaveis", "decisoes_necessarias"} <= set(colunas)
    assert not colunas["decisoes_necessarias"]["nullable"]
    _alembic(url, "downgrade", "0010")  # não apaga nada
    assert "decisoes_necessarias" in {c["name"] for c in inspect(create_engine(url)).get_columns("metricas_entregas")}


@so_pg
def test_migracao_0011_no_postgres_preserva_linhas_e_privilegios(pg_url):
    # pg_url já está na head (0011). Refaz o caminho 0010 -> 0011 num banco à parte, com uma linha antes.
    import uuid
    from sqlalchemy.engine import make_url
    nome = f"teste_0011_{uuid.uuid4().hex[:8]}"
    admin = create_engine(pg_url, isolation_level="AUTOCOMMIT")
    url = make_url(pg_url).set(database=nome).render_as_string(hide_password=False)
    with admin.connect() as cx:
        cx.execute(text(f'CREATE DATABASE "{nome}"'))
    try:
        _alembic(url, "upgrade", "0010")
        eng = create_engine(url)
        with eng.begin() as cx:
            cx.execute(text("INSERT INTO metricas_entregas (origem, grupo, lote, entrega, tempo_humano_min, "
                            "custo_centavos, interrupcoes, retrabalho, defeitos, saude) "
                            "VALUES ('sintetica', 'piloto', 'l', 'e', 1, 1, 0, 0, 0, 50)"))
        _alembic(url, "upgrade", "0011")
        _alembic(url, "upgrade", "head")
        with eng.connect() as cx:
            assert cx.execute(text("SELECT decisoes_dispensaveis, decisoes_necessarias FROM metricas_entregas")
                              ).one() == (0, 0)
            for papel, priv in ((ESCRITA, "INSERT"), (LEITURA, "SELECT")):
                for col in ("decisoes_dispensaveis", "decisoes_necessarias"):
                    assert cx.execute(text(f"SELECT has_column_privilege('{papel}', 'metricas_entregas', "
                                           f"'{col}', '{priv}')")).scalar(), (papel, col)
            assert not cx.execute(text(f"SELECT has_column_privilege('{ESCRITA}', 'metricas_entregas', "
                                       "'decisoes_necessarias', 'UPDATE')")).scalar()
        with eng.begin() as cx, pytest.raises(Exception):
            cx.execute(text("UPDATE metricas_entregas SET decisoes_necessarias = -1"))
        eng.dispose()
    finally:
        with admin.connect() as cx:
            cx.execute(text(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)'))
        admin.dispose()


def _paridade(engine) -> None:
    insp = inspect(engine)
    for nome in NOVAS:
        tabela = Base.metadata.tables[nome]
        assert {c["name"]: c["nullable"] for c in insp.get_columns(nome)} == {
            c.name: c.nullable for c in tabela.columns}, nome
        indices = {i["name"] for i in insp.get_indexes(nome)} | {u["name"] for u in insp.get_unique_constraints(nome)}
        esperados = {i.name for i in tabela.indexes} | {
            c.name for c in tabela.constraints if c.__class__.__name__ == "UniqueConstraint" and c.name}
        assert esperados <= indices, (nome, esperados - indices)
        checks = {c["name"] for c in insp.get_check_constraints(nome)}
        assert {c.name for c in tabela.constraints if c.__class__.__name__ == "CheckConstraint"} <= checks, nome


@so_pg
def test_migracao_0010_no_postgres_confere(pg_url):
    engine = create_engine(pg_url)
    try:
        _paridade(engine)
    finally:
        engine.dispose()


@so_pg
def test_privilegios_0010_pelo_catalogo(amb):
    estado = {"trabalho_passagens": {"estado", "aceita_em", "geracao_destino", "encerrada_por"},
              "trabalho_pausas": {"estado", "decisao_id", "aplicada_em", "encerrada_em", "desfecho"},
              "notificacoes": {"estado", "tentativas", "proxima_em", "enviada_em", "ultimo_erro"}}
    with amb.dono.connect() as cx:
        def tem(sql):
            return cx.execute(text(sql)).scalar()
        for tabela in NOVAS:
            for papel, esperado in ((ESCRITA, {"SELECT", "INSERT"}), (LEITURA, {"SELECT"})):
                tem_ = {x for x in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
                        if tem(f"SELECT has_table_privilege('{papel}', '{tabela}', '{x}')")}
                assert tem_ == esperado, (tabela, papel, tem_)
            colunas = {c["name"] for c in inspect(cx).get_columns(tabela)
                       if tem(f"SELECT has_column_privilege('{ESCRITA}', '{tabela}', '{c['name']}', 'UPDATE')")}
            assert colunas == estado.get(tabela, set()), tabela
            assert tem(f"SELECT has_sequence_privilege('{ESCRITA}', '{tabela}_id_seq', 'USAGE')")


@so_pg
def test_gatilhos_0010_barram_ate_o_dono(amb):
    j, r = _reservado_com_artefato(amb)
    amb.fila.associar_sessao(j, r["geracao"], "mac", SESSAO)
    p = amb.fila.transferir(j, r["geracao"], "mac", "vm-dev", SHA)
    amb.fila.reservar("vm-dev", trabalho_id=j)
    amb.fila.pedir_pausa(j, amb.titular)
    with amb.dono.begin() as cx:  # o gatilho de linha só dispara com linha: uma em cada tabela nova
        cx.execute(text("INSERT INTO notificacoes (titular, chave, tipo, conteudo, proxima_em) "
                        "VALUES (:t, :c, 'resumo', '{}', now())"), {"t": amb.titular, "c": f"teste:{j}"})
        cx.execute(text("INSERT INTO metricas_entregas (origem, grupo, lote, entrega, tempo_humano_min, "
                        "custo_centavos, interrupcoes, retrabalho, defeitos, saude) VALUES ('sintetica', 'piloto', "
                        ":l, 'e1', 1, 1, 0, 0, 0, 100)"), {"l": f"gatilho-{j}"})

    def recusa(sql, **args):
        with pytest.raises(IntegrityError) as erro, amb.dono.begin() as cx:
            cx.execute(text(sql), args)
        return str(erro.value)

    for tabela in NOVAS:
        assert "nada é apagado" in recusa(f"DELETE FROM {tabela}")
        assert "nada é apagado" in recusa(f"TRUNCATE {tabela}")
    assert "imutável" in recusa("UPDATE trabalho_sessoes SET maquina = 'x'")
    assert "imutável" in recusa("UPDATE trabalho_artefatos SET sha256 = 'x'")
    assert "não muda mais" in recusa("UPDATE trabalho_passagens SET estado = 'aberta' WHERE id = :i",
                                     i=p["passagem_id"])
    escrita = _engine(amb.dono.url.render_as_string(hide_password=False), ESCRITA)
    try:
        with pytest.raises(DBAPIError), escrita.begin() as cx:
            cx.execute(text("UPDATE trabalho_passagens SET destino = 'outra'"))
        with pytest.raises(DBAPIError), escrita.begin() as cx:
            cx.execute(text("DELETE FROM trabalho_pausas"))
    finally:
        escrita.dispose()


@so_pg
async def test_controles_mcp_com_papeis_postgres(amb, monkeypatch):
    """Pausa, retomada, resposta e cancelamento pela MCP funcionam com os GRANTs reais (papéis de escrita e leitura)."""
    from types import SimpleNamespace

    from fastmcp import Client, FastMCP

    from assistente import registro
    from assistente.controle_fila import registrar_controles
    from assistente.fila_mcp import PROJETO, registrar_consultas

    app = FastMCP("piloto")
    monkeypatch.setattr(registro, "get_access_token", lambda: SimpleNamespace(claims={"identidade": amb.titular}))
    monkeypatch.setattr(T, "_agora_utc", amb.relogio)
    registrar_consultas(app, amb.fila.bancos, amb.titular)
    registrar_controles(app, amb.fila.bancos, amb.titular)
    amb.projeto = PROJETO
    j, r = amb.reservado()

    async def confirmar(*args):
        return {"cancelar": True}

    async with Client(app, elicitation_handler=confirmar) as c:
        p = (await c.call_tool("pausar_trabalho", {"trabalho_id": j})).data
        amb.fila.aplicar_pausa(j, r["geracao"], "exec-a", p["id"])
        assert (await c.call_tool("retomar_trabalho", {"trabalho_id": j})).data["estado_trabalho"] == "reservado"
        d = amb.fila.pedir_decisao(j, r["geracao"], "exec-a", "Seguir?", ["sim", "não"])
        await c.call_tool("responder_pendencia", {"decisao_id": d["decisao_id"], "trabalho_id": j,
                                                  "plano_versao_id": d["plano_versao_id"], "geracao": r["geracao"],
                                                  "escolha": "sim"})
        assert (await c.call_tool("cancelar_trabalho", {"trabalho_id": j, "motivo": "fim do ensaio"})).data[
            "estado"] == "cancelado"


@so_pg
def test_duas_maquinas_disputam_a_passagem_e_so_o_destino_vence(amb):
    j, r = _reservado_com_artefato(amb)
    amb.fila.transferir(j, r["geracao"], "mac", "vm-dev", SHA)
    threads, saidas = _lancar([lambda: amb.fila.reservar("vm-dev", titular=amb.titular),
                               lambda: amb.fila.reservar("outra", titular=amb.titular),
                               lambda: amb.fila.reservar("vm-dev", titular=amb.titular)])
    _juntar(threads)
    vencedores = [x for x, erro in saidas if x]
    assert not [erro for _, erro in saidas if erro]
    assert len(vencedores) == 1 and vencedores[0]["executor"] == "vm-dev"


@so_pg
def test_pausa_e_conclusao_concorrentes_nunca_concluem_pausado(amb):
    for _ in range(5):
        j, r = amb.reservado()
        threads, saidas = _lancar([lambda: amb.fila.pedir_pausa(j, amb.titular),
                                   lambda: amb.fila.concluir(j, r["geracao"], "exec-a", EVIDENCIAS)])
        _juntar(threads)
        estado = amb.estado(j)
        pausas = amb.linhas(select(TrabalhoPausa.estado).where(TrabalhoPausa.trabalho_id == j))
        # Ou concluiu antes (e a pausa foi recusada por estado final) ou a pausa entrou e a conclusão foi recusada.
        assert (estado == "concluido" and pausas == []) or (estado == "reservado" and pausas == ["pedida"]), (
            estado, pausas, saidas)
