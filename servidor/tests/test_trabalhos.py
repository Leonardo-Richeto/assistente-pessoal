"""Fila transacional de trabalhos e contrato de retomada (P3; migração 0009; `assistente/trabalhos.py`).

Dados fictícios. Sem `TEST_DATABASE_URL` de Postgres, os testes de lógica rodam no SQLite e os marcados `so_pg`
(concorrência real, GRANTs, gatilhos, migração no Postgres) são pulados. Com Postgres (`docker compose ... run tests`):
- o módulo cria um banco `teste_p3_*` só dele, os papéis `assistente_escrita` e `assistente_leitura` (como o
  01-papeis.sh, com os privilégios padrão que a migração tem de apertar) e roda `alembic upgrade head` de verdade;
- a `Fila` usa os papéis REAIS (SET ROLE em cada conexão): se faltar GRANT, o teste de lógica quebra;
- o banco é apagado no fim. Nada aqui toca outro banco.
"""

import os
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, func, inspect, make_url, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from assistente import trabalhos as T
from assistente.db import Bancos, opcoes_engine
from assistente.modelos import (Auditoria, Base, PlanoVersao, Trabalho, TrabalhoAviso, TrabalhoDecisao,
                                TrabalhoDependencia, TrabalhoEvento)

SERVIDOR = Path(__file__).parent.parent
URL_TESTE = os.environ.get("TEST_DATABASE_URL", "")
EH_PG = URL_TESTE.startswith("postgresql")
so_pg = pytest.mark.skipif(not EH_PG, reason="precisa de Postgres (TEST_DATABASE_URL)")
ESCRITA, LEITURA = "assistente_escrita", "assistente_leitura"
BASE = "0123456789abcdef0123456789abcdef01234567"
TABELAS = ("planos_versoes", "trabalhos", "trabalho_dependencias", "trabalho_eventos", "trabalho_decisoes",
           "trabalho_avisos")
EVIDENCIAS = [{"tipo": "commit", "referencia": "abc1234"},
              {"tipo": "teste", "referencia": "pytest tests/test_trabalhos.py", "resumo": "todos passaram"}]


# ---------------------------------------------------------------- infraestrutura


def _alembic(url: str, *args: str) -> subprocess.CompletedProcess:
    # Em subprocesso: o env.py do Alembic reconfigura o logging (fileConfig) e afetaria os outros testes.
    r = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=SERVIDOR, capture_output=True, text=True,
                       env={**os.environ, "DATABASE_URL_MIGRACAO": url, "PYTHONIOENCODING": "utf-8"})
    assert r.returncode == 0, f"alembic {' '.join(args)} falhou:\n{r.stderr[-3000:]}"
    return r


def _engine(url: str, papel: str | None = None):
    """Engine com os prazos de produção; com `papel`, cada conexão faz SET ROLE (o Postgres confere os GRANTs dele)."""
    engine = create_engine(url, **opcoes_engine(url))
    if papel:
        @event.listens_for(engine, "connect")
        def _papel(conexao, _registro):
            with conexao.cursor() as cur:
                cur.execute(f"SET ROLE {papel}")
            conexao.commit()
    return engine


@pytest.fixture(scope="module")
def pg_url():
    """Banco temporário do módulo, migrado até a head com papéis iguais aos do deploy. Sem Postgres: None."""
    if not EH_PG:
        yield None
        return
    nome = f"teste_p3_{uuid.uuid4().hex[:10]}"
    admin = create_engine(URL_TESTE, isolation_level="AUTOCOMMIT")
    url = make_url(URL_TESTE).set(database=nome).render_as_string(hide_password=False)
    try:
        with admin.connect() as cx:
            cx.execute(text(f'CREATE DATABASE "{nome}"'))
            for papel in (ESCRITA, LEITURA):
                cx.execute(text(f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{papel}') "
                                f"THEN CREATE ROLE {papel} NOLOGIN; END IF; END $$"))
        banco = create_engine(url, isolation_level="AUTOCOMMIT")
        with banco.connect() as cx:  # os privilégios padrão do 01-papeis.sh: a migração tem de apertá-los
            cx.execute(text(f"ALTER DEFAULT PRIVILEGES GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {ESCRITA}"))
            cx.execute(text(f"ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO {LEITURA}"))
            cx.execute(text(f"ALTER DEFAULT PRIVILEGES GRANT USAGE, SELECT ON SEQUENCES TO {ESCRITA}"))
        banco.dispose()
        _alembic(url, "upgrade", "head")
        yield url
    finally:
        with admin.connect() as cx:
            cx.execute(text(f'DROP DATABASE IF EXISTS "{nome}" WITH (FORCE)'))
        admin.dispose()


class Relogio:
    """Tempo controlado pelo teste (UTC)."""

    def __init__(self):
        self.agora = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.agora

    def avancar(self, segundos: float) -> None:
        self.agora += timedelta(seconds=segundos)


@dataclass
class Amb:
    fila: T.Fila
    relogio: Relogio
    dono: object  # engine do dono do banco (nas verificações; a Fila usa os papéis)
    titular: str
    outro: str
    base_auditoria: int
    projeto: str = "projeto-ficticio"

    def plano(self, **mudar) -> dict:
        dados = dict(titular=self.titular, projeto=self.projeto, plano="plano-a", base_git=BASE,
                     permissoes=["ler_repositorio", "executar_testes"], conteudo={"passos": ["ler", "testar"]},
                     aprovado_por=mudar.get("titular", self.titular))
        dados.update(mudar)
        return self.fila.aprovar_plano(**dados)

    def pedido(self, plano: dict, chave: str | None = None, **mudar) -> dict:
        dados = dict(titular=plano["titular"], projeto=plano["projeto"], plano_versao_id=plano["id"],
                     chave=chave or f"k-{uuid.uuid4().hex[:12]}")
        dados.update(mudar)
        return self.fila.solicitar_trabalho(**dados)

    def trabalho(self, **mudar) -> dict:
        return self.pedido(self.plano(), **mudar)

    def reservado(self, executor: str = "exec-a", **mudar) -> tuple[int, dict]:
        j = self.trabalho(**mudar)
        return j["id"], self.fila.reservar(executor, trabalho_id=j["id"])

    def com_decisao(self) -> tuple[int, dict, dict]:
        j, r = self.reservado()
        d = self.fila.pedir_decisao(j, r["geracao"], "exec-a", "Posso seguir com a opção A?", ["sim", "não"])
        return j, r, d

    def auditoria(self) -> list[tuple[str, str]]:
        """(tabela, acao) das linhas da fila gravadas depois que o teste começou."""
        with Session(self.dono) as s:
            return [(a.tabela, a.acao) for a in s.scalars(select(Auditoria).where(
                Auditoria.id > self.base_auditoria, Auditoria.ferramenta == T.FERRAMENTA).order_by(Auditoria.id))]

    def linhas(self, consulta):
        with Session(self.dono) as s:
            return s.scalars(consulta).all()

    def estado(self, trabalho_id: int) -> str:
        return self.fila.consultar_trabalho(trabalho_id)["estado"]

    def varrer(self) -> list[int]:
        """Varredura de contato incerto só dos trabalhos deste teste (o banco do módulo é compartilhado)."""
        return self.fila.marcar_incertos(self.titular)


@pytest.fixture
def amb(tmp_path, pg_url):
    relogio = Relogio()
    if pg_url:
        dono, escrita, leitura = _engine(pg_url), _engine(pg_url, ESCRITA), _engine(pg_url, LEITURA)
    else:
        dono = escrita = leitura = create_engine(f"sqlite:///{tmp_path / 'teste.db'}")
        Base.metadata.create_all(dono)
    bancos = Bancos(leitura=sessionmaker(leitura, expire_on_commit=False),
                    escrita=sessionmaker(escrita, expire_on_commit=False))
    with Session(dono) as s:
        base = s.scalar(select(func.coalesce(func.max(Auditoria.id), 0)))
    sufixo = uuid.uuid4().hex[:8]
    yield Amb(T.Fila(bancos, relogio), relogio, dono, f"dono-{sufixo}", f"intruso-{sufixo}", base)
    for engine in {dono, escrita, leitura}:
        engine.dispose()


def _lancar(chamadas, barreira: bool = True):
    """Uma thread por chamada (largando juntas se `barreira`). Devolve (threads, saidas); saida = (resultado, erro)."""
    saidas = [None] * len(chamadas)
    largada = threading.Barrier(len(chamadas)) if barreira else None

    def rodar(i, chamada):
        try:
            if largada:
                largada.wait(10)
            saidas[i] = (chamada(), None)
        except Exception as erro:  # noqa: BLE001 (o teste inspeciona o erro)
            saidas[i] = (None, erro)

    threads = [threading.Thread(target=rodar, args=(i, c)) for i, c in enumerate(chamadas)]
    for t in threads:
        t.start()
    return threads, saidas


def _juntar(threads) -> None:
    for t in threads:
        t.join(timeout=15)
    assert not any(t.is_alive() for t in threads), "thread presa"


def _esperando_trava(engine, quantos: int, prazo_s: float = 5.0) -> int:
    """Quantas conexões deste banco estão paradas em trava (espera até `quantos` ou o prazo)."""
    fim = time.monotonic() + prazo_s
    while True:
        with engine.connect() as cx:
            n = cx.execute(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                "AND wait_event_type = 'Lock'")).scalar()
        if n >= quantos or time.monotonic() > fim:
            return n
        time.sleep(0.05)


# ---------------------------------------------------------------- plano aprovado


def test_plano_aprovado_guarda_titular_projeto_base_versao_e_permissoes(amb):
    p = amb.plano()
    assert (p["titular"], p["projeto"], p["versao"], p["base_git"]) == (amb.titular, "projeto-ficticio", 1, BASE)
    assert p["permissoes"] == ["executar_testes", "ler_repositorio"] and len(p["sha256"]) == 64
    assert p["repetido"] is False
    # O mesmo conteúdo de novo é a mesma versão; conteúdo novo é a versão seguinte (a anterior fica como está).
    assert amb.plano()["id"] == p["id"] and amb.plano()["repetido"] is True
    v2 = amb.plano(conteudo={"passos": ["outro"]})
    assert (v2["versao"], v2["id"] != p["id"]) == (2, True)
    linha = amb.linhas(select(PlanoVersao).where(PlanoVersao.id == p["id"]))[0]
    assert (linha.aprovado_por, linha.versao, linha.sha256) == (amb.titular, 1, p["sha256"])
    assert amb.auditoria() == [("planos_versoes", "aprovar_plano")] * 2


