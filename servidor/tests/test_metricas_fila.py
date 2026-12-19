"""P10: métricas de cinco entregas contra a linha de base, com dados EXPLICITAMENTE SINTÉTICOS.

Nenhum número aqui é medição real. Onde o teste grava `origem="medida"`, é só para provar que o relatório recusa
misturar origens; os valores continuam fictícios e moram no banco temporário do teste.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from assistente import metricas_fila as M
from assistente.modelos import Auditoria, MetricaEntrega
from test_trabalhos import EVIDENCIAS, amb, pg_url, so_pg  # noqa: F401

SHA, SHA2 = "ab" * 32, "cd" * 32
# Linha de base sintética: tempo humano médio 60 min, 1 defeito, saúde 80.
BASE = [(60, 500, 4, 1, 1, 80), (50, 450, 3, 1, 1, 80), (70, 550, 5, 2, 1, 80), (55, 500, 4, 0, 1, 80),
        (65, 500, 4, 1, 1, 80)]
# Piloto sintético: tempo humano médio 40 min (33% menor), 0,6 defeito, saúde 85.
PILOTO = [(35, 300, 1, 0, 1, 85), (40, 320, 2, 0, 0, 85), (38, 310, 1, 1, 1, 85), (42, 330, 1, 0, 1, 85),
          (45, 340, 2, 0, 0, 85)]


def _gravar(amb, lote, grupo, linhas, origem="sintetica"):
    m = M.Metricas(amb.fila.bancos, amb.relogio)
    for i, (t, c, inter, ret, d, s) in enumerate(linhas, 1):
        m.registrar(M.Medida(origem, grupo, lote, f"entrega-{i}", t, c, inter, ret, d, s), autor=amb.titular)
    return m


def _lotes(amb):
    return f"piloto-{amb.titular}", f"base-{amb.titular}"


def test_cinco_entregas_sinteticas_atingem_a_meta_mas_nao_valem_para_aceite(amb):
    piloto, base = _lotes(amb)
    _gravar(amb, base, "linha_de_base", BASE)
    m = _gravar(amb, piloto, "piloto", PILOTO)
    rel = m.relatorio(piloto, base)
    assert rel["origem"] == "sintetica" and rel["rotulo"].startswith("SINTETICO")
    assert (rel["entregas_piloto"], rel["entregas_base"], rel["completo"]) == (5, 5, True)
    assert rel["medias_base"]["tempo_humano_min"] == 60 and rel["medias_piloto"]["tempo_humano_min"] == 40
    assert rel["reducao"]["tempo_humano_min"] == pytest.approx(0.3333, abs=1e-4)
    assert rel["reducao"]["custo_centavos"] == pytest.approx(1 - 320 / 500, abs=1e-4)
    assert rel["reducao"]["defeitos"] == pytest.approx(0.4) and rel["reducao"]["saude"] == 5
    assert rel["atinge_meta"] is True and rel["vale_para_aceite"] is False
    md = M.texto(rel)
    assert md.startswith("# Métricas da fila — SINTETICO") and "Vale para aceite: não" in md
    assert "| tempo_humano_min | 60.0 | 40.0 | 33% |" in md


def test_reducao_de_29_por_cento_nao_atinge(amb):
    piloto, base = _lotes(amb)
    _gravar(amb, base, "linha_de_base", BASE)
    m = _gravar(amb, piloto, "piloto", [(42.6, 300, 1, 0, 1, 85)] * 5)
    rel = m.relatorio(piloto, base)
    assert rel["reducao"]["tempo_humano_min"] == pytest.approx(0.29) and rel["atinge_meta"] is False


@pytest.mark.parametrize("pior", [(30, 300, 1, 0, 2, 85), (30, 300, 1, 0, 0, 70)])
def test_tempo_menor_com_mais_defeito_ou_menos_saude_nao_atinge(amb, pior):
    piloto, base = _lotes(amb)
    _gravar(amb, base, "linha_de_base", BASE)
    m = _gravar(amb, piloto, "piloto", [pior] * 5)
    rel = m.relatorio(piloto, base)
    assert rel["reducao"]["tempo_humano_min"] == pytest.approx(0.5) and rel["atinge_meta"] is False


def test_menos_de_cinco_entregas_fica_incompleto(amb):
    piloto, base = _lotes(amb)
    _gravar(amb, base, "linha_de_base", BASE)
    m = _gravar(amb, piloto, "piloto", PILOTO[:4])
    rel = m.relatorio(piloto, base)
    assert rel["completo"] is False and rel["atinge_meta"] is False
    vazio = m.relatorio(f"nada-{amb.titular}", base)
    assert vazio["medias_piloto"] is None and "0 de 5" in M.texto(vazio)


def test_recusa_misturar_origem_grupo_trocado_e_base_vazia(amb):
    piloto, base = _lotes(amb)
    _gravar(amb, base, "linha_de_base", BASE)
    m = _gravar(amb, piloto, "piloto", PILOTO, origem="medida")  # fictício: só para provar a recusa
    with pytest.raises(M.ErroMetrica, match="origens misturadas"):
        m.relatorio(piloto, base)
    with pytest.raises(M.ErroMetrica, match="grupo trocado"):
        m.relatorio(base, base)
    with pytest.raises(M.ErroMetrica, match="vazia"):
        m.relatorio(piloto, f"nada-{amb.titular}")


def test_registro_idempotente_auditado_e_correcao_em_outro_lote(amb):
    piloto, _ = _lotes(amb)
    m = M.Metricas(amb.fila.bancos, amb.relogio)
    medida = M.Medida("sintetica", "piloto", piloto, "entrega-1", 30.5, 100, 1, 0, 0, 90)
    a = m.registrar(medida, autor=amb.titular)
    assert a["confirmacao"].endswith("(sintética) registrada.") and not a["repetido"]
    assert m.registrar(medida, autor=amb.titular) == {**a, "repetido": True,
                                                      "confirmacao": f"Medida {a['id']} já registrada."}
    with pytest.raises(M.ErroMetrica, match="outro lote"):
        m.registrar(M.Medida("sintetica", "piloto", piloto, "entrega-1", 31, 100, 1, 0, 0, 90), autor=amb.titular)
    with Session(amb.dono) as s:
        acoes = s.scalars(select(Auditoria.acao).where(Auditoria.ferramenta == M.FERRAMENTA,
                                                       Auditoria.registro_id == a["id"])).all()
    assert acoes == ["criar"]


@pytest.mark.parametrize("mudar", [
    dict(origem="real"), dict(grupo="outro"), dict(lote="com espaço"), dict(entrega=""),
    dict(tempo_humano_min=-1), dict(custo_centavos=1.5), dict(interrupcoes=True), dict(saude=101),
    dict(defeitos="2"), dict(trabalho_id=0.5),
])
def test_medida_invalida_recusada(mudar):
    dados = dict(origem="sintetica", grupo="piloto", lote="lote-1", entrega="e-1", tempo_humano_min=10,
                 custo_centavos=1, interrupcoes=0, retrabalho=0, defeitos=0, saude=50)
    dados.update(mudar)
    with pytest.raises(M.ErroMetrica):
        M.Medida(**dados)


def test_contadores_derivados_da_fila(amb):
    j, r = amb.reservado()
    g = r["geracao"]
    amb.fila.registrar_artefato(j, g, "exec-a", "volta", SHA, 10)
    amb.fila.registrar_artefato(j, g, "exec-a", "volta", SHA2, 10)
    d = amb.fila.pedir_decisao(j, g, "exec-a", "Seguir?", ["sim", "não"])
    plano = amb.fila.consultar_trabalho(j)["plano_versao_id"]
    amb.fila.decidir(d["decisao_id"], amb.titular, plano, g, "sim")
    p = amb.fila.pedir_pausa(j, amb.titular)
    amb.fila.aplicar_pausa(j, g, "exec-a", p["pausa_id"])  # a pausa abre uma pergunta: conta uma vez só
    m = M.Metricas(amb.fila.bancos, amb.relogio)
    assert m.contadores_da_fila(j) == {"interrupcoes": 2, "retrabalho": 1}


@so_pg
def test_papel_escrita_nao_altera_nem_apaga_medida(amb):
    from sqlalchemy import text
    piloto, _ = _lotes(amb)
    m = M.Metricas(amb.fila.bancos, amb.relogio)
    i = m.registrar(M.Medida("sintetica", "piloto", piloto, "e-1", 10, 1, 0, 0, 0, 50), autor=amb.titular)["id"]
    with amb.fila.bancos.escrita() as s:
        for sql in ("UPDATE metricas_entregas SET origem = 'medida' WHERE id = :i",
                    "DELETE FROM metricas_entregas WHERE id = :i"):
            with pytest.raises(DBAPIError):
                s.execute(text(sql), {"i": i})
            s.rollback()
    assert amb.linhas(select(MetricaEntrega).where(MetricaEntrega.id == i))[0].origem == "sintetica"
