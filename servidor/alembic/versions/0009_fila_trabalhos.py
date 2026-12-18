"""fila_trabalhos: fila transacional e contrato de retomada para um futuro executor (P3)

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-18

Escrita à mão e revisada (P3). Aditiva: cria seis tabelas; nenhuma tabela existente muda. Nada aqui liga executor,
endpoint, MCP nem envio de aviso.
- `planos_versoes`: versão aprovada de plano (titular, projeto, base Git, permissões, hash). Imutável.
- `trabalhos`: pedido na fila (chave idempotente por titular, prioridade, estado, geração da reserva, contato).
- `trabalho_dependencias`: só para um id MENOR (o trabalho novo depende de quem já existe): sem ciclo por construção.
- `trabalho_eventos`: eventos confirmados, únicos por (trabalho, sequência) e por (trabalho, chave). Só INSERT.
  CHECK: evento do contrato (entrega, falha, decisão) só com chave `sistema/...`, e vice-versa.
- `trabalho_decisoes`: pergunta de uso único ao titular; uma aberta por trabalho (índice único parcial).
- `trabalho_avisos`: aviso pendente gravado junto do encerramento. Nada o envia; o estado só aceita `pendente`.

GRANTs explícitos (Postgres). Os privilégios padrão do 01-papeis.sh dariam UPDATE e DELETE ao usuário de escrita:
- assistente_escrita: SELECT e INSERT em todas; UPDATE só das colunas de estado em `trabalhos` (nunca titular, projeto,
  plano, chave, prioridade nem permissões) e em `trabalho_decisoes` (estado, escolha, decidida_por, decidida_em).
  USAGE e SELECT nas sequências. Nada de DELETE.
- assistente_leitura: só SELECT.

Gatilhos (Postgres), valem também para o dono do banco: nada é apagado nem truncado; `planos_versoes`,
`trabalho_dependencias`, `trabalho_eventos` e `trabalho_avisos` não mudam depois de gravados; `trabalhos` não muda
depois de encerrado, não troca as colunas de identidade e não desce `geracao` nem `ultimo_evento`; a decisão só sai de
`pendente` uma vez (uso único). No SQLite (testes de modelo) não há gatilho nem GRANT.

Downgrade não apaga nada (como a 0005 a 0008): tabelas, dados, GRANTs e gatilhos ficam, sem uso pelo código da 0008.
Como não olha o banco, roda também em modo --sql. Subir de novo reaproveita as tabelas que ficaram e repete GRANTs e
gatilhos.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0009'
down_revision: Union[str, Sequence[str], None] = '0008'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABELAS = ("planos_versoes", "trabalhos", "trabalho_dependencias", "trabalho_eventos", "trabalho_decisoes",
           "trabalho_avisos")
# Tabelas com sequência de id (trabalho_dependencias tem chave composta, sem sequência).
COM_SEQUENCIA = tuple(t for t in TABELAS if t != "trabalho_dependencias")
ESTADOS_TRABALHO = ("pendente", "reservado", "aguardando_decisao", "incerto", "concluido", "falhou", "cancelado")
ESTADOS_DECISAO = ("pendente", "decidida", "invalidada")
TIPOS_EVENTO_DO_SISTEMA = ("decisao_registrada", "entrega", "falha")


def _em(coluna: str, valores: tuple[str, ...]) -> str:
    return f"{coluna} IN ({', '.join(repr(v) for v in valores)})"


def _existe(tabela: str) -> bool:
    if op.get_context().as_sql:  # modo --sql (offline): não há banco para olhar
        return False
    return sa.inspect(op.get_bind()).has_table(tabela)


def _criado_em() -> sa.Column:
    return sa.Column("criado_em", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    if not _existe("planos_versoes"):
        op.create_table(
            "planos_versoes",
            sa.Column("id", sa.Integer(), nullable=False),
            _criado_em(),
            sa.Column("titular", sa.String(length=80), nullable=False),
            sa.Column("projeto", sa.String(length=120), nullable=False),
            sa.Column("plano", sa.String(length=80), nullable=False),
            sa.Column("versao", sa.Integer(), nullable=False),
            sa.Column("base_git", sa.String(length=64), nullable=False),
            sa.Column("permissoes", sa.JSON(), nullable=False),
            sa.Column("conteudo", sa.JSON(), nullable=False),
            sa.Column("sha256", sa.String(length=64), nullable=False),
            sa.Column("aprovado_por", sa.String(length=80), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("titular", "projeto", "plano", "versao", name="uq_planos_versoes_versao"),
            sa.CheckConstraint("versao >= 1", name="ck_planos_versoes_versao"),
            sa.CheckConstraint("aprovado_por = titular", name="ck_planos_versoes_aprovado_pelo_titular"),
        )

    if not _existe("trabalhos"):
        op.create_table(
            "trabalhos",
            sa.Column("id", sa.Integer(), nullable=False),
            _criado_em(),
            sa.Column("atualizado_em", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("titular", sa.String(length=80), nullable=False),
            sa.Column("projeto", sa.String(length=120), nullable=False),
            sa.Column("plano_versao_id", sa.Integer(), nullable=False),
            sa.Column("chave", sa.String(length=80), nullable=False),
            sa.Column("pedido_sha256", sa.String(length=64), nullable=False),
            sa.Column("prioridade", sa.Integer(), server_default="0", nullable=False),
            sa.Column("permissoes", sa.JSON(), nullable=False),
            sa.Column("estado", sa.String(length=20), server_default="pendente", nullable=False),
            sa.Column("geracao", sa.Integer(), server_default="0", nullable=False),
            sa.Column("reservado_por", sa.String(length=80), nullable=True),
            sa.Column("reservado_em", sa.DateTime(timezone=True), nullable=True),
            sa.Column("contato_em", sa.DateTime(timezone=True), nullable=True),
            sa.Column("incerto_em", sa.DateTime(timezone=True), nullable=True),
            sa.Column("ultimo_evento", sa.Integer(), server_default="0", nullable=False),
            sa.Column("encerrado_em", sa.DateTime(timezone=True), nullable=True),
            sa.Column("motivo", sa.String(length=300), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["plano_versao_id"], ["planos_versoes.id"]),
            sa.UniqueConstraint("titular", "chave", name="uq_trabalhos_titular_chave"),
            sa.CheckConstraint(_em("estado", ESTADOS_TRABALHO), name="ck_trabalhos_estado"),
            sa.CheckConstraint("prioridade BETWEEN 0 AND 100", name="ck_trabalhos_prioridade"),
            sa.CheckConstraint("geracao >= 0", name="ck_trabalhos_geracao"),
        )
        op.create_index("ix_trabalhos_plano_versao_id", "trabalhos", ["plano_versao_id"])
        op.create_index("ix_trabalhos_fila", "trabalhos", [sa.text("prioridade DESC"), "id"],
                        postgresql_where=sa.text("estado = 'pendente'"), sqlite_where=sa.text("estado = 'pendente'"))
        op.create_index("ix_trabalhos_reservados", "trabalhos", ["contato_em"],
                        postgresql_where=sa.text("estado IN ('reservado', 'aguardando_decisao')"),
                        sqlite_where=sa.text("estado IN ('reservado', 'aguardando_decisao')"))

    if not _existe("trabalho_dependencias"):
        op.create_table(
            "trabalho_dependencias",
            sa.Column("trabalho_id", sa.Integer(), nullable=False),
            sa.Column("depende_de_id", sa.Integer(), nullable=False),
            sa.PrimaryKeyConstraint("trabalho_id", "depende_de_id"),
            sa.ForeignKeyConstraint(["trabalho_id"], ["trabalhos.id"]),
            sa.ForeignKeyConstraint(["depende_de_id"], ["trabalhos.id"]),
            sa.CheckConstraint("depende_de_id < trabalho_id", name="ck_trabalho_dependencias_sem_ciclo"),
        )
        op.create_index("ix_trabalho_dependencias_depende_de_id", "trabalho_dependencias", ["depende_de_id"])

    if not _existe("trabalho_eventos"):
        op.create_table(
            "trabalho_eventos",
            sa.Column("id", sa.Integer(), nullable=False),
            _criado_em(),
            sa.Column("trabalho_id", sa.Integer(), nullable=False),
            sa.Column("sequencia", sa.Integer(), nullable=False),
            sa.Column("chave", sa.String(length=80), nullable=False),
            sa.Column("tipo", sa.String(length=40), nullable=False),
            sa.Column("dados", sa.JSON(), nullable=False),
            sa.Column("dados_sha256", sa.String(length=64), nullable=False),
            sa.Column("geracao", sa.Integer(), nullable=False),
            sa.Column("ator", sa.String(length=80), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["trabalho_id"], ["trabalhos.id"]),
            sa.UniqueConstraint("trabalho_id", "sequencia", name="uq_trabalho_eventos_sequencia"),
            sa.UniqueConstraint("trabalho_id", "chave", name="uq_trabalho_eventos_chave"),
            # Evento do contrato (entrega, falha, decisão) se e somente se a chave começa por "sistema/" (a chave
            # do executor não aceita "/"): o executor não ocupa a chave que o contrato vai gravar (REVISAO-P3 D1).
            sa.CheckConstraint(f"({_em('tipo', TIPOS_EVENTO_DO_SISTEMA)}) = (chave LIKE 'sistema/%')",
                               name="ck_trabalho_eventos_chave_do_sistema"),
        )

    if not _existe("trabalho_decisoes"):
        op.create_table(
            "trabalho_decisoes",
            sa.Column("id", sa.Integer(), nullable=False),
            _criado_em(),
            sa.Column("trabalho_id", sa.Integer(), nullable=False),
            sa.Column("titular", sa.String(length=80), nullable=False),
            sa.Column("plano_versao_id", sa.Integer(), nullable=False),
            sa.Column("geracao", sa.Integer(), nullable=False),
            sa.Column("pergunta", sa.String(length=500), nullable=False),
            sa.Column("opcoes", sa.JSON(), nullable=False),
            sa.Column("estado", sa.String(length=20), server_default="pendente", nullable=False),
            sa.Column("escolha", sa.String(length=80), nullable=True),
            sa.Column("decidida_por", sa.String(length=80), nullable=True),
            sa.Column("decidida_em", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["trabalho_id"], ["trabalhos.id"]),
            sa.ForeignKeyConstraint(["plano_versao_id"], ["planos_versoes.id"]),
            sa.CheckConstraint(_em("estado", ESTADOS_DECISAO), name="ck_trabalho_decisoes_estado"),
        )
        op.create_index("ix_trabalho_decisoes_aberta", "trabalho_decisoes", ["trabalho_id"], unique=True,
                        postgresql_where=sa.text("estado = 'pendente'"), sqlite_where=sa.text("estado = 'pendente'"))

    if not _existe("trabalho_avisos"):
        op.create_table(
            "trabalho_avisos",
            sa.Column("id", sa.Integer(), nullable=False),
            _criado_em(),
            sa.Column("trabalho_id", sa.Integer(), nullable=False),
            sa.Column("titular", sa.String(length=80), nullable=False),
            sa.Column("tipo", sa.String(length=20), nullable=False),
            sa.Column("estado", sa.String(length=20), server_default="pendente", nullable=False),
            sa.Column("conteudo", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["trabalho_id"], ["trabalhos.id"]),
            sa.UniqueConstraint("trabalho_id", "tipo", name="uq_trabalho_avisos_tipo"),
            sa.CheckConstraint("tipo IN ('entrega', 'falha')", name="ck_trabalho_avisos_tipo"),
            sa.CheckConstraint("estado = 'pendente'", name="ck_trabalho_avisos_estado"),
        )
        op.create_index("ix_trabalho_avisos_titular", "trabalho_avisos", ["titular"])

    if op.get_context().dialect.name == "postgresql":
        _grants()
        _gatilhos()


def _grants() -> None:
    for tabela in TABELAS:
        # Primeiro tira tudo (inclusive UPDATE e DELETE dos privilégios padrão), depois dá só o necessário.
        op.execute(f"REVOKE ALL ON TABLE {tabela} FROM assistente_escrita, assistente_leitura")
        op.execute(f"GRANT SELECT, INSERT ON TABLE {tabela} TO assistente_escrita")
        op.execute(f"GRANT SELECT ON TABLE {tabela} TO assistente_leitura")
    for tabela in COM_SEQUENCIA:
        op.execute(f"REVOKE ALL ON SEQUENCE {tabela}_id_seq FROM assistente_escrita, assistente_leitura")
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {tabela}_id_seq TO assistente_escrita")
    op.execute("GRANT UPDATE (estado, atualizado_em, geracao, reservado_por, reservado_em, contato_em, incerto_em, "
               "ultimo_evento, encerrado_em, motivo) ON TABLE trabalhos TO assistente_escrita")
    op.execute("GRANT UPDATE (estado, escolha, decidida_por, decidida_em) ON TABLE trabalho_decisoes "
               "TO assistente_escrita")


def _gatilhos() -> None:
    erro = "USING ERRCODE = 'restrict_violation'"  # classe 23: o driver devolve IntegrityError
    op.execute(f"""