@pytest.mark.parametrize("mudar,erro", [
    ({"aprovado_por": "outra-pessoa"}, T.UsuarioNaoAutorizado),
    ({"permissoes": ["ler_repositorio", "publicar_em_producao"]}, T.PermissaoNaoAprovada),
    ({"permissoes": []}, T.DadoInvalido),
    ({"base_git": "abc123"}, T.DadoInvalido),
    ({"projeto": "../fora"}, T.DadoInvalido),
    ({"conteudo": ["nao", "e", "objeto"]}, T.DadoInvalido),
    ({"conteudo": {"nota": "token ghp_" + "A1b2C3d4E5" * 4}}, T.DadoRecusado),
])
def test_plano_recusado_nao_grava_nada(amb, mudar, erro):
    with pytest.raises(erro):
        amb.plano(**mudar)
    assert amb.linhas(select(PlanoVersao).where(PlanoVersao.titular == amb.titular)) == []
    assert amb.auditoria() == []


# ---------------------------------------------------------------- pedido: idempotência, validação, prioridade


def test_pedido_idempotente_devolve_o_mesmo_trabalho(amb):
    plano = amb.plano()
    a = amb.pedido(plano, "pedido-0001", prioridade=5)
    b = amb.pedido(plano, "pedido-0001", prioridade=5)
    assert (a["repetido"], b["repetido"], a["id"] == b["id"]) == (False, True, True)
    assert a["estado"] == "pendente" and a["geracao"] == 0 and a["permissoes"] == plano["permissoes"]
    assert len(amb.linhas(select(Trabalho).where(Trabalho.titular == amb.titular))) == 1
    assert amb.auditoria() == [("planos_versoes", "aprovar_plano"), ("trabalhos", "solicitar")]  # a repetição não audita


def test_mesma_chave_com_outro_pedido_e_conflito(amb):
    plano = amb.plano()
    amb.pedido(plano, "pedido-0002", prioridade=5)
    with pytest.raises(T.ConflitoIdempotencia):
        amb.pedido(plano, "pedido-0002", prioridade=6)
    with pytest.raises(T.ConflitoIdempotencia):
        amb.pedido(plano, "pedido-0002", prioridade=5, permissoes=["ler_repositorio"])
    assert len(amb.linhas(select(Trabalho).where(Trabalho.titular == amb.titular))) == 1


def test_chave_igual_de_outro_titular_e_outro_pedido(amb):
    a = amb.pedido(amb.plano(), "pedido-0003")
    outro = amb.plano(titular=amb.outro, aprovado_por=amb.outro)
    b = amb.pedido(outro, "pedido-0003")
    assert a["id"] != b["id"] and not b["repetido"]


def test_pedido_confere_titular_projeto_base_e_permissoes_do_plano(amb):
    plano = amb.plano()
    with pytest.raises(T.UsuarioNaoAutorizado):
        amb.pedido(plano, titular=amb.outro)
    with pytest.raises(T.PlanoDivergente):
        amb.pedido(plano, projeto="outro-projeto")
    with pytest.raises(T.PlanoDivergente):
        amb.pedido(plano, base_git="f" * 40)
    with pytest.raises(T.PermissaoNaoAprovada):
        amb.pedido(plano, permissoes=["ler_repositorio", "criar_commit"])  # o plano não aprovou criar_commit
    with pytest.raises(T.PermissaoNaoAprovada):
        amb.pedido(plano, permissoes=["rede_externa"])
    with pytest.raises(T.NaoEncontrado):
        amb.pedido(plano, plano_versao_id=999_999_999)
    with pytest.raises(T.DadoInvalido):
        amb.pedido(plano, prioridade=101)
    with pytest.raises(T.DadoInvalido):
        amb.pedido(plano, chave="tem espaço")
    ok = amb.pedido(plano, "pedido-0004", permissoes=["ler_repositorio"], base_git=BASE)  # subconjunto vale
    assert ok["permissoes"] == ["ler_repositorio"]
    assert amb.linhas(select(func.count(Trabalho.id)).where(Trabalho.titular == amb.titular)) == [1]


def test_versao_substituida_do_plano_nao_aceita_pedido_novo(amb):
    v1 = amb.plano()
    existente = amb.pedido(v1, "pedido-0005")
    amb.plano(conteudo={"passos": ["novo"]})  # v2
    with pytest.raises(T.VersaoAntiga):
        amb.pedido(v1, "pedido-0006")
    # O pedido que já existia segue idempotente: devolve o mesmo trabalho em vez de recusar.
    assert amb.pedido(v1, "pedido-0005")["id"] == existente["id"]


def test_prioridade_maior_primeiro_e_empate_pelo_mais_antigo(amb):
    plano = amb.plano()
    baixa = amb.pedido(plano, "p-baixa", prioridade=1)["id"]
    alta1 = amb.pedido(plano, "p-alta-1", prioridade=90)["id"]
    media = amb.pedido(plano, "p-media", prioridade=50)["id"]
    alta2 = amb.pedido(plano, "p-alta-2", prioridade=90)["id"]
    ordem = [amb.fila.reservar("exec-a", titular=amb.titular)["trabalho_id"] for _ in range(4)]
    assert ordem == [alta1, alta2, media, baixa]
    assert amb.fila.reservar("exec-a", titular=amb.titular) is None


def test_dependencia_bloqueia_ate_concluir_mesmo_com_prioridade_maior(amb):
    plano = amb.plano()
    a = amb.pedido(plano, "dep-a", prioridade=1)
    b = amb.pedido(plano, "dep-b", prioridade=100, dependencias=[a["id"]])
    assert b["dependencias"] == [a["id"]]
    with pytest.raises(T.ReservaIndisponivel):
        amb.fila.reservar("exec-a", trabalho_id=b["id"])
    ra = amb.fila.reservar("exec-a", titular=amb.titular)
    assert ra["trabalho_id"] == a["id"]
    assert amb.fila.reservar("exec-b", titular=amb.titular) is None  # b espera a conclusão, não só a reserva
    amb.fila.concluir(a["id"], ra["geracao"], "exec-a", EVIDENCIAS)
    rb = amb.fila.reservar("exec-b", titular=amb.titular)
    assert rb["trabalho_id"] == b["id"] and rb["geracao"] == 1


def test_dependencia_invalida_e_recusada(amb):
    plano = amb.plano()
    with pytest.raises(T.DependenciaInvalida):
        amb.pedido(plano, dependencias=[999_999_999])
    de_outro = amb.pedido(amb.plano(titular=amb.outro, aprovado_por=amb.outro))
    with pytest.raises(T.DependenciaInvalida):
        amb.pedido(plano, dependencias=[de_outro["id"]])
    cancelado = amb.pedido(plano)
    amb.fila.cancelar(cancelado["id"], amb.titular, "não vale mais")
    with pytest.raises(T.DependenciaInvalida):
        amb.pedido(plano, dependencias=[cancelado["id"]])
    with pytest.raises(T.DadoInvalido):
        amb.pedido(plano, dependencias=list(range(1, T.MAX_DEPENDENCIAS + 2)))


def test_dependente_de_trabalho_que_falhou_segue_bloqueado(amb):
    plano = amb.plano()
    a = amb.pedido(plano, "dep-falha-a")
    b = amb.pedido(plano, "dep-falha-b", dependencias=[a["id"]])
    ra = amb.fila.reservar("exec-a", titular=amb.titular)
    amb.fila.falhar(a["id"], ra["geracao"], "exec-a", "teste quebrou")
    assert amb.fila.reservar("exec-b", titular=amb.titular) is None
    assert amb.estado(b["id"]) == "pendente"


def test_dependencia_so_aponta_para_id_menor(amb):
    """Sem ciclo por construção: o CHECK recusa a dependência de um id maior (vale no Postgres e no SQLite)."""
    plano = amb.plano()
    a, b = amb.pedido(plano)["id"], amb.pedido(plano)["id"]
    with pytest.raises(IntegrityError), Session(amb.dono) as s, s.begin():
        s.add(TrabalhoDependencia(trabalho_id=a, depende_de_id=b))
    with pytest.raises(IntegrityError), Session(amb.dono) as s, s.begin():
        s.add(TrabalhoDependencia(trabalho_id=a, depende_de_id=a))


# ---------------------------------------------------------------- reserva, renovação, contato incerto


def test_reserva_traz_geracao_prazos_e_so_um_executor(amb):
    j = amb.trabalho(prioridade=7)
    r = amb.fila.reservar("exec-a", titular=amb.titular)
    assert (r["trabalho_id"], r["geracao"], r["executor"], r["prioridade"]) == (j["id"], 1, "exec-a", 7)
    assert (r["renovar_a_cada_s"], r["incerto_apos_s"]) == (30, 120)
    assert r["retomada"] == {"apos_sequencia": 0, "ultimo": None}
    assert r["base_git"] == BASE and r["permissoes"] == j["permissoes"] and r["versao_plano"] == 1
    assert amb.fila.reservar("exec-b", titular=amb.titular) is None
    with pytest.raises(T.ReservaIndisponivel):
        amb.fila.reservar("exec-b", trabalho_id=j["id"])
    atual = amb.fila.consultar_trabalho(j["id"])
    assert (atual["estado"], atual["reservado_por"], atual["geracao"]) == ("reservado", "exec-a", 1)
    assert amb.auditoria()[-2:] == [("trabalhos", "solicitar"), ("trabalhos", "reservar")]


def test_renovacao_a_cada_30s_mantem_a_reserva_por_muito_mais_de_120s(amb):
    j, r = amb.reservado()
    for _ in range(10):
        amb.relogio.avancar(T.INTERVALO_RENOVACAO_S)
        ok = amb.fila.renovar(j, r["geracao"], "exec-a")
    assert amb.varrer() == []
    assert amb.estado(j) == "reservado"
    assert ok["incerto_apos"] > ok["renovar_ate"] > ok["contato_em"]
    assert amb.auditoria().count(("trabalhos", "renovar")) == 10


def test_120s_sem_contato_deixa_incerto_e_nunca_libera(amb):
    j, r = amb.reservado()
    amb.relogio.avancar(119)
    assert amb.varrer() == []
    amb.relogio.avancar(1)  # 120 s
    assert amb.varrer() == [j]
    amb.relogio.avancar(7 * 24 * 3600)
    assert amb.varrer() == []  # já marcado; nada muda por esperar
    atual = amb.fila.consultar_trabalho(j)
    assert (atual["estado"], atual["reservado_por"], atual["geracao"]) == ("incerto", "exec-a", 1)
    assert amb.fila.reservar("exec-b", titular=amb.titular) is None  # incerto não volta para a fila
    with pytest.raises(T.ReservaIndisponivel):
        amb.fila.reservar("exec-b", trabalho_id=j)
    # E o contato antigo não "ressuscita" sozinho: tudo exige reconciliar primeiro.
    with pytest.raises(T.ContatoIncerto):
        amb.fila.renovar(j, 1, "exec-a")
    with pytest.raises(T.ContatoIncerto):
        amb.fila.registrar_evento(j, 1, "exec-a", "passo-1", "passo")
    with pytest.raises(T.ContatoIncerto):
        amb.fila.concluir(j, 1, "exec-a", EVIDENCIAS)
    assert amb.estado(j) == "incerto"
    assert ("trabalhos", "incerto") in amb.auditoria()


