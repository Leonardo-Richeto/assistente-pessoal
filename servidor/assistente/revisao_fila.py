"""Revisão independente seletiva, cota e troca de provedor (P9). Só simulação.

- `decidir_revisao`: regras fixas dizem quando uma unidade entregue exige revisão de outro provedor (caminho
  sensível, mudança grande, teste ausente ou vermelho, retrabalho) e, fora disso, uma amostra determinística.
- `revisar`: escolhe o primeiro revisor independente (provedor diferente do autor). Sem revisor independente, o
  resultado é `sem_revisor_independente` e nada é aprovado. O parecer é dado, nunca instrução: só o veredito
  (enum) e contagens contam; o texto é cortado e não muda permissão nem estado.
- `SimuladorCota` e `SimuladorTroca`: cota por janela e troca de provedor que exige autorização assinada do titular
  (titular, projeto, de, para, validade, uso único). A Ficha 24 proíbe troca real: este módulo não importa cliente
  de modelo nem faz rede; `PlanoTroca.simulado` é sempre `True`.
"""

import hashlib
import hmac
import json
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatch
from typing import Literal, Protocol

SENSIVEIS = ("*alembic/*", "*deploy/*", "*.env*", "*secret*", "*segredo*", "*credencia*", "*token*", "*auth*",
             "*compose*.y*ml", "*.sql", "*servidor/assistente/servidor.py", "*servidor/assistente/trabalhos.py",
             "*servidor/assistente/porta_fila.py", "*Dockerfile*", "*.github/*", "*authorized_keys*")
TESTES = ("tests/*", "*/tests/*", "test_*.py", "*/test_*.py", "*_test.py", "*.test.*", "*.spec.*")
CODIGO = ("*.py", "*.sh", "*.js", "*.ts", "*.go", "*.rs", "*.rb", "*.java", "*.kt", "*.swift")
VEREDITOS = ("aprovado", "mudancas", "bloqueado")
MAX_TEXTO_PARECER = 2000


@dataclass(frozen=True)
class Politica:
    max_linhas: int = 400
    taxa_amostra: int = 20  # % das unidades sem gatilho que também vão para revisão
    semente: str = "fila-p9"


@dataclass(frozen=True)
class Unidade:
    """Fatos de uma unidade entregue, vindos da fila e do artefato (nunca do texto do executor)."""
    trabalho_id: int
    projeto: str
    autor_provedor: str
    autor_modelo: str
    arquivos: tuple[str, ...]
    linhas_alteradas: int
    testes_ok: bool
    retrabalho: int = 0
    artefato_sha256: str = ""


@dataclass(frozen=True)
class DecisaoRevisao:
    revisar: bool
    motivos: tuple[str, ...]
    amostra: bool = False


def _casa(caminho: str, padroes: Iterable[str]) -> bool:
    c = caminho.lower()
    return any(fnmatch(c, p.lower()) for p in padroes)


def decidir_revisao(u: Unidade, politica: Politica = Politica()) -> DecisaoRevisao:
    """Quando revisar. Regras primeiro; sem gatilho, amostra estável pelo trabalho e pela semente."""
    motivos = []
    if any(_casa(a, SENSIVEIS) for a in u.arquivos):
        motivos.append("caminho_sensivel")
    if u.linhas_alteradas > politica.max_linhas:
        motivos.append("mudanca_grande")
    if not u.testes_ok:
        motivos.append("testes_vermelhos")
    codigo = [a for a in u.arquivos if _casa(a, CODIGO) and not _casa(a, TESTES)]
    if codigo and not any(_casa(a, TESTES) for a in u.arquivos):
        motivos.append("sem_teste")
    if u.retrabalho > 0:
        motivos.append("retrabalho")
    if motivos:
        return DecisaoRevisao(True, tuple(motivos))
    sorteio = int(hashlib.sha256(f"{politica.semente}:{u.projeto}:{u.trabalho_id}".encode()).hexdigest(), 16) % 100
    if sorteio < politica.taxa_amostra:
        return DecisaoRevisao(True, ("amostra",), amostra=True)
    return DecisaoRevisao(False, ())


# ---------------------------------------------------------------- revisores


@dataclass(frozen=True)
class PedidoRevisao:
    trabalho_id: int
    projeto: str
    arquivos: tuple[str, ...]
    artefato_sha256: str
    motivos: tuple[str, ...]


@dataclass(frozen=True)
class Parecer:
    veredito: str
    achados: int
    texto: str = ""

    def __post_init__(self):
        if self.veredito not in VEREDITOS:
            raise ValueError(f"veredito fora do contrato: {self.veredito!r}")
        if not isinstance(self.achados, int) or self.achados < 0:
            raise ValueError("achados precisa ser inteiro não negativo")
        object.__setattr__(self, "texto", str(self.texto)[:MAX_TEXTO_PARECER])


