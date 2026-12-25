"""metas: alvos da semana (Ficha 25) e o tipo `semana` na caixa de saída

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-25

Escrita à mão e revisada (Passo C9). Nenhuma linha existente muda.
- `metas`: uma em vigor por tipo (índice único parcial). Mudar o alvo cria linha nova e marca a anterior como desfeita.
- `notificacoes`: o CHECK do tipo passa a aceitar `semana`. No Postgres, troca o CHECK; no SQLite, que não troca CHECK,
  a tabela é refeita com as mesmas linhas. GRANTs e gatilhos da 0010 e da 0012 ficam como estão.

GRANTs explícitos (Postgres), como na 0005: REVOKE ALL e depois só o necessário.
- assistente_escrita: SELECT e INSERT; UPDATE só de `desfeito`. Nada de DELETE.
- assistente_leitura: só SELECT.

Downgrade não apaga nada (como a 0005 a 0014). Roda em modo --sql. Subir de novo reaproveita a tabela e repete CHECK e
GRANTs.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0015'
down_revision: Union[str, Sequence[str], None] = '0014'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIPOS = "tipo IN ('entrega', 'falha', 'pendencia', 'incerto', 'resumo', 'alerta', 'manha', 'semana')"


def _existe(tabela: str) -> bool:
    if op.get_context().as_sql:
        return False
    return sa.inspect(op.get_bind()).has_table(tabela)


def upgrade() -> None:
    if not _existe("metas"):
        op.create_table(
            "metas",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("criado_em", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("tipo", sa.String(length=20), nullable=False),
            sa.Column("projeto", sa.String(length=120), nullable=True),
            sa.Column("alvo", sa.Numeric(precision=6, scale=2), nullable=True),
            sa.Column("desfeito", sa.Boolean(), server_default="false", nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.CheckConstraint("tipo IN ('horas_projeto', 'treinos_semana', 'sono_medio')", name="ck_metas_tipo"),
            sa.CheckConstraint("(tipo = 'horas_projeto') = (projeto IS NOT NULL)", name="ck_metas_projeto"),
            sa.CheckConstraint("alvo > 0", name="ck_metas_alvo"),
        )
        op.create_index("ix_metas_tipo_em_vigor", "metas", ["tipo"], unique=True,
                        postgresql_where=sa.text("NOT desfeito"), sqlite_where=sa.text("NOT desfeito"))

    if op.get_context().dialect.name == "postgresql":
        op.execute("ALTER TABLE notificacoes DROP CONSTRAINT IF EXISTS ck_notificacoes_tipo")
        op.execute(f"ALTER TABLE notificacoes ADD CONSTRAINT ck_notificacoes_tipo CHECK ({TIPOS})")
        op.execute("REVOKE ALL ON TABLE metas FROM assistente_escrita, assistente_leitura")
        op.execute("REVOKE ALL ON SEQUENCE metas_id_seq FROM assistente_escrita, assistente_leitura")
        op.execute("GRANT SELECT, INSERT ON TABLE metas TO assistente_escrita")
        op.execute("GRANT UPDATE (desfeito) ON TABLE metas TO assistente_escrita")
        op.execute("GRANT USAGE, SELECT ON SEQUENCE metas_id_seq TO assistente_escrita")
        op.execute("GRANT SELECT ON TABLE metas TO assistente_leitura")
    else:
        with op.batch_alter_table("notificacoes", copy_from=_notificacoes(), recreate="always"):
            pass


def _notificacoes() -> sa.Table:
    """A tabela como está na 0014, com o CHECK novo (o SQLite refaz a tabela a partir daqui)."""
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


def downgrade() -> None:
    # De propósito, nada: apagar a tabela apagaria as metas, e o CHECK antigo recusaria os avisos já gravados.
    pass