def test_chamada_tardia_marca_incerto_e_grava_a_marca(amb):
    j, r = amb.reservado()
    amb.relogio.avancar(125)  # ninguém varreu; o executor volta tarde
    with pytest.raises(T.ContatoIncerto):
        amb.fila.renovar(j, r["geracao"], "exec-a")
    assert amb.estado(j) == "incerto"  # a recusa não desfez a marca
    assert amb.auditoria().count(("trabalhos", "incerto")) == 1
    assert amb.auditoria().count(("trabalhos", "renovar")) == 0


def test_reconciliar_retomar_so_pelo_executor_e_na_mesma_geracao(amb):
    j, r = amb.reservado()
    with pytest.raises(T.EstadoInvalido):  # contato saudável: nada a reconciliar
        amb.fila.reconciliar(j, 1, "exec-a", "retomar", "só conferindo")
    amb.relogio.avancar(121)
    amb.varrer()
    with pytest.raises(T.ExecutorErrado):
        amb.fila.reconciliar(j, 1, "exec-b", "retomar", "eu assumo")
    with pytest.raises(T.GeracaoAntiga):
        amb.fila.reconciliar(j, 0, "exec-a", "retomar", "geração errada")
    with pytest.raises(T.DadoInvalido):
        amb.fila.reconciliar(j, 1, "exec-a", "apagar", "desfecho desconhecido")
    assert amb.estado(j) == "incerto"
    volta = amb.fila.reconciliar(j, 1, "exec-a", "retomar", "o executor segue vivo")
    assert (volta["estado"], volta["geracao"]) == ("reservado", 1)
    amb.fila.renovar(j, 1, "exec-a")  # segue com a mesma reserva
    assert ("trabalhos", "reconciliar") in amb.auditoria()


def test_reconciliar_liberar_so_o_titular_sobe_a_geracao_e_recusa_o_executor_antigo(amb):
    j, r = amb.reservado()
    amb.fila.registrar_evento(j, 1, "exec-a", "passo-1", "passo", {"n": 1})
    amb.relogio.avancar(121)
    assert amb.varrer() == [j]
    with pytest.raises(T.UsuarioNaoAutorizado):
        amb.fila.reconciliar(j, 1, amb.outro, "liberar", "tentando liberar")
    with pytest.raises(T.UsuarioNaoAutorizado):
        amb.fila.reconciliar(j, 1, "exec-a", "liberar", "o próprio executor não se libera")
    liberado = amb.fila.reconciliar(j, 1, amb.titular, "liberar", "executor confirmado fora do ar")
    assert (liberado["estado"], liberado["geracao"], liberado["reservado_por"]) == ("pendente", 2, None)
    # O executor sumido, se voltar com a geração antiga, é recusado em tudo.
    for chamada in (lambda: amb.fila.renovar(j, 1, "exec-a"),
                    lambda: amb.fila.registrar_evento(j, 1, "exec-a", "passo-2", "passo"),
                    lambda: amb.fila.concluir(j, 1, "exec-a", EVIDENCIAS),
                    lambda: amb.fila.reconciliar(j, 1, "exec-a", "retomar", "voltei")):
        with pytest.raises(T.GeracaoAntiga):
            chamada()
    nova = amb.fila.reservar("exec-b", titular=amb.titular)
    assert (nova["trabalho_id"], nova["geracao"]) == (j, 3)
    with pytest.raises(T.GeracaoAntiga):
        amb.fila.renovar(j, 1, "exec-a")
    with pytest.raises(T.GeracaoAntiga):
        amb.fila.renovar(j, 2, "exec-b")  # nem a geração da liberação vale


# ---------------------------------------------------------------- eventos e retomada


def test_eventos_deduplicam_por_chave_e_so_o_conteudo_igual_repete(amb):
    j, r = amb.reservado()
    e1 = amb.fila.registrar_evento(j, 1, "exec-a", "passo-1", "passo", {"x": 1})
    assert (e1["sequencia"], e1["repetido"], e1["confirmado"]) == (1, False, True)
    de_novo = amb.fila.registrar_evento(j, 1, "exec-a", "passo-1", "passo", {"x": 1})
    assert (de_novo["sequencia"], de_novo["repetido"]) == (1, True)
    assert amb.fila.registrar_evento(j, 1, "exec-a", "passo-2", "passo")["sequencia"] == 2
    with pytest.raises(T.ConflitoDeEvento):
        amb.fila.registrar_evento(j, 1, "exec-a", "passo-1", "passo", {"x": 2})
    with pytest.raises(T.ConflitoDeEvento):
        amb.fila.registrar_evento(j, 1, "exec-a", "passo-1", "outro_tipo", {"x": 1})
    assert [e["chave"] for e in amb.fila.eventos_desde(j)] == ["passo-1", "passo-2"]
    assert [e["chave"] for e in amb.fila.eventos_desde(j, 1)] == ["passo-2"]
    assert amb.fila.consultar_trabalho(j)["ultimo_evento"] == 2
    assert amb.auditoria().count(("trabalho_eventos", "evento")) == 2  # a repetição não é mutação


def test_evento_recusa_tipo_do_contrato_segredo_e_executor_de_outro(amb):
    j, r = amb.reservado()
    for tipo in T.EVENTOS_DO_SISTEMA:
        with pytest.raises(T.DadoInvalido):
            amb.fila.registrar_evento(j, 1, "exec-a", "forjado", tipo)
    with pytest.raises(T.DadoRecusado):
        amb.fila.registrar_evento(j, 1, "exec-a", "segredo", "passo", {"nota": "ghp_" + "Z9y8X7w6V5" * 4})
    with pytest.raises(T.DadoInvalido):
        amb.fila.registrar_evento(j, 1, "exec-a", "grande", "passo", {"texto": "x" * T.MAX_BYTES_JSON})
    with pytest.raises(T.ExecutorErrado):
        amb.fila.registrar_evento(j, 1, "exec-b", "passo-1", "passo")
    assert amb.fila.eventos_desde(j) == []


def test_retomada_parte_do_ultimo_evento_confirmado(amb):
    j, r = amb.reservado()
    for i in (1, 2, 3):
        amb.fila.registrar_evento(j, 1, "exec-a", f"passo-{i}", "passo", {"i": i})
    amb.relogio.avancar(121)
    amb.varrer()
    amb.fila.reconciliar(j, 1, amb.titular, "liberar", "executor se foi")
    # Duplicata e evento novo do executor antigo: recusados, nada entra no registro.
    with pytest.raises(T.GeracaoAntiga):
        amb.fila.registrar_evento(j, 1, "exec-a", "passo-3", "passo", {"i": 3})
    with pytest.raises(T.GeracaoAntiga):
        amb.fila.registrar_evento(j, 1, "exec-a", "passo-4", "passo", {"i": 4})

    nova = amb.fila.reservar("exec-b", titular=amb.titular)
    assert nova["geracao"] == 3
    assert nova["retomada"]["apos_sequencia"] == 3
    assert (nova["retomada"]["ultimo"]["chave"], nova["retomada"]["ultimo"]["dados"]) == ("passo-3", {"i": 3})
    # O novo executor reenvia o passo 3 (não sabia se tinha sido confirmado): deduplica; o 4 continua a sequência.
    assert amb.fila.registrar_evento(j, 3, "exec-b", "passo-3", "passo", {"i": 3})["repetido"] is True
    assert amb.fila.registrar_evento(j, 3, "exec-b", "passo-4", "passo", {"i": 4})["sequencia"] == 4
    eventos = amb.fila.eventos_desde(j)
    assert [(e["sequencia"], e["chave"], e["geracao"]) for e in eventos] == [
        (1, "passo-1", 1), (2, "passo-2", 1), (3, "passo-3", 1), (4, "passo-4", 3)]


# ---------------------------------------------------------------- auditoria


def test_toda_mutacao_deixa_linha_de_auditoria_na_mesma_transacao(amb):
    j, r = amb.reservado()
    amb.fila.renovar(j, 1, "exec-a")
    amb.fila.registrar_evento(j, 1, "exec-a", "passo-1", "passo")
    d = amb.fila.pedir_decisao(j, 1, "exec-a", "Seguir?", ["sim", "não"])
    amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, "sim")
    amb.fila.concluir(j, 1, "exec-a", EVIDENCIAS)
    assert amb.auditoria() == [
        ("planos_versoes", "aprovar_plano"), ("trabalhos", "solicitar"), ("trabalhos", "reservar"),
        ("trabalhos", "renovar"), ("trabalho_eventos", "evento"), ("trabalho_decisoes", "pedir_decisao"),
        ("trabalho_decisoes", "decidir"), ("trabalhos", "concluir")]
    with Session(amb.dono) as s:
        autores = [a.autor for a in s.scalars(select(Auditoria).where(
            Auditoria.id > amb.base_auditoria, Auditoria.ferramenta == T.FERRAMENTA).order_by(Auditoria.id))]
    assert autores == [amb.titular, amb.titular, "exec-a", "exec-a", "exec-a", "exec-a", amb.titular, "exec-a"]


def test_auditoria_nao_guarda_texto_de_evento_nem_de_evidencia(amb):
    j, r = amb.reservado()
    amb.fila.registrar_evento(j, 1, "exec-a", "passo-1", "passo", {"texto": "conteudo-do-evento-ficticio"})
    amb.fila.concluir(j, 1, "exec-a", [{"tipo": "relatorio", "referencia": "evidencia-ficticia-xyz"}])
    with Session(amb.dono) as s:
        dados = [str(a.dados) for a in s.scalars(select(Auditoria).where(Auditoria.id > amb.base_auditoria))]
    assert not any("conteudo-do-evento-ficticio" in d or "evidencia-ficticia-xyz" in d for d in dados)


# ---------------------------------------------------------------- decisão de uso único


