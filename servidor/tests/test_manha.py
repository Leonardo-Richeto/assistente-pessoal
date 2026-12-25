"""Resumo da manhã (Ficha 13, passo C8): blocos, limite de linhas, horário, envio único, log e migração 0014.

Dados sintéticos. Mesma infraestrutura de `test_alertas.py`; o canal é sempre falso.
"""

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import partial

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from assistente import alertas as A
from assistente import manha as M
from assistente import notificacoes as N
from assistente.modelos import Gasto, Sessao
from test_notificacoes import CanalFalso, _notificacoes
from test_trabalhos import EVIDENCIAS, _alembic, amb as _amb, pg_url, so_pg  # noqa: F401

SEGREDO = "ghp_" + "A1b2C3d4E5" * 4
NOTA = """# Onde parei

## Tarefas por máquina

- Fora da seção. Próximo: não entra

## Trabalho em andamento

- **Horta comunitária**: canteiro em manutenção. Próximo: comprar mudas na [[feira|feira de sábado]].
- [[plano-de-estudos|Plano de estudos]] — capítulo 3.
  Próximo:
  - ler o capítulo 4
- [x] Item encerrado. Próximo: não entra
- Sem próxima ação.

### Oficina

- Próximo: lixar a bancada

## Depois

- Outra: Próximo: não entra
"""


@pytest.fixture
def amb(_amb):  # noqa: F811
    """O relógio começa em 18/12 às 09:00 de São Paulo. No Postgres, as tabelas do módulo começam vazias."""
    if _amb.dono.dialect.name == "postgresql":
        with _amb.dono.begin() as cx:
            cx.execute(text("SET LOCAL session_replication_role = replica"))
            cx.execute(text("TRUNCATE alertas, notificacoes, gastos, sessoes"))
    return _amb


@pytest.fixture
def vault(tmp_path):
    raiz = tmp_path / "vault"
    (raiz / "00-inbox").mkdir(parents=True)
    (raiz / "00-inbox" / "onde-parei.md").write_text(NOTA, encoding="utf-8")
    return raiz


def _caixa(amb, vault_path=""):
    resumo = partial(M.montar, amb.fila.bancos, amb.titular, str(vault_path))
    return N.CaixaDeSaida(amb.fila.bancos, amb.titular, agora=amb.relogio, resumo_manha=resumo)


def _linhas(amb, vault_path=""):
    return M.montar(amb.fila.bancos, amb.titular, str(vault_path), amb.relogio())[1].split("\n")


def _gravar(amb, *linhas):
    with Session(amb.dono) as s, s.begin():
        s.add_all(linhas)


def _gasto(valor, descricao, dia=date(2026, 12, 17), **extra):
    return Gasto(data=dia, valor=Decimal(valor), descricao=descricao, categoria="outros", **extra)


def _sessao(sessao, fim, ativo, projeto="projeto-a"):
    return Sessao(sessao=sessao, projeto=projeto, raiz="/x", maquina="m", fim=fim, duracao_min=999, titulo="t",
                  arquivos=[], comandos=[], commits=[], motivo_fim="other", versao_resumo=3, ativo_min=ativo)


def _vazio(tmp_path):
    (tmp_path / "v" / "00-inbox").mkdir(parents=True)
    (tmp_path / "v" / "00-inbox" / "onde-parei.md").write_text("## Trabalho em andamento\n", encoding="utf-8")
    return tmp_path / "v"


def test_sem_novidade_e_uma_linha(amb, tmp_path):
    assert M.montar(amb.fila.bancos, amb.titular, str(_vazio(tmp_path)), amb.relogio()) == (
        "Resumo da manhã de 18/12", "Sem novidade.")


def test_proximas_acoes_so_da_secao_de_andamento(amb, vault):
    assert _linhas(amb, vault) == [
        "Próximo em Horta comunitária: comprar mudas na feira de sábado.",
        "Próximo em Plano de estudos: ler o capítulo 4",
        "Próximo em Oficina: lixar a bancada"]


def test_proxima_acao_corta_em_120_e_tira_segredo_antes_do_corte():
    [(nome, acao)] = M.proximas_acoes(f"- Projeto: Próximo: {'a ' * 50}{SEGREDO} fim")
    assert nome == "Projeto" and len(acao) <= M.MAX_PROXIMO and "ghp_" not in acao


@pytest.mark.parametrize("caso", ["vazio", "ausente", "sem_nota", "sem_secao"])
def test_vault_que_nao_da_para_ler(amb, tmp_path, caso):
    raiz = {"vazio": "", "ausente": tmp_path / "nao-montado"}.get(caso, tmp_path)
    if caso == "sem_secao":
        (tmp_path / "00-inbox").mkdir()
        (tmp_path / "00-inbox" / "onde-parei.md").write_text("# Onde parei\n", encoding="utf-8")
    assert _linhas(amb, raiz) == ["Não consegui ler as próximas ações."]