CREATE OR REPLACE FUNCTION p3_recusar_apagar() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'fila de trabalhos: nada é apagado (% em %)', TG_OP, TG_TABLE_NAME {erro};
END $$""")
    op.execute(f"""
CREATE OR REPLACE FUNCTION p3_recusar_alterar() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'fila de trabalhos: % é imutável (% recusado)', TG_TABLE_NAME, TG_OP {erro};
END $$""")
    op.execute(f"""
CREATE OR REPLACE FUNCTION p3_guardar_trabalho() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.estado IN ('concluido', 'falhou', 'cancelado') THEN
        RAISE EXCEPTION 'trabalho % já encerrado (%): não muda mais', OLD.id, OLD.estado {erro};
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.titular IS DISTINCT FROM OLD.titular
       OR NEW.projeto IS DISTINCT FROM OLD.projeto OR NEW.plano_versao_id IS DISTINCT FROM OLD.plano_versao_id
       OR NEW.chave IS DISTINCT FROM OLD.chave OR NEW.pedido_sha256 IS DISTINCT FROM OLD.pedido_sha256
       OR NEW.prioridade IS DISTINCT FROM OLD.prioridade OR NEW.criado_em IS DISTINCT FROM OLD.criado_em
       OR NEW.permissoes::text IS DISTINCT FROM OLD.permissoes::text THEN
        RAISE EXCEPTION 'trabalho %: identidade do pedido não muda', OLD.id {erro};
    END IF;
    IF NEW.geracao < OLD.geracao THEN
        RAISE EXCEPTION 'trabalho %: a geração não desce (% para %)', OLD.id, OLD.geracao, NEW.geracao {erro};
    END IF;
    IF NEW.ultimo_evento < OLD.ultimo_evento THEN
        RAISE EXCEPTION 'trabalho %: o último evento não desce', OLD.id {erro};
    END IF;
    RETURN NEW;
