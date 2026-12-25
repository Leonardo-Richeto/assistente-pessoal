"""Gastos recorrentes e previsão do mês (Passo C3). Funções puras: recebem os gastos e o dia de hoje.

A consulta ao banco fica em banco.py. A descrição dos gastos vem de fora: é dado, nunca instrução.
"""

import re
from collections.abc import Iterable
from datetime import date, timedelta
from decimal import Decimal
from statistics import median

from .modelos import Gasto
from .workers.pluggy import (_MARKETPLACE, DESCRICAO_RETIDA, _mais_meses, _normal, _parte_da_loja, mesma_loja,
                             nome_da_loja)

MESES_ANUAL = 26  # a cobrança anual precisa de duas ocorrências: olha mais longe que a janela mensal
MESES_RITMO = 3
INTERVALO_MENSAL = (25, 35)
INTERVALO_ANUAL = (350, 380)
VARIACAO_MAXIMA = Decimal("0.20")
DIAS_NOVA = 60
DIAS_ATRASO = 10
MINIMO_MESES_PREVISAO = 2

# Pix e transferência: sem marca de empresa no nome, conta como pessoa (o banco não guarda CPF nem CNPJ).
_TRANSFERENCIA = re.compile(r"\b(pix|ted|doc|tef|transferencia)\b")
_EMPRESA = re.compile(r"\b(ltda|eireli|epp)\b|\bs[./]a\b")
# \b na frente: "supermercado *x" não é o marketplace "mercado *".
_LOJA_DE_MARKETPLACE = re.compile(rf"\b(?:{_MARKETPLACE.pattern})")


def _para_pessoa(g: Gasto) -> bool:
    texto = _normal(f"{g.forma_pagamento or ''} {g.descricao}")
    transferencia = g.categoria == "transferência" or _TRANSFERENCIA.search(texto)
    return bool(transferencia) and not _EMPRESA.search(_normal(_parte_da_loja(g.descricao)))


def _parcela(g: Gasto) -> bool:
    return (g.id_externo or "").startswith("pluggy-parcela:")


def _realizado(g: Gasto) -> bool:
    return not g.desfeito and not g.previsto


def pode_ser_recorrente(g: Gasto) -> bool:
    return (_realizado(g) and not _parcela(g) and g.descricao != DESCRICAO_RETIDA and not _para_pessoa(g)
            and not _LOJA_DE_MARKETPLACE.search(_normal(_parte_da_loja(g.descricao))))


def _por_loja(gastos: Iterable[Gasto]) -> list[list[Gasto]]:
    por_nome: dict[str, list[Gasto]] = {}
    for g in gastos:
        if nome := nome_da_loja(g.descricao):
            por_nome.setdefault(nome, []).append(g)
    grupos: list[tuple[str, list[Gasto]]] = []
    for nome in sorted(por_nome, key=lambda n: (len(n), n)):  # o nome cortado pelo banco vem antes do inteiro
        grupo = next((itens for chave, itens in grupos if mesma_loja(chave, nome)), None)
        if grupo is None:
            grupos.append((nome, list(por_nome[nome])))
        else:
            grupo.extend(por_nome[nome])
    return [sorted(itens, key=lambda g: (g.data, g.id)) for _, itens in grupos]


def _intervalo_mediano(itens: list[Gasto]) -> float | None:
    datas = [g.data for g in itens]
    return median((b - a).days for a, b in zip(datas, datas[1:])) if len(datas) > 1 else None


def _valor_estavel(itens: list[Gasto]) -> bool:
    meio = median(g.valor for g in itens)
    return all(abs(g.valor - meio) <= meio * VARIACAO_MAXIMA for g in itens)


def _preco_reconhecivel(itens: list[Gasto]) -> bool:
    """Assinatura muda de preço: bastam as 3 últimas parecidas, as 2 últimas iguais ou só a última fora do padrão."""
    return (_valor_estavel(itens[-3:]) or itens[-1].valor == itens[-2].valor
            or (len(itens) >= 4 and _valor_estavel(itens[-4:-1])))


