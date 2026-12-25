"""Porta da fila (servidor/assistente/porta_fila.py): canal privado autenticado por máquina, ações tipadas fixas,
escopo de titular e projeto, limites, artefatos privados e auditoria de sucesso e recusa. Tokens e dados fictícios."""

import base64
import json
import os
import threading
from pathlib import Path

import pytest
from sqlalchemy import select

import apoio_fila
from apoio_fila import pasta_socket  # noqa: F401
import unidade as u
from assistente import porta_fila as P
from assistente.modelos import PROJETO_FILA, Auditoria
from canal import Canal, ErroCanal, ErroTransporte
from test_trabalhos import amb, pg_url  # noqa: F401

TODAS = ["ler_repositorio", "escrever_repositorio", "executar_testes"]
TOKEN_VM, TOKEN_MAC = "v" * 40, "m" * 40


@pytest.fixture
def porta(amb, tmp_path):
    amb.projeto = PROJETO_FILA
    cfg = P.ConfigPorta(amb.titular, P.interpretar_maquinas(f"vm-dev=executor:{TOKEN_VM},mac=integrador:{TOKEN_MAC}"),
                        tmp_path / "artefatos")
    return P.Porta(amb.fila.bancos, cfg, fila=amb.fila)


def chamar(porta, token, acao, maquina_fixa=None, **dados):
    resposta = json.loads(porta.atender(json.dumps({"acao": acao, "token": token, "dados": dados}).encode(),
                                        maquina_fixa=maquina_fixa))
    if not resposta["ok"]:
        raise ErroCanal(resposta["erro"], resposta["mensagem"])
    return resposta["dados"]


def plano_sintetico(amb, permissoes=TODAS, plano="piloto"):
    arquivos = apoio_fila.projeto_sintetico()
    commit = u.commit_sintetico(arquivos)
    base = u.objeto("commit", commit)[0]
    p = amb.fila.aprovar_plano(titular=amb.titular, aprovado_por=amb.titular, projeto=amb.projeto, plano=plano,
                               base_git=base, permissoes=permissoes,
                               conteudo={"escopo": "Teste sintético", "ambiente": "copia_isolada", "versao": 1})
    return p, commit, arquivos


def ida_para(reserva, commit, arquivos, **mudar):
    dados = dict(trabalho_id=reserva["trabalho_id"], geracao=reserva["geracao"], projeto=reserva["projeto"],
                 plano_sha256=reserva["plano"]["sha256"], base_git=reserva["base_git"], commit=commit,
                 arquivos=arquivos)
    dados.update(mudar)
    return u.criar_ida(**dados)


def enviar(porta, token, reserva, bruto, sha, direcao="ida"):
    return chamar(porta, token, "enviar_artefato", trabalho_id=reserva["trabalho_id"], geracao=reserva["geracao"],
                  direcao=direcao, sha256=sha, conteudo_b64=base64.b64encode(bruto).decode())


def negados(amb):
    return [(a.autor, a.dados.get("acao"), a.dados.get("motivo")) for a in amb.linhas(
        select(Auditoria).where(Auditoria.id > amb.base_auditoria, Auditoria.ferramenta == P.FERRAMENTA,
                                Auditoria.acao == "negado").order_by(Auditoria.id))]


# ---------------------------------------------------------------- autenticação e envelope


@pytest.mark.parametrize("token", [None, "", "x" * 40, TOKEN_VM[:-1]])
def test_sem_token_valido_nada_acontece_e_a_recusa_e_auditada(porta, amb, token):
    amb.pedido(plano_sintetico(amb)[0])
    with pytest.raises(ErroCanal, match="nao_autenticado"):
        chamar(porta, token, "reservar")
    assert negados(amb) == [("desconhecido", None, "nao_autenticado")]
    assert amb.fila.reservar("ninguem", titular=amb.titular)["geracao"] == 1  # nada foi reservado antes


def test_stdio_exige_o_token_da_maquina_do_authorized_keys(porta, amb):
    with pytest.raises(ErroCanal, match="nao_autenticado"):
        chamar(porta, TOKEN_MAC, "minhas_reservas", maquina_fixa="vm-dev")
    assert chamar(porta, TOKEN_VM, "minhas_reservas", maquina_fixa="vm-dev") == []


@pytest.mark.parametrize("acao,dados,codigo", [
    ("executar", {}, "acao_desconhecida"),
    ("sql", {"consulta": "select 1"}, "acao_desconhecida"),
    ("renovar", {"trabalho_id": "1", "geracao": 1}, "dados_invalidos"),
    ("renovar", {"trabalho_id": 1, "geracao": 1, "executor": "mac"}, "dados_invalidos"),
    ("reservar", {"titular": "outro"}, "dados_invalidos"),
    ("transferir", {"trabalho_id": 1, "geracao": 1, "destino": "mac", "artefato_sha256": "../x"}, "dados_invalidos"),
])
def test_acoes_fixas_e_tipadas(porta, amb, acao, dados, codigo):
    with pytest.raises(ErroCanal, match=codigo):
        chamar(porta, TOKEN_MAC, acao, **dados)
    assert negados(amb)[-1][0] == "mac"


