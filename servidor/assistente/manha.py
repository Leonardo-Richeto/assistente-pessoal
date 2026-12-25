"""Resumo da manhã (Ficha 13, passo C8): montado por regra, sem IA, e enviado pela caixa de saída (`notificacoes.py`).

- Um bloco por assunto, na ordem da ficha. Cada bloco devolve as suas linhas; o que falha vira "não consegui ler" e não
  derruba os outros. O log leva só o nome do bloco e o tipo do erro, nunca a mensagem, que poderia ter texto de nota.
- Até `MAX_LINHAS` linhas, divididas entre os blocos; o que sobra de um vira "(e mais N)".
- Só leitura: banco por `bancos.leitura` e, do vault, só a nota `onde-parei`. Saúde não entra.
- O texto é montado na hora do envio e não é gravado. Nome de loja e texto de nota são dado, nunca instrução.
"""

import logging
import re
from collections import Counter
from collections.abc import Callable
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from . import alertas
from .banco import _brl
from .db import Bancos
from .modelos import Gasto, Sessao, Trabalho, TrabalhoDecisao
from .segredos import tirar_segredos
from .vault import ONDE_PAREI_CAMINHO, _ler_para_contexto, _secao_andamento
from .workers.pluggy import _parte_da_loja

log = logging.getLogger("assistente.manha")

FUSO = ZoneInfo("America/Sao_Paulo")
HORARIO = time(6, 30)
LIMITE_ENVIO = time(12, 0)  # daqui em diante o resumo do dia não sai mais
HORA_DA_NOITE = time(20, 0)  # "à noite": desde esta hora de ontem, a do resumo da fila
MAX_LINHAS = 12
MAX_PROXIMO = 120
MAX_NOME = 60
SEM_NOVIDADE = "Sem novidade."

_INICIO_DE_ITEM = re.compile(r"(?:[-*+]|\d+\.|#{3,6})[ \t]+(?!pr[óo]ximo\b)", re.IGNORECASE)
_MARCADOR = re.compile(r"^\s*(?:(?:[-*+]|\d+\.|#{3,6})[ \t]+)?(?:\[[ xX]\][ \t]*)?")
_FEITO = re.compile(r"^(?:[-*+]|\d+\.)[ \t]+\[[xX]\]")
_PROXIMO = re.compile(r"pr[óo]ximo:", re.IGNORECASE)
_LINK = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")
_FIM_DO_NOME = re.compile(r":|\.\s| [—–·-] |;| \(")


def _limpo(texto: str, limite: int) -> str:
    """Texto de fora em uma linha só, sem segredo (tirado antes do corte) e com até `limite` caracteres."""
    texto = " ".join(tirar_segredos(" ".join(texto.split())).split())
    return texto if len(texto) <= limite else texto[:limite - 1].rstrip() + "…"


# ---------------- Blocos: cada um devolve as suas linhas ----------------


def bloco_alertas(bancos: Bancos, agora: datetime) -> list[str]:
    itens = alertas.listar(bancos, True, 1, agora)["itens"]
    itens.sort(key=lambda a: a["gravidade"] != "critico")
    return [f"Alerta{' crítico' if a['gravidade'] == 'critico' else ''}: {a['assunto']}. {a['problema']}"
            for a in itens]


def bloco_entregas(bancos: Bancos, titular: str, agora: datetime) -> list[str]:
    ontem = agora.astimezone(FUSO).date() - timedelta(days=1)
    desde = datetime.combine(ontem, HORA_DA_NOITE, FUSO).astimezone(timezone.utc)
    with bancos.leitura() as s:
        trabalhos = s.execute(select(Trabalho.id, Trabalho.projeto, Trabalho.estado).where(
            Trabalho.titular == titular, Trabalho.estado.in_(("concluido", "falhou")),
            Trabalho.encerrado_em >= desde).order_by(Trabalho.estado.desc(), Trabalho.id)).all()  # falhas antes
    linhas = [f"VM: trabalho {t.id} ({_limpo(t.projeto, MAX_NOME)}) falhou" for t in trabalhos if t.estado == "falhou"]
    if entregues := Counter(_limpo(t.projeto, MAX_NOME) for t in trabalhos if t.estado == "concluido"):
        linhas.append("VM entregou: " + ", ".join(f"{n} em {projeto}" for projeto, n in entregues.most_common()))
    return linhas


