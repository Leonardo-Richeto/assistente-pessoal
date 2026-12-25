"""Testes de shell da câmera (scripts/testes) dentro da suíte."""

import shutil
import subprocess
from pathlib import Path

import pytest

RAIZ = Path(__file__).parents[2]


@pytest.mark.skipif(not (shutil.which("bash") and shutil.which("rsync")), reason="precisa de bash e rsync")
@pytest.mark.parametrize("nome", ["test_cameras_hd.sh", "test_cameras_protecao.sh", "test_resultado.sh"])
def test_script(nome):
    r = subprocess.run(["bash", str(RAIZ / "scripts/testes" / nome)], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