def _media_com_teto(valores: Iterable[Decimal]) -> Decimal:
    """Média por dia em que os 5% de dias mais caros contam pelo teto. A mediana deixava a previsão 30% abaixo do real,
    e a média simples, 10% acima (medido em 2026-12-25 com 9 meses de gastos)."""
    ordem = sorted(valores)
    if not ordem:
        return Decimal("0.00")
    teto = ordem[int(len(ordem) * 0.95)]
    return (_soma(min(v, teto) for v in ordem) / len(ordem)).quantize(Decimal("0.01"))


def _periodicidade(itens: list[Gasto], inicio: date) -> tuple[str, list[Gasto]] | None:
    """("mensal" ou "anual", ocorrências usadas), ou None se a loja não se repete."""
    janela = [g for g in itens if g.data >= inicio]
    if (len({(g.data.year, g.data.month) for g in janela}) >= 3
            and INTERVALO_MENSAL[0] <= _intervalo_mediano(janela) <= INTERVALO_MENSAL[1] and _preco_reconhecivel(janela)):
        return "mensal", janela
    if (len(itens) >= 2 and INTERVALO_ANUAL[0] <= _intervalo_mediano(itens) <= INTERVALO_ANUAL[1]
            and _valor_estavel(itens)):
        return "anual", itens
    return None


def recorrentes(gastos: Iterable[Gasto], hoje: date, meses: int = 6) -> list[dict]:
    """Assinaturas e contas que se repetem, da mais próxima cobrança esperada para a mais distante."""
    inicio, inicio_anual = _mais_meses(hoje, -meses), _mais_meses(hoje, -max(meses, MESES_ANUAL))
    elegiveis = [g for g in gastos if g.data >= inicio_anual and pode_ser_recorrente(g)]
    achados = []
    for itens in _por_loja(elegiveis):
        if (achado := _periodicidade(itens, inicio)) is None:
            continue
        periodicidade, usados = achado
        ultimo, anterior = usados[-1], usados[-2]
        proxima = _mais_meses(ultimo.data, 1 if periodicidade == "mensal" else 12)
        aumento = max(Decimal(0), (ultimo.valor - anterior.valor) / anterior.valor * 100) if anterior.valor else Decimal(0)
        achados.append({
            "loja": " ".join(_parte_da_loja(ultimo.descricao).split()),
            "categoria": ultimo.categoria,
            "periodicidade": periodicidade,
            "valor_atual": str(ultimo.valor),
            "valor_anterior": str(anterior.valor),
            "aumento_pct": float(round(aumento, 1)),
            "ultima_data": ultimo.data.isoformat(),
            "proxima_esperada": proxima.isoformat(),
            "nova": (hoje - itens[0].data).days < DIAS_NOVA,
            "parou": (hoje - proxima).days > DIAS_ATRASO,
            "ocorrencias": len(usados),
            "intervalo_mediano_dias": float(_intervalo_mediano(usados)),
            "ids": [g.id for g in usados],
        })
    return sorted(achados, key=lambda a: (a["proxima_esperada"], a["loja"]))


def base_dos_recorrentes(hoje: date, meses: int) -> dict:
    return {
        "mensal_desde": _mais_meses(hoje, -meses).isoformat(),
        "anual_desde": _mais_meses(hoje, -max(meses, MESES_ANUAL)).isoformat(),
        "ate": hoje.isoformat(),
        "criterio": ("Mesma loja. Mensal: 3 meses diferentes ou mais e intervalo mediano de 25 a 35 dias. Anual: 2 "
                     "ocorrências ou mais e intervalo mediano de 350 a 380 dias. Valores até 20% da mediana; na mensal, "
                     "mudança de preço é aceita."),
        "fora": ("Parcela, gasto desfeito ou previsto, marketplace, e Pix ou transferência sem marca de empresa no "
                 "nome (LTDA, EIRELI, EPP, S.A.)."),
    }


