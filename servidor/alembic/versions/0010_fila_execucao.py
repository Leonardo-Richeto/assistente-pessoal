"""fila_execucao: passagem de reserva, pausas, sessões, artefatos, caixa de saída e métricas (noite de 18/12/2026)

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-18

Escrita à mão e revisada. Aditiva: cria seis tabelas novas; nenhuma tabela existente muda (nem coluna, nem CHECK,
nem gatilho da 0009). Nada aqui liga executor, porta, envio de aviso ou ferramenta MCP: tudo segue desligado por
configuração.
- `trabalho_passagens`: troca segura de reserva entre máquinas; uma aberta por trabalho (índice único parcial).
- `trabalho_pausas`: pausa pedida pelo titular, aplicada no ponto seguro; uma ativa por trabalho.
- `trabalho_sessoes`: sessão do Claude Code ligada ao trabalho e à geração. Só INSERT.
- `trabalho_artefatos`: hash e metadados do artefato privado de cada unidade. Só INSERT.
- `notificacoes`: caixa de saída transacional, deduplicada pela chave; estado pendente → enviada | falhou.
- `metricas_entregas`: medidas de entrega, com `origem` sintetica | medida. Só INSERT.

GRANTs explícitos (Postgres), como na 0009: primeiro REVOKE ALL (os privilégios padrão do 01-papeis.sh dariam UPDATE
e DELETE), depois só o necessário.
- assistente_escrita: SELECT e INSERT em todas; UPDATE só das colunas de estado de `trabalho_passagens`,
  `trabalho_pausas` e `notificacoes`. USAGE e SELECT nas sequências. Nada de DELETE.
- assistente_leitura: só SELECT.

Gatilhos (Postgres), valem também para o dono do banco: nada é apagado nem truncado; sessões, artefatos e métricas
não mudam; passagem e pausa encerradas não mudam e não trocam a identidade; notificação enviada ou falha não muda,
não troca a identidade e não desce as tentativas.

Downgrade não apaga nada (como a 0005 a 0009). Roda em modo --sql. Subir de novo reaproveita as tabelas e repete GRANTs
e gatilhos.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0010'
down_revision: Union[str, Sequence[str], None] = '0009'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABELAS = ("trabalho_passagens", "trabalho_pausas", "trabalho_sessoes", "trabalho_artefatos", "notificacoes",
           "metricas_entregas")
IMUTAVEIS = ("trabalho_sessoes", "trabalho_artefatos", "metricas_entregas")
COLUNAS_DE_ESTADO = {
    "trabalho_passagens": "estado, aceita_em, geracao_destino, encerrada_por",
    "trabalho_pausas": "estado, decisao_id, aplicada_em, encerrada_em, desfecho",
    "notificacoes": "estado, tentativas, proxima_em, enviada_em, ultimo_erro",
}


def _em(coluna: str, valores: tuple[str, ...]) -> str:
    return f"{coluna} IN ({', '.join(repr(v) for v in valores)})"


def _existe(tabela: str) -> bool:
    if op.get_context().as_sql:
        return False
    return sa.inspect(op.get_bind()).has_table(tabela)


def _id() -> sa.Column:
    return sa.Column("id", sa.Integer(), nullable=False)


def _criado_em() -> sa.Column:
    return sa.Column("criado_em", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _trabalho() -> sa.Column:
    return sa.Column("trabalho_id", sa.Integer(), nullable=False)


def upgrade() -> None:
    if not _existe("trabalho_passagens"):
        op.create_table(
            "trabalho_passagens", _id(), _criado_em(), _trabalho(),
            sa.Column("origem", sa.String(length=80), nullable=False),
            sa.Column("destino", sa.String(length=80), nullable=False),
            sa.Column("geracao_origem", sa.Integer(), nullable=False),
            sa.Column("artefato_sha256", sa.String(length=64), nullable=False),
            sa.Column("estado", sa.String(length=20), server_default="aberta", nullable=False),
            sa.Column("aceita_em", sa.DateTime(timezone=True), nullable=True),
            sa.Column("geracao_destino", sa.Integer(), nullable=True),
            sa.Column("encerrada_por", sa.String(length=80), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["trabalho_id"], ["trabalhos.id"]),
            sa.CheckConstraint(_em("estado", ("aberta", "aceita", "cancelada")), name="ck_trabalho_passagens_estado"),
            sa.CheckConstraint("origem <> destino", name="ck_trabalho_passagens_destino"),
        )
        op.create_index("ix_trabalho_passagens_aberta", "trabalho_passagens", ["trabalho_id"], unique=True,
                        postgresql_where=sa.text("estado = 'aberta'"), sqlite_where=sa.text("estado = 'aberta'"))

    if not _existe("trabalho_pausas"):
        op.create_table(
            "trabalho_pausas", _id(), _criado_em(), _trabalho(),
            sa.Column("titular", sa.String(length=80), nullable=False),
            sa.Column("estado", sa.String(length=20), server_default="pedida", nullable=False),
            sa.Column("geracao_pedido", sa.Integer(), nullable=False),
            sa.Column("decisao_id", sa.Integer(), nullable=True),
            sa.Column("aplicada_em", sa.DateTime(timezone=True), nullable=True),
            sa.Column("encerrada_em", sa.DateTime(timezone=True), nullable=True),
            sa.Column("desfecho", sa.String(length=20), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["trabalho_id"], ["trabalhos.id"]),
            sa.ForeignKeyConstraint(["decisao_id"], ["trabalho_decisoes.id"]),
            sa.CheckConstraint(_em("estado", ("pedida", "aplicada", "encerrada")), name="ck_trabalho_pausas_estado"),
        )
        op.create_index("ix_trabalho_pausas_ativa", "trabalho_pausas", ["trabalho_id"], unique=True,
                        postgresql_where=sa.text("estado IN ('pedida', 'aplicada')"),
                        sqlite_where=sa.text("estado IN ('pedida', 'aplicada')"))

    if not _existe("trabalho_sessoes"):
        op.create_table(
            "trabalho_sessoes", _id(), _criado_em(), _trabalho(),
            sa.Column("geracao", sa.Integer(), nullable=False),
            sa.Column("maquina", sa.String(length=80), nullable=False),
            sa.Column("sessao", sa.String(length=80), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["trabalho_id"], ["trabalhos.id"]),
            sa.UniqueConstraint("trabalho_id", "sessao", name="uq_trabalho_sessoes_sessao"),
        )

    if not _existe("trabalho_artefatos"):
        op.create_table(
            "trabalho_artefatos", _id(), _criado_em(), _trabalho(),
            sa.Column("geracao", sa.Integer(), nullable=False),
            sa.Column("maquina", sa.String(length=80), nullable=False),
            sa.Column("direcao", sa.String(length=10), nullable=False),
            sa.Column("sha256", sa.String(length=64), nullable=False),
            sa.Column("tamanho", sa.Integer(), nullable=False),
            sa.Column("base_git", sa.String(length=64), nullable=False),
            sa.Column("arvore", sa.String(length=64), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["trabalho_id"], ["trabalhos.id"]),
            sa.UniqueConstraint("trabalho_id", "sha256", name="uq_trabalho_artefatos_sha"),
            sa.CheckConstraint(_em("direcao", ("ida", "volta")), name="ck_trabalho_artefatos_direcao"),
            sa.CheckConstraint("tamanho > 0", name="ck_trabalho_artefatos_tamanho"),
        )

    if not _existe("notificacoes"):
        op.create_table(
            "notificacoes", _id(), _criado_em(),
            sa.Column("titular", sa.String(length=80), nullable=False),
            sa.Column("chave", sa.String(length=120), nullable=False),
            sa.Column("tipo", sa.String(length=20), nullable=False),
            sa.Column("trabalho_id", sa.Integer(), nullable=True),
            sa.Column("conteudo", sa.JSON(), nullable=False),
            sa.Column("estado", sa.String(length=20), server_default="pendente", nullable=False),
            sa.Column("tentativas", sa.Integer(), server_default="0", nullable=False),
            sa.Column("proxima_em", sa.DateTime(timezone=True), nullable=False),
            sa.Column("enviada_em", sa.DateTime(timezone=True), nullable=True),
            sa.Column("ultimo_erro", sa.String(length=120), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["trabalho_id"], ["trabalhos.id"]),
            sa.UniqueConstraint("chave", name="uq_notificacoes_chave"),
            sa.CheckConstraint(_em("tipo", ("entrega", "falha", "pendencia", "incerto", "resumo")),
                               name="ck_notificacoes_tipo"),
            sa.CheckConstraint(_em("estado", ("pendente", "enviada", "falhou")), name="ck_notificacoes_estado"),
            sa.CheckConstraint("tentativas >= 0", name="ck_notificacoes_tentativas"),
        )
        op.create_index("ix_notificacoes_titular", "notificacoes", ["titular"])
        op.create_index("ix_notificacoes_fila", "notificacoes", ["proxima_em"],
                        postgresql_where=sa.text("estado = 'pendente'"), sqlite_where=sa.text("estado = 'pendente'"))

    if not _existe("metricas_entregas"):
        op.create_table(
            "metricas_entregas", _id(), _criado_em(),
            sa.Column("origem", sa.String(length=20), nullable=False),
            sa.Column("grupo", sa.String(length=20), nullable=False),
            sa.Column("lote", sa.String(length=80), nullable=False),
            sa.Column("entrega", sa.String(length=80), nullable=False),
            sa.Column("trabalho_id", sa.Integer(), nullable=True),
            sa.Column("tempo_humano_min", sa.Float(), nullable=False),
            sa.Column("custo_centavos", sa.Integer(), nullable=False),
            sa.Column("interrupcoes", sa.Integer(), nullable=False),
            sa.Column("retrabalho", sa.Integer(), nullable=False),
            sa.Column("defeitos", sa.Integer(), nullable=False),
            sa.Column("saude", sa.Integer(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("lote", "entrega", name="uq_metricas_entregas_entrega"),
            sa.CheckConstraint(_em("origem", ("sintetica", "medida")), name="ck_metricas_entregas_origem"),
            sa.CheckConstraint(_em("grupo", ("linha_de_base", "piloto")), name="ck_metricas_entregas_grupo"),
            sa.CheckConstraint("tempo_humano_min >= 0 AND custo_centavos >= 0 AND interrupcoes >= 0 AND "
                               "retrabalho >= 0 AND defeitos >= 0 AND saude BETWEEN 0 AND 100",
                               name="ck_metricas_entregas_valores"),
        )

    if op.get_context().dialect.name == "postgresql":
        _grants()
        _gatilhos()


def _grants() -> None:
    for tabela in TABELAS:
        op.execute(f"REVOKE ALL ON TABLE {tabela} FROM assistente_escrita, assistente_leitura")
        op.execute(f"GRANT SELECT, INSERT ON TABLE {tabela} TO assistente_escrita")
        op.execute(f"GRANT SELECT ON TABLE {tabela} TO assistente_leitura")
        op.execute(f"REVOKE ALL ON SEQUENCE {tabela}_id_seq FROM assistente_escrita, assistente_leitura")
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {tabela}_id_seq TO assistente_escrita")
    for tabela, colunas in COLUNAS_DE_ESTADO.items():
        op.execute(f"GRANT UPDATE ({colunas}) ON TABLE {tabela} TO assistente_escrita")


def _gatilhos() -> None:
    erro = "USING ERRCODE = 'restrict_violation'"
    op.execute(f"""
