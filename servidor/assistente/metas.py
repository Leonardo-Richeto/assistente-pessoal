"""Metas e revisão da semana (Ficha 25, passo C9): medida por regra, sem IA. O envio é de `notificacoes.py`.

- Uma meta em vigor por tipo, até 3 no total. O alvo é do dono; meta sem alvo só mostra o medido.
- Semana de segunda a domingo, em `America/Sao_Paulo`. A mediana é das 4 semanas anteriores que têm dado.
- Sem dado é `None`, nunca zero, e não conta como falha. Zero só quando houve medida na semana:
  - horas: alguma sessão medida, de qualquer projeto. A sessão entra inteira na semana em que terminou, como em
    `consultar_tempo_projetos`;
  - treinos: passos ou frequência cardíaca na semana, sinal de que o `export.zip` importado chega até ela.
- Só leitura (`bancos.leitura`). O log leva só o tipo da meta e o do erro, nunca valor de saúde.
"""

import logging
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from statistics import median
from typing import Literal, NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import saude_consulta, tempo_projetos
from .db import Bancos
from .modelos import Meta, SaudeAmostra
from .segredos import tirar_segredos

log = logging.getLogger("assistente.metas")

FUSO = ZoneInfo("America/Sao_Paulo")
DOMINGO = 6  # date.weekday()
HORARIO = time(19, 0)
LIMITE_ENVIO = time(23, 0)  # daqui em diante a revisão da semana não sai mais
SEMANAS_MEDIANA = 4
MAX_NOME = 60
PERGUNTA = "O que muda na próxima?"
SEM_DADO = "sem dado"

Tipo = Literal["horas_projeto", "treinos_semana", "sono_medio"]
UNIDADES: dict[str, str] = {"horas_projeto": "h", "treinos_semana": "treinos", "sono_medio": "h"}
ALVO_MAXIMO: dict[str, int] = {"horas_projeto": 168, "treinos_semana": 50, "sono_medio": 24}


class Medida(NamedTuple):
    valor: float | None  # None = sem dado
    nota: str | None = None  # o que falta na medida ou em que ela se baseia


def _numero(v: float | Decimal) -> str:
    """Até duas casas, sem zero à toa: 8,5 e 10."""
    return f"{v:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def _valor(tipo: str, v: float | Decimal) -> str:
    return _numero(v) + (" h" if UNIDADES[tipo] == "h" else "")


def nome(tipo: str, projeto: str | None) -> str:
    if tipo == "horas_projeto":
        return "Horas em " + " ".join(tirar_segredos(projeto or "").split())[:MAX_NOME]
    return {"treinos_semana": "Treinos na semana", "sono_medio": "Sono médio"}[tipo]


def descrever(tipo: str, projeto: str | None, alvo: Decimal | None) -> str:
    return f"{nome(tipo, projeto)}, " + ("sem alvo" if alvo is None else f"alvo {_valor(tipo, alvo)}")


def em_vigor(s: Session) -> list[Meta]:
    return list(s.scalars(select(Meta).where(Meta.desfeito.is_(False)).order_by(Meta.tipo)))


# ---------------- Medida de uma semana ----------------


def _horas(s: Session, projeto: str, segunda: date, hoje: date, tz: ZoneInfo) -> Medida:
    de, ate = saude_consulta._janela(segunda, segunda + timedelta(days=6), tz)
    linhas = tempo_projetos.por_projeto_e_semana(s.execute(tempo_projetos.ultimas_versoes(de, ate)).all(), tz)
    do_projeto = [x for x in linhas if x["projeto"].casefold() == projeto.casefold()]
    medidas = [x["horas_ativas"] for x in do_projeto if x["horas_ativas"] is not None]
    if medidas:
        falta = any(x["sessoes_sem_medida"] or x["sessoes_parciais"] for x in do_projeto)
        return Medida(round(sum(medidas), 2), "no mínimo: há sessão sem medida completa" if falta else None)
    if do_projeto or all(x["horas_ativas"] is None for x in linhas):
        return Medida(None)
    return Medida(0.0)


def _treinos(s: Session, projeto: str | None, segunda: date, hoje: date, tz: ZoneInfo) -> Medida:
    domingo = segunda + timedelta(days=6)
    treinos = saude_consulta.treinos(s, segunda, domingo, tz)
    de, ate = saude_consulta._janela(segunda, domingo, tz)
    # Tipos que o relógio e o iPhone gravam todo dia; o filtro por tipo usa o índice (tipo, inicio).
    ultima = s.scalar(select(func.max(SaudeAmostra.inicio)).where(
        SaudeAmostra.tipo.in_([saude_consulta.METRICAS[m][0] for m in ("passos", "frequencia_cardiaca")]),
        SaudeAmostra.inicio >= de, SaudeAmostra.inicio < ate, SaudeAmostra.desfeito.is_(False)))
    dias = [date.fromisoformat(t["data"]) for t in treinos]
    if ultima is not None:
        dias.append(saude_consulta._utc(ultima).astimezone(tz).date())
    if not dias:
        return Medida(None)
    return Medida(float(len(treinos)), f"dados até {max(dias):%d/%m}" if max(dias) < min(hoje, domingo) else None)