def test_decisao_do_titular_com_versao_e_geracao_certas_vale_uma_vez(amb):
    j, r, d = amb.com_decisao()
    assert (d["titular"], d["geracao"], d["opcoes"]) == (amb.titular, 1, ["sim", "não"])
    assert amb.estado(j) == "aguardando_decisao"
    out = amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, "sim")
    assert (out["escolha"], out["estado_trabalho"], out["sequencia"]) == ("sim", "reservado", 1)
    registrado = amb.fila.eventos_desde(j)[0]
    assert (registrado["tipo"], registrado["dados"]["escolha"], registrado["ator"]) == ("decisao_registrada", "sim",
                                                                                       amb.titular)
    linha = amb.linhas(select(TrabalhoDecisao).where(TrabalhoDecisao.id == d["decisao_id"]))[0]
    assert (linha.estado, linha.escolha, linha.decidida_por) == ("decidida", "sim", amb.titular)


def test_decisao_recusa_usuario_errado_e_continua_valendo_para_o_titular(amb):
    j, r, d = amb.com_decisao()
    with pytest.raises(T.UsuarioNaoAutorizado):
        amb.fila.decidir(d["decisao_id"], amb.outro, d["plano_versao_id"], 1, "sim")
    assert amb.linhas(select(TrabalhoDecisao.estado).where(TrabalhoDecisao.id == d["decisao_id"])) == ["pendente"]
    assert amb.estado(j) == "aguardando_decisao"
    assert ("trabalho_decisoes", "negado") in amb.auditoria()  # a tentativa fica registrada
    assert amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, "não")["escolha"] == "não"


def test_decisao_repetida_e_recusada_mesmo_com_a_mesma_escolha(amb):
    j, r, d = amb.com_decisao()
    amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, "sim")
    for escolha in ("sim", "não"):
        with pytest.raises(T.DecisaoJaUsada):
            amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, escolha)
    assert amb.linhas(select(TrabalhoDecisao.escolha).where(TrabalhoDecisao.id == d["decisao_id"])) == ["sim"]
    assert len(amb.fila.eventos_desde(j)) == 1  # um evento só
    assert amb.auditoria().count(("trabalho_decisoes", "decidir")) == 1


def test_decisao_recusa_versao_antiga_do_plano(amb):
    j, r, d = amb.com_decisao()
    with pytest.raises(T.VersaoAntiga):  # versão informada diferente da da pergunta
        amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"] + 1, 1, "sim")
    amb.plano(conteudo={"passos": ["versao-nova"]})  # a pergunta era da v1; a v2 a substituiu
    with pytest.raises(T.VersaoAntiga):
        amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, "sim")
    assert amb.linhas(select(TrabalhoDecisao.estado).where(TrabalhoDecisao.id == d["decisao_id"])) == ["pendente"]


def test_decisao_recusa_geracao_antiga_e_a_invalidada_pela_liberacao(amb):
    j, r, d = amb.com_decisao()
    with pytest.raises(T.GeracaoAntiga):
        amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 2, "sim")
    amb.relogio.avancar(121)
    amb.varrer()
    amb.fila.reconciliar(j, 1, amb.titular, "liberar", "executor se foi")
    assert amb.linhas(select(TrabalhoDecisao.estado).where(TrabalhoDecisao.id == d["decisao_id"])) == ["invalidada"]
    with pytest.raises(T.GeracaoAntiga):
        amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, "sim")
    assert amb.fila.eventos_desde(j) == []


def test_decisao_durante_contato_incerto_e_aceita_e_so_a_reconciliacao_destrava(amb):
    j, r, d = amb.com_decisao()
    amb.relogio.avancar(121)
    amb.varrer()
    out = amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, "sim")
    assert out["estado_trabalho"] == "incerto"  # a resposta humana não se perde, mas não reanima a reserva
    volta = amb.fila.reconciliar(j, 1, "exec-a", "retomar", "executor segue vivo")
    assert volta["estado"] == "reservado"
    assert [e["tipo"] for e in amb.fila.eventos_desde(j)] == ["decisao_registrada"]


def test_decisao_com_escolha_fora_das_opcoes_nao_consome(amb):
    j, r, d = amb.com_decisao()
    with pytest.raises(T.EscolhaInvalida):
        amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, "talvez")
    assert amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, "sim")["escolha"] == "sim"


def test_pergunta_aberta_bloqueia_nova_pergunta_e_entrega(amb):
    j, r, d = amb.com_decisao()
    with pytest.raises(T.EstadoInvalido):
        amb.fila.pedir_decisao(j, 1, "exec-a", "Outra pergunta?", ["a", "b"])
    with pytest.raises(T.EstadoInvalido):
        amb.fila.concluir(j, 1, "exec-a", EVIDENCIAS)
    with pytest.raises(T.DadoInvalido):
        amb.fila.pedir_decisao(j, 1, "exec-a", "Uma opção só?", ["unica"])
    assert amb.estado(j) == "aguardando_decisao"


def test_decisao_inexistente(amb):
    with pytest.raises(T.NaoEncontrado):
        amb.fila.decidir(999_999_999, amb.titular, 1, 1, "sim")


# ---------------------------------------------------------------- entrega com evidência e aviso pendente


@pytest.mark.parametrize("evidencias", [
    None, [], "commit abc1234", [{}], [{"tipo": "commit"}], [{"tipo": "commit", "referencia": "não-é-hash"}],
    [{"tipo": "intuicao", "referencia": "acho que sim"}], [{"tipo": "teste", "referencia": "x", "extra": "campo"}],
    [{"tipo": "teste", "referencia": "  "}], ["texto solto"],
])
def test_entrega_sem_evidencia_valida_e_recusada_sem_efeito(amb, evidencias):
    j, r = amb.reservado()
    with pytest.raises(T.DadoInvalido):  # EvidenciaObrigatoria é um DadoInvalido
        amb.fila.concluir(j, 1, "exec-a", evidencias)
    assert amb.estado(j) == "reservado"
    assert amb.fila.eventos_desde(j) == [] and amb.fila.avisos_pendentes(amb.titular) == []


def test_entrega_com_evidencia_conclui_e_registra_aviso_pendente_sem_enviar(amb):
    j, r = amb.reservado()
    out = amb.fila.concluir(j, 1, "exec-a", EVIDENCIAS)
    assert (out["estado"], out["sequencia"]) == ("concluido", 1)
    avisos = amb.fila.avisos_pendentes(amb.titular)
    assert [(a["id"], a["tipo"], a["estado"], a["trabalho_id"]) for a in avisos] == [
        (out["aviso_pendente_id"], "entrega", "pendente", j)]
    assert avisos[0]["conteudo"]["evidencias"] == 2 and "referencia" not in str(avisos[0]["conteudo"])
    evento = amb.fila.eventos_desde(j)[0]  # as evidências ficam no evento imutável, não no aviso
    assert (evento["tipo"], evento["dados"]["evidencias"]) == ("entrega", EVIDENCIAS)
    atual = amb.fila.consultar_trabalho(j)
    assert atual["estado"] == "concluido"
    with pytest.raises(T.EstadoInvalido):  # encerrado: sem segunda entrega, sem renovar
        amb.fila.concluir(j, 1, "exec-a", EVIDENCIAS)
    with pytest.raises(T.EstadoInvalido):
        amb.fila.renovar(j, 1, "exec-a")
    assert len(amb.fila.avisos_pendentes(amb.titular)) == 1
    assert amb.auditoria()[-1] == ("trabalhos", "concluir")


def test_entrega_e_aviso_na_mesma_transacao_falhou_um_nada_fica(amb):
    j, r = amb.reservado()
    with Session(amb.dono) as s, s.begin():  # um aviso de entrega já gravado: o do bloco colide
        s.add(TrabalhoAviso(trabalho_id=j, titular=amb.titular, tipo="entrega", estado="pendente", conteudo={}))
    with pytest.raises(IntegrityError):
        amb.fila.concluir(j, 1, "exec-a", EVIDENCIAS)
    assert amb.estado(j) == "reservado"
    assert amb.fila.eventos_desde(j) == []
    assert ("trabalhos", "concluir") not in amb.auditoria()
    assert amb.linhas(select(func.count(TrabalhoAviso.id)).where(TrabalhoAviso.trabalho_id == j)) == [1]


def test_entrega_com_geracao_antiga_ou_executor_errado_nao_muda_nada(amb):
    j, r = amb.reservado()
    with pytest.raises(T.GeracaoAntiga):
        amb.fila.concluir(j, 0, "exec-a", EVIDENCIAS)
    with pytest.raises(T.ExecutorErrado):
        amb.fila.concluir(j, 1, "exec-b", EVIDENCIAS)
    with pytest.raises(T.DadoRecusado):
        amb.fila.concluir(j, 1, "exec-a", [{"tipo": "relatorio", "referencia": "token ghp_" + "Q1w2E3r4T5" * 4}])
    assert amb.estado(j) == "reservado" and amb.fila.avisos_pendentes(amb.titular) == []


def test_falha_registra_aviso_de_falha_pendente(amb):
    j, r = amb.reservado()
    out = amb.fila.falhar(j, 1, "exec-a", "os testes quebraram")
    assert out["estado"] == "falhou"
    assert [(a["tipo"], a["estado"]) for a in amb.fila.avisos_pendentes(amb.titular)] == [("falha", "pendente")]
    assert amb.fila.eventos_desde(j)[0]["tipo"] == "falha"


def test_cancelar_so_o_titular_e_fecha_a_porta_para_o_executor(amb):
    j, r, d = amb.com_decisao()
    with pytest.raises(T.UsuarioNaoAutorizado):
        amb.fila.cancelar(j, amb.outro, "quero cancelar")
    out = amb.fila.cancelar(j, amb.titular, "mudei de ideia")
    assert (out["estado"], out["geracao"]) == ("cancelado", 2)
    for chamada in (lambda: amb.fila.renovar(j, 1, "exec-a"), lambda: amb.fila.concluir(j, 1, "exec-a", EVIDENCIAS)):
        with pytest.raises(T.EstadoInvalido):
            chamada()
    with pytest.raises(T.EstadoInvalido):
        amb.fila.cancelar(j, amb.titular, "de novo")
    assert amb.linhas(select(TrabalhoDecisao.estado).where(TrabalhoDecisao.id == d["decisao_id"])) == ["invalidada"]
    assert amb.fila.reservar("exec-b", titular=amb.titular) is None


def test_adulterar_o_plano_aprovado_bloqueia_o_pedido_e_a_reserva(amb):
    """O hash gravado confere o plano a cada uso. Só o dono do banco consegue alterar (no Postgres, o gatilho também
    barra: o teste desliga o gatilho só para simular o dano e restaura em seguida)."""
    plano = amb.plano()
    j = amb.pedido(plano, "adulterado-1")
    with amb.dono.begin() as cx:
        if EH_PG:
            cx.execute(text("ALTER TABLE planos_versoes DISABLE TRIGGER planos_versoes_imutavel"))
        cx.execute(text("UPDATE planos_versoes SET base_git = :b WHERE id = :i"), {"b": "e" * 40, "i": plano["id"]})
        if EH_PG:
            cx.execute(text("ALTER TABLE planos_versoes ENABLE TRIGGER planos_versoes_imutavel"))
    with pytest.raises(T.PlanoDivergente):
        amb.pedido(plano, "adulterado-2")
    with pytest.raises(T.PlanoDivergente):
        amb.fila.reservar("exec-a", trabalho_id=j["id"])
    assert amb.estado(j["id"]) == "pendente"