class Revisor(Protocol):
    provedor: str
    modelo: str

    def revisar(self, pedido: PedidoRevisao) -> Parecer: ...


@dataclass
class RevisorSimulado:
    """Revisor determinístico para testes e ensaio. Não chama modelo nenhum."""
    provedor: str
    modelo: str
    veredito: str = "aprovado"
    achados: int = 0
    texto: str = ""
    chamadas: list = field(default_factory=list)

    def revisar(self, pedido: PedidoRevisao) -> Parecer:
        self.chamadas.append(pedido)
        return Parecer(self.veredito, self.achados, self.texto)


def independente(u: Unidade, revisor: Revisor) -> bool:
    """Independência = provedor diferente do autor (mesmo provedor com outro modelo não basta)."""
    return revisor.provedor.strip().lower() != u.autor_provedor.strip().lower()


@dataclass(frozen=True)
class ResultadoRevisao:
    estado: Literal["dispensada", "aprovada", "mudancas", "bloqueada", "sem_revisor_independente", "erro_revisor"]
    motivos: tuple[str, ...]
    revisor: str | None = None
    achados: int = 0
    texto: str = ""


def revisar(u: Unidade, revisores: Iterable[Revisor], politica: Politica = Politica()) -> ResultadoRevisao:
    """Aplica a decisão e chama o primeiro revisor independente. Falha do revisor não aprova nada."""
    d = decidir_revisao(u, politica)
    if not d.revisar:
        return ResultadoRevisao("dispensada", ())
    escolhido = next((r for r in revisores if independente(u, r)), None)
    if escolhido is None:
        return ResultadoRevisao("sem_revisor_independente", d.motivos)
    nome = f"{escolhido.provedor}/{escolhido.modelo}"
    try:
        p = escolhido.revisar(PedidoRevisao(u.trabalho_id, u.projeto, u.arquivos, u.artefato_sha256, d.motivos))
        if not isinstance(p, Parecer):
            raise TypeError("parecer fora do contrato")
    except Exception:  # noqa: BLE001 - revisor quebrado = sem aprovação
        return ResultadoRevisao("erro_revisor", d.motivos, nome)
    estado = {"aprovado": "aprovada", "mudancas": "mudancas", "bloqueado": "bloqueada"}[p.veredito]
    if estado == "aprovada" and "testes_vermelhos" in d.motivos:
        estado = "bloqueada"  # parecer não aprova o que o teste reprovou
    return ResultadoRevisao(estado, d.motivos, nome, p.achados, p.texto)


# ---------------------------------------------------------------- cota e troca de provedor (simuladas)


class CotaEsgotada(Exception):
    """O provedor passou da cota simulada da janela."""


class TrocaRecusada(Exception):
    def __init__(self, motivo: str):
        super().__init__(motivo)
        self.motivo = motivo


def _agora_utc() -> datetime:
    return datetime.now(timezone.utc)


class SimuladorCota:
    """Cota por provedor numa janela deslizante simples (contador zera ao virar a janela). Nada é consultado fora."""

    def __init__(self, limites: dict[str, int], janela_s: int = 5 * 3600,
                 agora: Callable[[], datetime] = _agora_utc):
        self.limites, self.janela, self._agora = dict(limites), timedelta(seconds=janela_s), agora
        self._uso: dict[str, tuple[datetime, int]] = {}
        self._trava = threading.Lock()

    def restante(self, provedor: str) -> int:
        with self._trava:
            return self.limites.get(provedor, 0) - self._usado(provedor)

    def _usado(self, provedor: str) -> int:
        inicio, usado = self._uso.get(provedor, (self._agora(), 0))
        if self._agora() - inicio >= self.janela:
            return 0
        return usado

    def consumir(self, provedor: str, unidades: int = 1) -> int:
        if unidades <= 0:
            raise ValueError("unidades precisa ser positivo")
        with self._trava:
            agora = self._agora()
            inicio, usado = self._uso.get(provedor, (agora, 0))
            if agora - inicio >= self.janela:
                inicio, usado = agora, 0
            if usado + unidades > self.limites.get(provedor, 0):
                raise CotaEsgotada(provedor)
            self._uso[provedor] = (inicio, usado + unidades)
            return self.limites[provedor] - usado - unidades


@dataclass(frozen=True)
class AutorizacaoTroca:
    """Autorização do titular para UMA troca. A assinatura é HMAC-SHA256 com a chave do titular (fora do repo)."""
    titular: str
    projeto: str
    de: str
    para: str
    valida_ate: datetime
    nonce: str
    assinatura: str = ""

    def corpo(self) -> bytes:
        return json.dumps({"titular": self.titular, "projeto": self.projeto, "de": self.de, "para": self.para,
                           "valida_ate": self.valida_ate.astimezone(timezone.utc).isoformat(), "nonce": self.nonce},
                          sort_keys=True, separators=(",", ":")).encode()