def bloco_decisoes(bancos: Bancos, titular: str) -> list[str]:
    with bancos.leitura() as s:
        ids = s.scalars(select(TrabalhoDecisao.trabalho_id).join(
            Trabalho, Trabalho.id == TrabalhoDecisao.trabalho_id).where(
            TrabalhoDecisao.titular == titular, TrabalhoDecisao.estado == "pendente",
            TrabalhoDecisao.geracao == Trabalho.geracao).order_by(TrabalhoDecisao.id)).all()
    return [f"Decisão esperando no trabalho {i}" for i in ids]


def bloco_gastos(bancos: Bancos, agora: datetime) -> list[str]:
    """Os gastos de ontem: o total na primeira linha e um por linha, do maior para o menor."""
    ontem = agora.astimezone(FUSO).date() - timedelta(days=1)
    with bancos.leitura() as s:
        gastos = s.scalars(select(Gasto).where(
            Gasto.data == ontem, Gasto.desfeito.is_(False), Gasto.previsto.is_(False))
            .order_by(Gasto.valor.desc(), Gasto.id)).all()
    if not gastos:
        return []
    total = f"Gastos de ontem: {_brl(sum(g.valor for g in gastos))} em {len(gastos)}"
    return [total] + [f"{_brl(g.valor)} em {_limpo(_parte_da_loja(g.descricao), MAX_NOME)}" for g in gastos]


def bloco_a_conferir(bancos: Bancos) -> list[str]:
    with bancos.leitura() as s:
        quantos = s.scalar(select(func.count(Gasto.id)).where(Gasto.conferido.is_(False), Gasto.desfeito.is_(False)))
    return [f"Gastos a conferir: {quantos}"] if quantos else []


def bloco_horas(bancos: Bancos, agora: datetime) -> list[str]:
    """Horas ativas de ontem por projeto. A sessão retomada traz o total dela: desconta o que já havia antes de ontem."""
    hoje = datetime.combine(agora.astimezone(FUSO).date(), time.min, FUSO)
    inicio, fim = (hoje - timedelta(days=1)).astimezone(timezone.utc), hoje.astimezone(timezone.utc)
    ordem = (Sessao.fim, Sessao.id)  # a última de cada sessão, nesta ordem, é a que fica no dicionário
    with bancos.leitura() as s:
        ontem = {x.sessao: x for x in s.scalars(select(Sessao).where(Sessao.fim >= inicio, Sessao.fim < fim)
                                                .order_by(*ordem))}
        antes = {x.sessao: x.ativo_min or 0 for x in s.scalars(select(Sessao).where(
            Sessao.sessao.in_(ontem), Sessao.fim < inicio).order_by(*ordem))} if ontem else {}
    minutos: dict[str, int] = {}
    sem_medida = set()
    for x in ontem.values():
        if x.ativo_min is None:
            sem_medida.add(x.projeto)
        else:
            minutos[x.projeto] = minutos.get(x.projeto, 0) + max(0, x.ativo_min - antes.get(x.sessao, 0))
    partes = [f"{_limpo(p, MAX_NOME)} {f'{m / 60:.1f}'.replace('.', ',')} h"
              for p, m in sorted(minutos.items(), key=lambda par: (-par[1], par[0])) if m]
    partes += [f"{_limpo(p, MAX_NOME)} sem medida" for p in sorted(sem_medida - minutos.keys())]
    return ["Horas de ontem: " + ", ".join(partes)] if partes else []


