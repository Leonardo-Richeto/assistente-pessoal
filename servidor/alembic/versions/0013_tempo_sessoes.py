"""sessoes: tempo ativo e tokens por modelo

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-25

Escrita à mão e revisada (Passo C6). Aditiva: só ADD COLUMN, nulas e sem padrão; nenhuma linha muda.
- `ativo_min`: minutos ativos (só intervalos de até 15 min entre eventos).
- `tokens`: {modelo: {entrada, saida, cache_leitura, cache_escrita}}.
Nulo = sem medida: sessão gravada antes, ou por hook ainda na versão 2 do resumo.

GRANTs explícitos (Postgres), os mesmos da 0006, repetidos: o privilégio de tabela vale para as colunas novas.
- assistente_escrita: SELECT e INSERT na tabela; USAGE e SELECT na sequência. Nada de UPDATE nem DELETE.
- assistente_leitura: só SELECT na tabela.

Downgrade não apaga nada (como a 0005 a 0012): as colunas ficam, sem uso pelo código da 0012. Roda em modo --sql.
Subir de novo reaproveita as colunas e repete os GRANTs.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0013'
down_revision: Union[str, Sequence[str], None] = '0012'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABELA = "sessoes"


def _colunas() -> set[str]:
    if op.get_context().as_sql:  # modo --sql (offline): não há banco para olhar
        return set()
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABELA)}


def upgrade() -> None:
    existentes = _colunas()
    for coluna in (sa.Column("ativo_min", sa.Integer(), nullable=True), sa.Column("tokens", sa.JSON(), nullable=True)):
        if coluna.name not in existentes:
            op.add_column(TABELA, coluna)

    if op.get_context().dialect.name == "postgresql":
        op.execute(f"REVOKE ALL ON TABLE {TABELA} FROM assistente_escrita, assistente_leitura")
        op.execute(f"REVOKE ALL ON SEQUENCE {TABELA}_id_seq FROM assistente_escrita, assistente_leitura")
        op.execute(f"GRANT SELECT, INSERT ON TABLE {TABELA} TO assistente_escrita")
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {TABELA}_id_seq TO assistente_escrita")
        op.execute(f"GRANT SELECT ON TABLE {TABELA} TO assistente_leitura")


def downgrade() -> None:
    # De propósito, nada: apagar as colunas apagaria a medida das sessões.
    pass
