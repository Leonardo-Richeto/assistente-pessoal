"""Testes do rede/scripts/dns-casa.py sem roteador: página sintética no formato do Mitrastar GPT-2742GX4X5.

    python3 -I -m unittest discover -s rede/testes
"""
import hashlib
import importlib.util
import unittest
from pathlib import Path

_caminho = Path(__file__).resolve().parents[1] / "scripts" / "dns-casa.py"
_spec = importlib.util.spec_from_file_location("dns_casa", _caminho)
dns_casa = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dns_casa)


def pagina(dns_manual="0", primario="", secundario=""):
    """Trechos da settings-local-network.cgi que o script lê (IPs de exemplo, não os de casa)."""
    marcado = ("checked", "") if dns_manual == "1" else ("", "checked")
    return f"""
    <form id="form_DHCP" name="form_DHCP" method="POST">
	var IP="10.9.9.1";
	var Mask="255.255.255.0";
	var Pool_Start = "10.9.9.2";
	var PoolSize = "199";
	var LeaseTime = "14400";
	var dnsmanual  = "{primario}";
	if(dnsmanual != "")
	dnsmanual  = "{secundario}";
	if(dnsmanual != "")
    <input type="radio" name="dhcpTypeRadio" VALUE="1" checked onclick="CheckDHCPState()"/>
    <input type="radio" name="dhcpTypeRadio" VALUE="0"  onclick="CheckDHCPState()"/>
    <input type="radio" name="input_dns" id="input_dns" VALUE="1" {marcado[0]} onChange="UpdateDNS()"/>
    <input type="radio" name="input_dns" id="input_dns" VALUE="0" {marcado[1]} onChange="UpdateDNS()"/>
    """


class TestDnsCasa(unittest.TestCase):
    def test_hash_da_senha_igual_ao_javascript(self):
        # encodeURIComponent("a b#ç") = "a%20b%23%C3%A7"; o login.cgi baixa o hexa para minúsculo.
        esperado = hashlib.md5(b"a%20b%23%c3%a7:53509a05").hexdigest()
        self.assertEqual(dns_casa.hash_senha("a b#ç", "53509a05"), esperado)

    def test_le_estado_padrao(self):
        e = dns_casa.ler_dhcp(pagina())
        self.assertEqual((e["ip"], e["inicio"], e["tamanho"], e["lease"]), ("10.9.9.1", "10.9.9.2", "199", "14400"))
        self.assertEqual((e["dns_manual"], e["dhcp"]), ("0", "1"))
        self.assertTrue(dns_casa.no_modo(e, "roteador", "10.9.9.200"))

    def test_le_estado_adguard(self):
        e = dns_casa.ler_dhcp(pagina("1", "10.9.9.200", "10.9.9.200"))
        self.assertTrue(dns_casa.no_modo(e, "adguard", "10.9.9.200"))
        self.assertFalse(dns_casa.no_modo(e, "adguard", "10.9.9.201"))
        self.assertFalse(dns_casa.no_modo(e, "roteador", "10.9.9.200"))

    def test_dados_adguard_mantem_o_resto(self):
        d = dns_casa.dados_dhcp(dns_casa.ler_dhcp(pagina()), "adguard", "10.9.9.200")
        self.assertEqual((d["MLG_DNSServer1_LANSetup"], d["PrimaryDns"], d["SecondDns"]), ("1", "10.9.9.200", "10.9.9.200"))
        self.assertEqual((d["uiViewIPAddr"], d["StartIp"], d["EndIp"], d["dhcp_LeaseTime"]),
                         ("10.9.9.1", "10.9.9.2", "10.9.9.200", "14400"))

    def test_dados_roteador_volta_ao_proxy(self):
        d = dns_casa.dados_dhcp(dns_casa.ler_dhcp(pagina("1", "10.9.9.200", "10.9.9.200")), "roteador")
        self.assertEqual((d["MLG_DNSServer1_LANSetup"], d["PrimaryDns"]), ("2", "10.9.9.1"))

    def test_adguard_igual_ao_roteador_recusa(self):
        with self.assertRaises(dns_casa.Falha):
            dns_casa.dados_dhcp(dns_casa.ler_dhcp(pagina()), "adguard", "10.9.9.1")

    def test_adguard_fora_da_rede_ou_loopback_recusa(self):
        estado = dns_casa.ler_dhcp(pagina())
        with self.assertRaises(dns_casa.Falha):
            dns_casa.dados_dhcp(estado, "adguard", "10.9.8.200")
        env = {"ROTEADOR_IP": "10.9.9.1", "ROTEADOR_USUARIO": "u", "ROTEADOR_SENHA": "s"}
        for ip in ("127.0.0.1", "169.254.1.1"):
            with self.assertRaises(dns_casa.Falha):
                dns_casa.configuracao({**env, "DNS_ADGUARD": ip}, True)

    def test_pagina_mudada_nao_grava(self):
        with self.assertRaises(dns_casa.Falha):
            dns_casa.ler_dhcp(pagina().replace("PoolSize", "Tamanho"))
        with self.assertRaises(dns_casa.Falha):
            dns_casa.ler_dhcp(pagina().replace('name="input_dns"', 'name="outro"'))

    def test_configuracao_exige_ip_local_e_aceita_nomes_antigos(self):
        env = {"ROTEADOR_IP": "10.9.9.1", "ROUTER_USER": "u", "ROUTER_PASSWORD": "s", "DNS_ADGUARD": "10.9.9.200"}
        self.assertEqual(dns_casa.configuracao(env, True)["usuario"], "u")
        with self.assertRaises(dns_casa.Falha):
            dns_casa.configuracao({**env, "DNS_ADGUARD": "8.8.8.8"}, True)
        with self.assertRaises(dns_casa.Falha):
            dns_casa.configuracao({**env, "DNS_ADGUARD": ""}, True)


if __name__ == "__main__":
    unittest.main()