def test_blocos_na_ordem_da_ficha(amb, tmp_path):
    ontem = datetime(2026, 12, 17, 15, tzinfo=timezone.utc)
    A.conciliar(amb.fila.bancos, "backup",
                [A.Achado("backup:fotos", "backup_sem_resultado", "critico", {"nome": "fotos"})], amb.relogio())
    amb.relogio.avancar(-12 * 3600)  # 21:00 de ontem em São Paulo
    j, r = amb.reservado()
    amb.fila.concluir(j, r["geracao"], "exec-a", EVIDENCIAS)
    amb.relogio.avancar(12 * 3600)
    d, _, _ = amb.com_decisao()
    _gravar(amb, _gasto("20.00", "Compra no débito|PADARIA FICTICIA · recado do pix"),
            _gasto("64.20", "Mercado Inventado", conferido=False), _gasto("9.00", "de hoje", date(2026, 12, 18)),
            _gasto("9.00", "desfeito", desfeito=True), _gasto("9.00", "previsto", previsto=True),
            _sessao("sessao-um", ontem - timedelta(days=1), 100), _sessao("sessao-um", ontem, 250),
            _sessao("sessao-dois", ontem, None, "projeto-b"))
    linhas = _linhas(amb, _vazio(tmp_path))
    assert linhas[0].startswith("Alerta crítico: backup fotos.")
    assert linhas[1].startswith("VM entregou: 1 em ")
    assert linhas[2:] == [
        f"Decisão esperando no trabalho {d}", "Gastos de ontem: R$ 84,20 em 2", "R$ 64,20 em Mercado Inventado",
        "R$ 20,00 em PADARIA FICTICIA", "Gastos a conferir: 1",
        "Horas de ontem: projeto-a 2,5 h, projeto-b sem medida"]


def test_uma_proxima_acao_por_projeto_com_o_nome_curto(tmp_path):
    (tmp_path / "00-inbox").mkdir()
    (tmp_path / "00-inbox" / "onde-parei.md").write_text(
        "# Onde parei\n\n## Trabalho em andamento\n\n- **horta · canteiro novo (parado)**: x. Próximo: regar.\n"
        "- **horta · cerca**: y. Próximo: pintar.\n- **oficina** (desde maio): z. Próximo: lixar.\n", encoding="utf-8")
    assert M.bloco_proximas(str(tmp_path)) == ["Próximo em horta: regar.", "Próximo em oficina: lixar."]


def test_limite_de_12_linhas_sem_esconder_bloco(amb, vault):
    _gravar(amb, *[_gasto(f"{n}.00", f"Loja {n}", conferido=False) for n in range(1, 21)])
    linhas = _linhas(amb, vault)
    assert len(linhas) == M.MAX_LINHAS
    assert "Gastos a conferir: 20" in linhas and any(x.startswith("Próximo em Oficina") for x in linhas)
    assert sum("(e mais 13)" in x for x in linhas) == 1  # 21 linhas de gastos, 8 mostradas


def test_bloco_com_falha_nao_derruba_os_outros_nem_vaza_no_log(amb, vault, monkeypatch, caplog):
    def quebrar(*a):
        raise RuntimeError(f"{SEGREDO} comprar mudas")
    monkeypatch.setattr(M, "bloco_gastos", quebrar)
    monkeypatch.setattr(M, "bloco_alertas", quebrar)
    linhas = _linhas(amb, vault)
    assert linhas[:2] == ["Não consegui ler os alertas.", "Não consegui ler os gastos de ontem."]
    assert any("comprar mudas" in x for x in linhas)
    assert "RuntimeError" in caplog.text and SEGREDO not in caplog.text and "mudas" not in caplog.text


@pytest.mark.parametrize("hora,minuto,sai", [(6, 29, False), (6, 30, True), (11, 59, True), (12, 0, False),
                                             (21, 0, False)])
def test_horario_de_geracao(amb, hora, minuto, sai):
    amb.relogio.agora = datetime(2026, 12, 18, hora, minuto, tzinfo=M.FUSO).astimezone(timezone.utc)
    _caixa(amb).gerar()
    assert [n.tipo for n in _notificacoes(amb) if n.tipo == "manha"] == ["manha"] * sai


