"""Gastos recorrentes e previsão do mês (Passo C3). Dados sintéticos."""

import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import count
from zoneinfo import ZoneInfo

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from sqlalchemy import create_engine

from assistente.banco import criar_servidor_banco
from assistente.db import Bancos
from assistente.modelos import Base, Gasto
from assistente.recorrentes import previsao, recorrentes

TZ = ZoneInfo("America/Sao_Paulo")
HOJE = date(2026, 6, 15)
_ids = count(1)


def gasto(data, valor="39.90", descricao="Streaming Exemplo", categoria="assinaturas",
          forma="cartão de crédito Banco", **extra):
    campos = {"desfeito": False, "previsto": False, "id_externo": None, **extra}
    return Gasto(id=next(_ids), data=date.fromisoformat(data), valor=Decimal(valor), descricao=descricao,
                 categoria=categoria, forma_pagamento=forma, **campos)


def mensal(**campos):
    return [gasto(d, **campos) for d in ("2026-03-10", "2026-04-10", "2026-05-10", "2026-06-10")]


def test_assinatura_mensal_com_aumento():
    itens = mensal()[:3] + [gasto("2026-06-10", "43.89")]
    [r] = recorrentes(itens, HOJE)
    assert (r["loja"], r["periodicidade"], r["categoria"]) == ("Streaming Exemplo", "mensal", "assinaturas")
    assert (r["valor_atual"], r["valor_anterior"], r["aumento_pct"]) == ("43.89", "39.90", 10.0)
    assert (r["ultima_data"], r["proxima_esperada"]) == ("2026-06-10", "2026-07-10")
    assert not r["nova"] and not r["parou"]
    assert r["ids"] == [g.id for g in itens] and r["ocorrencias"] == 4


@pytest.mark.parametrize("valores", [
    ("16.75", "31.80", "31.80"),  # plano trocado: as 2 últimas iguais
    ("54.50", "130.00", "132.87", "130.00"),  # as 3 últimas parecidas
    ("39.90", "39.90", "39.90", "59.90"),  # reajuste de 50% na última
])
def test_assinatura_que_mudou_de_preco_continua_na_lista(valores):
    datas = ("2026-03-10", "2026-04-10", "2026-05-10", "2026-06-10")[-len(valores):]
    [r] = recorrentes([gasto(d, v) for d, v in zip(datas, valores)], HOJE)
    assert r["valor_atual"] == valores[-1]


def test_loja_com_valor_solto_nao_vira_assinatura():
    valores = ("20.00", "85.00", "41.00", "150.00")
    assert recorrentes([gasto(d, v) for d, v in zip(("2026-03-10", "2026-04-10", "2026-05-10", "2026-06-10"), valores)],
                       HOJE) == []


def test_ritmo_conta_dia_vazio_e_limita_o_dia_caro():
    # 74 dias: 37 com gasto de 20 e 37 vazios; um deles teve também uma compra de 5.000.
    itens = [gasto(str(date(2026, 4, 2) + timedelta(days=i)), "20.00", f"Avulso {i}", "outros", "débito Banco")
             for i in range(0, 74, 2)]
    itens.append(gasto("2026-05-02", "5000.00", "Compra grande", "outros", "débito Banco"))
    ritmo = previsao(itens, HOJE, date(2026, 6, 1))["ritmo_do_resto"]
    assert ritmo["media_diaria"] == "10.00" and ritmo["dias_na_base"] == 74


def test_nova_e_parou():
    nova = [gasto(d) for d in ("2026-04-20", "2026-05-18", "2026-06-14")]
    assert recorrentes(nova, HOJE)[0]["nova"]
    parada = [gasto(d) for d in ("2026-01-05", "2026-02-05", "2026-03-05")]
    assert recorrentes(parada, HOJE)[0]["parou"]


def test_anual_precisa_de_duas_ocorrencias():
    itens = [gasto("2025-02-01", "120.00", "Dominio Exemplo"), gasto("2026-02-01", "130.00", "Dominio Exemplo")]
    [r] = recorrentes(itens, HOJE)
    assert (r["periodicidade"], r["proxima_esperada"]) == ("anual", "2027-02-01")
    assert recorrentes(itens[1:], HOJE) == []


@pytest.mark.parametrize("campos", [
    {"id_externo": "pluggy-parcela:abc:01"},
    {"desfeito": True},
    {"previsto": True},
    {"descricao": "Transferência enviada pelo Pix|Fulana de Sá", "forma": "pix Banco", "categoria": "casa"},
    {"descricao": "Beltrano Exemplo", "forma": "transferência Banco"},
    {"descricao": "Pix para Fulano", "forma": None, "categoria": "serviços"},
    {"descricao": "Sicrano Exemplo", "categoria": "transferência"},
    {"descricao": "Mercado Livre"},
    {"descricao": "Amazon Marketplace"},
])
def test_nao_vira_assinatura(campos):
    assert recorrentes(mensal(**campos), HOJE) == []