def test_envelope_e_tamanho(porta):
    assert json.loads(porta.atender(b"nao json"))["erro"] == "pedido_invalido"
    assert json.loads(porta.atender(json.dumps({"acao": "reservar", "token": TOKEN_MAC, "maquina": "vm-dev"})
                                    .encode()))["erro"] == "pedido_invalido"
    assert json.loads(porta.atender(b"x" * (P.MAX_PEDIDO + 1)))["erro"] == "pedido_grande"


def test_configuracao_recusa_token_curto_repetido_e_porta_desligada():
    for texto in ("vm=executor:curto", "vm=dono:" + "a" * 40, f"a=executor:{'t' * 40},b=integrador:{'t' * 40}", ""):
        with pytest.raises(SystemExit):
            P.interpretar_maquinas(texto)
    with pytest.raises(SystemExit, match="desligada"):
        P.ConfigPorta.do_ambiente({})


# ---------------------------------------------------------------- escopo, permissões e limites


def test_papel_define_o_que_cada_maquina_reserva(porta, amb):
    p, _, _ = plano_sintetico(amb)
    j = amb.pedido(p)["id"]
    assert chamar(porta, TOKEN_VM, "reservar") is None  # a VM só recebe trabalho passado a ela
    r = chamar(porta, TOKEN_MAC, "reservar")
    assert r["trabalho_id"] == j and r["executor"] == "mac"
    amb.pedido(p)
    with pytest.raises(ErroCanal, match="limite_concorrencia"):
        chamar(porta, TOKEN_MAC, "reservar")
    assert [x["trabalho_id"] for x in chamar(porta, TOKEN_MAC, "minhas_reservas")] == [j]


def test_vm_recusa_plano_que_nao_aprova_leitura_edicao_e_testes(porta, amb):
    p, commit, arquivos = plano_sintetico(amb, permissoes=["ler_repositorio", "executar_testes"])
    amb.pedido(p)
    r = chamar(porta, TOKEN_MAC, "reservar")
    bruto, sha = ida_para(r, commit, arquivos)
    enviar(porta, TOKEN_MAC, r, bruto, sha)
    # A VM não desliga a escrita: a porta recusa a passagem em vez de deixá-la aberta para quem nunca a aceita.
    with pytest.raises(ErroCanal, match="destino_incompativel"):
        chamar(porta, TOKEN_MAC, "transferir", trabalho_id=r["trabalho_id"], geracao=r["geracao"],
               destino="vm-dev", artefato_sha256=sha)
    assert chamar(porta, TOKEN_VM, "reservar") is None
    assert [x["trabalho_id"] for x in chamar(porta, TOKEN_MAC, "minhas_reservas")] == [r["trabalho_id"]]


def test_commit_e_outro_titular_ou_projeto_ficam_fora(porta, amb):
    commit_plano = amb.fila.aprovar_plano(titular=amb.titular, aprovado_por=amb.titular, projeto=amb.projeto,
                                          plano="com-commit", base_git="a" * 40,
                                          permissoes=["criar_commit", "ler_repositorio"], conteudo={})
    amb.pedido(commit_plano)
    alheio = amb.pedido(amb.plano(titular=amb.outro))["id"]
    amb.projeto = "outro-projeto"
    outro_proj = amb.trabalho()["id"]
    assert chamar(porta, TOKEN_MAC, "reservar") is None
    for tid in (alheio, outro_proj):
        with pytest.raises(ErroCanal, match="nao_encontrado"):
            chamar(porta, TOKEN_MAC, "estado", trabalho_id=tid)


# ---------------------------------------------------------------- artefatos privados


