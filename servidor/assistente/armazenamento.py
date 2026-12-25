"""Saúde do armazenamento (Ficha 25, docs/ALERTAS.md): o histórico do `smartd`, o uso dos discos e o hd-alerta.json.

- Só lê o SSD: os CSV do `smartd` e a pasta de resultados. Nunca abre a pasta do HD de backup.
- O nome do CSV tem o número de série do disco. Ele nunca sai daqui: nem no retorno, nem no log, nem no arquivo gravado.
  O disco é o papel ("SSD", "HD de backup") e o modelo, os dois vindos de DISCOS_PAPEIS.
- Conta o aumento, não o valor: em alguns modelos o bruto é composto, e valor alto e parado não é problema novo.
- `gravar` deixa a última medição em hd-alerta.json. A cópia da câmera lê `setores`; `consultar` lê o resto.
"""

import json
import logging
import re
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("assistente.armazenamento")

FUSO = ZoneInfo("America/Sao_Paulo")

SSD, HD = "SSD", "HD de backup"
PAPEIS = {SSD: "ssd", HD: "hd"}  # papel -> como entra na chave do alerta

SETORES = (5, 187, 197, 198)
ERROS = (184, 199)
PARTIDAS = 4
NOMES = {
    4: "partidas do motor",
    5: "setores realocados",
    184: "erros internos de transferência",
    187: "erros sem correção",
    197: "setores pendentes",
    198: "setores ilegíveis",
    199: "erros no cabo",
}

JANELA = timedelta(days=7)
UM_DIA = timedelta(days=1)
FOLGA_FUTURO = timedelta(days=1)  # leitura com data além disto (relógio errado) não conta
FIM_DO_CSV = 512 * 1024
TAMANHO_GRAVADO = 8 * 1024
MEDICAO_ANTIGA = timedelta(minutes=20)  # o worker mede a cada 5 min

# Como o smartd escreve o modelo no nome do arquivo: o que não é letra nem número vira `_`; o hífen separa a série.
MODELO = re.compile(r"[A-Za-z0-9_]{1,40}")
_CAMPO = re.compile(r"(\d{1,3});(\d{1,3});(\d{1,20});")


def separar_papeis(valor: str) -> dict[str, str]:
    """`<modelo>=<papel>,...` -> {papel: modelo}. A mensagem de erro não repete o valor: poderia ter número de série."""
    papeis: dict[str, str] = {}
    for parte in filter(None, (p.strip() for p in valor.split(","))):
        modelo, _, papel = (x.strip() for x in parte.partition("="))
        if not MODELO.fullmatch(modelo):
            raise ValueError("DISCOS_PAPEIS: use o modelo como no nome do arquivo do smartd, só até o primeiro hífen.")
        if papel not in PAPEIS:
            raise ValueError(f"DISCOS_PAPEIS: o papel é um destes: {', '.join(PAPEIS)}.")
        if papel in papeis or modelo in papeis.values():
            raise ValueError("DISCOS_PAPEIS: um modelo por papel e um papel por modelo.")
        papeis[papel] = modelo
    return papeis


# ---------------- Histórico do smartd ----------------


@dataclass(frozen=True)
class Leitura:
    momento: datetime
    valores: dict[int, int]  # atributo -> valor bruto


def _ler_linha(linha: str) -> Leitura | None:
    """`data;` e, para cada atributo, tabulação e `id;normalizado;bruto;`. A data é a hora local do i7."""
    data, *campos = linha.strip().split("\t")
    try:
        momento = datetime.strptime(data.strip(), "%Y-%m-%d %H:%M:%S;").replace(tzinfo=FUSO).astimezone(timezone.utc)
    except ValueError:
        return None
    partes = [m for c in campos if (m := _CAMPO.fullmatch(c.strip()))]
    return Leitura(momento, {int(m[1]): int(m[3]) for m in partes}) if partes else None