# ---------------------------------------------------------------- nada executa nem envia


def test_modulo_nao_executa_comando_nao_envia_e_nao_esta_ligado_ao_servidor():
    fonte = (SERVIDOR / "assistente" / "trabalhos.py").read_text()
    for proibido in ("import subprocess", "import socket", "import smtplib", "import httpx", "import requests",
                     "os.system", "import urllib", "exec(", "eval("):
        assert proibido not in fonte, proibido
    for modulo in ("servidor.py", "banco.py", "registro.py", "vault.py"):
        assert "trabalhos" not in (SERVIDOR / "assistente" / modulo).read_text(), modulo
    nomes_de_tabela_livre = [n for n in dir(T.Fila) if "sql" in n.lower()]
    assert nomes_de_tabela_livre == []  # nenhuma porta para SQL livre


# ---------------------------------------------------------------- migração


def test_migracao_sobe_no_sqlite_e_confere_com_os_modelos(tmp_path):
    url = f"sqlite:///{tmp_path / 'migra.db'}"
    _alembic(url, "upgrade", "head")
    _paridade(create_engine(url))


def test_migracao_offline_gera_tabelas_gatilhos_e_grants():
    r = _alembic("postgresql+psycopg://x@localhost/x", "upgrade", "0008:0009", "--sql")
    for trecho in ("CREATE TABLE trabalhos", "CREATE TABLE planos_versoes", "CREATE TRIGGER trabalhos_guardar",
                   "CREATE TRIGGER trabalho_decisoes_guardar", "BEFORE TRUNCATE", "REVOKE ALL ON TABLE trabalhos",
                   "GRANT UPDATE (estado, atualizado_em"):
        assert trecho in r.stdout, trecho
    assert "DROP TABLE" not in r.stdout and "GRANT SELECT, INSERT, UPDATE, DELETE" not in r.stdout
    assert "GRANT DELETE" not in r.stdout


def _paridade(engine) -> None:
    """Colunas, índices, únicos e CHECKs da migração conferem com os modelos (a migração é escrita à mão)."""
    insp = inspect(engine)
    for nome in TABELAS:
        tabela = Base.metadata.tables[nome]
        colunas = {c["name"]: c["nullable"] for c in insp.get_columns(nome)}
        assert colunas == {c.name: c.nullable for c in tabela.columns}, nome
        indices = {i["name"] for i in insp.get_indexes(nome)} | {u["name"] for u in insp.get_unique_constraints(nome)}
        esperados = {i.name for i in tabela.indexes} | {
            c.name for c in tabela.constraints if c.__class__.__name__ == "UniqueConstraint" and c.name}
        assert esperados <= indices, (nome, esperados - indices)
        checks = {c["name"] for c in insp.get_check_constraints(nome)}
        assert {c.name for c in tabela.constraints if c.__class__.__name__ == "CheckConstraint"} <= checks, nome
        assert {tuple(fk["constrained_columns"]) for fk in insp.get_foreign_keys(nome)} == {
            tuple(c.name for c in fk.columns) for fk in tabela.foreign_key_constraints}, nome


@so_pg
def test_migracao_no_postgres_confere_com_os_modelos(pg_url):
    engine = create_engine(pg_url)
    try:
        _paridade(engine)
    finally:
        engine.dispose()


@so_pg
def test_migracao_repete_sem_perder_dado_e_reaplica_grants_e_gatilhos(amb, pg_url):
    j, r = amb.reservado()
    antes = amb.linhas(select(func.count(Trabalho.id)))
    _alembic(pg_url, "downgrade", "0008")  # a descida não apaga nada (convenção das migrações)
    assert amb.linhas(select(func.count(Trabalho.id))) == antes
    with amb.dono.connect() as cx:
        assert cx.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0008"
    _alembic(pg_url, "upgrade", "head")  # reaproveita as tabelas e repete GRANTs e gatilhos
    with amb.dono.connect() as cx:
        # A head passou a ser a 0011 (métricas de decisão, aditiva); a 0009 continua reaplicando GRANTs e gatilhos.
        assert cx.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0011"
    assert amb.linhas(select(func.count(Trabalho.id))) == antes
    assert amb.fila.consultar_trabalho(j)["estado"] == "reservado"
    with pytest.raises(DBAPIError), amb.dono.begin() as cx:
        cx.execute(text("DELETE FROM trabalhos WHERE id = :i"), {"i": j})


# ---------------------------------------------------------------- privilégios e gatilhos (Postgres)


@so_pg
def test_privilegios_pelo_catalogo(amb):
    COLUNAS_DE_ESTADO = {"estado", "atualizado_em", "geracao", "reservado_por", "reservado_em", "contato_em",
                         "incerto_em", "ultimo_evento", "encerrado_em", "motivo"}
    todos = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
    with amb.dono.connect() as cx:
        def tem(sql: str) -> bool:  # só constantes deste teste entram no SQL
            return cx.execute(text(sql)).scalar()

        for tabela in TABELAS:
            assert {x: tem(f"SELECT has_table_privilege('{ESCRITA}', '{tabela}', '{x}')") for x in todos} == {
                "SELECT": True, "INSERT": True, "UPDATE": False, "DELETE": False, "TRUNCATE": False,
                "REFERENCES": False, "TRIGGER": False}, tabela
            assert {x: tem(f"SELECT has_table_privilege('{LEITURA}', '{tabela}', '{x}')") for x in todos} == {
                "SELECT": True, "INSERT": False, "UPDATE": False, "DELETE": False, "TRUNCATE": False,
                "REFERENCES": False, "TRIGGER": False}, tabela
            if tabela != "trabalho_dependencias":
                seq = f"{tabela}_id_seq"
                assert tem(f"SELECT has_sequence_privilege('{ESCRITA}', '{seq}', 'USAGE')")
                assert not tem(f"SELECT has_sequence_privilege('{LEITURA}', '{seq}', 'USAGE')")

        def colunas_com_update(tabela: str, papel: str) -> set[str]:
            return {c for c in (x["name"] for x in inspect(cx).get_columns(tabela))
                    if tem(f"SELECT has_column_privilege('{papel}', '{tabela}', '{c}', 'UPDATE')")}

        assert colunas_com_update("trabalhos", ESCRITA) == COLUNAS_DE_ESTADO  # nunca titular, chave, prioridade...
        assert colunas_com_update("trabalho_decisoes", ESCRITA) == {"estado", "escolha", "decidida_por", "decidida_em"}
        for tabela in ("planos_versoes", "trabalho_dependencias", "trabalho_eventos", "trabalho_avisos"):
            assert colunas_com_update(tabela, ESCRITA) == set(), tabela
        for tabela in TABELAS:
            assert colunas_com_update(tabela, LEITURA) == set(), tabela


@so_pg
def test_papel_de_escrita_nao_apaga_nem_muda_identidade(amb):
    j, r, d = amb.com_decisao()
    escrita = _engine(amb.dono.url.render_as_string(hide_password=False), ESCRITA)
    comandos = {
        "apagar trabalho": ("DELETE FROM trabalhos WHERE id = :i", {"i": j}),
        "apagar evento": ("DELETE FROM trabalho_eventos", {}),
        "truncar": ("TRUNCATE trabalhos", {}),
        "trocar titular": ("UPDATE trabalhos SET titular = 'x' WHERE id = :i", {"i": j}),
        "trocar prioridade": ("UPDATE trabalhos SET prioridade = 100 WHERE id = :i", {"i": j}),
        "mexer em plano": ("UPDATE planos_versoes SET base_git = 'x'", {}),
        "mexer em pergunta": ("UPDATE trabalho_decisoes SET pergunta = 'x' WHERE id = :i", {"i": d["decisao_id"]}),
    }
    try:
        for sql, args in comandos.values():
            with pytest.raises(DBAPIError), escrita.begin() as cx:
                cx.execute(text(sql), args)
    finally:
        escrita.dispose()
    assert amb.estado(j) == "aguardando_decisao"


@so_pg
def test_gatilhos_barram_ate_o_dono_do_banco(amb):
    """Nada é apagado, nem pelo dono; versão, evento e aviso não mudam; encerrado não muda; geração não desce;
    a decisão sai de pendente uma vez."""
    j, r = amb.reservado()
    amb.fila.registrar_evento(j, 1, "exec-a", "passo-1", "passo")
    d = amb.fila.pedir_decisao(j, 1, "exec-a", "Seguir?", ["sim", "não"])
    amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, "sim")
    amb.fila.concluir(j, 1, "exec-a", EVIDENCIAS)
    amb.pedido(amb.plano(), dependencias=[j])  # uma dependência gravada, para o gatilho de `trabalho_dependencias`
    fechado = amb.reservado()[0]
    amb.fila.cancelar(fechado, amb.titular, "teste do gatilho")
    aberto, _ = amb.reservado()

    def recusa(sql: str, **args) -> str:
        with pytest.raises(IntegrityError) as erro, amb.dono.begin() as cx:
            cx.execute(text(sql), args)
        return str(erro.value)

    for tabela in TABELAS:
        assert "nada é apagado" in recusa(f"DELETE FROM {tabela}")
        assert "nada é apagado" in recusa(f"TRUNCATE {tabela} CASCADE")
    assert "imutável" in recusa("UPDATE planos_versoes SET base_git = :b", b="d" * 40)
    assert "imutável" in recusa("UPDATE trabalho_eventos SET tipo = 'x'")
    assert "imutável" in recusa("UPDATE trabalho_avisos SET titular = 'x'")
    assert "imutável" in recusa("UPDATE trabalho_dependencias SET depende_de_id = depende_de_id")
    assert "já encerrado" in recusa("UPDATE trabalhos SET motivo = 'x' WHERE id = :i", i=j)
    assert "já encerrado" in recusa("UPDATE trabalhos SET estado = 'pendente' WHERE id = :i", i=fechado)
    assert "identidade do pedido" in recusa("UPDATE trabalhos SET titular = 'x' WHERE id = :i", i=aberto)
    assert "identidade do pedido" in recusa("UPDATE trabalhos SET prioridade = 1 WHERE id = :i", i=aberto)
    assert "identidade do pedido" in recusa("UPDATE trabalhos SET permissoes = '[]' WHERE id = :i", i=aberto)
    assert "geração não desce" in recusa("UPDATE trabalhos SET geracao = 0 WHERE id = :i", i=aberto)
    assert "último evento não desce" in recusa("UPDATE trabalhos SET ultimo_evento = -1 WHERE id = :i", i=aberto)
    assert "uso único" in recusa("UPDATE trabalho_decisoes SET estado = 'pendente', escolha = NULL WHERE id = :i",
                                 i=d["decisao_id"])
    assert amb.fila.consultar_trabalho(aberto)["estado"] == "reservado"