def _sono(s: Session, projeto: str | None, segunda: date, hoje: date, tz: ZoneInfo) -> Medida:
    noites = saude_consulta.noites(s, segunda, segunda + timedelta(days=6), tz)
    if not noites:
        return Medida(None)
    n = len(noites)
    return Medida(round(sum(x["horas"] for x in noites) / n, 2), f"média de {n} noite{'s' if n > 1 else ''}")


_MEDIR: dict[str, Callable[..., Medida]] = {"horas_projeto": _horas, "treinos_semana": _treinos, "sono_medio": _sono}


def segunda_de(agora: datetime, tz: ZoneInfo) -> date:
    return tempo_projetos.segunda_da_semana(agora, tz)


def medir(s: Session, meta: Meta, agora: datetime, tz: ZoneInfo) -> dict:
    """Feito na semana de `agora`, alvo e mediana das 4 semanas anteriores. `None` = sem dado (ou sem alvo)."""
    segunda, hoje = segunda_de(agora, tz), agora.astimezone(tz).date()

    def semana(atras: int) -> Medida:
        return _MEDIR[meta.tipo](s, meta.projeto, segunda - timedelta(weeks=atras), hoje, tz)

    atual = semana(0)
    anteriores = [v for v in (semana(i).valor for i in range(1, SEMANAS_MEDIANA + 1)) if v is not None]
    return {"id": meta.id, "tipo": meta.tipo, "projeto": meta.projeto, "unidade": UNIDADES[meta.tipo],
            "alvo": None if meta.alvo is None else float(meta.alvo), "feito": atual.valor, "nota": atual.nota,
            "mediana_4_semanas": round(median(anteriores), 2) if anteriores else None,
            "semanas_com_dado": len(anteriores)}


# ---------------- Mensagem de domingo ----------------


def linha(m: dict) -> str:
    """Uma linha por meta. Sem dado, o alvo não aparece: não há o que comparar nem cobrar."""
    tipo, detalhes = m["tipo"], [m["nota"]] if m["nota"] else []
    if m["feito"] is None:
        texto = SEM_DADO
    else:
        texto = _valor(tipo, m["feito"]) + (f" de {_valor(tipo, m['alvo'])}" if m["alvo"] is not None else "")
    if (n := m["semanas_com_dado"]) == SEMANAS_MEDIANA:
        detalhes.append(f"mediana das {n} semanas anteriores: {_valor(tipo, m['mediana_4_semanas'])}")
    elif n:
        quais = "1 semana anterior" if n == 1 else f"{n} semanas anteriores"
        detalhes.append(f"mediana de {quais} com dado: {_valor(tipo, m['mediana_4_semanas'])}")
    return f"{nome(tipo, m['projeto'])}: {texto}" + (f" ({'; '.join(detalhes)})" if detalhes else "")


def montar(bancos: Bancos, agora: datetime, tz: ZoneInfo = FUSO) -> tuple[str, str] | None:
    """Título e texto da revisão da semana; None sem meta em vigor. Leitura que falha vira "Não consegui ler"."""
    segunda = segunda_de(agora, tz)
    titulo = f"Revisão da semana de {segunda:%d/%m} a {segunda + timedelta(days=6):%d/%m}"
    linhas = []
    try:
        with bancos.leitura() as s:
            metas = em_vigor(s)
    except Exception as e:  # noqa: BLE001 - uma falha aqui não pode travar a caixa de saída
        log.warning("revisão da semana: não consegui ler as metas (%s)", type(e).__name__)
        return titulo, "Não consegui ler as metas."
    if not metas:
        return None
    for meta in metas:
        try:
            with bancos.leitura() as s:  # uma sessão por meta: o erro de uma não derruba as outras
                linhas.append(linha(medir(s, meta, agora, tz)))
        except Exception as e:  # noqa: BLE001 - sem a mensagem, que poderia levar valor
            log.warning("revisão da semana: não consegui ler %s (%s)", meta.tipo, type(e).__name__)
            linhas.append(f"{nome(meta.tipo, meta.projeto)}: não consegui ler.")
    return titulo, "\n".join([*linhas, "", PERGUNTA])