def test_um_envio_por_dia_e_o_texto_nao_vai_ao_banco_nem_ao_log(amb, vault, caplog):
    canal = CanalFalso()
    with caplog.at_level("DEBUG", logger="assistente"):
        for _ in range(3):
            _caixa(amb, vault).ciclo(canal)  # reinício do serviço não repete
            amb.relogio.avancar(600)
    [(chave, titulo, texto)] = canal.recebidas
    assert chave == f"manha:{amb.titular}:2026-12-18" and titulo == "Resumo da manhã de 18/12"
    assert "comprar mudas" in texto
    assert _notificacoes(amb)[0].conteudo == {"data": "2026-12-18"} and "mudas" not in caplog.text
    amb.relogio.avancar(24 * 3600)
    _caixa(amb, vault).ciclo(canal)
    assert len(canal.recebidas) == 2


@pytest.mark.parametrize("horas", [3, 24])  # 12:00 do mesmo dia; 09:00 do dia seguinte
def test_resumo_atrasado_nao_sai(amb, horas):
    caixa, canal = _caixa(amb), CanalFalso()
    assert caixa.gerar() == 1
    amb.relogio.avancar(horas * 3600)
    caixa.enviar(canal)
    assert canal.recebidas == []
    assert (_notificacoes(amb)[0].estado, _notificacoes(amb)[0].ultimo_erro) == ("falhou", "fora do horário")


def test_canal_fora_do_ar_tenta_de_novo_ate_voltar(amb):
    class Fora(CanalFalso):
        def enviar(self, *a, **k):
            raise ConnectionError

    caixa, canal = _caixa(amb), CanalFalso()
    assert caixa.gerar() == 1
    for _ in range(12):  # duas séries e meia de tentativas, cerca de 20 min
        caixa.enviar(Fora())
        amb.relogio.avancar(120)
    assert _notificacoes(amb)[0].estado == "pendente"
    amb.relogio.avancar(600)
    caixa.enviar(canal)
    assert len(canal.recebidas) == 1 and _notificacoes(amb)[0].estado == "enviada"


def test_servico_liga_o_resumo_com_o_vault_do_ambiente(tmp_path, monkeypatch, vault):
    ligadas = []
    monkeypatch.setattr(N, "_canal_do_ambiente", CanalFalso)
    monkeypatch.setattr(N.CaixaDeSaida, "vigiar", lambda self, canal: ligadas.append(self))
    monkeypatch.setattr(N.logging, "basicConfig", lambda **kw: None)
    url = f"sqlite:///{tmp_path / 'app.db'}"
    for nome, valor in (("FILA_TITULAR", "dono@example.invalid"), ("DATABASE_URL_LEITURA", url),
                        ("DATABASE_URL_ESCRITA", url), ("VAULT_PATH", str(vault))):
        monkeypatch.setenv(nome, valor)
    assert N.main(["vigiar"]) == 0
    assert ligadas[0].resumo_manha.func is M.montar and ligadas[0].resumo_manha.args[2] == str(vault)


# ---------------------------------------------------------------- migração 0014


def _migrar_com_linha(url):
    _alembic(url, "upgrade", "0013")
    engine = create_engine(url)
    inserir = ("INSERT INTO notificacoes (titular, chave, tipo, conteudo, proxima_em) "
               "VALUES ('t', '{0}', '{1}', '{{}}', '2026-12-18 12:00:00')")
    with engine.begin() as cx:
        cx.execute(text(inserir.format("antes", "alerta")))
    with pytest.raises(IntegrityError), engine.begin() as cx:
        cx.execute(text(inserir.format("cedo", "manha")))
    for comando in (("upgrade", "0014"), ("downgrade", "0013"), ("upgrade", "0014")):
        engine.dispose()
        _alembic(url, *comando)
    with engine.begin() as cx:
        cx.execute(text(inserir.format("depois", "manha")))
        assert cx.execute(text("SELECT chave FROM notificacoes ORDER BY id")).scalars().all() == ["antes", "depois"]
    for chave, tipo in (("outra", "inventado"), ("antes", "resumo")):
        with pytest.raises(IntegrityError), engine.begin() as cx:
            cx.execute(text(inserir.format(chave, tipo)))
    engine.dispose()


def test_migracao_no_sqlite_preserva_linhas_e_repete(tmp_path):
    _migrar_com_linha(f"sqlite:///{tmp_path / 'm14.db'}")


@so_pg
def test_migracao_no_postgres_preserva_linhas_e_repete(pg_url):  # noqa: F811
    nome = f"teste_0014_{uuid.uuid4().hex[:8]}"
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
    saida = _alembic("postgresql+psycopg://x@localhost/x", "upgrade", "0013:0014", "--sql").stdout
    assert "ADD CONSTRAINT ck_notificacoes_tipo" in saida and "'manha'" in saida
    assert "DROP TABLE" not in saida and "GRANT" not in saida
