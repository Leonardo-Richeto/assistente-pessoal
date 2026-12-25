"""Aceite em contêiner próprio (ferramentas/fila/integrador/aceite_fila.py): os dois lados, com pastas no lugar dos volumes."""
import importlib.util
import os
import re
import threading
from pathlib import Path

import pytest

RAIZ = Path(__file__).parents[2]
_spec = importlib.util.spec_from_file_location("aceite_fila", RAIZ / "ferramentas/fila/integrador/aceite_fila.py")
A = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(A)
ID = "ab" * 16


class Amb:
    def __init__(self, raiz: Path):
        self.pedidos, self.respostas, self.scripts, self.copia = (raiz / n for n in ("ped", "resp", "app", "copia"))
        for p in (self.pedidos, self.respostas, self.scripts, self.copia):
            p.mkdir()
        (self.copia / "sub").mkdir()
        (self.copia / "sub" / "codigo.txt").write_text("7")
        self.script("exit $(cat sub/codigo.txt)")

    def script(self, texto: str) -> None:
        (self.scripts / "aceite-projeto-a.sh").write_text(texto + "\n")

    def atender(self, **kw) -> bool:
        return A.atender_um(pedidos=self.pedidos, respostas=self.respostas, scripts=self.scripts, **kw)

    def pedir(self, dormir, projeto="projeto-a", **kw) -> int:
        return A.pedir(projeto, self.copia, pedidos=self.pedidos, respostas=self.respostas, dormir=dormir, **kw)

    def solto(self, projeto="projeto-a") -> None:
        """Um pedido já na fila, sem o integrador esperando."""
        with A.tarfile.open(self.pedidos / f"{ID}.{projeto}.tar", "w") as t:
            t.add(self.copia, arcname=".")

    def saida(self) -> str:
        return (self.respostas / f"{ID}.saida").read_text().strip()


@pytest.fixture
def amb(tmp_path):
    return Amb(tmp_path)


def test_ida_e_volta_traz_o_codigo_de_saida_e_limpa(amb):
    assert amb.pedir(lambda s: amb.atender()) == 7
    assert list(amb.pedidos.iterdir()) == []
    assert amb.atender() is False and list(amb.respostas.iterdir()) == []  # resposta recolhida some na volta seguinte
    (amb.copia / "sub" / "codigo.txt").write_text("0")
    assert amb.pedir(lambda s: amb.atender()) == 0


def test_dois_lados_ao_mesmo_tempo(amb):
    fim = threading.Event()

    def laco():
        while not fim.wait(0.01):
            amb.atender()
    t = threading.Thread(target=laco)
    t.start()
    try:
        assert amb.pedir(lambda s: fim.wait(0.01)) == 7
    finally:
        fim.set()
        t.join()


def test_sem_ninguem_atendendo_e_indisponivel_e_nao_falha_de_teste(amb):
    agora = [0.0]
    r = amb.pedir(lambda s: agora.__setitem__(0, agora[0] + 60), relogio=lambda: agora[0])
    assert r == A.INDISPONIVEL and A.ESPERA_INICIO_S < agora[0] < A.ESPERA_FIM_S
    assert list(amb.pedidos.iterdir()) == []


def test_comecou_e_nao_terminou_e_tempo_esgotado(amb):
    agora = [0.0]

    def dormir(s):
        agora[0] += 60
        ident = next(amb.pedidos.iterdir()).name.split(".")[0]
        (amb.respostas / f"{ident}.inicio-1").touch()
    assert amb.pedir(dormir, relogio=lambda: agora[0]) == A.TEMPO


@pytest.mark.parametrize("forma", ["link", "fifo", "pasta", "texto", "grande", "vazio"])
def test_resposta_estranha_conta_como_falha_e_nao_trava(tmp_path, forma):
    alvo = tmp_path / "x.saida"
    if forma == "link":
        (tmp_path / "bom").write_text("0\n")
        alvo.symlink_to(tmp_path / "bom")
    elif forma == "fifo":
        os.mkfifo(alvo)
    elif forma == "pasta":
        alvo.mkdir()
    else:
        alvo.write_text({"texto": "ok", "grande": "0" * 5000, "vazio": ""}[forma])
    assert A._ler_saida(alvo) == 1


def test_queda_no_meio_tem_uma_segunda_chance_e_depois_falha(amb):
    amb.solto()
    (amb.respostas / f"{ID}.inicio-1").touch()  # o contêiner caiu na primeira
    assert amb.atender() and amb.saida() == "7"
    (amb.respostas / f"{ID}.saida").unlink()  # caiu também na segunda, antes de responder
    assert amb.atender() and amb.saida() == str(A.INTERROMPIDO)


def test_limite_de_tempo_sinal_e_125_do_teste_viram_falha(amb):
    for texto, esperado, limite in (("exec sleep 5", str(A.TEMPO), 0.2), ("kill -9 $$", "1", 30), ("exit 125", "1", 30)):
        amb.solto()
        amb.script(texto)
        assert amb.atender(limite_s=limite) and amb.saida() == esperado
        for r in amb.respostas.iterdir():
            r.unlink()


def test_projeto_sem_script_ou_com_nome_invalido(amb):
    amb.solto("outro")
    assert amb.atender() and amb.saida() == "2"
    assert amb.pedir(lambda s: None, projeto="../x") == 2


def test_contencao_do_conteiner_do_aceite_no_modelo_em_producao():
    """O modelo do documento é o arquivo do i7: o aceite não recebe token, estado, base nem o socket da porta."""
    doc = (RAIZ / "docs/fila-execucao.md").read_text(encoding="utf-8")
    bloco = re.search(r"\n  aceite-fila:\n(.*?)\n\n?volumes:", doc, re.S)[1]
    assert "network_mode: none" in bloco and 'user: "987:987"' in bloco and "fila-pedidos:/pedidos:ro" in bloco
    for proibido in ("env_file", "/estado", "/base", "/fila/run", "docker.sock"):
        assert proibido not in bloco
    assert "/respostas:ro" in doc.split("  aceite-fila:")[0]


def test_controle_nao_monta_o_disco_do_host():
    bloco = (RAIZ / "docker-compose.yml").read_text(encoding="utf-8").split("\n  controle:\n")[1].split("\n  # Nó Tailscale")[0]
    assert "- /:/" not in bloco and "./deploy/controle/medida:/host:ro" in bloco