CREATE OR REPLACE FUNCTION p10_guardar_passagem() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.estado <> 'aberta' THEN
        RAISE EXCEPTION 'passagem %: já está % e não muda mais', OLD.id, OLD.estado {erro};
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.trabalho_id IS DISTINCT FROM OLD.trabalho_id
       OR NEW.origem IS DISTINCT FROM OLD.origem OR NEW.destino IS DISTINCT FROM OLD.destino
       OR NEW.geracao_origem IS DISTINCT FROM OLD.geracao_origem
       OR NEW.artefato_sha256 IS DISTINCT FROM OLD.artefato_sha256 OR NEW.criado_em IS DISTINCT FROM OLD.criado_em THEN
        RAISE EXCEPTION 'passagem %: a identidade não muda', OLD.id {erro};
    END IF;
    RETURN NEW;
END $$""")
    op.execute(f"""
CREATE OR REPLACE FUNCTION p10_guardar_pausa() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.estado = 'encerrada' THEN
        RAISE EXCEPTION 'pausa %: encerrada, não muda mais', OLD.id {erro};
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.trabalho_id IS DISTINCT FROM OLD.trabalho_id
       OR NEW.titular IS DISTINCT FROM OLD.titular OR NEW.geracao_pedido IS DISTINCT FROM OLD.geracao_pedido
       OR NEW.criado_em IS DISTINCT FROM OLD.criado_em THEN
        RAISE EXCEPTION 'pausa %: a identidade não muda', OLD.id {erro};
    END IF;
    RETURN NEW;
