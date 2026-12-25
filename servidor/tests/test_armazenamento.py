"""Saúde do armazenamento (Ficha 25, passo C4): CSV do smartd, origem `disco`, hd-alerta.json, ferramenta e compose.

Dados sintéticos: modelos e números de série inventados. Mesmo banco de `test_alertas.py`.
"""

import json
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from pydantic import ValidationError
from sqlalchemy import create_engine, select

from assistente import alertas as A
from assistente import armazenamento as D
from assistente.config import Config
from assistente.fila_mcp import registrar_consultas
from assistente.modelos import Auditoria, Base
from assistente.servidor import criar_app
from test_alertas import _abertos, _alertas, _amb, _entrar, amb  # noqa: F401
from test_notificacoes import CanalFalso, _caixa
from test_trabalhos import pg_url  # noqa: F401

MODELO_HD, MODELO_SSD = "HDFICTICIO500", "SSD_FICTICIO_240"
SERIE, SERIE_NOVA = "SERIE0FICTICIA1", "SERIE0FICTICIA2"
# O disco de verdade tem valores altos e parados no 184 e no 199.
BOM = {4: 3000, 5: 0, 184: 25, 187: 0, 197: 0, 198: 0, 199: 13155}
Uso = namedtuple("Uso", "total used free")
GIB = 1024 ** 3


def _linha(momento, valores):
    return f"{momento.astimezone(D.FUSO):%Y-%m-%d %H:%M:%S};" + "".join(f"\t{a};100;{v};" for a, v in valores.items()) + "\n"


def _csv(casa, valores_em, dias=10, fim_h=0.0, modelo=MODELO_HD, serie=SERIE):
    """Uma leitura a cada 6 h. `valores_em(horas antes de agora)` diz o que mudou em relação a BOM."""
    horas = [fim_h + 6 * i for i in range(int(dias * 4), -1, -1)]
    texto = "".join(_linha(casa.agora() - timedelta(hours=h), {**BOM, **valores_em(h)}) for h in horas)
    (casa.smartd / f"attrlog.{modelo}-{serie}.ata.csv").write_text(texto, encoding="ascii")


class Casa:
    """As pastas do SSD, a configuração e o banco."""

    def __init__(self, amb, raiz):  # noqa: F811
        self.amb, self.agora = amb, amb.relogio
        self.smartd, self.resultados = raiz / "smartd", raiz / "resultados"
        self.arquivo = self.resultados / "hd-alerta.json"
        self.smartd.mkdir()
        self.resultados.mkdir()
        self.arquivo.touch()
        self.cfg = A.ConfigAlertas(
            _env_file=None, resultados_dir=str(self.resultados), alertas_backups="fotos,cameras",
            smartd_dir=str(self.smartd), hd_alerta_arquivo=str(self.arquivo),
            discos_papeis=f"{MODELO_HD}=HD de backup, {MODELO_SSD}=SSD")
        self.copia("fotos")

    def copia(self, nome, horas=1.0, uso=50.0, separado=True, **troca):
        fim = (self.agora() - timedelta(hours=horas)).isoformat()
        disco = {"separado": separado, "uso_pct": uso, "livre_gb": 200.0, "total_gb": 460.0}
        dados = {"formato": 1, "nome": nome, "fim": fim, "ok": True, "ultimo_ok": fim, "disco": disco, **troca}
        (self.resultados / f"{nome}.json").write_text(json.dumps(dados), encoding="utf-8")

    def conferir(self):
        """Uma checagem da origem; devolve as chaves abertas."""
        A.conferir_disco(self.amb.fila.bancos, self.cfg, self.agora())
        return sorted(_abertos(self.amb))

    def gravado(self):
        return json.loads(self.arquivo.read_text(encoding="utf-8"))


