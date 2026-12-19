"""Testes do executor. Nenhum deles chama o Claude verdadeiro."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

import retomada as r

FAKE = """#!/usr/bin/python3
from pathlib import Path
import sys, signal, json, os, time
args = sys.argv
resume = '--resume' in args
sid = args[args.index('--resume' if resume else '--session-id') + 1]
modo = Path('modo').read_text()
def evento(**dados):
    print(json.dumps(dict(session_id=sid, **dados)), flush=True)
evento(type='system', subtype='init')
assert os.environ['CLAUDE_CODE_OAUTH_TOKEN'] == 'ficticio'
if modo == 'sair':
    sys.exit(1)
if modo == 'erro':
    evento(type='result', subtype='error', is_error=True)
    sys.exit(1)
if modo == 'sem_fim':
    sys.exit()
if modo == 'sempre':
    os.kill(os.getpid(), signal.SIGKILL)
p = Path('passos')
if resume:
    assert Path('id').read_text() == sid
else:
    Path('id').write_text(sid)
for passo in range(len(p.read_text().splitlines()) + 1 if p.exists() and resume else 1, 7):
    with p.open('a') as f:
        print(passo, file=f)
    if passo == 3 and not resume:
        if modo == 'esperar':
            time.sleep(120)
        print('{"parcial":', end='', flush=True)
        os.kill(os.getpid(), signal.SIGKILL)