END $$""")
    op.execute(f"""
CREATE OR REPLACE FUNCTION p10_guardar_notificacao() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.estado <> 'pendente' THEN
        RAISE EXCEPTION 'notificação %: já está % e não muda mais', OLD.id, OLD.estado {erro};
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.titular IS DISTINCT FROM OLD.titular
       OR NEW.chave IS DISTINCT FROM OLD.chave OR NEW.tipo IS DISTINCT FROM OLD.tipo
       OR NEW.trabalho_id IS DISTINCT FROM OLD.trabalho_id OR NEW.criado_em IS DISTINCT FROM OLD.criado_em
       OR NEW.conteudo::text IS DISTINCT FROM OLD.conteudo::text THEN
        RAISE EXCEPTION 'notificação %: a identidade não muda', OLD.id {erro};
    END IF;
    IF NEW.tentativas < OLD.tentativas THEN
        RAISE EXCEPTION 'notificação %: as tentativas não descem', OLD.id {erro};
    END IF;
    RETURN NEW;
END $$""")

    def gatilho(tabela: str, nome: str, quando: str, funcao: str, por_linha: bool = True) -> None:
        op.execute(f"DROP TRIGGER IF EXISTS {nome} ON {tabela}")
        op.execute(f"CREATE TRIGGER {nome} BEFORE {quando} ON {tabela} "
                   f"FOR EACH {'ROW' if por_linha else 'STATEMENT'} EXECUTE FUNCTION {funcao}()")

    # p3_recusar_apagar e p3_recusar_alterar vêm da 0009 (CREATE OR REPLACE lá; aqui só reutiliza).
    for tabela in TABELAS:
        gatilho(tabela, f"{tabela}_nao_apagar", "DELETE", "p3_recusar_apagar")
        gatilho(tabela, f"{tabela}_nao_truncar", "TRUNCATE", "p3_recusar_apagar", por_linha=False)
    for tabela in IMUTAVEIS:
        gatilho(tabela, f"{tabela}_imutavel", "UPDATE", "p3_recusar_alterar")
    gatilho("trabalho_passagens", "trabalho_passagens_guardar", "UPDATE", "p10_guardar_passagem")
    gatilho("trabalho_pausas", "trabalho_pausas_guardar", "UPDATE", "p10_guardar_pausa")
    gatilho("notificacoes", "notificacoes_guardar", "UPDATE", "p10_guardar_notificacao")


def downgrade() -> None:
    # De propósito, nada: apagar as tabelas apagaria passagens, pausas, sessões, artefatos e avisos.
    pass