def ler_csv(arquivo: Path, agora: datetime) -> list[Leitura]:
    """As leituras do fim do arquivo, na ordem em que foram escritas. Linha cortada ou ilegível fica de fora."""
    with open(arquivo, "rb") as f:
        inicio = max(0, f.seek(0, 2) - FIM_DO_CSV)
        f.seek(inicio)
        linhas = f.read(FIM_DO_CSV).split(b"\n")[:-1]  # o último pedaço ainda não tem fim de linha
    if inicio:
        linhas = linhas[1:]
    leituras = (_ler_linha(x.decode("ascii", "replace")) for x in linhas)
    return [x for x in leituras if x and x.momento <= agora + FOLGA_FUTURO]


def _ultima(leituras: list[Leitura]) -> datetime | None:
    return max((x.momento for x in leituras), default=None)


def ler_historico(pasta: Path, modelo: str, agora: datetime) -> list[Leitura]:
    """Histórico do disco em uso deste modelo; vazio se não há arquivo.

    Cada número de série tem o seu arquivo. Disco trocado por outro igual: vale o de leitura mais nova, sozinho, para o
    contador de um nunca ser comparado com o do outro.
    """
    if not pasta.is_dir():
        raise NotADirectoryError("SMARTD_DIR não é uma pasta")
    historicos = [ler_csv(p, agora) for p in pasta.iterdir()
                  if p.name.startswith(f"attrlog.{modelo}-") and p.name.endswith(".ata.csv")]
    return max(filter(None, historicos), key=_ultima, default=[])


def _subida(leituras: list[Leitura], atributo: int, periodo: timedelta) -> tuple[int, float] | None:
    """(quanto subiu no período até a última leitura, dias medidos), ou None se o disco não tem o atributo.

    Soma as subidas entre leituras seguidas: setor pendente que subiu e voltou a zero também conta.
    """
    serie = [(x.momento, x.valores[atributo]) for x in leituras if atributo in x.valores]
    if not serie:
        return None
    inicio = _ultima(leituras) - periodo
    primeira = next((i for i, (momento, _) in enumerate(serie) if momento >= inicio), len(serie) - 1)
    serie = serie[max(0, primeira - 1):]  # a leitura anterior ao período é o ponto de partida
    subida = sum(max(0, b - a) for (_, a), (_, b) in zip(serie, serie[1:]))
    return subida, (serie[-1][0] - serie[0][0]) / UM_DIA


# ---------------- Medição ----------------


@dataclass(frozen=True)
class Espaco:
    """Uso de um disco. None = não deu para saber."""

    montado: bool | None = None
    uso_pct: float | None = None
    livre_gb: float | None = None


@dataclass(frozen=True)
class Disco:
    papel: str
    modelo: str
    lido: bool  # False: o histórico não pôde ser lido (diferente de lido e sem nenhuma leitura)
    ultima: datetime | None = None
    valores: dict[int, int] = field(default_factory=dict)
    aumentos: dict[int, int] = field(default_factory=dict)  # em 7 dias
    partidas_por_dia: int | None = None
    espaco: Espaco = Espaco()


def espaco_da_pasta(pasta: str) -> Espaco:
    """Uso do disco em que a pasta está, com a mesma conta de scripts/lib.sh."""
    if not pasta or not Path(pasta).is_dir():
        raise NotADirectoryError("a pasta não existe")
    uso = shutil.disk_usage(pasta)
    return Espaco(True, round(100 * uso.used / (uso.used + uso.free), 1), round(uso.free / 1024 ** 3, 1))


def _medir_disco(papel: str, modelo: str, pasta: Path, espaco: Espaco, agora: datetime) -> Disco:
    try:
        leituras = ler_historico(pasta, modelo, agora)
    except OSError as e:  # só o tipo do erro: a mensagem levaria o nome do arquivo, com o número de série
        log.error("armazenamento: não consegui ler o histórico do %s (%s)", papel, type(e).__name__)
        return Disco(papel, modelo, lido=False, espaco=espaco)
    if not leituras:
        return Disco(papel, modelo, lido=True, espaco=espaco)
    valores = {a: v for x in leituras for a, v in x.valores.items() if a in NOMES}
    subidas = {a: s[0] for a in (*SETORES, *ERROS) if (s := _subida(leituras, a, JANELA))}
    partidas = _subida(leituras, PARTIDAS, UM_DIA)
    # Menos de um dia medido não é projetado para o dia inteiro.
    por_dia = round(partidas[0] / max(1.0, partidas[1])) if partidas else None
    return Disco(papel, modelo, True, _ultima(leituras), valores, subidas, por_dia, espaco)


