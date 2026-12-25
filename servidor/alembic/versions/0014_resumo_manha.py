"""notificacoes: o tipo `manha` (resumo da manhã, Ficha 13)

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-25

Escrita à mão e revisada (Passo C8). Só o CHECK do tipo muda; nenhuma linha muda. No Postgres, troca o CHECK; no SQLite,
que não troca CHECK, a tabela é refeita com as mesmas linhas. GRANTs e gatilhos da 0010 e da 0012 ficam como estão.

Downgrade não apaga nada (como a 0005 a 0013): o CHECK antigo recusaria os resumos já gravados. Roda em modo --sql.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0014'
down_revision: Union[str, Sequence[str], None] = '0013'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TIPOS = "tipo IN ('entrega', 'falha', 'pendencia', 'incerto', 'resumo', 'alerta', 'manha')"


def upgrade() -> None:
    if op.get_context().dialect.name == "postgresql":
        op.execute("ALTER TABLE notificacoes DROP CONSTRAINT IF EXISTS ck_notificacoes_tipo")
        op.execute(f"ALTER TABLE notificacoes ADD CONSTRAINT ck_notificacoes_tipo CHECK ({TIPOS})")
    else:
        with op.batch_alter_table("notificacoes", copy_from=_notificacoes(), recreate="always"):
            pass


def _notificacoes() -> sa.Table:
    """A tabela como está na 0012, com o CHECK novo (o SQLite refaz a tabela a partir daqui)."""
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
    # De propósito, nada.
    pass
