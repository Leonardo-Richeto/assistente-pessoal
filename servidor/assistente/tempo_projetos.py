"""Tempo ativo, commits e tokens das sessões do Claude Code por projeto e semana (Passo C6).

`ultimas_versoes` monta a consulta (a versão mais nova de cada sessão); o resto são funções puras sobre as linhas dela.
Quem usa: `consultar_tempo_projetos` (banco.py) e a meta de horas (metas.py).
"""

from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Select, and_, func, select

from .modelos import Sessao
from .sessoes import CAMPOS_TOKENS


def ultimas_versoes(de: datetime, ate: datetime) -> Select:
    """Sessões terminadas em [de, ate), em UTC. Só a versão mais nova de cada uma, mesmo que termine depois do período:
    a sessão retomada noutra semana não conta nas duas."""
    ultima = (select(Sessao.sessao, func.max(Sessao.fim).label("fim")).where(Sessao.fim >= de)
              .group_by(Sessao.sessao).subquery())
    return (select(Sessao.projeto, Sessao.fim, Sessao.ativo_min, Sessao.tokens, Sessao.commits, Sessao.parcial)
            .join(ultima, and_(Sessao.sessao == ultima.c.sessao, Sessao.fim == ultima.c.fim))
            .where(Sessao.fim < ate))


def segunda_da_semana(momento: datetime, tz: ZoneInfo) -> date:
    """Segunda-feira da semana do momento, no fuso local. O SQLite (testes) devolve em UTC, sem fuso."""
    dia = (momento if momento.tzinfo else momento.replace(tzinfo=timezone.utc)).astimezone(tz).date()
    return dia - timedelta(days=dia.weekday())


def commits_distintos(ids: Iterable[str]) -> int:
    """O mesmo commit pode vir com o id em tamanhos diferentes: o id que é o começo de outro é o mesmo commit."""
    ordenados = sorted(set(ids))
    return sum(not seguinte.startswith(atual) for atual, seguinte in zip(ordenados, ordenados[1:] + [""]))


def _tokens(sessoes: list[Any]) -> dict | None:
    """Soma por modelo; None se nenhuma sessão tem medida."""
    medidas = [s.tokens for s in sessoes if s.tokens is not None]
    if not medidas:
        return None
    total: dict[str, dict[str, int]] = {}
    for tokens in medidas:
        for modelo, contagem in tokens.items():
            soma = total.setdefault(modelo, dict.fromkeys(CAMPOS_TOKENS, 0))
            for campo in CAMPOS_TOKENS:
                soma[campo] += contagem[campo]
    return dict(sorted(total.items()))


def por_projeto_e_semana(sessoes: Iterable[Any], tz: ZoneInfo) -> list[dict]:
    """Uma linha por projeto e semana do fim da sessão: a semana mais nova antes; nela, o projeto com mais horas."""
    grupos: dict[tuple[date, str], list[Any]] = defaultdict(list)
    for s in sessoes:
        grupos[segunda_da_semana(s.fim, tz), s.projeto].append(s)

    linhas = []
    for (segunda, projeto), grupo in grupos.items():
        ativos = [s.ativo_min for s in grupo if s.ativo_min is not None]
        linhas.append({
            "projeto": projeto,
            "semana": {"inicio": segunda.isoformat(), "fim": (segunda + timedelta(days=6)).isoformat()},
            "horas_ativas": round(sum(ativos) / 60, 2) if ativos else None,
            "sessoes": len(grupo),
            "sessoes_sem_medida": len(grupo) - len(ativos),
            "sessoes_parciais": sum(bool(s.parcial) for s in grupo),
            "commits": commits_distintos(c["id"] for s in grupo for c in s.commits or []),
            "tokens": _tokens(grupo),
        })
    linhas.sort(key=lambda x: (-date.fromisoformat(x["semana"]["inicio"]).toordinal(), -(x["horas_ativas"] or 0),
                               x["projeto"]))
    return linhas
