"""Avisos gerais da casa (Ficha 25): o que está errado agora, quando abriu e quando se resolveu.

- Cada origem devolve a lista completa do que está errado (`Achado`). `conciliar` compara com os alertas abertos dela:
  abre o novo, marca `visto_em` no que continua e resolve o que sumiu. Origem que não pôde ser lida não é conciliada:
  falha de leitura não resolve alerta.
- O texto é fixo por `tipo` (`montar`). `dados` só aceita os campos de `CAMPOS`, conferidos um a um: número, data ou
  nome de uma lista conhecida. Motivo de falha, mensagem de erro e id de conexão nunca entram.
- O envio é da caixa de saída (`notificacoes.py`): um aviso ao abrir e um ao resolver.
- Quem roda é o laço dos workers, a cada 5 min. A origem `pluggy-item` vai junto com a sincronização, que já lê o item.
"""

import json
import logging
import re
from collections.abc import Callable, Container, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy import or_, select, text
from sqlalchemy.dialects import postgresql, sqlite

from . import armazenamento
from .armazenamento import HD, PAPEIS, SSD, Disco, Espaco
from .db import Bancos
from .modelos import Alerta, Auditoria, Sincronizacao

log = logging.getLogger("assistente.alertas")

FUSO = ZoneInfo("America/Sao_Paulo")
FERRAMENTA = "alertas"
AUTOR = "worker:alertas"
LEITURAS_ALERTAS = {"consultar_alertas", "consultar_armazenamento"}

LIMITE_BACKUP = timedelta(hours=26)
LIMITE_PLUGGY = timedelta(hours=13)  # duas rodadas de 6 h perdidas e folga
LIMITE_CONEXAO = timedelta(hours=48)
FOLGA_RELOGIO = timedelta(hours=1)  # data no futuro além disto é inválida: esconderia o atraso
TAMANHO_RESULTADO = 64 * 1024
MAX_ITENS = 100
LIMITE_LEITURA_HD = timedelta(days=3)
LIMITE_PARTIDAS = 100  # por dia
LIMITE_USO = {SSD: 85, HD: 90}  # em %
CHAVE_SETORES_HD = f"disco:{PAPEIS[HD]}:setores"
# Resultados de quem não grava no HD: o `disco` deles não diz nada sobre ele (a conferência da câmera, passo C5).
RESULTADOS_SEM_HD = {"camera-conferencia"}

NOME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
STATUS_BONS = ("UPDATED", "UPDATING")
STATUS_RUINS = ("LOGIN_ERROR", "OUTDATED", "WAITING_USER_INPUT", "WAITING_USER_ACTION", "ERROR")
STATUS_DESCONHECIDO = "desconhecido"


@dataclass(frozen=True)
class Achado:
    """Um problema visto agora. `chave` começa pela origem ("backup:paperless") e identifica o problema."""

    chave: str
    tipo: str
    gravidade: str
    dados: dict = field(default_factory=dict)


# ---------------- Texto fixo por tipo ----------------


def _momento(valor: object) -> datetime | None:
    """Data ISO com fuso, ou None."""
    if not isinstance(valor, str):
        return None
    try:
        momento = datetime.fromisoformat(valor)
        return momento.astimezone(timezone.utc) if momento.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _quando(valor: object) -> str:
    momento = _utc(valor) if isinstance(valor, datetime) else _momento(valor)
    return f"{momento.astimezone(FUSO):%d/%m às %H:%M}" if momento else "data desconhecida"


def _desde(valor: object, sem_data: str) -> str:
    return f"desde {_quando(valor)}" if valor else sem_data


def _data_ou_nada(valor: object) -> bool:
    return valor is None or _momento(valor) is not None


def _nome(valor: object) -> bool:
    return isinstance(valor, str) and NOME.fullmatch(valor) is not None


def _posicao(valor: object) -> bool:
    return type(valor) is int and 1 <= valor <= 99


def _papel(valor: object) -> bool:
    return isinstance(valor, str) and valor in PAPEIS


def _aumentos(valor: object) -> bool:
    """{"<atributo>": quanto subiu}. A chave é texto porque o JSON do banco não guarda chave numérica."""
    conhecidos = {str(a) for a in armazenamento.NOMES}
    return isinstance(valor, dict) and bool(valor) and all(
        a in conhecidos and type(n) is int and n > 0 for a, n in valor.items())


def _numero(valor: object, maximo: float) -> bool:
    return type(valor) in (int, float) and 0 <= valor <= maximo