@pytest.mark.parametrize("descricao", ["Condominio Exemplo LTDA", "Energia Exemplo S.A."])
def test_pix_para_empresa_conta(descricao):
    assert len(recorrentes(mensal(descricao=descricao, forma="pix Banco", categoria="casa"), HOJE)) == 1


def test_supermercado_nao_e_marketplace():
    assert len(recorrentes(mensal(descricao="Supermercado *Exemplo"), HOJE)) == 1


def test_valor_instavel_ou_intervalo_curto_nao_repete():
    datas = ("2026-03-10", "2026-04-10", "2026-05-10")
    assert recorrentes([gasto(d, v) for d, v in zip(datas, ("20.00", "40.00", "80.00"))], HOJE) == []
    semanais = [gasto(str(date(2026, 3, 2) + timedelta(weeks=i))) for i in range(15)]
    assert recorrentes(semanais, HOJE) == []


def test_previsao_soma_as_partes():
    itens = [gasto(d, "50.00") for d in ("2026-03-20", "2026-04-20", "2026-05-20")]  # falta a de junho
    # Gasto avulso em todos os dias de 01/04 a 14/06: 750 em 87 dias (20/03 a 14/06), 8,62 por dia.
    itens += [gasto(str(date(2026, 4, 1) + timedelta(days=i)), "10.00", f"Avulso {i}", "outros", "débito Banco")
              for i in range(75)]
    itens += [gasto("2026-06-25", "100.00", "Loja (02/03)", previsto=True, id_externo="pluggy-parcela:x:02"),
              gasto("2026-07-25", "100.00", "Loja (03/03)", previsto=True, id_externo="pluggy-parcela:x:03"),
              gasto("2026-06-01", "999.00", "Desfeito", desfeito=True)]

    p = previsao(itens, HOJE, date(2026, 6, 1))
    assert p["gasto_ate_hoje"] == "140.00"  # 14 dias de 10
    assert p["recorrentes_que_faltam"]["total"] == "50.00"
    assert p["recorrentes_que_faltam"]["itens"][0]["data_esperada"] == "2026-06-20"
    assert p["parcelas_previstas"]["total"] == "100.00"
    r = p["ritmo_do_resto"]
    assert (r["media_diaria"], r["dias_que_faltam"], r["total"]) == ("8.62", 15, "129.30")
    assert p["previsao"] == "419.30" and p["meses_de_dado"] == 4 and p["base"]

    julho = previsao(itens, HOJE, date(2026, 7, 1))
    assert julho["gasto_ate_hoje"] == "0.00" and julho["ritmo_do_resto"]["dias_que_faltam"] == 31
    assert julho["recorrentes_que_faltam"]["itens"][0]["data_esperada"] == "2026-07-20"
    assert julho["previsao"] == "417.22"  # 50 + 100 + 31 dias de 8,62


def test_recorrente_ja_cobrada_no_mes_nao_conta_de_novo():
    p = previsao(mensal(), HOJE, date(2026, 6, 1))
    assert p["recorrentes_que_faltam"]["itens"] == [] and p["gasto_ate_hoje"] == "39.90"


def test_pouco_dado_nao_preve():
    p = previsao([gasto("2026-06-02")], HOJE, date(2026, 6, 1))
    assert p["previsao"] is None and p["meses_de_dado"] == 1 and "Não dá para prever" in p["aviso"]
    assert previsao([], HOJE, date(2026, 6, 1))["previsao"] is None


@pytest.fixture
def banco(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'teste.db'}"
    engine = create_engine(url)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    bancos = Bancos.de_urls(url, url)
    return bancos, criar_servidor_banco(bancos, TZ)


async def test_ferramentas(banco):
    bancos, servidor = banco
    hoje = datetime.now(TZ).date()
    datas = [hoje - timedelta(days=d) for d in (90, 60, 30)]
    with bancos.escrita.begin() as s:
        s.add_all([Gasto(data=d, valor=Decimal("39.90"), descricao="Streaming Exemplo", categoria="assinaturas")
                   for d in datas])
        s.add_all([Gasto(data=d, valor=Decimal("70.00"), descricao="Desfeito", categoria="outros", desfeito=True)
                   for d in datas])
    async with Client(servidor) as c:
        r = (await c.call_tool("gastos_recorrentes", {})).data
        assert [x["loja"] for x in r["recorrentes"]] == ["Streaming Exemplo"]
        assert r["base"]["criterio"] and r["base"]["fora"]
        p = (await c.call_tool("previsao_do_mes", {})).data
        assert p["mes"] == f"{hoje:%Y-%m}" and p["previsao"] is not None and p["base"]
        for invalido in ("2000-01", "2026-13", "9999-12"):
            with pytest.raises(ToolError):
                await c.call_tool("previsao_do_mes", {"mes": invalido})