def medir(papeis: dict[str, str], smartd_dir: str, pasta_no_ssd: str, espaco_hd: Espaco, agora: datetime) -> list[Disco]:
    """Mede cada disco configurado. Uma parte ilegível não impede as outras."""
    discos = []
    for papel, modelo in papeis.items():
        espaco = espaco_hd
        if papel == SSD:
            try:
                espaco = espaco_da_pasta(pasta_no_ssd)
            except OSError as e:
                log.error("armazenamento: não consegui medir o uso do SSD (%s)", type(e).__name__)
                espaco = Espaco()
        # Path("") seria a pasta atual.
        discos.append(_medir_disco(papel, modelo, Path(smartd_dir or "/nao-configurada"), espaco, agora))
    return discos


# ---------------- hd-alerta.json ----------------


def _local(momento: datetime | None) -> str | None:
    return momento.astimezone(FUSO).isoformat(timespec="seconds") if momento else None


def _resumo(d: Disco) -> dict:
    atributos = [{"id": a, "nome": NOMES[a], "valor": v, "aumento_7d": d.aumentos.get(a)}
                 for a, v in sorted(d.valores.items()) if a != PARTIDAS]
    return {"papel": d.papel, "modelo": d.modelo, "ultima_leitura": _local(d.ultima), "atributos": atributos,
            "partidas": d.valores.get(PARTIDAS), "partidas_por_dia": d.partidas_por_dia, "montado": d.espaco.montado,
            "uso_pct": d.espaco.uso_pct, "livre_gb": d.espaco.livre_gb}


def gravar(arquivo: str, setores: bool, discos: Iterable[Disco], agora: datetime) -> None:
    """Grava a medição por cima, sem criar o arquivo: ele é montado sozinho no contêiner, e a pasta não é gravável.

    O tamanho é sempre o mesmo (espaços no fim valem em JSON), para quem lê nunca achar o arquivo vazio ou pela metade.
    """
    if not Path(arquivo).is_file():
        raise FileNotFoundError("hd-alerta.json não foi criado ou não é um arquivo")
    dados = {"formato": 1, "setores": setores, "atualizado_em": _local(agora), "discos": [_resumo(d) for d in discos]}
    bruto = json.dumps(dados, ensure_ascii=False).encode()
    if len(bruto) >= TAMANHO_GRAVADO:
        raise ValueError("medição grande demais para o hd-alerta.json")
    with open(arquivo, "r+b", buffering=0) as f:
        f.write(bruto.ljust(TAMANHO_GRAVADO - 1) + b"\n")
        f.truncate(TAMANHO_GRAVADO)


def consultar(arquivo: str, agora: datetime | None = None) -> dict:
    """A última medição gravada pelo worker."""
    vazio = {"medido_em": None, "discos": [], "aviso": "Sem medição. Confira a configuração em docs/ALERTAS.md."}
    if not arquivo or not Path(arquivo).is_file():
        return vazio
    try:
        with open(arquivo, "rb") as f:
            dados = json.loads(f.read(TAMANHO_GRAVADO))
        medido = datetime.fromisoformat(dados["atualizado_em"])
        antiga = (agora or datetime.now(timezone.utc)) - medido > MEDICAO_ANTIGA
        return {"medido_em": dados["atualizado_em"], "discos": dados["discos"],
                "aviso": "Medição antiga: o serviço workers pode estar parado." if antiga else None}
    except (OSError, ValueError, KeyError, TypeError):
        return vazio
