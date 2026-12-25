"""alertas: avisos gerais da casa (Ficha 25) e o tipo `alerta` na caixa de saída

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-25

Escrita à mão e revisada. Nenhuma linha existente muda.
- `alertas`: um problema aberto por `chave` (índice único parcial). Reabrir depois de resolvido cria linha nova.
- `notificacoes`: o CHECK do tipo passa a aceitar `alerta`. No Postgres, troca o CHECK; no SQLite, que não troca CHECK,
  a tabela é refeita com as mesmas linhas.
- `p10_guardar_notificacao` (0010): passa a aceitar só mais uma mudança, `falhou` -> `pendente` em notificação de alerta.
  O resto continua: identidade fixa, tentativas não descem, enviada não muda.

GRANTs explícitos (Postgres), como na 0010: REVOKE ALL e depois só o necessário.
- assistente_escrita: SELECT e INSERT; UPDATE só de `visto_em`, `resolvido_em` e `dados`. Nada de DELETE.
- assistente_leitura: só SELECT.

Gatilhos (Postgres), valem também para o dono do banco: alerta não é apagado nem truncado, resolvido não muda e a
identidade não muda.

Downgrade não apaga nada (como a 0005 a 0011). Roda em modo --sql. Subir de novo reaproveita a tabela e repete CHECK,
GRANTs e gatilhos.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0012'
down_revision: Union[str, Sequence[str], None] = '0011'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIPOS = "tipo IN ('entrega', 'falha', 'pendencia', 'incerto', 'resumo', 'alerta')"


def _existe(tabela: str) -> bool:
    if op.get_context().as_sql:
        return False
    return sa.inspect(op.get_bind()).has_table(tabela)


def upgrade() -> None:
    if not _existe("alertas"):
        op.create_table(
            "alertas",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("origem", sa.String(length=30), nullable=False),
            sa.Column("chave", sa.String(length=120), nullable=False),
            sa.Column("gravidade", sa.String(length=10), nullable=False),
            sa.Column("tipo", sa.String(length=40), nullable=False),
            sa.Column("dados", sa.JSON(), nullable=False),
            sa.Column("aberto_em", sa.DateTime(timezone=True), nullable=False),
            sa.Column("visto_em", sa.DateTime(timezone=True), nullable=False),
            sa.Column("resolvido_em", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.CheckConstraint("gravidade IN ('aviso', 'critico')", name="ck_alertas_gravidade"),
        )
        op.create_index("ix_alertas_chave_aberta", "alertas", ["chave"], unique=True,
                        postgresql_where=sa.text("resolvido_em IS NULL"),
                        sqlite_where=sa.text("resolvido_em IS NULL"))

    if op.get_context().dialect.name == "postgresql":
        op.execute("ALTER TABLE notificacoes DROP CONSTRAINT IF EXISTS ck_notificacoes_tipo")
        op.execute(f"ALTER TABLE notificacoes ADD CONSTRAINT ck_notificacoes_tipo CHECK ({TIPOS})")
        _grants()
        _gatilhos()
    else:
        with op.batch_alter_table("notificacoes", copy_from=_notificacoes(), recreate="always"):
            pass


def _notificacoes() -> sa.Table:
    """A tabela da 0010 com o CHECK novo (o SQLite refaz a tabela a partir daqui)."""
    pendente = sa.text("estado = 'pendente'")
    return sa.Table(
        "notificacoes", sa.MetaData(),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("criado_em", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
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
        sa.CheckConstraint(TIPOS, name="ck_notificacoes_tipo"),
        sa.CheckConstraint("estado IN ('pendente', 'enviada', 'falhou')", name="ck_notificacoes_estado"),
        sa.CheckConstraint("tentativas >= 0", name="ck_notificacoes_tentativas"),
        sa.Index("ix_notificacoes_titular", "titular"),
        sa.Index("ix_notificacoes_fila", "proxima_em", postgresql_where=pendente, sqlite_where=pendente),
    )


def _grants() -> None:
    op.execute("REVOKE ALL ON TABLE alertas FROM assistente_escrita, assistente_leitura")
    op.execute("GRANT SELECT, INSERT ON TABLE alertas TO assistente_escrita")
    op.execute("GRANT UPDATE (visto_em, resolvido_em, dados) ON TABLE alertas TO assistente_escrita")
    op.execute("GRANT SELECT ON TABLE alertas TO assistente_leitura")
    op.execute("REVOKE ALL ON SEQUENCE alertas_id_seq FROM assistente_escrita, assistente_leitura")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE alertas_id_seq TO assistente_escrita")


def _gatilhos() -> None:
    erro = "USING ERRCODE = 'restrict_violation'"
    op.execute(f"""
CREATE OR REPLACE FUNCTION p12_guardar_alerta() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.resolvido_em IS NOT NULL THEN
        RAISE EXCEPTION 'alerta %: já resolvido, não muda mais', OLD.id {erro};
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.origem IS DISTINCT FROM OLD.origem
       OR NEW.chave IS DISTINCT FROM OLD.chave OR NEW.gravidade IS DISTINCT FROM OLD.gravidade
       OR NEW.tipo IS DISTINCT FROM OLD.tipo OR NEW.aberto_em IS DISTINCT FROM OLD.aberto_em THEN
        RAISE EXCEPTION 'alerta %: a identidade não muda', OLD.id {erro};
    END IF;
    RETURN NEW;
END $$""")
    # A mesma função da 0010, com uma exceção: o aviso de alerta que esgotou as tentativas pode voltar à fila.
    op.execute(f"""
CREATE OR REPLACE FUNCTION p10_guardar_notificacao() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.estado <> 'pendente'
       AND NOT (OLD.tipo = 'alerta' AND OLD.estado = 'falhou' AND NEW.estado = 'pendente') THEN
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
    # p3_recusar_apagar vem da 0009.
    for nome, quando, funcao, alvo in (
            ("alertas_nao_apagar", "DELETE", "p3_recusar_apagar", "ROW"),
            ("alertas_nao_truncar", "TRUNCATE", "p3_recusar_apagar", "STATEMENT"),
            ("alertas_guardar", "UPDATE", "p12_guardar_alerta", "ROW")):
        op.execute(f"DROP TRIGGER IF EXISTS {nome} ON alertas")
        op.execute(f"CREATE TRIGGER {nome} BEFORE {quando} ON alertas FOR EACH {alvo} EXECUTE FUNCTION {funcao}()")


def downgrade() -> None:
    # De propósito, nada: apagar a tabela apagaria os alertas, e o CHECK antigo recusaria os avisos já gravados.
    pass
