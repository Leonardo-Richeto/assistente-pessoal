"""Testes do rede/scripts/configurar.py sem AdGuard: o plano de mudanças a partir de um estado simulado.

    python3 -I -m unittest discover -s rede/testes
"""
import copy
import importlib.util
import json
import unittest
from pathlib import Path

_raiz = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("configurar", _raiz / "scripts" / "configurar.py")
configurar = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(configurar)
CONF = json.loads((_raiz / "deploy" / "configuracao.json").read_text(encoding="utf-8"))
DIA = configurar.DIA_MS


def estado_de_fabrica():
    """Como o AdGuard v0.107 fica logo depois do assistente de instalação."""
    return {
        "status": {"protection_enabled": True},
        "navegacao_segura": {"enabled": False},
        "parental": {"enabled": False},
        "busca_segura": {"enabled": False, "google": True, "youtube": True},
        "filtros": {"enabled": True, "interval": 24, "filters": [
            {"url": "https://adguardteam.github.io/HostlistsRegistry/assets/filter_1.txt", "name": "AdGuard DNS filter",
             "enabled": True, "id": 1},
            {"url": "https://adguardteam.github.io/HostlistsRegistry/assets/filter_2.txt", "name": "AdAway Default Blocklist",
             "enabled": False, "id": 2}]},
        "dns": {"upstream_dns": ["https://dns10.quad9.net/dns-query"], "fallback_dns": [], "bootstrap_dns": ["9.9.9.10"]},
        "registro": {"enabled": True, "interval": 90 * DIA, "anonymize_client_ip": False, "ignored": []},
        "estatísticas": {"enabled": True, "interval": 1 * DIA, "ignored": []},
        "servicos": {"ids": [], "schedule": {"time_zone": "Local"}},
    }


def estado_pronto():
    """Estado depois de aplicar o plano inteiro (o que o AdGuard devolveria)."""
    e = estado_de_fabrica()
    e["navegacao_segura"]["enabled"] = True
    e["filtros"]["filters"] += [{"url": l["url"], "name": l["nome"], "enabled": True, "id": 10 + i}
                                for i, l in enumerate(CONF["listas"][1:])]
    e["dns"] = dict(CONF["dns"])
    e["registro"]["interval"] = 7 * DIA
    e["estatísticas"]["interval"] = 7 * DIA
    e["servicos"] = {"ids": [], "schedule": {"time_zone": "America/Sao_Paulo"}}
    return e


class TestConfigurar(unittest.TestCase):
    def test_plano_de_fabrica(self):
        caminhos = [c for _, _, c, _ in configurar.plano(CONF, estado_de_fabrica())]
        self.assertIn("safebrowsing/enable", caminhos)
        self.assertEqual(caminhos.count("filtering/add_url"), 3)
        self.assertIn("dns_config", caminhos)
        self.assertIn("querylog/config/update", caminhos)
        self.assertIn("stats/config/update", caminhos)
        self.assertNotIn("parental/enable", caminhos)

    def test_registro_de_7_dias_mantem_o_resto(self):
        passos = {c: corpo for _, _, c, corpo in configurar.plano(CONF, estado_de_fabrica())}
        corpo = passos["querylog/config/update"]
        self.assertEqual(corpo["interval"], 7 * DIA)
        self.assertFalse(corpo["anonymize_client_ip"])

    def test_estado_pronto_nao_muda_nada(self):
        self.assertEqual(configurar.plano(CONF, estado_pronto()), [])

    def test_dia_zerado_vale_como_sem_janela(self):
        e = estado_pronto()
        e["servicos"]["schedule"]["mon"] = {"start": 0, "end": 0}
        self.assertEqual(configurar.plano(CONF, e), [])

    def test_lista_fora_do_arquivo_e_desligada(self):
        e = estado_pronto()
        e["filtros"]["filters"][1]["enabled"] = True  # AdAway ligada pelo painel
        passos = configurar.plano(CONF, e)
        self.assertEqual(len(passos), 1)
        _, _, caminho, corpo = passos[0]
        self.assertEqual(caminho, "filtering/set_url")
        self.assertFalse(corpo["data"]["enabled"])

    def test_bloqueio_por_horario_desligado_nao_bloqueia(self):
        e = estado_pronto()
        e["servicos"]["ids"] = ["youtube"]
        corpo = [c for _, _, cam, c in configurar.plano(CONF, e) if cam == "blocked_services/update"][0]
        self.assertEqual(corpo["ids"], [])

    def test_bloqueio_por_horario_ligado(self):
        conf = copy.deepcopy(CONF)
        conf["bloqueio_por_horario"].update(ativo=True, liberado={"seg": ["06:00", "22:00"]})
        corpo = [c for _, _, cam, c in configurar.plano(conf, estado_pronto()) if cam == "blocked_services/update"][0]
        self.assertEqual(corpo["ids"], ["facebook", "instagram", "youtube"])
        self.assertEqual(corpo["schedule"]["mon"], {"start": 6 * 3_600_000, "end": 22 * 3_600_000})
        self.assertNotIn("tue", corpo["schedule"])

    def test_chamada_sem_corpo_vai_sem_content_type(self):
        """O AdGuard v0.107.80 devolve 415 para corpo vazio com Content-Type JSON (visto no i7 em 2026-12-03)."""
        pedidos = []

        class Resposta:
            def __init__(self): self.texto = b""
            def read(self): return self.texto
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def abrir(req, timeout):
            pedidos.append(req)
            return Resposta()

        original = configurar.urllib.request.urlopen
        configurar.urllib.request.urlopen = abrir
        try:
            ag = configurar.AdGuard("http://x", "u", "s")
            ag.chamar("POST", "safebrowsing/enable")
            ag.chamar("POST", "protection", {"enabled": True})
        finally:
            configurar.urllib.request.urlopen = original
        self.assertIsNone(pedidos[0].get_header("Content-type"))
        self.assertEqual(pedidos[1].get_header("Content-type"), "application/json")

    def test_janela_invalida_recusa(self):
        for janela in (["22:00", "06:00"], ["25:00", "26:00"], ["6h", "22h"]):
            with self.assertRaises(configurar.Falha):
                configurar.agenda({"seg": janela})
        with self.assertRaises(configurar.Falha):
            configurar.agenda({"segunda": ["06:00", "22:00"]})


if __name__ == "__main__":
    unittest.main()