evento(type='result', subtype='success', is_error=False, result='6 passos')
"""

class Teste(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        config = patch.multiple(r, HOME=home, ROOT=home/"tarefas", CLAUDE=home/".local/bin/claude")
        config.start()
        self.addCleanup(config.stop)
        r.CLAUDE.parent.mkdir(parents=True)
        r.CLAUDE.write_text(FAKE)
        r.CLAUDE.chmod(0o700)
        (home/".claude-token").write_text("ficticio")
        r.ROOT.mkdir()
        self.repo = home/"copia"
        self.repo.mkdir()
        r.git(self.repo, "init", "-q")
        r.git(self.repo, "-c", "user.name=Teste", "-c", "user.email=teste@example.invalid",
              "-c", "commit.gpgSign=false", "commit", "-q", "--allow-empty", "-m", "base")
        self.pedido = home/"pedido"
        self.pedido.write_text("Seis passos")
        self.d = r.pasta("lab-" + uuid.uuid4().hex[:12])
        self.modo = self.repo/"modo"
        self.modo.write_text("normal")
        r.cadastrar(self.d, self.repo, self.pedido)

    def conferir(self):
        m = r.ler(self.d)
        self.assertEqual((m["fase"], m["tentativas"]), ("concluida", 2))
        self.assertEqual((self.repo/"passos").read_text().splitlines(), list("123456"))
        self.assertEqual(r.resumo(self.d)[3], {m["sessao"]})

    def test_queda_e_resultado_antes_da_gravacao(self):
        self.assertEqual(r.worker(self.d), 75)
        self.assertEqual(r.worker(self.d), 0)
        self.conferir()
        r.salvar(self.d, r.ler(self.d), "rodando", "simular corte após evento final")
        r.worker(self.d)
        self.conferir()

    def test_boot_interrompido(self):
        r.worker(self.d)
        r.salvar(self.d, r.ler(self.d), "rodando", "simular boot")
        r.worker(self.d)
        self.conferir()

    def test_limite(self):
        self.modo.write_text("sempre")
        self.assertEqual([r.worker(self.d) for _ in range(5)], [75, 75, 75, 0, 0])
        self.assertEqual(r.ler(self.d)["tentativas"], 4)
        self.assertEqual(r.ler(self.d)["fase"], "bloqueada")

    def test_erros_nao_repetem(self):
        for modo in ["erro", "sair", "sem_fim"]:
            d = r.pasta(modo)
            r.cadastrar(d, self.repo, self.pedido)
            self.modo.write_text(modo)
            self.assertEqual(r.worker(d), 0)
            r.worker(d)
            self.assertEqual(r.ler(d)["tentativas"], 1)
            self.assertEqual(r.ler(d)["fase"], "bloqueada")

    @patch.object(r, "ctl")
    def test_pausa_e_retomada(self, ctl):
        r.worker(self.d)
        r.controlar(self.d, "--pausar")
        r.worker(self.d)
        self.assertEqual(r.ler(self.d)["fase"], "pausada")
        r.controlar(self.d, "--retomar")
        r.worker(self.d)
        self.conferir()

    @patch.object(r, "ctl")
    def test_cancelamento(self, ctl):
        r.controlar(self.d, "--cancelar")
        r.worker(self.d)
        self.assertEqual(r.ler(self.d)["tentativas"], 0)
        with self.assertRaises(ValueError):
            r.controlar(self.d, "--retomar")

    def test_pedido_alterado(self):
        (self.d/"pedido.md").write_text("outro")
        r.worker(self.d)
        self.assertEqual(r.ler(self.d)["fase"], "bloqueada")

    def test_sessao_alheia(self):
        (self.d/"eventos.jsonl").write_text(json.dumps({"session_id":"outra"}))
        r.worker(self.d)
        self.assertEqual(r.ler(self.d)["tentativas"], 0)

    def test_trava(self):
        chave = r.hashlib.sha256(str(self.repo).encode()).hexdigest()
        with r.trava(r.ROOT/(".repo-" + chave)):
            r.worker(self.d)
        self.assertEqual(r.ler(self.d)["fase"], "bloqueada")
        self.assertEqual(r.ler(self.d)["tentativas"], 0)

    def test_legado_e_nome(self):
        with self.assertRaises(ValueError):
            r.pasta("../abc")
        legado = r.pasta("m3")
        legado.mkdir()
        with self.assertRaises(FileExistsError):
            r.cadastrar(legado, self.repo, self.pedido)
        with self.assertRaises(FileNotFoundError):
            r.worker(legado)

    def test_copia(self):
        src = r.HOME/"agente-whatsapp"
        self.repo.rename(src)
        for p in ["codigo", ".env", "secrets/chave", "eval/runs/log", "eval/catalogos/exemplo"]:
            (src/p).parent.mkdir(parents=True, exist_ok=True)
            (src/p).write_text("original")
        r.git(src, "add", "-f", ".")
        (src/"codigo").write_text("mudança local")
        repo = r.copiar(r.pasta("nova"))
        self.assertEqual((repo/"codigo").read_text(), "mudança local")
        self.assertNotIn("original", (repo/".env").read_text())
        self.assertEqual((src/".env").read_text(), "original")
        self.assertEqual(r.git(repo, "ls-files").splitlines(), ["codigo", "eval/catalogos/exemplo", "modo"])
        self.assertEqual(r.git(repo, "remote"), "")

    def test_sem_login(self):
        (r.HOME/".claude-token").write_text("")
        self.assertEqual(r.worker(self.d), 0)
        self.assertEqual(r.ler(self.d)["fase"], "bloqueada")
        self.assertEqual(r.ler(self.d)["tentativas"], 0)

    def test_branch(self):
        r.git(self.repo, "checkout", "-qb", "outra")
        r.worker(self.d)
        self.assertEqual(r.ler(self.d)["fase"], "bloqueada")

    @unittest.skipUnless(os.environ.get("M3_SYSTEMD") == "1", "requer systemd do usuário na VM")
    def test_systemd(self):
        self.integracao(False)

    @unittest.skipUnless(os.environ.get("M3_SYSTEMD") == "1", "requer systemd do usuário na VM")
    def test_systemd_boot(self):
        self.integracao(True)

    def integracao(self, boot):
        if boot:
            self.modo.write_text("esperar")
        # Instância exclusiva, com HOME e binários fictícios. Só ela pode ser parada aqui.
        src = Path(__file__).resolve().parent
        (r.HOME/"bin").mkdir()
        shutil.copyfile(src/"retomada.py", r.HOME/"bin/retomada.py")
        modelo = (src/"systemd/tarefa@.service").read_text()
        unit = (Path.home()/".config/systemd/user"/r.unidade(self.d))
        unit.parent.mkdir(parents=True, exist_ok=True)
        dados = modelo.replace("%h", str(r.HOME)).replace("RestartSec=20s", "RestartSec=2s")
        dados = dados.replace("[Service]", f"[Service]\nEnvironment=HOME={r.HOME}")
        recarregar = ["systemctl", "--user", "daemon-reload"]
        with unit.open("x") as f:
            f.write(dados)
        try:
            subprocess.run(recarregar, check=True)
            r.ativar(self.d)
            link = unit.parent/"default.target.wants"/unit.name
            self.assertTrue(link.is_symlink())
            if boot:
                p = self.repo/"passos"
                for _ in range(100):
                    if p.exists() and p.read_text().splitlines() == list("123"):
                        break
                    time.sleep(0.1)
                self.assertEqual(p.read_text().splitlines(), list("123"))
                r.ctl(self.d, "stop")
                self.assertTrue(link.is_symlink())
                self.assertEqual(r.ler(self.d)["fase"], "rodando")
                self.modo.write_text("normal")
                r.ctl(self.d, "start")
            for _ in range(120):
                if r.ler(self.d)["fase"] in r.FIM and not link.is_symlink():
                    break
                time.sleep(0.2)
            self.conferir()
            self.assertFalse(link.is_symlink())
            print("Reentrada no boot" if boot else "Queda do processo", "- systemd recuperou a mesma sessão após o passo 3. Seis passos únicos, duas tentativas.")
        finally:
            r.ctl(self.d, "disable", "--now", "--quiet", exigir=False)
            unit.unlink()
            subprocess.run(recarregar, check=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)