def test_artefato_conferido_guardado_privado_e_entregue_so_ao_destino(porta, amb):
    p, commit, arquivos = plano_sintetico(amb)
    amb.pedido(p)
    r = chamar(porta, TOKEN_MAC, "reservar")
    bruto, sha = ida_para(r, commit, arquivos)
    with pytest.raises(ErroCanal, match="sem_reserva"):
        enviar(porta, TOKEN_VM, r, bruto, sha)
    with pytest.raises(ErroCanal, match="artefato_alterado"):
        enviar(porta, TOKEN_MAC, r, bruto, "0" * 64)
    outro, outro_sha = ida_para(r, commit, arquivos, trabalho_id=r["trabalho_id"] + 1000)
    with pytest.raises(ErroCanal, match="artefato_divergente"):
        enviar(porta, TOKEN_MAC, r, outro, outro_sha)
    registro = enviar(porta, TOKEN_MAC, r, bruto, sha)
    assert registro["direcao"] == "ida" and registro["base_git"] == r["base_git"]
    arquivo = porta.cfg.artefatos / sha
    assert (os.stat(arquivo).st_mode & 0o777) == 0o600 and (os.stat(porta.cfg.artefatos).st_mode & 0o777) == 0o700
    with pytest.raises(ErroCanal, match="sem_acesso"):
        chamar(porta, TOKEN_VM, "obter_artefato", trabalho_id=r["trabalho_id"], sha256=sha)
    with pytest.raises(ErroCanal, match="destino_desconhecido"):
        chamar(porta, TOKEN_MAC, "transferir", trabalho_id=r["trabalho_id"], geracao=r["geracao"],
               destino="estranha", artefato_sha256=sha)
    chamar(porta, TOKEN_MAC, "transferir", trabalho_id=r["trabalho_id"], geracao=r["geracao"], destino="vm-dev",
           artefato_sha256=sha)
    obtido = chamar(porta, TOKEN_VM, "obter_artefato", trabalho_id=r["trabalho_id"], sha256=sha)
    assert base64.b64decode(obtido["conteudo_b64"]) == bruto
    arquivo.write_bytes(bruto + b"x")  # disco adulterado: a porta não entrega
    with pytest.raises(ErroCanal, match="artefato_alterado"):
        chamar(porta, TOKEN_VM, "obter_artefato", trabalho_id=r["trabalho_id"], sha256=sha)


def test_artefato_acima_do_limite_e_recusado(porta, amb, monkeypatch):
    p, commit, arquivos = plano_sintetico(amb)
    amb.pedido(p)
    r = chamar(porta, TOKEN_MAC, "reservar")
    bruto, sha = ida_para(r, commit, arquivos)
    monkeypatch.setattr(P, "MAX_ARTEFATO", len(bruto) - 1)
    with pytest.raises(ErroCanal, match="artefato_grande"):
        enviar(porta, TOKEN_MAC, r, bruto, sha)


def test_auditoria_de_sucesso_e_recusa_sem_conteudo(porta, amb):
    p, commit, arquivos = plano_sintetico(amb)
    amb.pedido(p)
    r = chamar(porta, TOKEN_MAC, "reservar")
    bruto, sha = ida_para(r, commit, arquivos)
    enviar(porta, TOKEN_MAC, r, bruto, sha)
    with pytest.raises(ErroCanal):
        chamar(porta, TOKEN_VM, "obter_artefato", trabalho_id=r["trabalho_id"], sha256=sha)
    linhas = amb.linhas(select(Auditoria).where(Auditoria.id > amb.base_auditoria,
                                                Auditoria.ferramenta == P.FERRAMENTA).order_by(Auditoria.id))
    assert [(a.autor, a.acao, a.dados["acao"]) for a in linhas] == [
        ("mac", "ok", "reservar"), ("mac", "ok", "enviar_artefato"), ("vm-dev", "negado", "obter_artefato")]
    texto = str([(a.dados, a.autor) for a in linhas])
    assert TOKEN_MAC not in texto and base64.b64encode(bruto).decode()[:40] not in texto


def test_consulta_e_reserva_vazia_nao_enchem_a_auditoria(porta, amb):
    assert chamar(porta, TOKEN_MAC, "minhas_reservas") == []
    assert chamar(porta, TOKEN_MAC, "reservar") is None
    assert not amb.linhas(select(Auditoria).where(Auditoria.id > amb.base_auditoria, Auditoria.ferramenta == P.FERRAMENTA))
    with pytest.raises(ErroCanal):  # recusa continua auditada
        chamar(porta, TOKEN_MAC, "estado", trabalho_id=999999)
    assert len(amb.linhas(select(Auditoria).where(Auditoria.id > amb.base_auditoria,
                                                  Auditoria.ferramenta == P.FERRAMENTA))) == 1


# ---------------------------------------------------------------- socket Unix real


def test_socket_unix_privado_atende_o_cliente(porta, amb, pasta_socket):
    pasta = pasta_socket
    servidor = P.servidor_unix(porta, pasta / "porta.sock")
    t = threading.Thread(target=servidor.serve_forever, daemon=True)
    t.start()
    try:
        assert (os.stat(pasta / "porta.sock").st_mode & 0o777) == 0o600
        amb.pedido(plano_sintetico(amb)[0])
        canal = Canal(TOKEN_MAC, socket_path=pasta / "porta.sock")
        assert canal.chamar("reservar")["executor"] == "mac"
        with pytest.raises(ErroCanal, match="nao_autenticado"):
            Canal("z" * 40, socket_path=pasta / "porta.sock").chamar("reservar")
        assert TOKEN_MAC not in repr(canal)
    finally:
        servidor.shutdown()
        servidor.server_close()
    with pytest.raises(ErroTransporte):
        Canal(TOKEN_MAC, socket_path=pasta / "porta.sock", prazo=1).chamar("reservar")