@pytest.fixture
def casa(amb, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(D.shutil, "disk_usage", lambda pasta: Uso(100 * GIB, 40 * GIB, 60 * GIB))
    return Casa(amb, tmp_path)


# ---------------------------------------------------------------- disco bom, piorando, trocado e ausente


def test_disco_bom_com_valor_alto_e_parado_nao_alerta(casa):
    _csv(casa, lambda h: {})
    assert casa.conferir() == []
    gravado = casa.gravado()
    assert gravado["setores"] is False
    hd = gravado["discos"][0]
    assert (hd["papel"], hd["modelo"], hd["partidas_por_dia"]) == ("HD de backup", MODELO_HD, 0)
    assert {a["id"]: (a["valor"], a["aumento_7d"]) for a in hd["atributos"]} == {
        a: (v, 0) for a, v in BOM.items() if a != 4}


@pytest.mark.parametrize("atributo", [5, 184, 187, 197, 198, 199])
def test_disco_piorando_alerta_e_so_setor_segura_a_camera(casa, atributo):
    _csv(casa, lambda h: {atributo: BOM[atributo] + (8 if h < 48 else 0)})
    setor = atributo in D.SETORES
    assert casa.conferir() == ["disco:hd:setores" if setor else "disco:hd:erros"]
    [a] = _alertas(casa.amb)
    assert a.gravidade == ("critico" if setor else "aviso")
    assert a.dados == {"papel": "HD de backup", "aumentos": {str(atributo): 8}}
    assert casa.gravado()["setores"] is setor
    assert f"(atributo {atributo}) +8" in A.montar(a)[1]


def test_aumento_do_ssd_alerta_mas_nao_segura_a_camera(casa):
    _csv(casa, lambda h: {})
    _csv(casa, lambda h: {5: 3 if h < 48 else 0}, modelo=MODELO_SSD)
    assert casa.conferir() == ["disco:ssd:setores"] and casa.gravado()["setores"] is False


def test_setor_pendente_que_subiu_e_voltou_a_zero_conta(casa):
    _csv(casa, lambda h: {197: 8 if 24 < h < 72 else 0})
    assert casa.conferir() == ["disco:hd:setores"]


def test_alerta_de_aumento_resolve_depois_de_7_dias_sem_subir(casa):
    subiu_em = casa.agora() - timedelta(hours=6)

    def valores(h):
        return {5: 8 if casa.agora() - timedelta(hours=h) >= subiu_em else 0}
    _csv(casa, valores)
    assert casa.conferir() == ["disco:hd:setores"]
    casa.agora.avancar(6 * 86400)
    _csv(casa, valores)
    assert casa.conferir() == ["disco:hd:setores"] and casa.gravado()["setores"] is True
    casa.agora.avancar(86400 + 6 * 3600)
    _csv(casa, valores)
    casa.copia("fotos")
    assert casa.conferir() == [] and casa.gravado()["setores"] is False
    assert len(_alertas(casa.amb)) == 1


def test_disco_trocado_nao_e_comparado_com_o_antigo(casa):
    _csv(casa, lambda h: {5: 8 if h < 48 else 0}, fim_h=6)
    assert casa.conferir() == ["disco:hd:setores"]
    # Outro número de série, mesmo modelo, contadores já altos.
    _csv(casa, lambda h: {5: 900, 184: 70, 199: 50000}, dias=1, serie=SERIE_NOVA)
    assert casa.conferir() == [] and casa.gravado()["setores"] is False


def test_troca_por_outro_modelo_vale_quando_o_papel_muda(casa):
    _csv(casa, lambda h: {5: 8 if h < 48 else 0})
    casa.conferir()
    _csv(casa, lambda h: {}, modelo="OUTRO_MODELO", serie=SERIE_NOVA)
    casa.cfg.discos_papeis = {"HD de backup": "OUTRO_MODELO"}
    assert casa.conferir() == []


def test_disco_ausente_alerta_e_nao_resolve_o_que_estava_aberto(casa):
    assert casa.conferir() == ["disco:hd:leitura"]  # só o HD de backup: SSD sem CSV não alerta
    assert _alertas(casa.amb)[0].dados["ultima"] is None
    _csv(casa, lambda h: {5: 8 if h < 48 else 0})
    assert casa.conferir() == ["disco:hd:setores"]
    next(casa.smartd.iterdir()).unlink()
    assert casa.conferir() == ["disco:hd:leitura", "disco:hd:setores"] and casa.gravado()["setores"] is True


@pytest.mark.parametrize("horas,esperado", [(71, []), (73, ["disco:hd:leitura"])])
def test_hd_sem_linha_nova_ha_3_dias(casa, horas, esperado):
    _csv(casa, lambda h: {}, fim_h=horas)
    assert casa.conferir() == esperado


@pytest.mark.parametrize("por_dia,esperado", [(24, []), (100, []), (460, ["disco:hd:partidas"])])
def test_liga_e_desliga(casa, por_dia, esperado):
    _csv(casa, lambda h: {4: round(32000 - h / 24 * por_dia)})
    assert casa.conferir() == esperado
    assert abs(casa.gravado()["discos"][0]["partidas_por_dia"] - por_dia) <= 1


def test_poucas_horas_de_historico_nao_viram_partidas_por_dia(casa):
    _csv(casa, lambda h: {4: round(32000 - h / 24 * 200)}, dias=0.25)
    assert casa.conferir() == [] and casa.gravado()["discos"][0]["partidas_por_dia"] == 50


# ---------------------------------------------------------------- leitura do CSV


def test_le_so_o_fim_e_ignora_linha_ruim(tmp_path):
    agora = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
    boa = _linha(agora, BOM)
    arquivo = tmp_path / "x.csv"
    velhas = "".join(_linha(agora - timedelta(minutes=30 * i), {**BOM, 5: 77}) for i in range(9000, 8000, -1))
    recheio = ("lixo " * 20 + "\n") * (D.FIM_DO_CSV // 100)
    arquivo.write_text(velhas + recheio + "data ruim;\t5;1;1;\n" + "2026-12-18 08:00:00;\n"
                       + "2026-12-18 08:30:00;\t5;100;abc;\t197;100;0;\n" + boa
                       + _linha(agora + timedelta(days=400), BOM) + boa.rstrip("\n")[:-3], encoding="ascii")
    leituras = D.ler_csv(arquivo, agora)
    assert [x.valores for x in leituras] == [{197: 0}, BOM] and leituras[-1].momento == agora
    arquivo.write_bytes(b"")
    assert D.ler_csv(arquivo, agora) == []


def test_data_do_csv_e_hora_local(tmp_path):
    arquivo = tmp_path / "x.csv"
    arquivo.write_text("2026-12-25 14:39:59;\t5;100;0;\n", encoding="ascii")
    [leitura] = D.ler_csv(arquivo, datetime(2026, 12, 25, 18, tzinfo=timezone.utc))
    assert leitura.momento == datetime(2026, 12, 25, 17, 39, 59, tzinfo=timezone.utc)


def test_historico_ilegivel_nao_abre_nem_resolve_e_o_resto_continua(casa, caplog):
    _csv(casa, lambda h: {5: 8 if h < 48 else 0})
    casa.conferir()
    casa.cfg.smartd_dir = str(casa.smartd / "nao-montada")
    casa.copia("fotos", uso=95.0)
    assert casa.conferir() == ["disco:hd:setores", "disco:hd:uso"] and casa.gravado()["setores"] is True
    casa.cfg.smartd_dir = str(casa.smartd)
    (casa.smartd / f"attrlog.{MODELO_HD}-{SERIE_NOVA}.ata.csv").mkdir()  # não é arquivo
    assert casa.conferir() == ["disco:hd:setores", "disco:hd:uso"]
    assert "IsADirectoryError" in caplog.text and "SERIE0" not in caplog.text


# ---------------------------------------------------------------- uso e montagem


@pytest.mark.parametrize("usado,esperado", [(85, []), (86, ["disco:ssd:uso"])])
def test_uso_do_ssd(casa, monkeypatch, usado, esperado):
    _csv(casa, lambda h: {})
    pastas = []

    def medir(pasta):
        pastas.append(str(pasta))
        return Uso(100 * GIB, usado * GIB, (100 - usado) * GIB)
    monkeypatch.setattr(D.shutil, "disk_usage", medir)
    assert casa.conferir() == esperado
    assert pastas == [str(casa.resultados)]  # nenhuma outra pasta é medida, muito menos a do HD


@pytest.mark.parametrize("troca,esperado", [
    ({"uso": 90.0}, []),
    ({"uso": 90.1}, ["disco:hd:uso"]),
    ({"separado": False}, ["disco:hd:montagem"]),
    ({"disco": None}, ["disco:hd:montagem"]),
    ({"disco": "texto"}, []),
    ({"disco": {}}, []),
    ({"uso": "95"}, []),
    ({"uso": float("nan")}, []),
])
def test_hd_pelo_resultado_da_copia(casa, troca, esperado):
    _csv(casa, lambda h: {})
    casa.copia("fotos", **troca)
    assert casa.conferir() == esperado


def test_hd_vale_o_resultado_mais_novo_e_a_conferencia_da_camera_nao_conta(casa):
    _csv(casa, lambda h: {})
    casa.copia("fotos", horas=9, separado=False)
    casa.copia("cameras", horas=1)
    casa.copia("camera-conferencia", horas=0, separado=False)
    casa.cfg.alertas_backups = ["fotos", "cameras", "camera-conferencia"]
    assert casa.conferir() == []


def test_sem_resultado_legivel_o_alerta_do_hd_continua(casa):
    _csv(casa, lambda h: {})
    casa.copia("fotos", separado=False)
    assert casa.conferir() == ["disco:hd:montagem"]
    (casa.resultados / "fotos.json").write_text("nao e json", encoding="utf-8")
    assert casa.conferir() == ["disco:hd:montagem"]


# ---------------------------------------------------------------- configuração, laço e número de série


def test_papeis_vem_do_ambiente_e_o_erro_nao_repete_o_valor(monkeypatch):
    monkeypatch.setenv("DISCOS_PAPEIS", f"{MODELO_HD}=HD de backup")
    assert A.ConfigAlertas(_env_file=None).discos_papeis == {"HD de backup": MODELO_HD}
    monkeypatch.setenv("DISCOS_PAPEIS", "")
    assert A.ConfigAlertas(_env_file=None).discos_papeis == {}
    for ruim in (f"{MODELO_HD}-{SERIE}=SSD", f"{SERIE}=outro papel", SERIE, f"{SERIE}=SSD,{MODELO_SSD}=SSD",
                 f"{SERIE}=SSD,{SERIE}=HD de backup"):
        monkeypatch.setenv("DISCOS_PAPEIS", ruim)
        with pytest.raises(ValidationError) as erro:
            A.ConfigAlertas(_env_file=None)
        assert SERIE not in str(erro.value)


def test_laco_confere_o_disco_so_com_papeis(casa):
    casa.cfg.alertas_backups = []
    A.conferir(casa.amb.fila.bancos, casa.cfg, casa.agora())
    assert _abertos(casa.amb) == ["disco:hd:leitura"]
    casa.arquivo.write_text("", encoding="utf-8")
    casa.cfg.discos_papeis = {}
    A.conferir(casa.amb.fila.bancos, casa.cfg, casa.agora())
    assert casa.arquivo.read_text(encoding="utf-8") == ""


def test_numero_de_serie_nunca_sai(casa, caplog):
    _csv(casa, lambda h: {5: 8 if h < 48 else 0, 199: 13155 + (h < 24), 4: round(90000 - h * 40)}, fim_h=0)
    canal = CanalFalso()
    with caplog.at_level("DEBUG", logger="assistente"):
        assert len(casa.conferir()) == 3
        _caixa(casa.amb).ciclo(canal)
        casa.cfg.hd_alerta_arquivo = str(casa.smartd)
        casa.conferir()  # não é arquivo: só log
    assert len(canal.recebidas) == 3
    auditado = [x.dados for x in casa.amb.linhas(select(Auditoria).where(Auditoria.id > casa.amb.base_auditoria))]
    guardado = [(x.chave, x.dados) for x in _alertas(casa.amb)]
    tudo = f"{canal.recebidas}{auditado}{guardado}{caplog.text}{casa.gravado()}{D.consultar(str(casa.arquivo))}"
    assert SERIE not in tudo and MODELO_HD in tudo


# ---------------------------------------------------------------- hd-alerta.json


def test_grava_no_mesmo_arquivo_com_tamanho_fixo(casa):
    _csv(casa, lambda h: {5: 8 if h < 48 else 0})
    casa.arquivo.write_text("x" * 20_000, encoding="utf-8")
    antes = casa.arquivo.stat().st_ino
    for _ in range(2):
        casa.conferir()
        assert casa.arquivo.stat().st_ino == antes  # montado sozinho: trocar o arquivo perderia a ligação com o host
        assert casa.arquivo.stat().st_size == D.TAMANHO_GRAVADO
        assert casa.gravado()["setores"] is True


def test_nao_cria_o_arquivo_nem_escreve_no_dev_null(casa, caplog):
    casa.arquivo.unlink()
    casa.conferir()
    assert not casa.arquivo.exists() and "FileNotFoundError" in caplog.text
    with pytest.raises(FileNotFoundError):  # o padrão do compose, sem a variável
        D.gravar("/dev/null", True, [], casa.agora())


def test_consulta_sem_medicao_e_com_medicao_antiga(casa):
    for arquivo in ("", "/dev/null", str(casa.arquivo), str(casa.arquivo) + "x"):
        r = D.consultar(arquivo, casa.agora())
        assert r["discos"] == [] and "Sem medição" in r["aviso"]
    casa.conferir()
    assert D.consultar(str(casa.arquivo), casa.agora())["aviso"] is None
    assert "Medição antiga" in D.consultar(str(casa.arquivo), casa.agora() + timedelta(hours=1))["aviso"]


# ---------------------------------------------------------------- ferramenta e compose


async def test_consultar_armazenamento_so_para_o_titular(casa, monkeypatch):
    _csv(casa, lambda h: {})
    casa.conferir()
    app = FastMCP("teste")
    registrar_consultas(app, casa.amb.fila.bancos, casa.amb.titular, hd_alerta_arquivo=str(casa.arquivo))
    async with Client(app) as c:
        _entrar(monkeypatch, casa.amb.titular)
        r = (await c.call_tool("consultar_armazenamento", {})).data
        assert [d["papel"] for d in r["discos"]] == ["HD de backup", "SSD"]
        assert r["medido_em"].endswith("-03:00") and r["discos"][1]["uso_pct"] == 40.0
        assert "SERIE0" not in str(r)
        _entrar(monkeypatch, casa.amb.outro)
        assert "consultar_armazenamento" not in {f.name for f in await c.list_tools()}
        with pytest.raises(ToolError, match="não autorizada"):
            await c.call_tool("consultar_armazenamento", {})


async def test_ferramenta_no_servidor_so_com_titular(casa, tmp_path, monkeypatch):
    casa.conferir()
    dono = "dono@example.invalid"
    _entrar(monkeypatch, dono)
    url = f"sqlite:///{tmp_path / 'app.db'}"
    Base.metadata.create_all(create_engine(url))
    for titular in (dono, ""):
        cfg = Config(_env_file=None, database_url_leitura=url, database_url_escrita=url, auth_provedor="google",
                     google_client_id="teste", google_client_secret="teste", jwt_signing_key="a" * 48,
                     google_emails_permitidos=[dono], fila_titular=titular, hd_alerta_arquivo=str(casa.arquivo))
        async with Client(criar_app(cfg)) as c:
            ferramentas = {f.name: f for f in await c.list_tools()}
            assert ("consultar_armazenamento" in ferramentas) == bool(titular)
            if titular:
                assert ferramentas["consultar_armazenamento"].annotations.read_only_hint
                assert len((await c.call_tool("consultar_armazenamento", {})).data["discos"]) == 2


def test_compose_da_ao_worker_so_o_hd_alerta_para_gravar():
    texto = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text(encoding="utf-8")

    def volumes(servico, seguinte):
        bloco = texto.split(f"\n  {servico}:\n")[1].split(f"\n  {seguinte}:\n")[0]
        return [x.strip()[2:] for x in bloco.split("    volumes:\n")[1].splitlines() if x.startswith("      - $")]
    assert volumes("workers", "saude") == [
        "${RESULTADOS_DIR:-${ASSISTENTE_HOME}/resultados}:/resultados:ro", "${SMARTD_DIR:-/dev/null}:/smartd:ro",
        "${HD_ALERTA_ARQUIVO:-/dev/null}:/hd-alerta.json"]
    servidor = volumes("servidor", "workers")
    assert "${HD_ALERTA_ARQUIVO:-/dev/null}:/hd-alerta.json:ro" in servidor
    assert not any("smartd" in v or "/resultados" in v for v in servidor)
