"""Métricas das entregas da fila (P10): cinco entregas do piloto comparadas com a linha de base.

- Cada medida é uma linha imutável em `metricas_entregas` com `origem` explícita: `sintetica` (ensaio) ou `medida`
  (medição real). Nada é apagado; corrigir = gravar em outro lote.
- O relatório recusa misturar origens e marca o resultado sintético com o rótulo SINTETICO e
  `vale_para_aceite = False`. Medição real só existe quando alguém grava `origem="medida"` com números reais.
- Meta (D32, 2026-12-19): nas cinco entregas do piloto, no máximo 1 decisão DISPENSÁVEL no total (decisão que chegou
  ao Leonardo sem precisar) e defeitos médios do piloto não piores que os da linha de base. Decisões NECESSÁRIAS só
  são registradas e não contam contra. O Leonardo anota em cada decisão se precisava chegar a ele; a medida guarda
  as contagens por entrega. Tempo humano, saúde, custo, interrupções e retrabalho são só informativos.
- `contadores_da_fila` deriva da própria fila o que dá para contar (interrupções e retrabalho); tempo humano,
  custo, defeitos e saúde não são inventados: vêm de quem mede.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select

from .db import Bancos
from .modelos import (ORIGENS_METRICA, GRUPOS_METRICA, Auditoria, MetricaEntrega, TrabalhoArtefato, TrabalhoDecisao,
                      TrabalhoPausa)

FERRAMENTA = "metricas_fila"
N_ENTREGAS = 5
MAX_DISPENSAVEIS = 1
CAMPOS = ("tempo_humano_min", "custo_centavos", "interrupcoes", "retrabalho", "defeitos", "saude")
DECISOES = ("decisoes_dispensaveis", "decisoes_necessarias")  # fora de CAMPOS: contam em total, não em média
ROTULO_SINTETICO = "SINTETICO — dados de ensaio, não é medição real"


class ErroMetrica(ValueError):
    """Medida ou relatório recusado."""


def _agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def _nome(valor: str, campo: str) -> str:
    valor = str(valor).strip()
    if not 1 <= len(valor) <= 80 or not all(c.isalnum() or c in "-_." for c in valor):
        raise ErroMetrica(f"{campo} inválido (1 a 80 caracteres: letras, números, - _ .)")
    return valor


def _numero(valor, campo: str, inteiro: bool, teto: float) -> float | int:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)) or (inteiro and not isinstance(valor, int)):
        raise ErroMetrica(f"{campo} precisa ser {'inteiro' if inteiro else 'número'}")
    if not 0 <= valor <= teto:
        raise ErroMetrica(f"{campo} fora do intervalo 0..{teto}")
    return valor


@dataclass(frozen=True)
class Medida:
    origem: str
    grupo: str
    lote: str
    entrega: str
    tempo_humano_min: float
    custo_centavos: int
    interrupcoes: int
    retrabalho: int
    defeitos: int
    saude: int
    trabalho_id: int | None = None
    decisoes_dispensaveis: int = 0
    decisoes_necessarias: int = 0

    def __post_init__(self):
        if self.origem not in ORIGENS_METRICA:
            raise ErroMetrica("origem precisa ser 'sintetica' ou 'medida'")
        if self.grupo not in GRUPOS_METRICA:
            raise ErroMetrica("grupo precisa ser 'linha_de_base' ou 'piloto'")
        object.__setattr__(self, "lote", _nome(self.lote, "lote"))
        object.__setattr__(self, "entrega", _nome(self.entrega, "entrega"))
        _numero(self.tempo_humano_min, "tempo_humano_min", False, 100_000)
        _numero(self.custo_centavos, "custo_centavos", True, 100_000_000)
        for campo in ("interrupcoes", "retrabalho", "defeitos"):
            _numero(getattr(self, campo), campo, True, 10_000)
        _numero(self.saude, "saude", True, 100)
        for campo in ("decisoes_dispensaveis", "decisoes_necessarias"):
            _numero(getattr(self, campo), campo, True, 10_000)
        if self.trabalho_id is not None:
            _numero(self.trabalho_id, "trabalho_id", True, 2**31 - 1)

    def valores(self) -> dict:
        return {c: getattr(self, c) for c in CAMPOS}

    def decisoes(self) -> dict:
        return {c: getattr(self, c) for c in DECISOES}


class Metricas:
    def __init__(self, bancos: Bancos, agora: Callable[[], datetime] | None = None):
        self.bancos = bancos
        self._agora = agora or _agora_utc

    def registrar(self, m: Medida, autor: str) -> dict:
        """Grava uma medida (só INSERT) com auditoria. Repetir a mesma medida devolve a mesma linha."""
        with self.bancos.escrita.begin() as s:
            antiga = s.scalars(select(MetricaEntrega).where(
                MetricaEntrega.lote == m.lote, MetricaEntrega.entrega == m.entrega)).first()
            if antiga is not None:
                if (antiga.origem, antiga.grupo, antiga.trabalho_id, self._valores(antiga)) != (
                        m.origem, m.grupo, m.trabalho_id, {**m.valores(), **m.decisoes()}):
                    raise ErroMetrica("essa entrega já tem outra medida neste lote; grave a correção em outro lote")
                return {"id": antiga.id, "repetido": True, "confirmacao": f"Medida {antiga.id} já registrada."}
            linha = MetricaEntrega(criado_em=self._agora(), origem=m.origem, grupo=m.grupo, lote=m.lote,
                                   entrega=m.entrega, trabalho_id=m.trabalho_id, **m.valores(), **m.decisoes())
            s.add(linha)
            s.flush()
            s.add(Auditoria(ferramenta=FERRAMENTA, tabela="metricas_entregas", registro_id=linha.id, acao="criar",
                            dados={"origem": m.origem, "grupo": m.grupo, "lote": m.lote, "entrega": m.entrega},
                            autor=autor))
            rotulo = " (sintética)" if m.origem == "sintetica" else ""
            return {"id": linha.id, "repetido": False,
                    "confirmacao": f"Medida {linha.id} de {m.entrega} no lote {m.lote}{rotulo} registrada."}

    @staticmethod
    def _valores(linha: MetricaEntrega) -> dict:
        return {c: getattr(linha, c) for c in CAMPOS + DECISOES}

    def contadores_da_fila(self, trabalho_id: int) -> dict:
        """O que a fila já sabe contar: perguntas e pausas (interrupções) e voltas além da primeira (retrabalho)."""
        with self.bancos.leitura() as s:
            da_pausa = select(TrabalhoPausa.decisao_id).where(TrabalhoPausa.decisao_id.is_not(None))
            perguntas = s.scalar(select(func.count(TrabalhoDecisao.id)).where(
                TrabalhoDecisao.trabalho_id == trabalho_id, TrabalhoDecisao.id.not_in(da_pausa)))  # pausa conta 1
            pausas = s.scalar(select(func.count(TrabalhoPausa.id)).where(TrabalhoPausa.trabalho_id == trabalho_id))
            voltas = s.scalar(select(func.count(TrabalhoArtefato.id)).where(
                TrabalhoArtefato.trabalho_id == trabalho_id, TrabalhoArtefato.direcao == "volta"))
        return {"interrupcoes": perguntas + pausas, "retrabalho": max(0, voltas - 1)}

    def _lote(self, lote: str) -> list[MetricaEntrega]:
        with self.bancos.leitura() as s:
            return list(s.scalars(select(MetricaEntrega).where(
                MetricaEntrega.lote == _nome(lote, "lote")).order_by(MetricaEntrega.id)))

    def relatorio(self, lote_piloto: str, lote_base: str) -> dict:
        """Compara as cinco entregas do piloto com a linha de base. Recusa lote vazio, grupo errado ou origens
        misturadas. Redução positiva = melhorou (informativa). Meta D32: ver o docstring do módulo."""
        piloto, base = self._lote(lote_piloto), self._lote(lote_base)
        if not base:
            raise ErroMetrica("linha de base vazia")
        if {m.grupo for m in piloto} - {"piloto"} or {m.grupo for m in base} - {"linha_de_base"}:
            raise ErroMetrica("lote com grupo trocado")
        origens = {m.origem for m in piloto + base}
        if len(origens) > 1:
            raise ErroMetrica("origens misturadas: não compare dado sintético com medição real")
        origem = origens.pop() if origens else None
        completo = len(piloto) == N_ENTREGAS
        medias_base = _medias(base)
        medias_piloto = _medias(piloto) if piloto else None
        total_base, total_piloto = _totais(base), _totais(piloto)
        reducao = None
        atinge = False
        if medias_piloto:
            reducao = {c: _reducao(medias_base[c], medias_piloto[c]) for c in CAMPOS if c != "saude"}
            reducao["saude"] = round(medias_piloto["saude"] - medias_base["saude"], 2)  # pontos; positivo = melhor
            atinge = (completo and total_piloto["decisoes_dispensaveis"] <= MAX_DISPENSAVEIS
                      and medias_piloto["defeitos"] <= medias_base["defeitos"])
        return {
            "origem": origem,
            "rotulo": ROTULO_SINTETICO if origem == "sintetica" else "medição real",
            "lote_piloto": lote_piloto, "lote_base": lote_base,
            "entregas_piloto": len(piloto), "entregas_base": len(base), "completo": completo,
            "medias_base": medias_base, "medias_piloto": medias_piloto, "reducao": reducao,
            "max_dispensaveis": MAX_DISPENSAVEIS, "total_base": total_base, "total_piloto": total_piloto,
            "atinge_meta": atinge,
            "vale_para_aceite": atinge and origem == "medida",
        }


def _medias(linhas: list[MetricaEntrega]) -> dict:
    return {c: round(sum(getattr(m, c) for m in linhas) / len(linhas), 2) for c in CAMPOS}


def _totais(linhas: list[MetricaEntrega]) -> dict:
    return {c: sum(getattr(m, c) for m in linhas) for c in DECISOES}


def _reducao(base: float, piloto: float) -> float | None:
    if base == 0:
        return None if piloto == 0 else -1.0  # sem base para percentual: piorou de zero
    return round((base - piloto) / base, 4)


def texto(rel: dict) -> str:
    """Relatório em Markdown, com o rótulo sintético no topo quando for o caso."""
    linhas = [f"# Métricas da fila — {rel['rotulo']}", "",
              f"Piloto `{rel['lote_piloto']}`: {rel['entregas_piloto']} de {N_ENTREGAS} entregas. "
              f"Linha de base `{rel['lote_base']}`: {rel['entregas_base']} entregas.", ""]
    if rel["medias_piloto"]:
        linhas += ["| Medida | Linha de base | Piloto | Redução |", "|---|---|---|---|"]
        for c in CAMPOS:
            r = rel["reducao"][c]
            fmt = "—" if r is None else (f"{r:+.2f} pontos" if c == "saude" else f"{r:.0%}")
            linhas.append(f"| {c} | {rel['medias_base'][c]} | {rel['medias_piloto'][c]} | {fmt} |")
        linhas.append("")
    tp, tb = rel["total_piloto"], rel["total_base"]
    linhas.append(f"Decisões dispensáveis (total): piloto {tp['decisoes_dispensaveis']}, linha de base "
                  f"{tb['decisoes_dispensaveis']}. Decisões necessárias (só registro): piloto "
                  f"{tp['decisoes_necessarias']}, linha de base {tb['decisoes_necessarias']}.")
    linhas.append("Tempo humano, saúde, custo, interrupções e retrabalho são só informativos.")
    linhas.append("")
    linhas.append(f"Meta (D32): nas {N_ENTREGAS} entregas do piloto, no máximo {rel['max_dispensaveis']} decisão "
                  f"dispensável no total e defeitos médios não piores que a linha de base. "
                  f"Atingida: {'sim' if rel['atinge_meta'] else 'não'}. "
                  f"Vale para aceite: {'sim' if rel['vale_para_aceite'] else 'não'}.")
    return "\n".join(linhas) + "\n"