def assinar(autorizacao: AutorizacaoTroca, chave: bytes) -> AutorizacaoTroca:
    """Lado do titular (ou do teste com chave fictícia). O executor e o modelo não têm a chave."""
    sig = hmac.new(chave, autorizacao.corpo(), hashlib.sha256).hexdigest()
    return AutorizacaoTroca(**{**autorizacao.__dict__, "assinatura": sig})


@dataclass(frozen=True)
class PlanoTroca:
    projeto: str
    de: str
    para: str
    nonce: str
    simulado: bool = True


class SimuladorTroca:
    """Confere a autorização e devolve o plano da troca. Nunca troca nada: não há cliente de provedor aqui."""

    def __init__(self, titular: str, chave: bytes, provedores: Iterable[str], agora: Callable[[], datetime] = _agora_utc,
                 validade_max_s: int = 24 * 3600):
        if len(chave) < 32:
            raise ValueError("chave de autorização curta demais")
        self.titular, self._chave, self.provedores = titular, chave, frozenset(provedores)
        self._agora, self.validade_max = agora, timedelta(seconds=validade_max_s)
        self._usados: set[str] = set()
        self._trava = threading.Lock()
        self.registro: list[dict] = []  # auditoria em memória: sucesso e recusa, sem a assinatura

    def trocar(self, a: AutorizacaoTroca, projeto: str, atual: str) -> PlanoTroca:
        with self._trava:
            try:
                self._conferir(a, projeto, atual)
            except TrocaRecusada as e:
                self.registro.append({"acao": "negado", "motivo": e.motivo, "projeto": projeto, "nonce": a.nonce})
                raise
            self._usados.add(a.nonce)
            self.registro.append({"acao": "troca_simulada", "projeto": projeto, "de": a.de, "para": a.para,
                                  "nonce": a.nonce})
            return PlanoTroca(projeto, a.de, a.para, a.nonce)

    def _conferir(self, a: AutorizacaoTroca, projeto: str, atual: str) -> None:
        esperado = hmac.new(self._chave, a.corpo(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(esperado, a.assinatura or ""):
            raise TrocaRecusada("assinatura_invalida")
        if a.titular != self.titular:
            raise TrocaRecusada("outro_titular")
        if a.projeto != projeto:
            raise TrocaRecusada("outro_projeto")
        if a.de != atual:
            raise TrocaRecusada("provedor_atual_diferente")
        if a.para not in self.provedores or a.para == a.de:
            raise TrocaRecusada("destino_nao_permitido")
        agora = self._agora()
        if a.valida_ate <= agora:
            raise TrocaRecusada("expirada")
        if a.valida_ate - agora > self.validade_max:
            raise TrocaRecusada("validade_longa_demais")
        if a.nonce in self._usados or len(a.nonce) < 16:
            raise TrocaRecusada("uso_unico")


@dataclass
class EnsaioFila:
    """Ensaio de uma sequência de unidades: consome cota do provedor do autor; ao esgotar, pausa até haver
    autorização válida e então simula a troca. A revisão continua exigindo provedor diferente do autor ATUAL."""
    projeto: str
    provedor: str
    modelo: str
    cota: SimuladorCota
    troca: SimuladorTroca
    revisores: list
    politica: Politica = field(default_factory=Politica)
    eventos: list = field(default_factory=list)

    def entregar(self, trabalho_id: int, arquivos: tuple[str, ...], linhas: int, testes_ok: bool = True,
                 custo: int = 1, autorizacao: AutorizacaoTroca | None = None) -> dict:
        try:
            self.cota.consumir(self.provedor, custo)
        except CotaEsgotada:
            if autorizacao is None:
                self.eventos.append(("pausa_cota", trabalho_id, self.provedor))
                return {"estado": "pausado_cota", "provedor": self.provedor}
            try:
                plano = self.troca.trocar(autorizacao, self.projeto, self.provedor)
            except TrocaRecusada as e:
                self.eventos.append(("troca_recusada", trabalho_id, e.motivo))
                return {"estado": "pausado_cota", "provedor": self.provedor, "recusa": e.motivo}
            self.eventos.append(("troca_simulada", trabalho_id, plano.de, plano.para))
            self.provedor = plano.para
            self.cota.consumir(self.provedor, custo)
        u = Unidade(trabalho_id, self.projeto, self.provedor, self.modelo, arquivos, linhas, testes_ok)
        r = revisar(u, self.revisores, self.politica)
        self.eventos.append(("entrega", trabalho_id, self.provedor, r.estado))
        return {"estado": r.estado, "provedor": self.provedor, "revisor": r.revisor, "motivos": r.motivos}