def test_socket_recusa_pasta_aberta(porta, tmp_path):
    pasta = tmp_path / "aberta"
    pasta.mkdir(mode=0o755)
    pasta.chmod(0o755)
    with pytest.raises(SystemExit):
        P.servidor_unix(porta, pasta / "porta.sock")


def test_token_do_cliente_exige_arquivo_privado(tmp_path):
    from canal import ler_token
    arquivo = tmp_path / "token"
    arquivo.write_text("t" * 40)
    arquivo.chmod(0o644)
    with pytest.raises(ErroCanal, match="token_inseguro"):
        ler_token(arquivo)
    arquivo.chmod(0o600)
    assert ler_token(arquivo) == "t" * 40


# ---------------------------------------------------------------- vários projetos (Ficha 24, 2026-12-22)


def test_porta_reserva_em_qualquer_projeto_da_lista_ou_so_no_pedido(amb, tmp_path):
    cfg = P.ConfigPorta(amb.titular, P.interpretar_maquinas(f"vm-dev=executor:{TOKEN_VM},mac=integrador:{TOKEN_MAC}"),
                        tmp_path / "artefatos", max_reservas=3, projetos=("agente-whatsapp", "curriculo"))
    porta = P.Porta(amb.fila.bancos, cfg, fila=amb.fila)
    ids = {}
    for nome in ("agente-whatsapp", "curriculo", "fora"):
        amb.projeto = nome
        ids[nome] = amb.pedido(plano_sintetico(amb, plano="p-" + nome)[0])["id"]
    with pytest.raises(ErroCanal, match="projeto_fora"):
        chamar(porta, TOKEN_MAC, "reservar", projeto="fora")
    r = chamar(porta, TOKEN_MAC, "reservar", projeto="curriculo")
    assert (r["trabalho_id"], r["projeto"]) == (ids["curriculo"], "curriculo")
    r = chamar(porta, TOKEN_MAC, "reservar")
    assert (r["trabalho_id"], r["projeto"]) == (ids["agente-whatsapp"], "agente-whatsapp")
    assert chamar(porta, TOKEN_MAC, "reservar") is None  # o de fora da lista nunca aparece
    assert {x["projeto"] for x in chamar(porta, TOKEN_MAC, "minhas_reservas")} == {"agente-whatsapp", "curriculo"}
    with pytest.raises(ErroCanal, match="nao_encontrado"):
        chamar(porta, TOKEN_MAC, "estado", trabalho_id=ids["fora"])


@pytest.mark.parametrize("valor", ["", "a,a", "a b"])
def test_porta_recusa_fila_projetos_invalida(valor, tmp_path):
    env = {"PORTA_FILA_ATIVA": "true", "FILA_TITULAR": "dono@example.invalid", "PORTA_FILA_ARTEFATOS": str(tmp_path),
           "PORTA_FILA_MAQUINAS": f"vm-dev=executor:{TOKEN_VM}", "FILA_PROJETOS": valor}
    with pytest.raises(SystemExit):
        P.ConfigPorta.do_ambiente(env)


def test_porta_sem_fila_projetos_fica_no_agente_whatsapp(tmp_path):
    env = {"PORTA_FILA_ATIVA": "true", "FILA_TITULAR": "dono@example.invalid", "PORTA_FILA_ARTEFATOS": str(tmp_path),
           "PORTA_FILA_MAQUINAS": f"vm-dev=executor:{TOKEN_VM}"}
    assert P.ConfigPorta.do_ambiente(env).projetos == (PROJETO_FILA,)


def test_porta_limite_de_reservas_vale_por_projeto(amb, tmp_path):
    cfg = P.ConfigPorta(amb.titular, P.interpretar_maquinas(f"mac=integrador:{TOKEN_MAC}"), tmp_path / "artefatos",
                        projetos=("agente-whatsapp", "curriculo"))
    porta = P.Porta(amb.fila.bancos, cfg, fila=amb.fila)
    for nome in ("agente-whatsapp", "agente-whatsapp", "curriculo"):
        amb.projeto = nome
        amb.pedido(plano_sintetico(amb, plano="p-" + nome)[0])
    assert chamar(porta, TOKEN_MAC, "reservar")["projeto"] == "agente-whatsapp"
    with pytest.raises(ErroCanal, match="limite_concorrencia"):
        chamar(porta, TOKEN_MAC, "reservar", projeto="agente-whatsapp")
    assert chamar(porta, TOKEN_MAC, "reservar")["projeto"] == "curriculo"  # o projeto livre segue
    with pytest.raises(ErroCanal, match="limite_concorrencia"):
        chamar(porta, TOKEN_MAC, "reservar")