def _lista_de_aumentos(d: dict) -> str:
    return ", ".join(f"{armazenamento.NOMES[int(a)]} (atributo {a}) +{n}" for a, n in (d.get("aumentos") or {}).items())


# Os campos que cada tipo aceita em `dados`, e a conferência de cada um.
CAMPOS: dict[str, dict[str, Callable[[object], bool]]] = {
    "backup_atrasado": {"nome": _nome, "ultimo_ok": _data_ou_nada},
    "backup_sem_resultado": {"nome": _nome},
    "backup_invalido": {"nome": _nome},
    "pluggy_falhando": {"ultima_boa": _data_ou_nada},
    "pluggy_atrasado": {"ultima_boa": _data_ou_nada},
    "pluggy_conexao_erro": {"posicao": _posicao, "status": lambda v: v in (*STATUS_RUINS, STATUS_DESCONHECIDO)},
    "pluggy_conexao_parada": {"posicao": _posicao, "atualizado_em": _data_ou_nada},
    "disco_setores": {"papel": _papel, "aumentos": _aumentos},
    "disco_erros": {"papel": _papel, "aumentos": _aumentos},
    "disco_partidas": {"papel": _papel, "por_dia": lambda v: type(v) is int and v > 0},
    "disco_sem_leitura": {"papel": _papel, "ultima": _data_ou_nada},
    "disco_uso": {"papel": _papel, "uso_pct": lambda v: _numero(v, 100)},
    "disco_nao_montado": {"papel": _papel},
}

# (assunto, o que está errado). Só valores conferidos por CAMPOS entram no texto.
TEXTOS: dict[str, Callable[[dict], tuple[str, str]]] = {
    "backup_atrasado": lambda d: (
        f"backup {d.get('nome')}",
        f"Sem resultado bom {_desde(d.get('ultimo_ok'), 'registrado')} (limite: 26 h)."),
    "backup_sem_resultado": lambda d: (f"backup {d.get('nome')}", "O arquivo de resultado não existe."),
    "backup_invalido": lambda d: (f"backup {d.get('nome')}", "O arquivo de resultado não pôde ser lido."),
    "pluggy_falhando": lambda d: (
        "sincronização do Pluggy",
        f"As duas últimas rodadas falharam. Sem rodada boa {_desde(d.get('ultima_boa'), 'registrada')}."),
    "pluggy_atrasado": lambda d: (
        "sincronização do Pluggy", f"Sem rodada boa {_desde(d.get('ultima_boa'), 'registrada')} (limite: 13 h)."),
    "pluggy_conexao_erro": lambda d: (
        f"conexão {d.get('posicao')} do Pluggy",
        f"O estado da conexão é {d.get('status')}. Confira a conexão no Meu Pluggy."),
    "pluggy_conexao_parada": lambda d: (
        f"conexão {d.get('posicao')} do Pluggy",
        f"O banco não manda dado novo desde {_quando(d.get('atualizado_em'))} (limite: 48 h)."),
    "disco_setores": lambda d: (f"setores do {d.get('papel')}", f"Subiu em 7 dias: {_lista_de_aumentos(d)}."),
    "disco_erros": lambda d: (f"erros do {d.get('papel')}", f"Subiu em 7 dias: {_lista_de_aumentos(d)}."),
    "disco_partidas": lambda d: (
        f"liga e desliga do {d.get('papel')}",
        f"{d.get('por_dia')} partidas no último dia medido (limite: {LIMITE_PARTIDAS})."),
    "disco_sem_leitura": lambda d: (
        f"leitura do {d.get('papel')}",
        f"O smartd não registra o disco {_desde(d.get('ultima'), 'nenhuma vez')} (limite: 3 dias)."),
    "disco_uso": lambda d: (
        f"espaço do {d.get('papel')}", f"{d.get('uso_pct')}% em uso (limite: {LIMITE_USO.get(d.get('papel'))}%)."),
    "disco_nao_montado": lambda d: (f"{d.get('papel')}", "A última cópia não achou o disco montado."),
}


def _descrever(a: Alerta) -> tuple[str, str]:
    # Tipo sem texto (linha de uma versão mais nova) não pode travar a fila de envio.
    fazer = TEXTOS.get(a.tipo)
    return fazer(a.dados or {}) if fazer else ("alerta da casa", "Veja em consultar_alertas.")