# ---------------------------------------------------------------- concorrência real (Postgres)


@so_pg
def test_duas_solicitacoes_concorrentes_criam_um_trabalho(amb):
    plano = amb.plano()
    for rodada in range(12):
        chave = f"corrida-{rodada}"
        threads, saidas = _lancar([lambda: amb.pedido(plano, chave, prioridade=3)] * 2)
        _juntar(threads)
        assert [e for _, e in saidas if e] == []
        resultados = [r for r, _ in saidas]
        assert len({r["id"] for r in resultados}) == 1
        assert sorted(r["repetido"] for r in resultados) == [False, True]
    assert amb.linhas(select(func.count(Trabalho.id)).where(Trabalho.titular == amb.titular)) == [12]
    assert amb.auditoria().count(("trabalhos", "solicitar")) == 12


@so_pg
def test_solicitacao_espera_a_gravacao_concorrente_e_nao_duplica(amb):
    """Determinístico: a outra transação já inseriu a chave e não commitou; o pedido PARA na trava do índice único
    (não grava em duplicata nem estoura IntegrityError) e, solta a trava, responde com o que a outra gravou."""
    plano = amb.plano()
    with Session(amb.dono) as outra, outra.begin():
        outra.add(Trabalho(titular=amb.titular, projeto=amb.projeto, plano_versao_id=plano["id"], chave="espera-1",
                           pedido_sha256="0" * 64, permissoes=["ler_repositorio"]))
        outra.flush()
        threads, saidas = _lancar([lambda: amb.pedido(plano, "espera-1")], barreira=False)
        parados = _esperando_trava(amb.dono, 1)
    _juntar(threads)
    assert parados == 1
    assert isinstance(saidas[0][1], T.ConflitoIdempotencia)  # a chave era de outro pedido
    assert amb.linhas(select(func.count(Trabalho.id)).where(Trabalho.titular == amb.titular)) == [1]
    assert amb.auditoria().count(("trabalhos", "solicitar")) == 0


@so_pg
def test_duas_reservas_concorrentes_tem_um_vencedor(amb):
    plano = amb.plano()
    for rodada in range(15):
        j = amb.pedido(plano, f"reserva-{rodada}")["id"]
        threads, saidas = _lancar([lambda i=i: amb.fila.reservar(f"exec-{i}", titular=amb.titular) for i in (1, 2)])
        _juntar(threads)
        assert [e for _, e in saidas if e] == []
        vencedores = [r for r, _ in saidas if r is not None]
        assert len(vencedores) == 1 and vencedores[0]["trabalho_id"] == j and vencedores[0]["geracao"] == 1
        atual = amb.fila.consultar_trabalho(j)
        assert (atual["geracao"], atual["reservado_por"]) == (1, vencedores[0]["executor"])
    assert amb.auditoria().count(("trabalhos", "reservar")) == 15


@so_pg
def test_reserva_por_id_com_trava_aberta_tem_um_vencedor(amb):
    """Determinístico: as duas reservas do mesmo id ficam paradas na trava da linha e disputam ao soltar."""
    j = amb.trabalho()["id"]
    with Session(amb.dono) as trava, trava.begin():
        trava.execute(select(Trabalho).where(Trabalho.id == j).with_for_update())
        threads, saidas = _lancar([lambda i=i: amb.fila.reservar(f"exec-{i}", trabalho_id=j) for i in (1, 2)],
                                  barreira=False)
        parados = _esperando_trava(amb.dono, 2)
    _juntar(threads)
    assert parados == 2
    ganhou = [r for r, e in saidas if e is None]
    perdeu = [e for r, e in saidas if e is not None]
    assert len(ganhou) == 1 and len(perdeu) == 1 and isinstance(perdeu[0], T.ReservaIndisponivel)
    assert amb.fila.consultar_trabalho(j)["geracao"] == 1
    assert amb.auditoria().count(("trabalhos", "reservar")) == 1


@so_pg
def test_reserva_sem_id_pula_o_trabalho_travado_em_vez_de_esperar_ou_duplicar(amb):
    j = amb.trabalho()["id"]
    with Session(amb.dono) as trava, trava.begin():
        trava.execute(select(Trabalho).where(Trabalho.id == j).with_for_update())
        inicio = time.monotonic()
        assert amb.fila.reservar("exec-a", titular=amb.titular) is None  # outra reserva está em curso nele
        assert time.monotonic() - inicio < 2
    assert amb.fila.reservar("exec-a", titular=amb.titular)["trabalho_id"] == j


@so_pg
def test_duas_decisoes_concorrentes_so_uma_vale(amb):
    j, r, d = amb.com_decisao()
    with Session(amb.dono) as trava, trava.begin():
        trava.execute(select(Trabalho).where(Trabalho.id == j).with_for_update())
        threads, saidas = _lancar([lambda e=e: amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, e)
                                   for e in ("sim", "não")], barreira=False)
        parados = _esperando_trava(amb.dono, 2)
    _juntar(threads)
    assert parados == 2
    ganhou = [r for r, e in saidas if e is None]
    perdeu = [e for r, e in saidas if e is not None]
    assert len(ganhou) == 1 and len(perdeu) == 1 and isinstance(perdeu[0], T.DecisaoJaUsada)
    assert [e["tipo"] for e in amb.fila.eventos_desde(j)] == ["decisao_registrada"]
    assert amb.linhas(select(TrabalhoDecisao.escolha).where(TrabalhoDecisao.id == d["decisao_id"])) == [
        ganhou[0]["escolha"]]
    acoes = amb.auditoria()
    assert acoes.count(("trabalho_decisoes", "decidir")) == 1 and acoes.count(("trabalho_decisoes", "negado")) == 1


@so_pg
def test_eventos_concorrentes_nao_repetem_nem_pulam_sequencia(amb):
    j, r = amb.reservado()
    chamadas = [lambda i=i: amb.fila.registrar_evento(j, 1, "exec-a", f"passo-{i}", "passo", {"i": i})
                for i in range(8)] + [lambda: amb.fila.registrar_evento(j, 1, "exec-a", "passo-0", "passo", {"i": 0})]
    threads, saidas = _lancar(chamadas)
    _juntar(threads)
    assert [e for _, e in saidas if e] == []
    assert [e["sequencia"] for e in amb.fila.eventos_desde(j)] == list(range(1, 9))
    assert amb.linhas(select(func.count(TrabalhoEvento.id)).where(TrabalhoEvento.trabalho_id == j)) == [8]
    assert amb.fila.consultar_trabalho(j)["ultimo_evento"] == 8


@so_pg
def test_renovacao_e_liberacao_concorrentes_nao_deixam_reserva_dupla(amb):
    """Quem perde a corrida entre renovar e liberar é recusado pela geração; nunca há dois donos."""
    for rodada in range(8):
        j, r = amb.reservado(f"exec-{rodada}")
        amb.relogio.avancar(121)
        amb.varrer()
        threads, saidas = _lancar([
            lambda: amb.fila.reconciliar(j, 1, amb.titular, "liberar", "executor se foi"),
            lambda: amb.fila.reconciliar(j, 1, f"exec-{rodada}", "retomar", "estou vivo"),
        ])
        _juntar(threads)
        erros = [e for _, e in saidas if e]
        assert all(isinstance(e, (T.GeracaoAntiga, T.EstadoInvalido)) for e in erros), erros
        atual = amb.fila.consultar_trabalho(j)
        assert (atual["estado"], atual["geracao"], atual["reservado_por"]) in {
            ("pendente", 2, None), ("reservado", 1, f"exec-{rodada}")}
        amb.fila.cancelar(j, amb.titular, "limpando a rodada")


# ---------------------------------------------------------------- correções da revisão (REVISAO-P3.md, D1 a D4)


# D1: o executor não ocupa as chaves que o próprio contrato grava (entrega, falha, decisão).


@pytest.mark.parametrize("chave,tipo", [("entrega", "entrega"), ("falha", "falha")])
def test_chave_do_executor_nao_bloqueia_entrega_nem_falha(amb, chave, tipo):
    j, r = amb.reservado()
    amb.fila.registrar_evento(j, 1, "exec-a", chave, "passo")  # um passo chamado "entrega" é nome natural
    if tipo == "entrega":
        out = amb.fila.concluir(j, 1, "exec-a", EVIDENCIAS)
    else:
        out = amb.fila.falhar(j, 1, "exec-a", "os testes quebraram")
    assert out["estado"] == ("concluido" if tipo == "entrega" else "falhou")
    assert [(e["chave"], e["tipo"]) for e in amb.fila.eventos_desde(j)] == [(chave, "passo"), (f"sistema/{tipo}", tipo)]
    assert [a["tipo"] for a in amb.fila.avisos_pendentes(amb.titular)] == [tipo]


def test_chave_do_executor_nao_bloqueia_a_resposta_do_titular(amb):
    j, r, d = amb.com_decisao()
    n = d["decisao_id"]
    for chave in (f"decisao-{n}", f"decisao-{n + 1}"):  # a desta decisão e a de uma futura
        amb.fila.registrar_evento(j, 1, "exec-a", chave, "passo")
    out = amb.fila.decidir(n, amb.titular, d["plano_versao_id"], 1, "sim")
    assert (out["estado_trabalho"], out["sequencia"]) == ("reservado", 3)
    assert amb.fila.eventos_desde(j, 2)[0]["chave"] == f"sistema/decisao/{n}"
    d2 = amb.fila.pedir_decisao(j, 1, "exec-a", "E agora?", ["a", "b"])
    assert amb.fila.decidir(d2["decisao_id"], amb.titular, d2["plano_versao_id"], 1, "a")["escolha"] == "a"


def test_executor_nao_usa_o_espaco_de_chaves_do_contrato(amb):
    j, r = amb.reservado()
    # passagem-g e pausa- são gravadas por transferir e aplicar_pausa: ocupadas antes, travariam a passagem e a pausa.
    for chave in ("sistema/entrega", "sistema/falha", "sistema/decisao/1", "x/y", "passagem-g3", "pausa-5"):
        with pytest.raises(T.DadoInvalido):
            amb.fila.registrar_evento(j, 1, "exec-a", chave, "passo")
    assert amb.fila.eventos_desde(j) == []


