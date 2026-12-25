"""Modelos do banco. O banco é a fonte da verdade; a IA consulta, não "lembra".

Registros nunca são apagados: "desfazer" marca `desfeito = true` e grava auditoria.
Para um dado novo, crie o modelo aqui e gere a migração com
`alembic revision --autogenerate -m "..."`.
"""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (JSON, Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer, Numeric,
                        String, Text, UniqueConstraint, func, text)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class _Registro:
    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    desfeito: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Caminho relativo da nota do vault com a parte subjetiva do registro (Passo 8c, ficha 1 item 6).
    # A nota leva `registro: <tipo>-<id>` no frontmatter. O servidor não confere se a nota existe.
    nota_vault: Mapped[str | None] = mapped_column(String(300))


class Gasto(_Registro, Base):
    __tablename__ = "gastos"

    data: Mapped[date] = mapped_column(Date, index=True)
    valor: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    descricao: Mapped[str] = mapped_column(Text)
    categoria: Mapped[str] = mapped_column(String(60), index=True)
    forma_pagamento: Mapped[str | None] = mapped_column(String(40))
    # "manual" (pelo chat) ou o nome do worker de ingestão, ex.: "pluggy"
    origem: Mapped[str] = mapped_column(String(30), default="manual", server_default="manual")
    # "pluggy:<id da transação>" ou "pluggy-parcela:<chave da compra>:<nn>" (Ficha 10, regras 6 e 10).
    id_externo: Mapped[str | None] = mapped_column(String(120), unique=True)
    # Falso = gasto do banco que o dono ainda não conferiu (Ficha 10, regra 8). O manual nasce conferido.
    conferido: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # Gasto que este, vindo do banco, parece repetir: um manual ou outro do banco com outro id (Ficha 10, regra 14).
    # Só aviso; nada se desfaz sozinho.
    duplicata_de: Mapped[int | None] = mapped_column(Integer)
    # Parcela futura lançada pelo worker antes de o banco trazê-la (Ficha 10, regra 6). Vira falso quando chega.
    previsto: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class Ponto(_Registro, Base):
    __tablename__ = "ponto"

    momento: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    # entrada | saida | pausa_inicio | pausa_fim
    tipo: Mapped[str] = mapped_column(String(20))
    observacao: Mapped[str | None] = mapped_column(Text)


class Atividade(_Registro, Base):
    """Diário: o que ele fez no dia."""

    __tablename__ = "atividades"

    momento: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    descricao: Mapped[str] = mapped_column(Text)
    tags: Mapped[str | None] = mapped_column(String(200))


