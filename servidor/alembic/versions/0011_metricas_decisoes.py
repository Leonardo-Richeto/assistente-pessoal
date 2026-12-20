"""metricas_decisoes: contagem de decisões dispensáveis e necessárias por entrega (D32, 2026-12-19)

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-20

Escrita à mão e revisada. Aditiva: adiciona duas colunas a `metricas_entregas`, INTEGER NOT NULL DEFAULT 0 com
CHECK >= 0. Só adiciona se a coluna não existir. Nenhuma linha muda de valor além do padrão 0.
- `decisoes_dispensaveis`: decisões que chegaram ao Leonardo sem precisar (contam contra a meta do 8.5).
- `decisoes_necessarias`: decisões que precisavam chegar a ele (só registradas).

GRANTs: nenhum novo. Os da 0010 são em nível de tabela (INSERT e SELECT para assistente_escrita, SELECT para
assistente_leitura) e cobrem colunas novas; a tabela não tem GRANT por coluna. O gatilho de imutabilidade da 0010
vale para UPDATE e DELETE de linha e não bloqueia o ALTER TABLE.

Downgrade não apaga nada (como a 0005 a 0010). Roda em modo --sql.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0011'
down_revision: Union[str, Sequence[str], None] = '0010'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUNAS = ("decisoes_dispensaveis", "decisoes_necessarias")


def _existe(tabela: str, coluna: str) -> bool:
    if op.get_context().as_sql:
        return False
    insp = sa.inspect(op.get_bind())
    return insp.has_table(tabela) and coluna in {c["name"] for c in insp.get_columns(tabela)}


def upgrade() -> None:
    for coluna in COLUNAS:
        if not _existe("metricas_entregas", coluna):
            op.execute(f"ALTER TABLE metricas_entregas ADD COLUMN {coluna} INTEGER NOT NULL DEFAULT 0 "
                       f"CONSTRAINT ck_metricas_entregas_{coluna} CHECK ({coluna} >= 0)")


def downgrade() -> None:
    # De propósito, nada: apagar as colunas apagaria as contagens de decisão já medidas.
    pass