@pytest.mark.parametrize("chave,tipo", [("entrega", "entrega"), ("falha", "falha"), ("decisao-1", "decisao_registrada"),
                                        ("sistema/passo", "passo")])
def test_banco_amarra_tipo_do_contrato_ao_espaco_de_chaves(amb, chave, tipo):
    """Defesa no banco (CHECK, vale no SQLite e no Postgres): evento do contrato só com chave `sistema/`, e vice-versa."""
    j, r = amb.reservado()
    with pytest.raises(IntegrityError), Session(amb.dono) as s, s.begin():
        s.add(TrabalhoEvento(trabalho_id=j, sequencia=99, chave=chave, tipo=tipo, dados={}, dados_sha256="0" * 64,
                             geracao=1, ator="exec-a"))


# D2: dependência cancelada ou falhada em paralelo não é aceita.


@so_pg
@pytest.mark.parametrize("estado", ["cancelado", "falhou"])
def test_dependencia_encerrada_em_paralelo_e_recusada(amb, estado):
    """Determinístico: outra transação encerra A e não commitou; o pedido que depende de A ESPERA (FOR SHARE) e,
    com o commit, vê A encerrado e recusa. Antes da correção, gravava B dependendo de A (preso para sempre)."""
    plano = amb.plano()
    a = amb.pedido(plano)["id"]
    with amb.dono.connect() as outra:
        transacao = outra.begin()
        outra.execute(text("UPDATE trabalhos SET estado = :e, geracao = geracao + 1 WHERE id = :i"),
                      {"e": estado, "i": a})
        threads, saidas = _lancar([lambda: amb.pedido(plano, "dep-paralela", dependencias=[a])], barreira=False)
        parados = _esperando_trava(amb.dono, 1)
        transacao.commit()
    _juntar(threads)
    assert parados == 1
    assert isinstance(saidas[0][1], T.DependenciaInvalida), saidas[0]
    assert amb.linhas(select(Trabalho.id).where(Trabalho.titular == amb.titular, Trabalho.chave == "dep-paralela")) == []
    assert amb.auditoria().count(("trabalhos", "solicitar")) == 1


@so_pg
def test_dependencia_com_encerramento_desfeito_em_paralelo_e_aceita(amb):
    plano = amb.plano()
    a = amb.pedido(plano)["id"]
    with amb.dono.connect() as outra:
        transacao = outra.begin()
        outra.execute(text("UPDATE trabalhos SET estado = 'cancelado' WHERE id = :i"), {"i": a})
        threads, saidas = _lancar([lambda: amb.pedido(plano, "dep-desfeita", dependencias=[a])], barreira=False)
        parados = _esperando_trava(amb.dono, 1)
        transacao.rollback()
    _juntar(threads)
    assert parados == 1 and saidas[0][1] is None
    assert saidas[0][0]["dependencias"] == [a] and amb.estado(a) == "pendente"


@so_pg
def test_cancelar_e_pedido_dependente_concorrentes_nunca_gravam_dependente_de_cancelado(amb):
    """Com a Fila dos dois lados e largada simultânea: ou o pedido é recusado, ou ele segurou A (FOR SHARE) até gravar
    e o cancelamento de A só foi gravado depois (ordem na auditoria)."""
    plano = amb.plano()
    for rodada in range(10):
        a = amb.pedido(plano, f"base-{rodada}")["id"]
        threads, saidas = _lancar([lambda: amb.pedido(plano, f"filho-{rodada}", dependencias=[a]),
                                   lambda: amb.fila.cancelar(a, amb.titular, "corrida")])
        _juntar(threads)
        (filho, erro_filho), (cancelado, erro_cancelar) = saidas
        assert erro_cancelar is None and cancelado["estado"] == "cancelado"
        if erro_filho is not None:
            assert isinstance(erro_filho, T.DependenciaInvalida), erro_filho
            continue
        with Session(amb.dono) as s:
            acoes = [(x.registro_id, x.acao) for x in s.scalars(select(Auditoria).where(
                Auditoria.id > amb.base_auditoria, Auditoria.ferramenta == T.FERRAMENTA,
                Auditoria.registro_id.in_([a, filho["id"]]), Auditoria.acao.in_(("solicitar", "cancelar"))
            ).order_by(Auditoria.id))]
        assert acoes[-2:] == [(filho["id"], "solicitar"), (a, "cancelar")]


@so_pg
def test_pedidos_concorrentes_com_a_mesma_dependencia_nao_se_bloqueiam(amb):
    plano = amb.plano()
    a = amb.pedido(plano)["id"]
    threads, saidas = _lancar([lambda i=i: amb.pedido(plano, f"irmao-{i}", dependencias=[a]) for i in range(6)])
    _juntar(threads)
    assert [e for _, e in saidas if e] == []
    assert len({r["id"] for r, _ in saidas}) == 6


# D3: pedir_decisao idempotente; decisão aberta descoberta e retomada.


def test_pedir_decisao_repetido_devolve_a_mesma_pergunta(amb):
    j, r, d = amb.com_decisao()
    assert d["repetido"] is False
    de_novo = amb.fila.pedir_decisao(j, 1, "exec-a", "Posso seguir com a opção A?", ["sim", "não"])
    assert (de_novo["decisao_id"], de_novo["repetido"]) == (d["decisao_id"], True)
    with pytest.raises(T.EstadoInvalido):  # outra pergunta (ou outra ordem de opções) segue recusada
        amb.fila.pedir_decisao(j, 1, "exec-a", "Posso seguir com a opção A?", ["não", "sim"])
    assert amb.linhas(select(func.count(TrabalhoDecisao.id)).where(TrabalhoDecisao.trabalho_id == j)) == [1]
    assert amb.auditoria().count(("trabalho_decisoes", "pedir_decisao")) == 1  # a repetição não é mutação
    with pytest.raises(T.ExecutorErrado):
        amb.fila.pedir_decisao(j, 1, "exec-b", "Posso seguir com a opção A?", ["sim", "não"])
    with pytest.raises(T.GeracaoAntiga):
        amb.fila.pedir_decisao(j, 0, "exec-a", "Posso seguir com a opção A?", ["sim", "não"])


@so_pg
def test_pedir_decisao_concorrente_cria_uma_pergunta(amb):
    for rodada in range(8):
        j, r = amb.reservado()
        threads, saidas = _lancar([lambda: amb.fila.pedir_decisao(j, 1, "exec-a", "Seguir?", ["sim", "não"])] * 2)
        _juntar(threads)
        assert [e for _, e in saidas if e] == []
        assert len({x["decisao_id"] for x, _ in saidas}) == 1
        assert sorted(x["repetido"] for x, _ in saidas) == [False, True]
    assert amb.auditoria().count(("trabalho_decisoes", "pedir_decisao")) == 8


def test_decisao_aberta_e_descoberta_pelo_titular_e_so_por_ele(amb):
    j, r, d = amb.com_decisao()
    outro_j, outro_r = amb.reservado()  # outro trabalho do titular, sem pergunta
    de_outro = amb.pedido(amb.plano(titular=amb.outro, aprovado_por=amb.outro))["id"]
    ro = amb.fila.reservar("exec-o", trabalho_id=de_outro)
    amb.fila.pedir_decisao(de_outro, ro["geracao"], "exec-o", "Do outro?", ["a", "b"])
    pendentes = amb.fila.decisoes_pendentes(amb.titular)
    assert [(x["decisao_id"], x["trabalho_id"], x["plano_versao_id"], x["geracao"], x["opcoes"]) for x in pendentes] \
        == [(d["decisao_id"], j, d["plano_versao_id"], 1, ["sim", "não"])]
    assert pendentes[0]["pergunta"] == "Posso seguir com a opção A?"
    assert [x["trabalho_id"] for x in amb.fila.decisoes_pendentes(amb.outro)] == [de_outro]  # isolamento por titular
    with pytest.raises(T.DadoInvalido):
        amb.fila.decisoes_pendentes("não é identidade")
    aberta = amb.fila.consultar_trabalho(j)["decisao_aberta"]
    assert (aberta["decisao_id"], aberta["geracao"]) == (d["decisao_id"], 1)
    assert amb.fila.consultar_trabalho(outro_j)["decisao_aberta"] is None
    x = pendentes[0]
    amb.fila.decidir(x["decisao_id"], amb.titular, x["plano_versao_id"], x["geracao"], "sim")
    assert amb.fila.decisoes_pendentes(amb.titular) == []
    assert amb.fila.consultar_trabalho(j)["decisao_aberta"] is None


def test_decisao_aberta_volta_na_retomada_do_contato_incerto(amb):
    j, r, d = amb.com_decisao()
    amb.relogio.avancar(121)
    assert amb.varrer() == [j]
    volta = amb.fila.reconciliar(j, 1, "exec-a", "retomar", "segue vivo")
    assert volta["estado"] == "aguardando_decisao"
    assert volta["decisao_aberta"]["decisao_id"] == d["decisao_id"]
    # A resposta do pedido tinha se perdido: repetir devolve a mesma pergunta em vez de EstadoInvalido.
    assert amb.fila.pedir_decisao(j, 1, "exec-a", "Posso seguir com a opção A?", ["sim", "não"])["repetido"] is True
    assert amb.fila.decidir(d["decisao_id"], amb.titular, d["plano_versao_id"], 1, "não")["estado_trabalho"] == "reservado"


def test_decisao_invalidada_pela_liberacao_some_da_descoberta(amb):
    j, r, d = amb.com_decisao()
    amb.relogio.avancar(121)
    amb.varrer()
    liberado = amb.fila.reconciliar(j, 1, amb.titular, "liberar", "executor se foi")
    assert liberado["decisao_aberta"] is None
    assert amb.fila.decisoes_pendentes(amb.titular) == []
    assert amb.fila.consultar_trabalho(j)["decisao_aberta"] is None


# D4: entrada fora do JSON estrito ou de tipo errado sai como DadoInvalido, sem gravar nada.


@pytest.mark.parametrize("conteudo", [{"x": float("nan")}, {"x": float("inf")}, {"x": [float("-inf")]},
                                      {"x": "\ud800"}, {1: "chave não texto", "a": 2}])
def test_plano_com_json_nao_estrito_e_dado_invalido(amb, conteudo):
    with pytest.raises(T.DadoInvalido):
        amb.plano(conteudo=conteudo)
    assert amb.linhas(select(PlanoVersao).where(PlanoVersao.titular == amb.titular)) == []
    assert amb.auditoria() == []


@pytest.mark.parametrize("dados", [{"x": float("nan")}, {"x": float("inf")}, {"x": "\udfff"}])
def test_evento_com_json_nao_estrito_e_dado_invalido(amb, dados):
    j, r = amb.reservado()
    with pytest.raises(T.DadoInvalido):
        amb.fila.registrar_evento(j, 1, "exec-a", "passo-1", "passo", dados)
    assert amb.fila.eventos_desde(j) == []