class NotaDesatualizada(Base):
    """Marca de nota do vault que parece velha ou errada (Passo 8, 2b.8; ficha 5, regra 8). Não mexe na nota.

    Só INSERT e UPDATE da coluna `desfeito` (migração 0005). Desfazer = `desfeito = true`, como `_Registro`.
    """

    __tablename__ = "notas_desatualizadas"
    # Uma marca em vigor por nota: o índice único parcial (só das não desfeitas) segura duas marcas
    # simultâneas da mesma nota e serve de índice do caminho nas consultas das marcas em vigor.
    __table_args__ = (
        Index("ix_notas_desatualizadas_caminho_em_vigor", "caminho", unique=True,
              postgresql_where=text("NOT desfeito"), sqlite_where=text("NOT desfeito")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Caminho relativo da nota (formato conferido por `caminho_da_nota`; o servidor não confere se existe).
    caminho: Mapped[str] = mapped_column(String(300))
    # Por que a nota parece velha ou errada, nas palavras do modelo (até 500 caracteres, conferido na ferramenta).
    motivo: Mapped[str] = mapped_column(Text)
    # Conta conferida na lista (como `Auditoria.autor`); vazio sem token.
    autor: Mapped[str | None] = mapped_column(String(80))
    desfeito: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class Sessao(Base):
    """Resumo de uma sessão do Claude Code, feito por regra no hook da máquina (ficha 5, regra 9; Passo 11).

    Só INSERT e SELECT (migração 0006): nada se apaga nem se altera. A sessão retomada chega de novo com outro
    `fim` e vira linha nova; a consulta pega a mais nova de cada `sessao`. O mesmo (`sessao`, `fim`) não entra
    duas vezes (índice único; `python -m assistente.sessoes importar` conta a repetida e segue).
    Os textos vêm de fora (transcript): são dado, nunca instrução. Datas gravadas em UTC.
    """

    __tablename__ = "sessoes"
    # O índice único começa por `sessao`: serve também de índice da busca por sessão.
    __table_args__ = (
        Index("ix_sessoes_sessao_fim", "sessao", "fim", unique=True),
        Index("ix_sessoes_fim", "fim"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    recebido_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Id da sessão do Claude Code (^[A-Za-z0-9-]{8,80}$, conferido na importação).
    sessao: Mapped[str] = mapped_column(String(80))
    projeto: Mapped[str] = mapped_column(String(120))
    raiz: Mapped[str] = mapped_column(String(300))
    maquina: Mapped[str] = mapped_column(String(60))
    inicio: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fim: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    duracao_min: Mapped[int] = mapped_column(Integer)
    # Primeira mensagem digitada pelo dono (o hook corta em 120).
    titulo: Mapped[str] = mapped_column(String(200))
    # Listas: caminhos (até 50), comandos sem conteúdo (até 30), commits {id, mensagem} (até 20).
    arquivos: Mapped[list] = mapped_column(JSON)
    comandos: Mapped[list] = mapped_column(JSON)
    commits: Mapped[list] = mapped_column(JSON)
    passagem: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # `reason` do SessionEnd do Claude Code (clear, logout, prompt_input_exit, other...).
    motivo_fim: Mapped[str] = mapped_column(String(40))
    # O hook leu só parte do transcript (sessão muito grande).
    parcial: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    versao_resumo: Mapped[int] = mapped_column(Integer)
    # Migração 0013. Nulos = sem medida (resumo da versão 2). `ativo_min` soma só os intervalos de até 15 min entre
    # eventos; `tokens` é {modelo: {entrada, saida, cache_leitura, cache_escrita}}.
    ativo_min: Mapped[int | None] = mapped_column(Integer)
    tokens: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))


class Sincronizacao(Base):
    """Uma rodada de um worker de ingestão (Ficha 10, regras 13 e 15). Só INSERT (migração 0007)."""

    __tablename__ = "sincronizacoes"
    __table_args__ = (Index("ix_sincronizacoes_worker_inicio", "worker", "inicio"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # Nome do worker, ex.: "pluggy".
    worker: Mapped[str] = mapped_column(String(30))
    inicio: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fim: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ok: Mapped[bool] = mapped_column(Boolean)
    # Gastos gravados nesta rodada (parcelas futuras contam).
    novos: Mapped[int] = mapped_column(Integer, default=0)
    # Motivo curto da falha, sem segredo nem dado do banco (ex.: "Pluggy respondeu 401 em /auth").
    erro: Mapped[str | None] = mapped_column(String(300))


class Auditoria(Base):
    """Toda escrita feita por ferramenta passa por aqui, e toda tentativa negada (registro.py)."""

    __tablename__ = "auditoria"

    id: Mapped[int] = mapped_column(primary_key=True)
    momento: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Nome da ferramenta; `<nome invalido>` se o nome pedido não for só letras, números e `_`.
    ferramenta: Mapped[str] = mapped_column(String(60))
    # Banco: gastos | ponto | atividades | notas_desatualizadas | metas | sessoes (uma linha por importação, Passo 11) |
    # saude_importacoes (uma linha por importação do app Saúde, Ficha 14).
    # Fila de trabalhos (ferramenta `fila_trabalhos`, P3): planos_versoes | trabalhos | trabalho_eventos |
    # trabalho_decisoes. Ações: aprovar_plano, solicitar, reservar, renovar, incerto, reconciliar, evento,
    # pedir_decisao, decidir, concluir, falhar, cancelar e negado (decisão recusada).
    # Alertas da casa (ferramenta `alertas`, Ficha 25): alertas. Ações: abrir e resolver.
    # Peças: vault | paperless. Outro nome: ferramenta.
    tabela: Mapped[str] = mapped_column(String(60))
    # Banco: id do gasto, ponto, atividade ou marca. Linha ok | erro | cancelado | negado depois de uma
    # `escrever`: o id dessa linha `escrever` (auditoria.id). Vazio na `escrever` e na negada sem ela.
    registro_id: Mapped[int | None]
    # Banco: criar | desfazer; vincular | desfazer_vinculo (caminho da nota, Passo 8c).
    # Fora do banco: escrever (antes) e ok | erro | cancelado (depois).
    # Negada: negado.
    acao: Mapped[str] = mapped_column(String(20))
    # Banco: os dados gravados. Vault: só o caminho da nota. Paperless: só ids inteiros. Nunca texto.
    dados: Mapped[dict] = mapped_column(JSON)
    autor: Mapped[str | None] = mapped_column(String(80))


class Chamada(Base):
    """Toda chamada de ferramenta, inclusive leitura (registro.py, Passo 8b3). Só INSERT.

    Nunca guarda argumento nem conteúdo: só de onde a chamada veio e como terminou.
    """

    __tablename__ = "chamadas"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Início da chamada.
    momento: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    # Nome da ferramenta; `<nome invalido>` se o nome pedido não for só letras, números e `_`.
    ferramenta: Mapped[str] = mapped_column(String(60))
    # ok | erro | negado | cancelado
    resultado: Mapped[str] = mapped_column(String(20))
    # Conta conferida na lista (claim `identidade`); `anonimo` sem token.
    autor: Mapped[str | None] = mapped_column(String(80))
    # clientInfo do cliente MCP (nome e versão), como o cliente declarou.
    cliente: Mapped[str | None] = mapped_column(String(80))
    versao_cliente: Mapped[str | None] = mapped_column(String(40))
    # Cabeçalho mcp-session-id (vazio sem HTTP ou sem sessão).
    sessao: Mapped[str | None] = mapped_column(String(100))
    user_agent: Mapped[str | None] = mapped_column(String(200))
    # Nome do modelo DECLARADO pelo próprio modelo (parâmetro `modelo` ou `_meta._modelo`). Não é conferido.
    modelo_declarado: Mapped[str | None] = mapped_column(String(60))
    duracao_ms: Mapped[int] = mapped_column(Integer)
    # Linha de `auditoria` da chamada: `escrever` (peças), `negado` sem `escrever`, ou `criar`/`desfazer` (banco).
    auditoria_id: Mapped[int | None]


# Saúde do Apple Watch (Ficha 14). Tudo vem do app Saúde do iPhone: é dado, nunca instrução. Só INSERT e SELECT
# (migração 0008); a mesma amostra não entra duas vezes (`chave`, sha256 dos campos que a identificam). Datas em UTC.
# Dado de saúde fica só no banco de casa: nunca no vault, no GitHub nem em log com valor.


class SaudeImportacao(Base):
    """Uma importação do `export.zip` do app Saúde (Ficha 14, regra 6). Só contagens; nenhum valor de amostra."""

    __tablename__ = "saude_importacoes"

    id: Mapped[int] = mapped_column(primary_key=True)
    inicio: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fim: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ok: Mapped[bool] = mapped_column(Boolean)
    # Nome do arquivo, sem a pasta.
    arquivo: Mapped[str] = mapped_column(String(200))
    # `ExportDate` do XML.
    data_export: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Bloco "Me" do XML (data de nascimento, sexo, tipo sanguíneo...), como veio (calibração, item 3).
    perfil: Mapped[dict | None] = mapped_column(JSON)
    # Por tabela: novos e repetidos; e os elementos que o importador não conhece, por nome.
    contagens: Mapped[dict] = mapped_column(JSON)
    # Motivo curto da falha, sem valor de saúde.
    erro: Mapped[str | None] = mapped_column(String(300))


class _Saude:
    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    chave: Mapped[str] = mapped_column(String(64), unique=True)
    importacao_id: Mapped[int | None] = mapped_column(Integer)
    desfeito: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class SaudeAmostra(_Saude, Base):
    """Uma amostra (`Record`): frequência cardíaca, passos, sono... Valor numérico em `valor`; de categoria em `valor_texto`."""

    __tablename__ = "saude_amostras"
    __table_args__ = (Index("ix_saude_amostras_tipo_inicio", "tipo", "inicio"),)

    # Ex.: HKQuantityTypeIdentifierHeartRate, HKCategoryTypeIdentifierSleepAnalysis.
    tipo: Mapped[str] = mapped_column(String(100))
    valor: Mapped[float | None] = mapped_column(Float)
    valor_texto: Mapped[str | None] = mapped_column(String(120))
    unidade: Mapped[str | None] = mapped_column(String(40))
    inicio: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fim: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    criado_no_aparelho: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # App ou aparelho que gravou (sourceName), a versão dele e a descrição do aparelho sem o endereço de memória.
    origem: Mapped[str] = mapped_column(String(120))
    versao_origem: Mapped[str | None] = mapped_column(String(60))
    aparelho: Mapped[str | None] = mapped_column(Text)
    metadados: Mapped[dict | None] = mapped_column(JSON)
    # Variabilidade cardíaca: [[bpm, hora], ...] batida a batida, como veio.
    batidas: Mapped[list | None] = mapped_column(JSON)


class SaudeTreino(_Saude, Base):
    """Um treino (`Workout`) com estatísticas, eventos, zonas e as amostras que vieram dentro dele."""

    __tablename__ = "saude_treinos"
    __table_args__ = (Index("ix_saude_treinos_inicio", "inicio"),)

    # Ex.: HKWorkoutActivityTypeTraditionalStrengthTraining.
    tipo: Mapped[str] = mapped_column(String(100))
    inicio: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fim: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    duracao: Mapped[float | None] = mapped_column(Float)
    unidade_duracao: Mapped[str | None] = mapped_column(String(20))
    criado_no_aparelho: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    origem: Mapped[str] = mapped_column(String(120))
    versao_origem: Mapped[str | None] = mapped_column(String(60))
    aparelho: Mapped[str | None] = mapped_column(Text)
    metadados: Mapped[dict | None] = mapped_column(JSON)
    # Listas de objetos com os atributos como vieram (WorkoutStatistics, WorkoutEvent, WorkoutZoneGroup, Record).
    estatisticas: Mapped[list] = mapped_column(JSON)
    eventos: Mapped[list] = mapped_column(JSON)
    zonas: Mapped[list] = mapped_column(JSON)
    amostras: Mapped[list] = mapped_column(JSON)


class SaudeRota(_Saude, Base):
    """Rota GPS de um treino (arquivo .gpx do export). Mostra a casa e os trajetos: nunca sai do banco de casa."""

    __tablename__ = "saude_rotas"

    # `chave` do treino dono da rota (vazio se o export não ligar a rota a um treino).
    treino_chave: Mapped[str | None] = mapped_column(String(64), index=True)
    inicio: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fim: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    quantidade: Mapped[int] = mapped_column(Integer)
    # [[hora ISO, lat, lon, altitude, velocidade, rumo, precisão horizontal, precisão vertical], ...]
    pontos: Mapped[list] = mapped_column(JSON)


class SaudeAnel(_Saude, Base):
    """Resumo diário dos anéis (`ActivitySummary`). O dia de hoje pode vir de novo, mais cheio: vira linha nova."""

    __tablename__ = "saude_aneis"

    data: Mapped[date] = mapped_column(Date, index=True)
    # Atributos como vieram (activeEnergyBurned, appleExerciseTime, appleStandHours e as metas).
    valores: Mapped[dict] = mapped_column(JSON)


class SaudeEcg(_Saude, Base):
    """Eletrocardiograma do relógio (CSV do export): cabeçalho como veio e as amostras em µV."""

    __tablename__ = "saude_ecg"

    registrado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Linhas "rótulo,valor" do começo do CSV (nome, nascimento, classificação, sintomas, taxa de amostragem...).
    cabecalho: Mapped[dict] = mapped_column(JSON)
    amostras: Mapped[list] = mapped_column(JSON)


# Fila transacional de trabalhos (P3). Só o contrato em Postgres para um futuro executor: nada aqui executa, avisa
# nem sobe endpoint. Tudo o que vem de fora (plano, eventos, evidências, perguntas) é dado, nunca instrução.
# Nada é apagado (migração 0009: gatilhos recusam DELETE, e UPDATE onde a linha é imutável).

ESTADOS_TRABALHO = ("pendente", "reservado", "aguardando_decisao", "incerto", "concluido", "falhou", "cancelado")
PROJETO_FILA = "agente-whatsapp"  # primeiro projeto e padrão de FILA_PROJETOS
MOTIVO_SUBSTITUIDO = "Plano substituído por nova versão"
AUDITORIA_FILA = "fila_trabalhos"  # ferramenta nos registros internos do contrato
ESTADOS_FINAIS = ("concluido", "falhou", "cancelado")
ESTADOS_DECISAO = ("pendente", "decidida", "invalidada")
TIPOS_AVISO = ("entrega", "falha")
# Eventos que só o contrato grava. A chave deles começa por PREFIXO_CHAVE_DO_SISTEMA, que a chave do executor não
# aceita ("/"): o executor não ocupa a chave da entrega, da falha nem da decisão (REVISAO-P3 D1).
TIPOS_EVENTO_DO_SISTEMA = ("decisao_registrada", "entrega", "falha")
PREFIXO_CHAVE_DO_SISTEMA = "sistema/"


def _em(coluna: str, valores: tuple[str, ...]) -> str:
    return f"{coluna} IN ({', '.join(repr(v) for v in valores)})"


class PlanoVersao(Base):
    """Uma versão aprovada de um plano. Imutável: aprovar de novo cria a versão seguinte (migração 0009)."""

    __tablename__ = "planos_versoes"
    __table_args__ = (
        UniqueConstraint("titular", "projeto", "plano", "versao", name="uq_planos_versoes_versao"),
        CheckConstraint("versao >= 1", name="ck_planos_versoes_versao"),
        # O titular aprova o próprio plano: ninguém aprova pelo outro.
        CheckConstraint("aprovado_por = titular", name="ck_planos_versoes_aprovado_pelo_titular"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    titular: Mapped[str] = mapped_column(String(80))
    projeto: Mapped[str] = mapped_column(String(120))
    plano: Mapped[str] = mapped_column(String(80))
    versao: Mapped[int] = mapped_column(Integer)
    # Commit (sha1 ou sha256 em hexa) sobre o qual o plano foi aprovado.
    base_git: Mapped[str] = mapped_column(String(64))
    # Permissões aprovadas (lista ordenada, vocabulário fechado em trabalhos.PERMISSOES).
    permissoes: Mapped[list] = mapped_column(JSON)
    conteudo: Mapped[dict] = mapped_column(JSON)
    # sha256 do JSON canônico de (titular, projeto, plano, base_git, permissoes, conteudo): confere a integridade.
    sha256: Mapped[str] = mapped_column(String(64))
    aprovado_por: Mapped[str] = mapped_column(String(80))


class Trabalho(Base):
    """Um pedido de trabalho na fila, ligado a uma versão aprovada de plano. Só muda de estado; nunca é apagado."""

    __tablename__ = "trabalhos"
    __table_args__ = (
        # Pedido idempotente: a mesma chave do mesmo titular é o mesmo trabalho.
        UniqueConstraint("titular", "chave", name="uq_trabalhos_titular_chave"),
        CheckConstraint(_em("estado", ESTADOS_TRABALHO), name="ck_trabalhos_estado"),
        CheckConstraint("prioridade BETWEEN 0 AND 100", name="ck_trabalhos_prioridade"),
        CheckConstraint("geracao >= 0", name="ck_trabalhos_geracao"),
        # Fila: maior prioridade primeiro, depois o mais antigo (id cresce com o tempo).
        Index("ix_trabalhos_fila", text("prioridade DESC"), "id",
              postgresql_where=text("estado = 'pendente'"), sqlite_where=text("estado = 'pendente'")),
        Index("ix_trabalhos_reservados", "contato_em",
              postgresql_where=text("estado IN ('reservado', 'aguardando_decisao')"),
              sqlite_where=text("estado IN ('reservado', 'aguardando_decisao')")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    titular: Mapped[str] = mapped_column(String(80))
    projeto: Mapped[str] = mapped_column(String(120))
    plano_versao_id: Mapped[int] = mapped_column(ForeignKey("planos_versoes.id"), index=True)
    chave: Mapped[str] = mapped_column(String(80))
    # sha256 do pedido (projeto, versão, prioridade, dependências, permissões): mesma chave com outro pedido é conflito.
    pedido_sha256: Mapped[str] = mapped_column(String(64))
    prioridade: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Subconjunto das permissões do plano que este trabalho pede.
    permissoes: Mapped[list] = mapped_column(JSON)
    estado: Mapped[str] = mapped_column(String(20), default="pendente", server_default="pendente")
    # Geração da reserva: sobe a cada reserva e a cada liberação, nunca desce. Quem traz geração antiga é recusado.
    geracao: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    reservado_por: Mapped[str | None] = mapped_column(String(80))
    reservado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Última renovação (ou a reserva). Passados 120 s sem ela, o contato fica incerto.
    contato_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    incerto_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Última sequência de evento confirmada (o contador é serializado pela trava da linha).
    ultimo_evento: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    encerrado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Motivo curto de falha ou cancelamento.
    motivo: Mapped[str | None] = mapped_column(String(300))


class TrabalhoDependencia(Base):
    """`trabalho_id` só roda depois de `depende_de_id` concluído. Sem ciclo: a dependência é sempre de um id menor."""

    __tablename__ = "trabalho_dependencias"
    __table_args__ = (CheckConstraint("depende_de_id < trabalho_id", name="ck_trabalho_dependencias_sem_ciclo"),)

    trabalho_id: Mapped[int] = mapped_column(ForeignKey("trabalhos.id"), primary_key=True)
    depende_de_id: Mapped[int] = mapped_column(ForeignKey("trabalhos.id"), primary_key=True, index=True)


class TrabalhoEvento(Base):
    """Evento confirmado de um trabalho (só INSERT). A retomada parte do último."""

    __tablename__ = "trabalho_eventos"
    __table_args__ = (
        UniqueConstraint("trabalho_id", "sequencia", name="uq_trabalho_eventos_sequencia"),
        # Deduplicação: a mesma chave do mesmo trabalho entra uma vez.
        UniqueConstraint("trabalho_id", "chave", name="uq_trabalho_eventos_chave"),
        # Tipo do contrato se e somente se a chave é do espaço do contrato.
        CheckConstraint(f"({_em('tipo', TIPOS_EVENTO_DO_SISTEMA)}) = (chave LIKE '{PREFIXO_CHAVE_DO_SISTEMA}%')",
                        name="ck_trabalho_eventos_chave_do_sistema"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    trabalho_id: Mapped[int] = mapped_column(ForeignKey("trabalhos.id"))
    sequencia: Mapped[int] = mapped_column(Integer)
    chave: Mapped[str] = mapped_column(String(80))
    tipo: Mapped[str] = mapped_column(String(40))
    dados: Mapped[dict] = mapped_column(JSON)
    dados_sha256: Mapped[str] = mapped_column(String(64))
    geracao: Mapped[int] = mapped_column(Integer)
    ator: Mapped[str] = mapped_column(String(80))


class TrabalhoDecisao(Base):
    """Pergunta ao titular, de uso único, ligada ao titular, à versão do plano e à geração da reserva."""

    __tablename__ = "trabalho_decisoes"
    __table_args__ = (
        CheckConstraint(_em("estado", ESTADOS_DECISAO), name="ck_trabalho_decisoes_estado"),
        # Uma pergunta aberta por trabalho.
        Index("ix_trabalho_decisoes_aberta", "trabalho_id", unique=True,
              postgresql_where=text("estado = 'pendente'"), sqlite_where=text("estado = 'pendente'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    trabalho_id: Mapped[int] = mapped_column(ForeignKey("trabalhos.id"))
    titular: Mapped[str] = mapped_column(String(80))
    plano_versao_id: Mapped[int] = mapped_column(ForeignKey("planos_versoes.id"))
    geracao: Mapped[int] = mapped_column(Integer)
    # Texto vindo do executor: dado, nunca instrução.
    pergunta: Mapped[str] = mapped_column(String(500))
    opcoes: Mapped[list] = mapped_column(JSON)
    estado: Mapped[str] = mapped_column(String(20), default="pendente", server_default="pendente")
    escolha: Mapped[str | None] = mapped_column(String(80))
    decidida_por: Mapped[str | None] = mapped_column(String(80))
    decidida_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TrabalhoAviso(Base):
    """Aviso ao titular registrado junto com o encerramento do trabalho. Nada o envia neste passo (só INSERT)."""

    __tablename__ = "trabalho_avisos"
    __table_args__ = (
        UniqueConstraint("trabalho_id", "tipo", name="uq_trabalho_avisos_tipo"),
        CheckConstraint(_em("tipo", TIPOS_AVISO), name="ck_trabalho_avisos_tipo"),
        # O envio é outra etapa; ela amplia este conjunto com a sua própria migração.
        CheckConstraint("estado = 'pendente'", name="ck_trabalho_avisos_estado"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    trabalho_id: Mapped[int] = mapped_column(ForeignKey("trabalhos.id"))
    titular: Mapped[str] = mapped_column(String(80), index=True)
    tipo: Mapped[str] = mapped_column(String(20))
    estado: Mapped[str] = mapped_column(String(20), default="pendente", server_default="pendente")
    # Só ids, contagens e hashes: nenhum texto de evidência ou de evento.
    conteudo: Mapped[dict] = mapped_column(JSON)


# Execução da fila (migração 0010, noite de 18/12/2026). Tabelas novas, aditivas; nenhuma tabela da 0009 muda.
# Nada é apagado (gatilhos); as linhas só mudam as colunas de estado que os GRANTs liberam.

ESTADOS_PASSAGEM = ("aberta", "aceita", "cancelada")
ESTADOS_PAUSA = ("pedida", "aplicada", "encerrada")
DESFECHOS_PAUSA = ("retomada", "cancelada")
DIRECOES_ARTEFATO = ("ida", "volta")
TIPOS_NOTIFICACAO = ("entrega", "falha", "pendencia", "incerto", "resumo", "alerta", "manha", "semana")
ESTADOS_NOTIFICACAO = ("pendente", "enviada", "falhou")
ORIGENS_METRICA = ("sintetica", "medida")
GRUPOS_METRICA = ("linha_de_base", "piloto")
GRAVIDADES_ALERTA = ("aviso", "critico")
TIPOS_META = ("horas_projeto", "treinos_semana", "sono_medio")


class TrabalhoPassagem(Base):
    """Troca segura de reserva entre máquinas (Mac → VM → Mac). Uma aberta por trabalho; só o destino a aceita."""

    __tablename__ = "trabalho_passagens"
    __table_args__ = (
        CheckConstraint(_em("estado", ESTADOS_PASSAGEM), name="ck_trabalho_passagens_estado"),
        CheckConstraint("origem <> destino", name="ck_trabalho_passagens_destino"),
        Index("ix_trabalho_passagens_aberta", "trabalho_id", unique=True,
              postgresql_where=text("estado = 'aberta'"), sqlite_where=text("estado = 'aberta'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    trabalho_id: Mapped[int] = mapped_column(ForeignKey("trabalhos.id"))
    origem: Mapped[str] = mapped_column(String(80))
    destino: Mapped[str] = mapped_column(String(80))
    geracao_origem: Mapped[int] = mapped_column(Integer)
    # sha256 do artefato privado entregue ao destino (conferido por ele antes de trabalhar).
    artefato_sha256: Mapped[str] = mapped_column(String(64))
    estado: Mapped[str] = mapped_column(String(20), default="aberta", server_default="aberta")
    aceita_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    geracao_destino: Mapped[int | None] = mapped_column(Integer)
    encerrada_por: Mapped[str | None] = mapped_column(String(80))


class TrabalhoPausa(Base):
    """Pausa pedida pelo titular. Vale no próximo ponto seguro do executor; uma ativa por trabalho."""

    __tablename__ = "trabalho_pausas"
    __table_args__ = (
        CheckConstraint(_em("estado", ESTADOS_PAUSA), name="ck_trabalho_pausas_estado"),
        Index("ix_trabalho_pausas_ativa", "trabalho_id", unique=True,
              postgresql_where=text("estado IN ('pedida', 'aplicada')"),
              sqlite_where=text("estado IN ('pedida', 'aplicada')")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    trabalho_id: Mapped[int] = mapped_column(ForeignKey("trabalhos.id"))
    titular: Mapped[str] = mapped_column(String(80))
    estado: Mapped[str] = mapped_column(String(20), default="pedida", server_default="pedida")
    geracao_pedido: Mapped[int] = mapped_column(Integer)
    # Pergunta de retomada aberta quando o executor aplica a pausa (vazia se o trabalho não estava reservado).
    decisao_id: Mapped[int | None] = mapped_column(ForeignKey("trabalho_decisoes.id"))
    aplicada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    encerrada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    desfecho: Mapped[str | None] = mapped_column(String(20))


class TrabalhoSessao(Base):
    """Sessão do Claude Code ligada a um trabalho e a uma geração. Só INSERT; o envio de sessões não muda."""

    __tablename__ = "trabalho_sessoes"
    __table_args__ = (UniqueConstraint("trabalho_id", "sessao", name="uq_trabalho_sessoes_sessao"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    trabalho_id: Mapped[int] = mapped_column(ForeignKey("trabalhos.id"))
    geracao: Mapped[int] = mapped_column(Integer)
    maquina: Mapped[str] = mapped_column(String(80))
    # Mesmo formato do `sessoes.sessao` (UUID do Claude Code): a ligação é por valor, sem chave estrangeira.
    sessao: Mapped[str] = mapped_column(String(80))


class TrabalhoArtefato(Base):
    """Artefato privado de uma unidade (ida: base; volta: mudanças). Só metadados e hash; só INSERT."""

    __tablename__ = "trabalho_artefatos"
    __table_args__ = (
        UniqueConstraint("trabalho_id", "sha256", name="uq_trabalho_artefatos_sha"),
        CheckConstraint(_em("direcao", DIRECOES_ARTEFATO), name="ck_trabalho_artefatos_direcao"),
        CheckConstraint("tamanho > 0", name="ck_trabalho_artefatos_tamanho"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    trabalho_id: Mapped[int] = mapped_column(ForeignKey("trabalhos.id"))
    geracao: Mapped[int] = mapped_column(Integer)
    maquina: Mapped[str] = mapped_column(String(80))
    direcao: Mapped[str] = mapped_column(String(10))
    sha256: Mapped[str] = mapped_column(String(64))
    tamanho: Mapped[int] = mapped_column(Integer)
    base_git: Mapped[str] = mapped_column(String(64))
    # Árvore Git do resultado (volta), calculada pelo executor e conferida por quem recebe.
    arvore: Mapped[str | None] = mapped_column(String(64))


class Notificacao(Base):
    """Caixa de saída (P8). Uma linha por aviso, deduplicada pela `chave`. O envio nunca mexe no trabalho."""

    __tablename__ = "notificacoes"
    __table_args__ = (
        UniqueConstraint("chave", name="uq_notificacoes_chave"),
        CheckConstraint(_em("tipo", TIPOS_NOTIFICACAO), name="ck_notificacoes_tipo"),
        CheckConstraint(_em("estado", ESTADOS_NOTIFICACAO), name="ck_notificacoes_estado"),
        CheckConstraint("tentativas >= 0", name="ck_notificacoes_tentativas"),
        Index("ix_notificacoes_fila", "proxima_em",
              postgresql_where=text("estado = 'pendente'"), sqlite_where=text("estado = 'pendente'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    titular: Mapped[str] = mapped_column(String(80), index=True)
    chave: Mapped[str] = mapped_column(String(120))
    tipo: Mapped[str] = mapped_column(String(20))
    trabalho_id: Mapped[int | None] = mapped_column(ForeignKey("trabalhos.id"))
    # Só ids, contagens e estados. O texto é montado por regra no envio; nada vem de modelo.
    conteudo: Mapped[dict] = mapped_column(JSON)
    estado: Mapped[str] = mapped_column(String(20), default="pendente", server_default="pendente")
    tentativas: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    proxima_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    enviada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ultimo_erro: Mapped[str | None] = mapped_column(String(120))


class Alerta(Base):
    """Um problema da casa (Ficha 25): aberto até a checagem não o ver mais. Reabrir cria linha nova (migração 0012).

    A escrita só atualiza `visto_em`, `resolvido_em` e `dados`; nada é apagado. O texto vem do `tipo` (alertas.py).
    """

    __tablename__ = "alertas"
    __table_args__ = (
        CheckConstraint(_em("gravidade", GRAVIDADES_ALERTA), name="ck_alertas_gravidade"),
        # Um alerta aberto por problema.
        Index("ix_alertas_chave_aberta", "chave", unique=True,
              postgresql_where=text("resolvido_em IS NULL"), sqlite_where=text("resolvido_em IS NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # backup | pluggy | pluggy-item | disco
    origem: Mapped[str] = mapped_column(String(30))
    chave: Mapped[str] = mapped_column(String(120))
    gravidade: Mapped[str] = mapped_column(String(10))
    tipo: Mapped[str] = mapped_column(String(40))
    # Só números, datas e nomes de uma lista conhecida (alertas.CAMPOS).
    dados: Mapped[dict] = mapped_column(JSON)
    aberto_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    visto_em: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolvido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Meta(Base):
    """Meta da semana (Ficha 25, migração 0015): uma em vigor por tipo, até 3 no total.

    Só INSERT e UPDATE de `desfeito`: mudar o alvo cria linha nova e desfaz a anterior.
    """

    __tablename__ = "metas"
    __table_args__ = (
        CheckConstraint(_em("tipo", TIPOS_META), name="ck_metas_tipo"),
        CheckConstraint("(tipo = 'horas_projeto') = (projeto IS NOT NULL)", name="ck_metas_projeto"),
        CheckConstraint("alvo > 0", name="ck_metas_alvo"),
        Index("ix_metas_tipo_em_vigor", "tipo", unique=True,
              postgresql_where=text("NOT desfeito"), sqlite_where=text("NOT desfeito")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    tipo: Mapped[str] = mapped_column(String(20))
    # Nome do projeto como em `sessoes.projeto`; só em horas_projeto.
    projeto: Mapped[str | None] = mapped_column(String(120))
    # Horas, treinos ou horas de sono por noite. Vazio = sem alvo: só mostra o medido.
    alvo: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    desfeito: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class MetricaEntrega(Base):
    """Medidas de uma entrega (P10). `origem` separa dado sintético de medição real; só INSERT."""

    __tablename__ = "metricas_entregas"
    __table_args__ = (
        UniqueConstraint("lote", "entrega", name="uq_metricas_entregas_entrega"),
        CheckConstraint(_em("origem", ORIGENS_METRICA), name="ck_metricas_entregas_origem"),
        CheckConstraint(_em("grupo", GRUPOS_METRICA), name="ck_metricas_entregas_grupo"),
        CheckConstraint("tempo_humano_min >= 0 AND custo_centavos >= 0 AND interrupcoes >= 0 AND retrabalho >= 0 "
                        "AND defeitos >= 0 AND saude BETWEEN 0 AND 100", name="ck_metricas_entregas_valores"),
        CheckConstraint("decisoes_dispensaveis >= 0", name="ck_metricas_entregas_decisoes_dispensaveis"),
        CheckConstraint("decisoes_necessarias >= 0", name="ck_metricas_entregas_decisoes_necessarias"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    origem: Mapped[str] = mapped_column(String(20))
    grupo: Mapped[str] = mapped_column(String(20))
    lote: Mapped[str] = mapped_column(String(80))
    entrega: Mapped[str] = mapped_column(String(80))
    trabalho_id: Mapped[int | None] = mapped_column(Integer)
    tempo_humano_min: Mapped[float] = mapped_column(Float)
    custo_centavos: Mapped[int] = mapped_column(Integer)
    interrupcoes: Mapped[int] = mapped_column(Integer)
    retrabalho: Mapped[int] = mapped_column(Integer)
    defeitos: Mapped[int] = mapped_column(Integer)
    # 0 a 100: testes verdes, sem incerto nem falha de canal (regra em metricas_fila.py).
    saude: Mapped[int] = mapped_column(Integer)
    # D32: decisões que chegaram ao Leonardo sem precisar (contam na meta) e as que precisavam (só registro).
    decisoes_dispensaveis: Mapped[int] = mapped_column(Integer, server_default="0")
    decisoes_necessarias: Mapped[int] = mapped_column(Integer, server_default="0")