def montar(a: Alerta, avisado: bool = False) -> tuple[str, str]:
    """Título e texto do aviso. Resolvido sem o dono ter sido avisado da abertura: os dois momentos num só aviso."""
    assunto, problema = _descrever(a)
    if a.resolvido_em is None:
        rotulo = "Alerta crítico" if a.gravidade == "critico" else "Alerta"
        return f"{rotulo}: {assunto}", f"{problema} Aberto em {_quando(a.aberto_em)}."
    periodo = f"Aberto em {_quando(a.aberto_em)}, resolvido em {_quando(a.resolvido_em)}."
    if avisado:
        return f"Resolvido: {assunto}", f"A checagem não aponta mais o problema. {periodo}"
    return f"Alerta já resolvido: {assunto}", f"{problema} A checagem não aponta mais o problema. {periodo}"


# ---------------- Conciliação ----------------


def _utc(momento: datetime | None) -> datetime | None:
    if momento is None:
        return None
    return (momento if momento.tzinfo else momento.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _conferir_achado(origem: str, a: Achado) -> None:
    """Barreira do que vai para o banco e para o aviso. A mensagem não repete o valor recusado."""
    campos = CAMPOS.get(a.tipo)
    if campos is None:
        raise ValueError("alerta com tipo sem texto fixo")
    if not a.chave.startswith(f"{origem}:") or len(a.chave) > 120:
        raise ValueError(f"alerta {a.tipo}: a chave precisa começar pela origem")
    if set(a.dados) != set(campos) or not all(vale(a.dados[c]) for c, vale in campos.items()):
        raise ValueError(f"alerta {a.tipo}: dados fora do formato")


def conciliar(bancos: Bancos, origem: str, achados: Iterable[Achado], agora: datetime,
              sem_leitura: Container[str] = ()) -> dict:
    """Põe os alertas da `origem` de acordo com `achados`, numa transação. Só chame se a origem foi lida inteira.

    `sem_leitura`: as chaves que não puderam ser conferidas agora, numa origem de várias partes. Ficam como estão.

    Se o problema continua com outro tipo (o arquivo sumiu e antes estava atrasado), é o mesmo alerta: nada de novo
    aviso, e `tipo` e `dados` ficam os da abertura. Só abrir e resolver vão para a auditoria; `visto_em` muda a cada
    5 min.
    """
    agora = _utc(agora)
    vistos: dict[str, Achado] = {}
    for a in achados:
        _conferir_achado(origem, a)
        vistos.setdefault(a.chave, a)
    resultado = {"abertos": 0, "continuam": 0, "resolvidos": 0}
    with bancos.escrita.begin() as s:
        def auditar(alerta_id: int, acao: str, chave: str, tipo: str) -> None:
            s.add(Auditoria(ferramenta=FERRAMENTA, tabela="alertas", registro_id=alerta_id, acao=acao,
                            dados={"chave": chave, "tipo": tipo}, autor=AUTOR))

        abertos = {x.chave: x for x in s.scalars(select(Alerta).where(
            Alerta.origem == origem, Alerta.resolvido_em.is_(None)).order_by(Alerta.id).with_for_update())}
        for chave, alerta in abertos.items():
            if (achado := vistos.get(chave)) is None:
                if chave in sem_leitura:
                    continue
                alerta.resolvido_em = agora
                auditar(alerta.id, "resolver", chave, alerta.tipo)
                resultado["resolvidos"] += 1
                continue
            alerta.visto_em = agora
            if achado.tipo == alerta.tipo and achado.dados != alerta.dados:
                alerta.dados = dict(achado.dados)
            resultado["continuam"] += 1
        inserir = postgresql.insert if s.get_bind().dialect.name == "postgresql" else sqlite.insert
        for chave, achado in vistos.items():
            if chave in abertos:
                continue
            novo = s.scalar(inserir(Alerta.__table__).values(
                origem=origem, chave=chave, gravidade=achado.gravidade, tipo=achado.tipo, dados=dict(achado.dados),
                aberto_em=agora, visto_em=agora).on_conflict_do_nothing(
                index_elements=["chave"], index_where=text("resolvido_em IS NULL")).returning(Alerta.__table__.c.id))
            if novo is not None:  # None: outro processo abriu o mesmo alerta agora
                auditar(novo, "abrir", chave, achado.tipo)
                resultado["abertos"] += 1
    return resultado


# ---------------- Origem: backup ----------------


class ConfigAlertas(BaseSettings):
    # O erro de configuração vai para o log: sem o valor, que em DISCOS_PAPEIS poderia ter número de série.
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore", hide_input_in_errors=True)

    # Pasta dos resultados das cópias (scripts/lib.sh, registrar_resultado), no SSD. No container, só leitura.
    resultados_dir: str = ""
    # Nomes dos resultados a vigiar, com vírgula (ex.: assistente,paperless,fotos). Vazio desliga a origem `backup`.
    alertas_backups: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Origem `disco` (armazenamento.py). DISCOS_PAPEIS: `<modelo>=<papel>`, com vírgula; vazio desliga. Aqui, {papel: modelo}.
    discos_papeis: Annotated[dict[str, str], NoDecode] = Field(default_factory=dict)
    smartd_dir: str = ""  # histórico do smartd; no container, só leitura
    hd_alerta_arquivo: str = ""  # o único arquivo que o worker grava; vazio não grava

    @field_validator("discos_papeis", mode="before")
    @classmethod
    def _separar_papeis(cls, v):
        return armazenamento.separar_papeis(v) if isinstance(v, str) else v

    @field_validator("alertas_backups", mode="before")
    @classmethod
    def _separar(cls, v):
        if isinstance(v, str):
            v = [x.strip() for x in v.split(",") if x.strip()]
        if not all(_nome(x) for x in v):
            raise ValueError("ALERTAS_BACKUPS: use nomes com letras minúsculas, números, '-' e '_', separados por vírgula.")
        return list(dict.fromkeys(v))


def _ler_resultado(pasta: Path, nome: str) -> object:
    """O JSON de um resultado de cópia; None se for inválido ou grande demais."""
    with open(pasta / f"{nome}.json", "rb") as f:
        bruto = f.read(TAMANHO_RESULTADO + 1)
    try:
        return json.loads(bruto) if len(bruto) <= TAMANHO_RESULTADO else None
    except (ValueError, RecursionError):
        return None


def _achado_do_backup(pasta: Path, nome: str, agora: datetime) -> Achado | None:
    def achado(tipo: str, **dados) -> Achado:
        return Achado(f"backup:{nome}", tipo, "critico", {"nome": nome, **dados})

    try:
        conteudo = _ler_resultado(pasta, nome)
    except FileNotFoundError:
        return achado("backup_sem_resultado")
    except OSError:  # sem permissão, é uma pasta...: não dá para dizer que o backup está bom
        return achado("backup_invalido")
    if not isinstance(conteudo, dict) or "ultimo_ok" not in conteudo:
        return achado("backup_invalido")
    if conteudo["ultimo_ok"] is None:  # nunca houve cópia boa
        return achado("backup_atrasado", ultimo_ok=None)
    ultimo = _momento(conteudo["ultimo_ok"])
    if ultimo is None or ultimo > agora + FOLGA_RELOGIO:
        return achado("backup_invalido")
    if agora - ultimo > LIMITE_BACKUP:
        return achado("backup_atrasado", ultimo_ok=ultimo.isoformat())
    return None


def achados_backup(cfg: ConfigAlertas, agora: datetime) -> list[Achado]:
    """Regra 3 da Ficha 25: backup sem resultado bom há mais de 26 h. Lê só o SSD; nunca toca o HD (regra 4)."""
    pasta = Path(cfg.resultados_dir)
    if not cfg.resultados_dir or not pasta.is_dir():
        raise OSError("RESULTADOS_DIR não é uma pasta")
    return [a for nome in cfg.alertas_backups if (a := _achado_do_backup(pasta, nome, agora)) is not None]


# ---------------- Origens: pluggy e pluggy-item ----------------


def achados_pluggy(bancos: Bancos, agora: datetime) -> list[Achado]:
    """Duas rodadas seguidas com falha, ou nenhuma boa há mais de 13 h. Sem nenhuma rodada, o worker não está em uso."""
    rodadas = select(Sincronizacao).where(Sincronizacao.worker == "pluggy")
    recente = (Sincronizacao.inicio.desc(), Sincronizacao.id.desc())
    with bancos.leitura() as s:
        ultimas = s.scalars(rodadas.order_by(*recente).limit(2)).all()
        if not ultimas:
            return []
        boa = s.scalar(rodadas.where(Sincronizacao.ok.is_(True)).order_by(*recente).limit(1))
        primeira = s.scalar(rodadas.order_by(Sincronizacao.inicio, Sincronizacao.id).limit(1))
    if len(ultimas) == 2 and not any(r.ok for r in ultimas):
        tipo = "pluggy_falhando"
    elif agora - _utc((boa or primeira).inicio) > LIMITE_PLUGGY:
        tipo = "pluggy_atrasado"
    else:
        return []
    return [Achado("pluggy:sincronizacao", tipo, "aviso",
                   {"ultima_boa": _utc(boa.inicio).isoformat() if boa else None})]


def achados_itens(itens: list[dict], agora: datetime) -> list[Achado]:
    """Conexões com erro ou sem dado novo há mais de 48 h (PLANO 13.5). A conexão é a posição na lista, nunca o id."""
    achados = []
    for posicao, item in enumerate(itens, 1):
        chave, status = f"pluggy-item:conexao-{posicao}", item.get("status")
        if status not in STATUS_BONS:
            status = status if status in STATUS_RUINS else STATUS_DESCONHECIDO
            achados.append(Achado(chave, "pluggy_conexao_erro", "aviso", {"posicao": posicao, "status": status}))
            continue
        atualizado = _momento(item.get("lastUpdatedAt"))  # ausente ou ilegível: não dá para medir a idade
        if atualizado is not None and agora - atualizado > LIMITE_CONEXAO:
            achados.append(Achado(chave, "pluggy_conexao_parada", "aviso",
                                  {"posicao": posicao, "atualizado_em": atualizado.isoformat()}))
    return achados


def conferir_itens(bancos: Bancos, itens: list[dict], agora: datetime) -> None:
    """Chamado pelo worker do Pluggy com todos os itens já lidos. Erro aqui nunca atrapalha a sincronização."""
    _sem_derrubar(bancos, "pluggy-item", lambda: achados_itens(itens, agora), agora)


# ---------------- Origem: disco ----------------


def _espaco_do_hd(cfg: ConfigAlertas, agora: datetime) -> Espaco:
    """O HD como a última cópia o viu: o campo `disco` do resultado mais novo. O HD não é tocado."""
    vistos = []
    for nome in cfg.alertas_backups:
        if nome in RESULTADOS_SEM_HD:
            continue
        try:
            conteudo = _ler_resultado(Path(cfg.resultados_dir), nome)
        except OSError:  # a origem `backup` já avisa
            continue
        if not isinstance(conteudo, dict) or "disco" not in conteudo:
            continue
        fim = _momento(conteudo.get("fim"))
        if fim is not None and fim <= agora + FOLGA_RELOGIO:
            vistos.append((fim, conteudo["disco"]))
    if not vistos:
        return Espaco()
    disco = max(vistos, key=lambda x: x[0])[1]
    if disco is None:  # a pasta de destino não existia
        return Espaco(montado=False)
    if not isinstance(disco, dict) or type(disco.get("separado")) is not bool:
        return Espaco()
    if not disco["separado"]:  # a pasta existia, mas no disco do sistema
        return Espaco(montado=False)
    uso, livre = disco.get("uso_pct"), disco.get("livre_gb")
    return Espaco(True, uso if _numero(uso, 100) else None, livre if _numero(livre, 1e6) else None)


def achados_disco(discos: Iterable[Disco], agora: datetime) -> tuple[list[Achado], set[str]]:
    """Os problemas de cada disco e as chaves que não puderam ser conferidas (essas não abrem nem resolvem)."""
    achados: list[Achado] = []
    sem_leitura: set[str] = set()
    for d in discos:
        def chave(parte: str, d: Disco = d) -> str:
            return f"disco:{PAPEIS[d.papel]}:{parte}"

        def achar(parte: str, tipo: str, gravidade: str, d: Disco = d, **dados) -> None:
            achados.append(Achado(chave(parte), tipo, gravidade, {"papel": d.papel, **dados}))

        if d.ultima is None:  # ilegível ou sem nenhuma leitura: o que estava aberto continua
            sem_leitura |= {chave("setores"), chave("erros"), chave("partidas")}
        for parte, gravidade, atributos in (("setores", "critico", armazenamento.SETORES),
                                            ("erros", "aviso", armazenamento.ERROS)):
            if subiu := {str(a): d.aumentos[a] for a in atributos if d.aumentos.get(a)}:
                achar(parte, f"disco_{parte}", gravidade, aumentos=subiu)
        if d.partidas_por_dia is not None and d.partidas_por_dia > LIMITE_PARTIDAS:
            achar("partidas", "disco_partidas", "aviso", por_dia=d.partidas_por_dia)
        if not d.lido:
            sem_leitura.add(chave("leitura"))
        elif d.papel == HD and (d.ultima is None or agora - d.ultima > LIMITE_LEITURA_HD):
            achar("leitura", "disco_sem_leitura", "aviso", ultima=d.ultima.isoformat() if d.ultima else None)

        if d.espaco.montado is None:
            sem_leitura.add(chave("montagem"))
        elif not d.espaco.montado:
            achar("montagem", "disco_nao_montado", "critico")
        if d.espaco.uso_pct is None:
            sem_leitura.add(chave("uso"))
        elif d.espaco.uso_pct > LIMITE_USO[d.papel]:
            achar("uso", "disco_uso", "aviso", uso_pct=d.espaco.uso_pct)
    return achados, sem_leitura


def conferir_disco(bancos: Bancos, cfg: ConfigAlertas, agora: datetime) -> None:
    """Mede, concilia e grava o hd-alerta.json. `setores` segue o alerta aberto: falha de leitura não libera a câmera."""
    try:
        discos = armazenamento.medir(cfg.discos_papeis, cfg.smartd_dir, cfg.resultados_dir, _espaco_do_hd(cfg, agora),
                                     agora)
        achados, sem_leitura = achados_disco(discos, agora)
        _sem_derrubar(bancos, "disco", lambda: achados, agora, sem_leitura)
        if not cfg.hd_alerta_arquivo:
            return
        with bancos.leitura() as s:
            aberto = s.scalar(select(Alerta.id).where(Alerta.chave == CHAVE_SETORES_HD, Alerta.resolvido_em.is_(None)))
        setores = aberto is not None or any(a.chave == CHAVE_SETORES_HD for a in achados)
        armazenamento.gravar(cfg.hd_alerta_arquivo, setores, discos, agora)
    except Exception as e:  # sem a mensagem: poderia levar nome de arquivo com número de série
        log.error("alertas: não consegui medir os discos ou gravar o hd-alerta.json (%s)", type(e).__name__)


# ---------------- Rodada e consulta ----------------


def _sem_derrubar(bancos: Bancos, origem: str, ler: Callable[[], list[Achado]], agora: datetime,
                  sem_leitura: Container[str] = ()) -> None:
    try:
        r = conciliar(bancos, origem, ler(), agora, sem_leitura)
        if r["abertos"] or r["resolvidos"]:
            log.info("alertas: %s: %d abertos, %d resolvidos", origem, r["abertos"], r["resolvidos"])
    except Exception as e:  # sem traceback: a mensagem poderia levar parâmetro de SQL ou caminho para o log
        log.error("alertas: não consegui conferir %s (%s)", origem, type(e).__name__)


def conferir(bancos: Bancos, cfg: ConfigAlertas, agora: datetime | None = None) -> None:
    """Uma checagem das origens do laço. Uma origem com erro não impede a outra; nada sobe para o laço."""
    agora = agora or datetime.now(timezone.utc)
    if cfg.alertas_backups:
        _sem_derrubar(bancos, "backup", lambda: achados_backup(cfg, agora), agora)
    _sem_derrubar(bancos, "pluggy", lambda: achados_pluggy(bancos, agora), agora)
    if cfg.discos_papeis:
        conferir_disco(bancos, cfg, agora)


def listar(bancos: Bancos, abertos: bool, dias: int, agora: datetime | None = None) -> dict:
    """Os alertas abertos e, sem `abertos`, também os resolvidos nos últimos `dias`. Mais novos primeiro."""
    limite = _utc(agora or datetime.now(timezone.utc)) - timedelta(days=dias)
    em_aberto = Alerta.resolvido_em.is_(None)
    q = select(Alerta).where(em_aberto if abertos else or_(em_aberto, Alerta.resolvido_em >= limite))
    with bancos.leitura() as s:
        linhas = s.scalars(q.order_by(em_aberto.desc(), Alerta.id.desc()).limit(MAX_ITENS + 1)).all()

    def local(momento: datetime | None) -> str | None:
        return _utc(momento).astimezone(FUSO).isoformat(timespec="seconds") if momento else None

    itens = []
    for a in linhas[:MAX_ITENS]:
        assunto, problema = _descrever(a)
        itens.append({"id": a.id, "origem": a.origem, "gravidade": a.gravidade, "assunto": assunto,
                      "problema": problema, "aberto_em": local(a.aberto_em), "visto_em": local(a.visto_em),
                      "resolvido_em": local(a.resolvido_em)})
    return {"itens": itens, "cortado": len(linhas) > MAX_ITENS}