def proximas_acoes(secao: str) -> list[tuple[str, str]]:
    """(assunto, próxima ação) de cada item da seção que tem "Próximo:". Item marcado como feito fica de fora."""
    itens: list[list[str]] = []
    for linha in tirar_segredos(secao).splitlines():
        if not linha.strip():
            continue
        if not itens or _INICIO_DE_ITEM.match(linha):
            itens.append([])
        itens[-1].append(_LINK.sub(r"\1", linha).replace("**", "").replace("__", "").replace("`", ""))
    saida = []
    for item in itens:
        if _FEITO.match(item[0]):
            continue
        for i, linha in enumerate(item):
            if achado := _PROXIMO.search(linha):
                acao = linha[achado.end():].strip() or (_MARCADOR.sub("", item[i + 1]) if i + 1 < len(item) else "")
                titulo = _MARCADOR.sub("", item[0])
                nome = "" if _PROXIMO.match(titulo) else _FIM_DO_NOME.split(titulo, maxsplit=1)[0]
                if acao.strip():
                    saida.append((_limpo(nome, MAX_NOME), _limpo(acao, MAX_PROXIMO)))
                break
    return saida


def bloco_proximas(vault_path: str) -> list[str]:
    """Do `onde-parei.md`, só a seção "Trabalho em andamento". Sem vault, nota ou seção: erro ("não consegui ler")."""
    texto = _ler_para_contexto(Path(vault_path), ONDE_PAREI_CAMINHO) if vault_path else None
    secao = None if texto is None else _secao_andamento(texto)
    if secao is None:
        raise LookupError("sem a seção de trabalho em andamento")
    por_assunto: dict[str, str] = {}
    for nome, acao in proximas_acoes(secao):  # um por projeto: vale o primeiro, o mais novo da nota
        por_assunto.setdefault(nome or acao, f"Próximo em {nome}: {acao}" if nome else f"Próximo: {acao}")
    return list(por_assunto.values())


# ---------------- Montagem ----------------


def distribuir(blocos: list[list[str]], maximo: int = MAX_LINHAS) -> list[str]:
    """Uma linha por bloco de cada vez, até o máximo: um bloco grande não tira os outros. A sobra vira "(e mais N)"."""
    cotas = [0] * len(blocos)
    livres = maximo
    while livres and any(c < len(b) for c, b in zip(cotas, blocos)):
        for i, bloco in enumerate(blocos):
            if livres and cotas[i] < len(bloco):
                cotas[i] += 1
                livres -= 1
    linhas = []
    for bloco, cota in zip(blocos, cotas):
        mostradas = bloco[:cota]
        if mostradas and len(bloco) > cota:
            mostradas[-1] += f" (e mais {len(bloco) - cota})"
        linhas += mostradas
    return linhas


def montar(bancos: Bancos, titular: str, vault_path: str, agora: datetime) -> tuple[str, str]:
    """Título e texto do resumo. Nunca falha por causa de uma fonte."""
    fontes: list[tuple[str, Callable[[], list[str]]]] = [
        ("os alertas", lambda: bloco_alertas(bancos, agora)),
        ("as entregas da VM", lambda: bloco_entregas(bancos, titular, agora)),
        ("as decisões", lambda: bloco_decisoes(bancos, titular)),
        ("os gastos de ontem", lambda: bloco_gastos(bancos, agora)),
        ("os gastos a conferir", lambda: bloco_a_conferir(bancos)),
        ("as horas de ontem", lambda: bloco_horas(bancos, agora)),
        ("as próximas ações", lambda: bloco_proximas(vault_path)),
    ]
    blocos = []
    for nome, ler in fontes:
        try:
            blocos.append(ler())
        except Exception as e:  # noqa: BLE001 - sem a mensagem nem o traceback: poderiam levar texto de nota
            log.warning("resumo da manhã: não consegui ler %s (%s)", nome, type(e).__name__)
            blocos.append([f"Não consegui ler {nome}."])
    texto = "\n".join(distribuir(blocos)) or SEM_NOVIDADE
    return f"Resumo da manhã de {agora.astimezone(FUSO):%d/%m}", texto
