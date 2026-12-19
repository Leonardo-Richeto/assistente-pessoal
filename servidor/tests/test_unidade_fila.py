"""Artefato de unidade (ferramentas/fila/unidade.py): base Git conferida em Python puro, privados que não viajam,
volta só com mudanças e recusa de commit feito na cópia. Dados sintéticos."""

import base64
import os
import shutil
import subprocess

import pytest

import apoio_fila
import unidade as u

TID, PROJ, PLANO = 7, "agente-whatsapp", "e" * 64


def _ida(arquivos=None):
    arquivos = arquivos or apoio_fila.projeto_sintetico()
    commit = u.commit_sintetico(arquivos)
    base = u.objeto("commit", commit)[0]
    bruto, sha = u.criar_ida(trabalho_id=TID, geracao=2, projeto=PROJ, plano_sha256=PLANO, base_git=base,
                             commit=commit, arquivos=arquivos)
    return bruto, sha, base


def _conferir(m, base):
    return u.conferir_ida(m, trabalho_id=TID, projeto=PROJ, base_git=base, plano_sha256=PLANO)


def test_formato_de_objetos_confere_com_vetores_conhecidos_do_git():
    # Vetores públicos do Git: blob "hello\n" e árvore vazia (iguais em qualquer instalação).
    assert u.sha_blob(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a"
    assert u.arvore({})[0] == "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    # Ordem do Git: "a.b" vem antes da pasta "a" (que conta como "a/"), e "a" antes de "a0".
    raiz, objetos = u.arvore({"a.b": ("100644", u.sha_blob(b"1")), "a/x": ("100644", u.sha_blob(b"2")),
                              "a0": ("100644", u.sha_blob(b"3"))})
    dados, nomes = objetos[raiz].split(b"\0", 1)[1], []
    while dados:  # entrada: "<modo> <nome>\0" + 20 bytes do SHA
        fim = dados.index(b"\0")
        nomes.append(dados[:fim].split(b" ", 1)[1])
        dados = dados[fim + 21:]
    assert nomes == [b"a.b", b"a", b"a0"]


def test_ida_confere_e_os_privados_nao_viajam():
    bruto, sha, base = _ida()
    m = u.abrir(bruto, sha)
    b = _conferir(m, base)
    assert set(b.arquivos) == {"contador", "app/main.py", "scripts/rodar.sh"}
    assert set(b.omitidos) == {".env", "secrets/chave"}
    assert b"nao-viaja" not in bruto and b"privado-ficticio" not in base64.b64decode(base64.b64encode(bruto))
    assert "nao-viaja" not in str(m)


@pytest.mark.parametrize("estrago", ["conteudo", "commit", "base", "plano", "trabalho", "caminho", "git", "omitido"])
def test_ida_adulterada_e_recusada(estrago):
    bruto, sha, base = _ida()
    m = u.abrir(bruto, sha)
    if estrago == "conteudo":
        m["arquivos"][0]["conteudo_b64"] = base64.b64encode(b"9").decode()
    elif estrago == "commit":
        m["commit_b64"] = base64.b64encode(base64.b64decode(m["commit_b64"]) + b" ").decode()
    elif estrago == "base":
        base = "0" * 40
        m["base_git"] = base
    elif estrago == "plano":
        m["plano_sha256"] = "f" * 64
    elif estrago == "trabalho":
        m["trabalho_id"] = 8
    elif estrago == "caminho":
        m["arquivos"].append({"caminho": "../fora", "modo": "100644", "conteudo_b64": ""})
    elif estrago == "git":
        m["arquivos"].append({"caminho": ".git/config", "modo": "100644", "conteudo_b64": ""})
    else:
        m["omitidos"][0]["blob"] = "1" * 40
    with pytest.raises(u.UnidadeInvalida):
        _conferir(m, base)


def test_bytes_alterados_nao_abrem():
    bruto, sha, _ = _ida()
    with pytest.raises(u.UnidadeInvalida, match="hash"):
        u.abrir(bruto[:-1] + bytes([bruto[-1] ^ 1]), sha)


def test_volta_leva_so_mudancas_e_a_arvore_confere(tmp_path):
    bruto, sha, base_git = _ida()
    ida = u.abrir(bruto, sha)
    base = _conferir(ida, base_git)
    repo = u.materializar(base, tmp_path / "repo", "fila-7-g2")
    assert u.head(repo) == base_git and (repo / ".env").read_text() == u.ENV_FICTICIO
    (repo / "contador").write_text("2")
    (repo / "app" / "novo.py").write_text("x = 1\n")
    (repo / "scripts" / "rodar.sh").unlink()
    (repo / ".env.local").write_text("PRIVADO=1")  # privado criado na cópia: ignorado, nunca volta
    volta_bruto, volta_sha, arvore = u.criar_volta(base=base, ida=ida, ida_sha256=sha, repo=repo, geracao=2,
                                                   evidencias=[])
    volta = u.abrir(volta_bruto, volta_sha)
    assert [m["caminho"] for m in volta["mudancas"]] == ["app/novo.py", "contador", "scripts/rodar.sh"]
    assert volta["privados_ignorados"] == 2 and b"PRIVADO" not in volta_bruto
    arquivos, conferida = u.conferir_volta(volta, base=base, ida=ida, ida_sha256=sha)
    assert conferida == arvore and arquivos["contador"] == ("100644", b"2")
    destino = u.aplicar(arquivos, tmp_path / "revisao")
    assert (destino / "contador").read_text() == "2" and not (destino / "scripts" / "rodar.sh").exists()
    assert not (destino / ".git").exists()


def test_volta_recusa_commit_link_e_caminho_privado(tmp_path):
    bruto, sha, base_git = _ida()
    ida = u.abrir(bruto, sha)
    base = _conferir(ida, base_git)

    def nova(nome):
        return u.materializar(base, tmp_path / nome, "fila-7-g2")

    repo = nova("commit")
    ref = (repo / ".git" / "HEAD").read_text().split()[1]
    (repo / ".git" / ref).write_text("f" * 40 + "\n")
    with pytest.raises(u.UnidadeInvalida, match="não comita"):
        u.criar_volta(base=base, ida=ida, ida_sha256=sha, repo=repo, geracao=2, evidencias=[])
    repo = nova("link")
    os.symlink("/etc/hostname", repo / "atalho")
    with pytest.raises(u.UnidadeInvalida, match="link"):
        u.criar_volta(base=base, ida=ida, ida_sha256=sha, repo=repo, geracao=2, evidencias=[])
    with pytest.raises(u.UnidadeInvalida):
        u.resultado(base, [{"caminho": "secrets/chave", "modo": "100644", "conteudo_b64": ""}])


def test_volta_adulterada_ou_de_outra_ida_e_recusada(tmp_path):
    bruto, sha, base_git = _ida()
    ida = u.abrir(bruto, sha)
    base = _conferir(ida, base_git)
    repo = u.materializar(base, tmp_path / "repo", "fila-7-g2")
    (repo / "contador").write_text("2")
    vb, vs, _ = u.criar_volta(base=base, ida=ida, ida_sha256=sha, repo=repo, geracao=2, evidencias=[])
    volta = u.abrir(vb, vs)
    with pytest.raises(u.UnidadeInvalida, match="desta ida"):
        u.conferir_volta(volta, base=base, ida=ida, ida_sha256="0" * 64)
    volta["mudancas"][0]["conteudo_b64"] = base64.b64encode(b"3").decode()
    with pytest.raises(u.UnidadeInvalida, match="árvore"):
        u.conferir_volta(volta, base=base, ida=ida, ida_sha256=sha)


@pytest.mark.skipif(shutil.which("git") is None or apoio_fila.sem_git_real(), reason="sem o binário git real")
def test_git_real_aceita_a_copia_materializada(tmp_path):  # pragma: no cover - roda onde houver git
    bruto, sha, base_git = _ida()
    base = _conferir(u.abrir(bruto, sha), base_git)
    repo = u.materializar(base, tmp_path / "repo", "fila-7-g2")
    saida = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True)
    assert saida.stdout.strip() == u.arvore_do_commit(base.commit)
    u.inicializar_indice_git(repo, base.omitidos)
    assert subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"], text=True) == ""
    (repo / "contador").write_text("2")
    assert subprocess.check_output(["git", "-C", str(repo), "status", "--porcelain"], text=True) == " M contador\n"


@pytest.mark.parametrize("caminho", [".git/config", ".GIT/config", ".Git/hooks/pre-commit", "sub/.git./HEAD",
                                     ".git /config"])
def test_caminho_dentro_de_git_em_qualquer_caixa_e_recusado(caminho):
    # No APFS do Mac, sem diferenciar maiúsculas, `.GIT/config` cai na pasta `.git` da revisão.
    with pytest.raises(u.UnidadeInvalida, match=".git"):
        u.conferir_caminho(caminho)


def test_nome_parecido_com_git_continua_valido():
    assert u.conferir_caminho(".gitignore") == ".gitignore"
    assert u.conferir_caminho("docs/.github/x.yml") == "docs/.github/x.yml"