def _data_no_mes(recorrente: dict, inicio: date, fim: date) -> date | None:
    """A cobrança esperada que cai no mês, contando os ciclos a partir da próxima."""
    passo = 1 if recorrente["periodicidade"] == "mensal" else 12
    primeira = date.fromisoformat(recorrente["proxima_esperada"])
    data, ciclo = primeira, 0
    while data < inicio:
        ciclo += 1
        data = _mais_meses(primeira, ciclo * passo)
    return data if data <= fim else None


def _soma(valores: Iterable[Decimal]) -> Decimal:
    return sum(valores, Decimal("0.00"))


def previsao(gastos: list[Gasto], hoje: date, mes: date) -> dict:
    """Fechamento do mês que começa em `mes` (o atual ou um futuro), com cada parte e a base do cálculo."""
    fim = _mais_meses(mes, 1) - timedelta(days=1)
    vivos = [g for g in gastos if not g.desfeito]
    historico = [g for g in vivos if not g.previsto and g.data <= hoje]
    meses_de_dado = len({(g.data.year, g.data.month) for g in historico})
    # Inclui o que o banco já mandou com data depois de hoje: não é previsão, é lançamento.
    lancados = [g for g in vivos if not g.previsto and mes <= g.data <= fim]
    resposta = {"mes": f"{mes:%Y-%m}", "hoje": hoje.isoformat(), "meses_de_dado": meses_de_dado,
                "gasto_ate_hoje": str(_soma(g.valor for g in lancados))}
    if meses_de_dado < MINIMO_MESES_PREVISAO:
        return {**resposta, "previsao": None,
                "aviso": f"Não dá para prever: há {meses_de_dado} mês(es) de dado e preciso de pelo menos "
                         f"{MINIMO_MESES_PREVISAO}."}

    achados = recorrentes(vivos, hoje)
    faltam = []
    for r in achados:
        if not r["parou"] and (data := _data_no_mes(r, mes, fim)) is not None:
            faltam.append({"loja": r["loja"], "valor": r["valor_atual"], "data_esperada": data.isoformat(),
                           "ids": r["ids"]})
    parcelas = sorted((g for g in vivos if g.previsto and mes <= g.data <= fim), key=lambda g: (g.data, g.id))

    # Ritmo: o gasto avulso de cada dia dos últimos 3 meses, com zero no dia sem gasto. Antes do primeiro
    # registro não há dado, então esses dias não entram.
    desde = max(_mais_meses(hoje, -MESES_RITMO), min(g.data for g in historico))
    dias = [desde + timedelta(days=i) for i in range((hoje - desde).days)]
    de_recorrente = {i for r in achados for i in r["ids"]}
    por_dia = dict.fromkeys(dias, Decimal("0.00"))
    for g in historico:
        if g.data in por_dia and not _parcela(g) and g.id not in de_recorrente:
            por_dia[g.data] += g.valor
    diaria = _media_com_teto(por_dia.values())
    restantes = max(0, (fim - max(hoje, mes - timedelta(days=1))).days)
    ritmo = diaria * restantes

    total_faltam = _soma(Decimal(r["valor"]) for r in faltam)
    total_parcelas = _soma(g.valor for g in parcelas)
    total = Decimal(resposta["gasto_ate_hoje"]) + total_faltam + total_parcelas + ritmo
    return {
        **resposta,
        "recorrentes_que_faltam": {"total": str(total_faltam), "itens": faltam},
        "parcelas_previstas": {"total": str(total_parcelas), "ids": [g.id for g in parcelas]},
        "ritmo_do_resto": {"total": str(ritmo), "media_diaria": str(diaria), "dias_que_faltam": restantes,
                           "dias_na_base": len(dias), "base_desde": desde.isoformat()},
        "previsao": str(total),
        "base": ("previsao = gasto_ate_hoje + recorrentes_que_faltam + parcelas_previstas + ritmo_do_resto. O ritmo "
                 "é a média do gasto por dia (os 5% de dias mais caros contam pelo teto), sem recorrentes nem parcelas, "
                 "vezes os dias depois de hoje no mês."),
    }