END $$""")
    op.execute(f"""
CREATE OR REPLACE FUNCTION p3_guardar_decisao() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.estado <> 'pendente' THEN
        RAISE EXCEPTION 'decisão %: uso único, já está %', OLD.id, OLD.estado {erro};
    END IF;
    IF NEW.id IS DISTINCT FROM OLD.id OR NEW.trabalho_id IS DISTINCT FROM OLD.trabalho_id
       OR NEW.titular IS DISTINCT FROM OLD.titular OR NEW.plano_versao_id IS DISTINCT FROM OLD.plano_versao_id
       OR NEW.geracao IS DISTINCT FROM OLD.geracao OR NEW.pergunta IS DISTINCT FROM OLD.pergunta
       OR NEW.criado_em IS DISTINCT FROM OLD.criado_em OR NEW.opcoes::text IS DISTINCT FROM OLD.opcoes::text THEN
        RAISE EXCEPTION 'decisão %: a pergunta não muda', OLD.id {erro};
    END IF;
    RETURN NEW;
END $$""")

    def gatilho(tabela: str, nome: str, quando: str, funcao: str, por_linha: bool = True) -> None:
        op.execute(f"DROP TRIGGER IF EXISTS {nome} ON {tabela}")
        op.execute(f"CREATE TRIGGER {nome} BEFORE {quando} ON {tabela} "
                   f"FOR EACH {'ROW' if por_linha else 'STATEMENT'} EXECUTE FUNCTION {funcao}()")

    for tabela in TABELAS:
        gatilho(tabela, f"{tabela}_nao_apagar", "DELETE", "p3_recusar_apagar")
        gatilho(tabela, f"{tabela}_nao_truncar", "TRUNCATE", "p3_recusar_apagar", por_linha=False)
    for tabela in ("planos_versoes", "trabalho_dependencias", "trabalho_eventos", "trabalho_avisos"):
        gatilho(tabela, f"{tabela}_imutavel", "UPDATE", "p3_recusar_alterar")
    gatilho("trabalhos", "trabalhos_guardar", "UPDATE", "p3_guardar_trabalho")
    gatilho("trabalho_decisoes", "trabalho_decisoes_guardar", "UPDATE", "p3_guardar_decisao")


def downgrade() -> None:
    # De propósito, nada: apagar as tabelas apagaria planos, eventos e avisos (nada é apagado).
    pass