@pytest.mark.parametrize("permissoes", [[["ler_repositorio"]], [{"a": 1}], [1, "ler_repositorio"], [None],
                                        "ler_repositorio", 7])
def test_permissoes_de_tipo_errado_sao_dado_invalido(amb, permissoes):
    with pytest.raises(T.DadoInvalido):
        amb.plano(permissoes=permissoes)
    plano = amb.plano()
    with pytest.raises(T.DadoInvalido):
        amb.pedido(plano, permissoes=permissoes)


@pytest.mark.parametrize("ruim", ["1", None, 0, -1, True, 1.0])
def test_trabalho_id_invalido_e_dado_invalido_em_toda_entrada(amb, ruim):
    j, r = amb.reservado()
    chamadas = [
        lambda: amb.fila.renovar(ruim, 1, "exec-a"),
        lambda: amb.fila.registrar_evento(ruim, 1, "exec-a", "passo-1", "passo"),
        lambda: amb.fila.pedir_decisao(ruim, 1, "exec-a", "Seguir?", ["sim", "não"]),
        lambda: amb.fila.concluir(ruim, 1, "exec-a", EVIDENCIAS),
        lambda: amb.fila.falhar(ruim, 1, "exec-a", "motivo"),
        lambda: amb.fila.cancelar(ruim, amb.titular, "motivo"),
        lambda: amb.fila.reconciliar(ruim, 1, "exec-a", "retomar", "motivo"),
        lambda: amb.fila.eventos_desde(ruim),
        lambda: amb.fila.consultar_trabalho(ruim),
    ]
    for chamada in chamadas:
        with pytest.raises(T.DadoInvalido):
            chamada()
    assert amb.estado(j) == "reservado" and amb.fila.eventos_desde(j) == []


# P4 fica nos testes. O servidor de produção não importa este conector.
class ExecutorSimulado:
    """Um ciclo por chamada, sem processo, rede, modelo ou relógio real."""

    nome = "mac-simulado"

    def __init__(self, amb):
        self.fila = amb.fila
        self.titular = amb.titular

    def ciclo(self):
        reserva = self.fila.reservar(self.nome, titular=self.titular)
        if not reserva:
            return None
        tid = reserva["trabalho_id"]
        self.fila.registrar_evento(tid, reserva["geracao"], self.nome, "iniciado", "simulacao")
        return tid

    def finalizar(self, tid):
        t = self.fila.consultar_trabalho(tid)
        assert t["titular"] == self.titular
        return self.fila.concluir(tid, t["geracao"], self.nome,
                                  [{"tipo": "teste", "referencia": "resultado-ficticio"}])


def conector_simulado(amb, plano):
    from fastmcp import FastMCP

    mcp = FastMCP("simulacao-p4")
    fila = amb.fila

    def conferir(tid):
        t = fila.consultar_trabalho(tid)
        if t["titular"] != amb.titular or t["plano_versao_id"] != plano["id"]:
            raise ValueError("Trabalho fora da simulação")
        return t

    @mcp.tool
    def enfileirar_plano(chave: str, depende_de: int | None = None) -> dict:
        if depende_de is not None:
            conferir(depende_de)
        return amb.pedido(plano, chave, dependencias=[] if depende_de is None else [depende_de])

    @mcp.tool
    def pausar_trabalho(tid: int, geracao: int) -> dict:
        conferir(tid)
        return fila.pedir_decisao(tid, geracao, ExecutorSimulado.nome, "Retomar a simulação?",
                                  ["retomar", "cancelar"])

    @mcp.tool
    def retomar_trabalho(tid: int, decisao: int, geracao: int) -> dict:
        aberta = conferir(tid)["decisao_aberta"]
        if not aberta or aberta["decisao_id"] != decisao:
            raise ValueError("Pausa inválida")
        return fila.decidir(decisao, amb.titular, plano["id"], geracao, "retomar")

    return mcp


async def test_p4_pausa_retomada_e_ramo_independente(amb):
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    executor = ExecutorSimulado(amb)
    async with Client(conector_simulado(amb, amb.plano())) as cliente:
        async def chamar(nome, **dados):
            return (await cliente.call_tool(nome, dados)).data

        a = (await chamar("enfileirar_plano", chave="a"))["id"]
        assert (await chamar("enfileirar_plano", chave="a"))["id"] == a
        assert executor.ciclo() == a
        pausa = await chamar("pausar_trabalho", tid=a, geracao=1)
        with pytest.raises(T.EstadoInvalido):
            executor.finalizar(a)
        b = (await chamar("enfileirar_plano", chave="b", depende_de=a))["id"]
        assert executor.ciclo() is None
        c = (await chamar("enfileirar_plano", chave="c"))["id"]
        assert executor.ciclo() == c
        assert executor.finalizar(c)["estado"] == "concluido"
        assert amb.fila.consultar_trabalho(b)["estado"] == "pendente"
        for _ in range(5):
            amb.relogio.avancar(30)
            amb.fila.renovar(a, 1, executor.nome)
        args = dict(tid=a, decisao=pausa["decisao_id"], geracao=1)
        with pytest.raises(ToolError):
            await chamar("retomar_trabalho", **{**args, "geracao": 2})
        assert (await chamar("retomar_trabalho", **args))["estado_trabalho"] == "reservado"
        with pytest.raises(ToolError):
            await chamar("retomar_trabalho", **args)
        executor.finalizar(a)
        assert executor.ciclo() == b
        executor.finalizar(b)
        assert executor.ciclo() is None
        assert len(amb.fila.avisos_pendentes(amb.titular)) == 3


async def test_p4_recusa_outro_titular(amb):
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    outro = amb.pedido(amb.plano(titular=amb.outro))["id"]
    async with Client(conector_simulado(amb, amb.plano())) as cliente:
        with pytest.raises(ToolError):
            await cliente.call_tool("enfileirar_plano", {"chave": "dep", "depende_de": outro})
        with pytest.raises(ToolError):
            await cliente.call_tool("pausar_trabalho", {"tid": outro, "geracao": 1})
        assert ExecutorSimulado(amb).ciclo() is None


@so_pg
async def test_consultas_mcp_papeis_postgres(amb, monkeypatch):
    """A consulta e a auditoria funcionam com os GRANTs do piloto."""
    from types import SimpleNamespace

    from fastmcp import Client, FastMCP

    from assistente import registro
    from assistente.fila_mcp import PROJETO, registrar_consultas

    app = FastMCP("piloto")
    monkeypatch.setattr(registro, "get_access_token",
                        lambda: SimpleNamespace(claims={"identidade": amb.titular}))
    registrar_consultas(app, amb.fila.bancos, amb.titular)
    amb.projeto = PROJETO
    tid = amb.trabalho()["id"]
    amb.fila.reservar("vm", trabalho_id=tid, titular=amb.titular)
    amb.fila.pedir_decisao(tid, 1, "vm", "Continuar?", ["sim", "não"])
    async with Client(app) as c:
        assert (await c.call_tool("consultar_fila", {})).data["itens"][0]["id"] == tid
        assert (await c.call_tool("consultar_pendencias", {})).data["itens"][0]["trabalho_id"] == tid
        assert (await c.call_tool("consultar_entrega", {"trabalho_id": tid})).data["estado"] == "aguardando_decisao"
        assert (await c.call_tool("consultar_eventos", {"trabalho_id": tid})).data["itens"] == []


@pytest.mark.parametrize("divergente", [False, True])
def test_enfileiramento_mcp_concorrente(amb, divergente):
    from assistente.pedido_fila import Pedido

    def enviar(texto):
        return Pedido(amb.titular, "teste", 1, BASE, texto, ("executar_testes",)).confirmar(amb.fila)

    threads, saidas = _lancar([lambda: enviar("Teste"), lambda: enviar("Outro" if divergente else "Teste")])
    _juntar(threads)
    erros = [erro for _, erro in saidas if erro]
    if divergente:
        assert len(erros) == 1 and isinstance(erros[0], T.ConflitoIdempotencia), erros
    else:
        assert not erros, erros
        assert len({r["id"] for r, _ in saidas}) == 1
        assert sorted(r["repetido"] for r, _ in saidas) == [False, True]
    assert amb.auditoria().count(("trabalhos", "solicitar")) == 1
    assert amb.auditoria().count(("planos_versoes", "aprovar_plano")) == 1


@so_pg
async def test_aprovacao_mcp_com_papeis_e_substituicao(amb, monkeypatch):
    from types import SimpleNamespace

    from fastmcp import Client, FastMCP

    from assistente import registro
    from assistente.enfileiramento import registrar_enfileiramento
    from assistente.fila_mcp import registrar_consultas

    app = FastMCP("piloto")
    monkeypatch.setattr(registro, "get_access_token",
                        lambda: SimpleNamespace(claims={"identidade": amb.titular}))
    registrar_consultas(app, amb.fila.bancos, amb.titular)
    # O cliente e o executor do ensaio precisam usar o mesmo relógio.
    monkeypatch.setattr(T, "_agora_utc", amb.relogio)
    registrar_enfileiramento(app, amb.fila.bancos, amb.titular)

    async def sim(*args):
        return {"aprovar": True}

    dados = {"plano": "teste", "versao": 1, "base_git": BASE, "escopo": "Testar entrega",
             "permissoes": ["ler_repositorio", "escrever_repositorio", "executar_testes"]}
    async with Client(app, elicitation_handler=sim) as c:
        a = (await c.call_tool("enfileirar_plano", dados)).data
        assert (await c.call_tool("enfileirar_plano", dados)).data["id"] == a["id"]
        amb.fila.reservar("vm", trabalho_id=a["id"], titular=amb.titular)
        amb.fila.pedir_decisao(a["id"], 1, "vm", "Continuar?", ["sim", "não"])
        from fastmcp.exceptions import ToolError
        amb.relogio.avancar(121)
        with pytest.raises(ToolError, match="ponto seguro"):
            await c.call_tool("enfileirar_plano", dados | {"versao": 2})
        assert amb.fila.marcar_incertos(amb.titular) == [a["id"]]
        amb.fila.reconciliar(a["id"], 1, "vm", "retomar", "Retorno confirmado no ensaio")
        b = (await c.call_tool("enfileirar_plano", dados | {"versao": 2})).data
        assert (await c.call_tool("consultar_pendencias", {})).data["itens"] == []
        assert [t["estado"] for t in (await c.call_tool("consultar_fila", {})).data["itens"]] == [
            "pendente", "suspenso"]
        assert amb.fila.reservar("vm", titular=amb.titular)["trabalho_id"] == b["id"]
