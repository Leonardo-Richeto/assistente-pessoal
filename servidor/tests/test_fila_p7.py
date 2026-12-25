"""P7 de ponta a ponta, sem o Mac real: Mac simulado → porta do i7 (socket Unix real) → executor da VM sobre o
retomada.py com a CLI substituta → Mac. Postgres do Compose com os papéis reais (ou SQLite sem TEST_DATABASE_URL).

SIMULAÇÃO: o Claude é a CLI substituta (apoio_fila.CLAUDE_FALSO), o git é o substituto de leitura, o Mac é a classe
ClienteMac com fonte e teste sintéticos e a "rede" é um socket Unix numa pasta temporária. Nenhuma transferência
externa, modelo, mensagem ou credencial real. As quedas são injetadas no cliente do canal (antes do envio ou depois
da confirmação do servidor).
"""

import gzip
import json
import os
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select

import apoio_fila
from apoio_fila import pasta_socket  # noqa: F401
import executor_fila as X
import retomada as r
import unidade as u
from assistente import porta_fila as P
from assistente.modelos import (PROJETO_FILA, Auditoria, Trabalho, TrabalhoArtefato, TrabalhoEvento,
                                TrabalhoPassagem, TrabalhoSessao)
from assistente.pedido_fila import Pedido
from canal import Canal, ErroCanal, ErroTransporte
from cliente_mac import ClienteMac
from test_trabalhos import amb, pg_url  # noqa: F401

TODAS = ("ler_repositorio", "escrever_repositorio", "executar_testes")
TOKEN_VM, TOKEN_MAC = "v" * 40, "m" * 40


class CanalInstavel:
    """Canal real com quedas injetadas: 'antes' (nada chega ao servidor) ou 'depois' (o servidor aplicou e a
    resposta se perdeu)."""

    def __init__(self, canal):
        self.canal, self.falhas, self.registro = canal, {}, []

    def chamar(self, acao, **dados):
        plano = self.falhas.get(acao)
        modo = plano.pop(0) if plano else None
        self.registro.append((acao, modo))
        if modo == "antes":
            raise ErroTransporte("queda simulada antes do envio")
        resultado = self.canal.chamar(acao, **dados)
        if modo == "depois":
            raise ErroTransporte("queda simulada depois da confirmação")
        return resultado


@pytest.fixture
def p7(amb, tmp_path, monkeypatch, pasta_socket):
    amb.projeto = PROJETO_FILA
    home = (tmp_path / "vm").resolve()
    home.mkdir()
    for nome, valor in (("HOME", home), ("ROOT", home / "tarefas"), ("CLAUDE", home / ".local/bin/claude")):
        monkeypatch.setattr(r, nome, valor)
    r.ROOT.mkdir()
    apoio_fila.instalar_executaveis(home, tmp_path / "bin-falso")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin-falso'}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("HOME", str(home))  # o retomada.ambiente repassa o HOME do processo, como na VM real
    cfg = P.ConfigPorta(amb.titular, P.interpretar_maquinas(f"vm-dev=executor:{TOKEN_VM},mac=integrador:{TOKEN_MAC}"),
                        tmp_path / "artefatos")
    porta = P.Porta(amb.fila.bancos, cfg, fila=amb.fila)
    pasta = pasta_socket
    servidor = P.servidor_unix(porta, pasta / "porta.sock")
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    arquivos = apoio_fila.projeto_sintetico()
    commit = u.commit_sintetico(arquivos)
    base = u.objeto("commit", commit)[0]
    ambiente = SimpleNamespace(amb=amb, home=home, porta=porta, base=base, evidencias=[],
                               canal_vm=CanalInstavel(Canal(TOKEN_VM, socket_path=pasta / "porta.sock")),
                               canal_mac=CanalInstavel(Canal(TOKEN_MAC, socket_path=pasta / "porta.sock")),
                               teste_ok=True, tmp=tmp_path)

    def fonte(base_git):
        assert base_git == base  # o Mac lê o commit pedido, nunca a pasta de trabalho
        return commit, arquivos, {}

    def teste(revisao):
        ok = ambiente.teste_ok and (revisao / "contador").read_text() == "2"
        return ok, "contador=2" if ok else "contador inesperado"

    ambiente.vm = lambda **opcoes: X.Executor(ambiente.canal_vm, amb.titular, execucao=X.ExecucaoDireta(),
                                              dormir=lambda s: None, min_livre=0, **opcoes)
    ambiente.mac = lambda **opcoes: ClienteMac(ambiente.canal_mac, amb.titular, PROJETO_FILA, tmp_path / "mac",
                                               fonte, teste, **opcoes)
    ambiente.modo = lambda m: (home / "falso" / "modo").write_text(m)

    def enfileirar(plano="piloto-p7", escopo="Subir o contador sintético de 1 para 2."):
        return Pedido(amb.titular, plano, 1, base, escopo, TODAS).confirmar(amb.fila)["id"]
    ambiente.enfileirar = enfileirar
    yield ambiente
    servidor.shutdown()
    servidor.server_close()


def _linhas(amb, modelo, tid):
    return amb.linhas(select(modelo).where(modelo.trabalho_id == tid))


def _estragar(arquivo):
    """Inverte um bit no meio do artefato guardado (o fim do gzip pode já ser zero)."""
    dados = bytearray(arquivo.read_bytes())
    dados[len(dados) // 2] ^= 0x01
    arquivo.write_bytes(bytes(dados))


def _tipos(amb, tid):
    return [e.tipo for e in amb.linhas(select(TrabalhoEvento).where(TrabalhoEvento.trabalho_id == tid)
                                       .order_by(TrabalhoEvento.sequencia))]


# ---------------------------------------------------------------- caminho feliz com quedas e reinício


def test_p7_ponta_a_ponta_com_quedas_reinicio_e_contato_incerto(p7, capsys):
    amb, ev = p7.amb, p7.evidencias
    tid = p7.enfileirar()
    mac = p7.mac()
    p7.canal_mac.falhas["transferir"] = ["depois"]  # a passagem foi gravada e a resposta se perdeu
    assert mac.passo() == "enviado"
    assert amb.auditoria().count(("trabalho_passagens", "transferir")) == 1
    ev.append(f"Mac: ida enviada e passagem confirmada com 1 queda depois da confirmação (trabalho {tid})")

    p7.modo("cair")
    vm = p7.vm()
    assert vm.ciclo() == "iniciado"
    assert vm.ciclo() == "executando"  # a CLI substituta caiu (SIGKILL) no passo 3; o retomada pediu nova tentativa
    ev.append("VM: base conferida (commit → árvore → arquivos), cópia materializada, CLI caiu no passo 3")

    amb.relogio.avancar(130)  # o executor ficou fora mais de 120 s
    p7.canal_vm.falhas["transferir"] = ["depois"]
    vm = p7.vm()  # reinício do serviço: outro objeto, mesmo estado em disco
    assert vm.ciclo() == "reconciliado"
    assert vm.ciclo() == "devolvido"
    ev.append("VM: reiniciada após 130 s sem contato, reconciliou, retomou a mesma sessão e devolveu ao Mac")

    assert mac.passo() == "concluido"
    assert mac.passo() == "ocioso"
    ev.append("Mac: volta conferida (hash, ida, árvore), aplicada em pasta de revisão, teste verde, concluído")

    t = amb.fila.consultar_trabalho(tid)
    assert t["estado"] == "concluido"
    sessoes = _linhas(amb, TrabalhoSessao, tid)
    assert len(sessoes) == 1 and sessoes[0].maquina == "vm-dev"
    tarefa = next(p for p in r.ROOT.glob("fila-*") if p.is_dir())
    m = r.ler(tarefa)
    assert (m["fase"], m["tentativas"], m["sessao"]) == ("concluida", 2, sessoes[0].sessao)
    passos = (p7.home / "falso" / f"passos-{m['sessao']}").read_text().splitlines()
    assert passos == list("123456")  # seis passos únicos, nenhum repetido depois da queda
    artefatos = sorted((a.direcao, a.maquina) for a in _linhas(amb, TrabalhoArtefato, tid))
    assert artefatos == [("ida", "mac"), ("volta", "vm-dev")]
    assert _tipos(amb, tid) == ["passagem", "execucao", "passagem", "entrega"]
    assert [p.estado for p in _linhas(amb, TrabalhoPassagem, tid)] == ["aceita", "aceita"]
    assert [a["tipo"] for a in amb.fila.avisos_pendentes(amb.titular)] == ["entrega"]
    revisao = next((p7.tmp / "mac").glob(f"{tid}-g*-revisao"))
    assert (revisao / "contador").read_text() == "2" and not (revisao / ".env").exists()
    for a in _linhas(amb, TrabalhoArtefato, tid):  # os privados nunca saíram da origem
        texto = gzip.decompress((p7.porta.cfg.artefatos / a.sha256).read_bytes())
        assert b"nao-viaja" not in texto and b"privado-ficticio" not in texto
    volta = next(a for a in _linhas(amb, TrabalhoArtefato, tid) if a.direcao == "volta")
    manifesto = json.loads(gzip.decompress((p7.porta.cfg.artefatos / volta.sha256).read_bytes()))
    assert [x["caminho"] for x in manifesto["mudancas"]] == ["contador"] and manifesto["base_git"] == p7.base
    entrega = amb.linhas(select(TrabalhoEvento).where(TrabalhoEvento.trabalho_id == tid,
                                                      TrabalhoEvento.tipo == "entrega"))[0]
    assert entrega.dados["evidencias"][0]["referencia"] == f"volta-sha256:{volta.sha256}"
    negadas = amb.linhas(select(Auditoria).where(Auditoria.id > amb.base_auditoria,
                                                 Auditoria.ferramenta == P.FERRAMENTA, Auditoria.acao == "negado"))
    ev.append(f"Auditoria da porta: {len(amb.linhas(select(Auditoria).where(Auditoria.id > amb.base_auditoria, Auditoria.ferramenta == P.FERRAMENTA)))} linhas, "
              f"{len(negadas)} recusa(s) (contato incerto antes da reconciliação)")
    print("\nEVIDENCIAS-P7 " + json.dumps({"trabalho": tid, "eventos": _tipos(amb, tid), "base_git": p7.base,
                                            "volta_sha256": volta.sha256, "arvore": volta.arvore,
                                            "sessao": sessoes[0].sessao, "passos": passos, "relato": ev},
                                           ensure_ascii=False))


# ---------------------------------------------------------------- quedas do Mac antes e depois da confirmação


def test_p7_mac_cai_antes_da_confirmacao_e_reenvia(p7):
    tid = p7.enfileirar()
    p7.canal_mac.falhas["transferir"] = ["antes"] * 5
    with pytest.raises(ErroTransporte):
        p7.mac().passo()
    assert p7.amb.estado(tid) == "reservado"  # nada passou: a reserva continua com o Mac
    assert p7.mac().passo() == "enviado"  # outro processo do Mac retoma pelo estado local
    assert len(_linhas(p7.amb, TrabalhoPassagem, tid)) == 1
    assert len(_linhas(p7.amb, TrabalhoArtefato, tid)) == 1


def test_p7_mac_cai_depois_da_confirmacao_e_recupera_o_recibo(p7):
    tid = p7.enfileirar()
    p7.canal_mac.falhas["transferir"] = ["depois"] * 5
    with pytest.raises(ErroTransporte):
        p7.mac().passo()
    assert p7.amb.estado(tid) == "pendente"  # a passagem foi gravada
    assert p7.mac().passo() == "passagem_confirmada"
    assert p7.amb.auditoria().count(("trabalho_passagens", "transferir")) == 1
    assert p7.vm().ciclo() == "iniciado"


def test_p7_resposta_da_reserva_perdida_e_recuperada(p7):
    tid = p7.enfileirar()
    assert p7.mac().passo() == "enviado"
    p7.canal_vm.falhas["reservar"] = ["depois"]
    vm = p7.vm()
    assert vm.ciclo() == "reserva_incerta"
    assert vm.ciclo() == "iniciado"  # descoberta por minhas_reservas, sem segunda reserva
    assert p7.amb.auditoria().count(("trabalhos", "reservar")) == 2  # a do Mac e uma da VM


# ---------------------------------------------------------------- controles do titular durante a execução


def test_p7_pausa_no_ponto_seguro_retomada_e_cancelamento(p7):
    amb = p7.amb
    tid = p7.enfileirar()
    p7.mac().passo()
    p7.modo("cair")
    vm = p7.vm()
    assert vm.ciclo() == "iniciado" and vm.ciclo() == "executando"
    pausa = amb.fila.pedir_pausa(tid, amb.titular)
    assert vm.ciclo() == "pausado"
    tarefa = next(p for p in r.ROOT.glob("fila-*") if p.is_dir())
    assert r.ler(tarefa)["fase"] == "pausada"
    amb.relogio.avancar(100)
    assert vm.ciclo() == "pausado"  # renova durante a pausa: a reserva não fica incerta
    amb.relogio.avancar(100)
    assert vm.ciclo() == "pausado"
    assert amb.fila.decisoes_pendentes(amb.titular)[0]["opcoes"] == ["retomar", "cancelar"]
    amb.fila.retomar(tid, amb.titular)
    assert vm.ciclo() == "retomado"
    assert vm.ciclo() == "devolvido"
    assert r.ler(tarefa)["tentativas"] == 2
    assert pausa["estado"] == "pedida"

    outro = p7.enfileirar(plano="piloto-p7-b")
    assert p7.mac().passo() == "concluido"  # o Mac recebe a volta do primeiro antes de preparar o segundo
    assert p7.mac().passo() == "enviado"
    p7.modo("cair")
    assert vm.ciclo() == "iniciado" and vm.ciclo() == "executando"
    amb.fila.cancelar(outro, amb.titular, "Cancelado no ensaio")
    assert vm.ciclo() == "reserva_perdida"
    tarefa_b = r.pasta(f"fila-{outro}-g{amb.fila.consultar_trabalho(outro)['geracao'] - 1}")
    assert r.ler(tarefa_b)["fase"] == "cancelada"
    assert vm.ciclo() == "ocioso"


# ---------------------------------------------------------------- falhas que não podem virar entrega


def test_p7_erro_da_cli_vira_falha_com_aviso(p7):
    tid = p7.enfileirar()
    p7.mac().passo()
    p7.modo("erro")
    vm = p7.vm()
    assert vm.ciclo() == "iniciado"
    assert vm.ciclo() == "falhou"
    assert p7.amb.estado(tid) == "falhou"
    assert [a["tipo"] for a in p7.amb.fila.avisos_pendentes(p7.amb.titular)] == ["falha"]


def test_p7_commit_na_copia_e_recusado(p7):
    tid = p7.enfileirar()
    p7.mac().passo()
    p7.modo("commit")
    vm = p7.vm()
    assert vm.ciclo() == "iniciado"
    assert vm.ciclo() == "executando"
    assert vm.ciclo() == "falhou"
    linha = p7.amb.linhas(select(Trabalho).where(Trabalho.id == tid))[0]
    assert linha.estado == "falhou" and "não comita" in linha.motivo
    assert not [a for a in _linhas(p7.amb, TrabalhoArtefato, tid) if a.direcao == "volta"]


def test_p7_ida_adulterada_na_porta_nao_e_executada(p7):
    tid = p7.enfileirar()
    p7.mac().passo()
    sha = _linhas(p7.amb, TrabalhoArtefato, tid)[0].sha256
    _estragar(p7.porta.cfg.artefatos / sha)
    assert p7.vm().ciclo() == "falhou"
    assert not list(r.ROOT.glob("fila-*/execucao.json"))  # nada foi cadastrado no retomada


def _motivo(p7, tid):
    return p7.amb.linhas(select(Trabalho.motivo).where(Trabalho.id == tid))


def test_p7_reinicia_sem_repetir_teste_e_registra_evidencia_da_vm(p7):
    chamadas = []

    def verificar(repo, tarefa):
        chamadas.append(tarefa)
        assert (repo / "contador").read_text() == "2"
        return True, "1 teste passou"

    tid = p7.enfileirar()
    assert p7.mac().passo() == "enviado"
    p7.modo("cair")
    assert p7.vm(verificar=verificar).ciclo() == "iniciado"
    assert p7.vm(verificar=verificar).ciclo() == "executando"
    p7.amb.relogio.avancar(130)
    assert p7.vm(verificar=verificar).ciclo() == "reconciliado"
    p7.canal_vm.falhas["transferir"] = ["antes"] * 5
    with pytest.raises(ErroTransporte):
        p7.vm(verificar=verificar).ciclo()
    assert p7.vm(verificar=verificar).ciclo() == "devolvido"
    assert chamadas == [f"fila-{tid}-g3"]
    assert p7.mac(exigir_teste_vm=True).passo() == "concluido"
    assert p7.mac(exigir_teste_vm=True).passo() == "ocioso"
    assert _tipos(p7.amb, tid).count("entrega") == 1
    assert json.loads((p7.tmp / "mac" / f"{tid}.json").read_text())["testes_vm"] == [
        {"tipo": "teste", "referencia": "teste automático da VM", "resumo": "1 teste passou"}
    ]


def test_p7_teste_vermelho_na_vm_impede_devolucao(p7):
    tid = p7.enfileirar()
    assert p7.mac().passo() == "enviado"
    vm = p7.vm(verificar=lambda repo, tarefa: (False, "saída 1"))
    assert vm.ciclo() == "iniciado"
    assert vm.ciclo() == "falhou"
    assert any("Teste automático da VM falhou" in motivo for motivo in _motivo(p7, tid))
    assert p7.mac(exigir_teste_vm=True).passo() == "ocioso"
    assert "entrega" not in _tipos(p7.amb, tid)


def test_p7_mac_recusa_pacote_sem_teste_automatico_da_vm(p7):
    tid = p7.enfileirar()
    assert p7.mac().passo() == "enviado"
    assert p7.vm().ciclo() == "iniciado"
    assert p7.vm().ciclo() == "devolvido"
    assert p7.mac(exigir_teste_vm=True).passo() == "volta_recusada"
    assert "entrega" not in _tipos(p7.amb, tid)


def test_p7_mac_retoma_teste_indisponivel_sem_duplicar_pasta(p7):
    tid = p7.enfileirar()
    assert p7.mac().passo() == "enviado"
    vm = p7.vm(verificar=lambda repo, tarefa: (True, "1 teste passou"))
    assert vm.ciclo() == "iniciado"
    assert vm.ciclo() == "devolvido"
    mac = p7.mac(exigir_teste_vm=True)

    def indisponivel(pasta):
        raise ErroTransporte("ambiente de teste indisponível")

    mac.teste = indisponivel
    with pytest.raises(ErroTransporte):
        mac.passo()
    pasta = p7.tmp / "mac"
    revisoes = list(pasta.glob("*-revisao*"))
    assert len(revisoes) == 1
    assert p7.mac(exigir_teste_vm=True).passo() == "concluido"
    assert list(pasta.glob("*-revisao*")) == revisoes
    assert _tipos(p7.amb, tid).count("entrega") == 1


def test_p7_teste_vermelho_no_mac_nao_conclui(p7):
    tid = p7.enfileirar()
    p7.mac().passo()
    vm = p7.vm()
    vm.ciclo()
    assert vm.ciclo() == "devolvido", _motivo(p7, tid)
    p7.teste_ok = False
    assert p7.mac().passo() == "teste_falhou"
    assert p7.amb.estado(tid) == "falhou"


def test_p7_volta_adulterada_e_recusada_pelo_mac(p7):
    tid = p7.enfileirar()
    p7.mac().passo()
    vm = p7.vm()
    vm.ciclo()
    assert vm.ciclo() == "devolvido"
    volta = next(a for a in _linhas(p7.amb, TrabalhoArtefato, tid) if a.direcao == "volta")
    _estragar(p7.porta.cfg.artefatos / volta.sha256)
    with pytest.raises(ErroCanal, match="artefato_alterado"):
        p7.mac().passo()  # a porta já recusa entregar o artefato alterado
    assert p7.amb.estado(tid) == "reservado"  # nada concluído com volta adulterada


def test_p7_pausa_pedida_durante_o_teste_do_mac_nao_vira_conclusao(p7):
    amb = p7.amb
    tid = p7.enfileirar()
    p7.mac().passo()
    vm = p7.vm()
    vm.ciclo()
    assert vm.ciclo() == "devolvido", _motivo(p7, tid)
    mac = p7.mac()
    teste = mac.teste

    def teste_com_pausa(revisao):  # o titular pausa enquanto o Mac testa a volta
        amb.fila.pedir_pausa(tid, amb.titular)
        return teste(revisao)
    mac.teste = teste_com_pausa
    assert mac.passo() == "aguardando"  # concluir foi recusado pela pausa: o Mac não marca entrega
    assert amb.estado(tid) != "concluido"
    mac.teste = teste
    assert mac.passo() == "pausado"  # ponto seguro: aplica a pausa e abre a pergunta de retomada
    assert amb.fila.decisoes_pendentes(amb.titular)[0]["opcoes"] == ["retomar", "cancelar"]
    assert mac.passo() == "pausado"
    amb.fila.retomar(tid, amb.titular)
    assert mac.passo() == "concluido"
    assert amb.estado(tid) == "concluido"
    assert [e["tipo"] for e in amb.fila.eventos_desde(tid)].count("entrega") == 1


def test_p7_plano_que_a_vm_nao_aceita_vira_falha_no_mac_sem_passagem_presa(p7):
    amb = p7.amb
    tid = Pedido(amb.titular, "so-ler-testar", 1, p7.base, "Ler e testar sem editar.",
                 ["ler_repositorio", "executar_testes"]).confirmar(amb.fila)["id"]
    assert p7.mac().passo() == "destino_incompativel"
    assert amb.estado(tid) == "falhou"  # com aviso de falha, em vez de pendente com a passagem aberta
    assert p7.mac().passo() == "ocioso"
    assert p7.vm().ciclo() == "ocioso"


def test_p7_vm_reinicia_no_meio_da_preparacao_reconcilia_e_segue(p7):
    amb = p7.amb
    tid = p7.enfileirar()
    p7.mac().passo()
    vm = p7.vm()
    p7.canal_vm.falhas["associar_sessao"] = ["antes"] * 5  # porta fora depois do cadastro local
    with pytest.raises(ErroTransporte):
        vm.ciclo()
    amb.relogio.avancar(130)
    amb.fila.marcar_incertos()
    assert amb.estado(tid) == "incerto"
    vm = p7.vm()  # serviço reiniciado
    assert vm.ciclo() == "reconciliado"  # antes, contato_incerto na preparação derrubava o processo
    assert vm.ciclo() == "iniciado"
    assert vm.ciclo() == "devolvido", _motivo(p7, tid)
    assert p7.mac().passo() == "concluido"


def test_p7_estado_local_de_outro_banco_com_o_mesmo_id_e_arquivado_sem_apagar(p7):
    """2026-12-20, produção: a VM guardava o trabalho 1 do piloto (mesmo id e geração, já devolvido, outro plano).
    O executor reaproveitou pasta e volta antigas; a porta recusou com artefato_divergente. Agora arquiva e refaz."""
    amb = p7.amb
    tid = p7.enfileirar()
    assert p7.mac().passo() == "enviado"
    g = amb.fila.consultar_trabalho(tid)["geracao"] + 1  # a reserva da VM sobe a geração
    tarefa = f"fila-{tid}-g{g}"
    estado = r.ROOT / ".fila"
    estado.mkdir(mode=0o700)
    velho = {"trabalho_id": tid, "geracao": g, "fase": "devolvido", "tarefa": tarefa,
             "reserva": {"plano": {"sha256": "0" * 64}, "base_git": "1" * 40}}
    (estado / f"{tid}.json").write_text(json.dumps(velho))
    (estado / f"{tid}-volta.gz").write_bytes(b"volta do piloto")
    (r.ROOT / tarefa).mkdir()
    (r.ROOT / tarefa / "execucao.json").write_text("{}")
    (p7.home / "trabalhos" / tarefa).mkdir(parents=True)

    vm = p7.vm()
    assert vm.ciclo() == "iniciado"
    assert vm.ciclo() == "devolvido", _motivo(p7, tid)
    assert p7.mac().passo() == "concluido"
    antigos = list((estado / "antigos").iterdir())
    assert len(antigos) == 1
    nomes = sorted(p.name for p in antigos[0].iterdir())
    assert any(n.endswith(f"-{tid}.json") for n in nomes) and any(n.endswith(f"-{tid}-volta.gz") for n in nomes)
    assert sum(n.endswith(f"-{tarefa}") for n in nomes) == 2, nomes  # pasta da tarefa e cópia de trabalho, só movidas
    assert json.loads(next(p for p in antigos[0].iterdir() if p.name.endswith(".json")).read_text()) == velho


def test_repetir_trata_indisponivel_como_transitorio():
    from canal import repetir
    respostas = [ErroCanal("indisponivel", "banco fora"), ErroCanal("indisponivel", "banco fora"), "ok"]

    def chamada():
        r = respostas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    assert repetir(chamada, dormir=lambda s: None) == "ok"
    with pytest.raises(ErroCanal, match="sem_reserva"):
        repetir(lambda: (_ for _ in ()).throw(ErroCanal("sem_reserva", "x")), dormir=lambda s: None)


def test_p7_executor_com_token_do_mac_nao_falha_trabalho_alheio(p7):
    """8.1.2 em produção (2026-12-20): com o token do Mac, a porta reservou trabalho novo para "mac" e o executor da
    VM o marcou como falhou. Agora devolve sem escrever nada e o Mac segue com a reserva dele."""
    amb = p7.amb
    tid = p7.enfileirar()
    vm_com_token_errado = X.Executor(p7.canal_mac, amb.titular, execucao=X.ExecucaoDireta(), dormir=lambda s: None,
                                     min_livre=0)
    assert vm_com_token_errado.ciclo() == "reserva_de_outra_maquina"
    assert amb.estado(tid) == "reservado" and not (r.ROOT / ".fila" / f"{tid}.json").exists()
    assert "falha" not in _tipos(amb, tid)
    assert p7.mac().passo() == "enviado"  # o Mac recupera a reserva por minhas_reservas
    vm = p7.vm()
    assert vm.ciclo() == "iniciado"
    assert vm.ciclo() == "devolvido", _motivo(p7, tid)
    assert p7.mac().passo() == "concluido"


# ---------------------------------------------------------------- teste automático da VM em produção


def _saida(codigo, texto):
    return SimpleNamespace(returncode=codigo, stdout=texto.encode())


def test_verificador_da_vm_roda_unitarios_sem_rede_e_devolve_evidencia(tmp_path):
    chamadas = []

    def rodar(cmd, **kw):
        chamadas.append(cmd)
        return _saida(0, "....\n1585 passed, 1 deselected in 59.62s\n")
    cfg = {"imagem": "fila-teste-agente:1", "deselecionar": ["tests/unit/x.py::T::t"]}
    ok, resumo = X.verificador(cfg, rodar)(tmp_path, "fila-3-g3")
    assert ok and resumo.startswith("1585 passed, 1 deselected in 59.62s; sha256 ")
    cmd = chamadas[0]
    assert cmd[:2] == ["docker", "run"] and "--network" in cmd and cmd[cmd.index("--network") + 1] == "none"
    assert "--read-only" in cmd and f"type=bind,src={tmp_path},dst=/src,readonly" in cmd
    assert "'--deselect' 'tests/unit/x.py::T::t'" in cmd[-1] and "'-m' 'unit' 'tests/unit'" in cmd[-1]


@pytest.mark.parametrize("codigo,texto", [(1, "3 failed, 1582 passed in 60s"), (0, "sem resumo"), (2, "")])
def test_verificador_da_vm_reprova_falha_ou_relatorio_ausente(tmp_path, codigo, texto):
    ok, resumo = X.verificador({"imagem": "img:1"}, lambda c, **k: _saida(codigo, texto))(tmp_path, "t")
    assert ok is False and resumo.startswith("saída")


def test_verificador_da_vm_docker_fora_e_transitorio_e_imagem_invalida_recusa(tmp_path):
    with pytest.raises(ErroTransporte):
        X.verificador({"imagem": "img:1"}, lambda c, **k: _saida(125, ""))(tmp_path, "t")
    with pytest.raises(u.UnidadeInvalida):
        X.verificador({"imagem": "img;rm -rf /"}, lambda c, **k: _saida(0, ""))(tmp_path, "t")


# ---------------------------------------------------------------- perfis e dois projetos (P11.2)

OUTRO = "projeto-dois"


@pytest.fixture
def dois(p7):
    """A mesma fila com dois projetos; o segundo tem perfil, base e aceite próprios."""
    p7.porta.cfg.projetos = (PROJETO_FILA, OUTRO)
    p7.testes = []

    def enfileirar(projeto, plano):
        return Pedido(p7.amb.titular, plano, 1, p7.base, "Subir o contador.", TODAS, projeto).confirmar(p7.amb.fila)["id"]
    p7.pedir = enfileirar
    fonte = p7.mac().fonte

    def aceite(pasta):
        p7.testes.append(OUTRO)
        return (pasta / "contador").read_text() == "2", "aceite do segundo"
    p7.integrador = lambda **o: p7.mac(outros={OUTRO: (fonte, aceite)}, **o)
    p7.perfis = {PROJETO_FILA: X.Perfil(),
                 OUTRO: X.Perfil(env_ficticio="COMPOSE_FILE=docker-compose.teste.yml\n", testar_durante=True,
                                 verificar=lambda repo, tarefa: (True, "suíte do segundo"),
                                 modelo=("claude-sonnet-5-6", "medium"), modelos={"c1": ("claude-opus-5-6", "high")})}
    return p7


def _tarefa(tid):
    return next(d for d in r.ROOT.glob(f"fila-{tid}-g*") if d.is_dir())


def test_dois_projetos_do_pedido_a_entrega_cada_um_com_o_seu_perfil(dois):
    a, b = dois.pedir(PROJETO_FILA, "plano-a"), dois.pedir(OUTRO, "c1")
    mac, vm = dois.integrador(), dois.vm(perfis=dois.perfis)
    passos = [f() for _ in range(6) for f in (mac.passo, vm.ciclo)]
    assert dois.amb.estado(a) == dois.amb.estado(b) == "concluido", passos
    assert dois.testes == [OUTRO]  # o aceite de um não roda no outro
    ma, mb = r.ler(_tarefa(a)), r.ler(_tarefa(b))
    assert (ma["modelo"], ma["effort"]) == ("claude-sonnet-5-5", "medium")  # o de antes
    assert (mb["modelo"], mb["effort"]) == ("claude-opus-5-6", "high")
    assert (dois.home / "trabalhos" / _tarefa(b).name / "repo" / ".env").read_text().startswith("COMPOSE_FILE=")
    assert (dois.home / "trabalhos" / _tarefa(a).name / "repo" / ".env").read_text() == u.ENV_FICTICIO
    assert "run --rm --build tests" in (_tarefa(b) / "pedido.md").read_text()


def test_plano_fora_da_lista_de_modelos_usa_o_padrao_do_perfil(dois):
    assert dois.perfis[OUTRO].do_plano("c99") == ("claude-sonnet-5-6", "medium")
    assert dois.perfis[PROJETO_FILA].do_plano("c1") == (None, None)


def test_trabalho_de_projeto_sem_perfil_e_recusado(dois):
    tid = dois.pedir(OUTRO, "c1")
    assert dois.integrador().passo() == "enviado"
    assert dois.vm().ciclo() == "falhou"  # executor.json antigo: só o agente WhatsApp
    assert any("sem perfil" in m for m in _motivo(dois, tid))
    assert not list(r.ROOT.glob("fila-*/execucao.json"))


def test_projeto_pausado_na_vm_nao_segura_o_outro(dois):
    amb = dois.amb
    a = dois.pedir(PROJETO_FILA, "plano-a")
    mac, vm = dois.integrador(), dois.vm(perfis=dois.perfis)
    assert mac.passo() == "enviado"
    dois.modo("cair")
    assert vm.ciclo() == "iniciado" and vm.ciclo() == "executando"
    b = dois.pedir(OUTRO, "c1")
    assert mac.passo() == "enviado"
    amb.fila.pedir_pausa(a, amb.titular)
    dois.modo("direto")
    assert vm.ciclo() == "iniciado"  # no mesmo ciclo: aplica a pausa e pega o outro projeto
    assert r.ler(_tarefa(a))["fase"] == "pausada"
    assert vm.ciclo() == "devolvido"
    assert mac.passo() == "concluido"
    assert (amb.estado(a), amb.estado(b)) == ("aguardando_decisao", "concluido")
    assert vm.ciclo() == "pausado"  # e continua renovando o parado
    amb.fila.retomar(a, amb.titular)
    assert vm.ciclo() == "retomado" and vm.ciclo() == "devolvido"
    assert mac.passo() == "concluido"


def test_projeto_com_problema_no_integrador_nao_segura_o_outro(dois):
    amb = dois.amb
    a = dois.pedir(PROJETO_FILA, "plano-a")
    mac, vm = dois.integrador(), dois.vm(perfis=dois.perfis)
    assert mac.passo() == "enviado"
    assert vm.ciclo() == "iniciado" and vm.ciclo() == "devolvido"
    volta = next(x for x in _linhas(amb, TrabalhoArtefato, a) if x.direcao == "volta")
    _estragar(dois.porta.cfg.artefatos / volta.sha256)
    b = dois.pedir(OUTRO, "c1")
    for _ in range(4):
        try:
            mac.passo()
        except ErroCanal as e:
            assert e.codigo == "artefato_alterado"
        vm.ciclo()
    assert amb.estado(b) == "concluido" and amb.estado(a) == "reservado"


def test_perfis_do_executor_json():
    antigo = X.ler_perfis({"teste_vm": {"imagem": "img:1"}})
    assert list(antigo) == [PROJETO_FILA] and antigo[PROJETO_FILA].verificar is not None
    assert antigo[PROJETO_FILA].env_ficticio == u.ENV_FICTICIO and not antigo[PROJETO_FILA].testar_durante
    novo = X.ler_perfis({"perfis": {OUTRO: {"env": {"A": "1"}, "modelos": {"c1": ["claude-opus-5-6", "medium"]}}}})
    assert list(novo) == [OUTRO] and novo[OUTRO].env_ficticio == "A=1\n"
    assert novo[OUTRO].do_plano("c1") == ("claude-opus-5-6", "medium")
    for ruim in ({}, {OUTRO: {"comando": "rm"}}, {OUTRO: {"modelos": {"c1": ["x y", "medium"]}}},
                 {OUTRO: {"modelo": ["claude-opus-5-6", "max"]}}):
        with pytest.raises(u.UnidadeInvalida):
            X.ler_perfis({"perfis": ruim})


def test_verificador_com_pasta_sem_marca_e_pythonpath(tmp_path):
    chamadas = []
    cfg = {"imagem": "img:1", "pasta": "servidor", "testes": "tests", "marca": "", "pythonpath": "."}
    ok, _ = X.verificador(cfg, lambda c, **k: chamadas.append(c) or _saida(0, "9 passed in 1s\n"))(tmp_path, "t")
    assert ok and "cd '/tmp/e/servidor'" in chamadas[0][-1] and "'-m' 'unit'" not in chamadas[0][-1]
    assert "PYTHONPATH=." in chamadas[0] and chamadas[0][-1].endswith("'tests'")
    with pytest.raises(u.UnidadeInvalida):
        X.verificador({**cfg, "pasta": "../fora"}, lambda c, **k: _saida(0, ""))(tmp_path, "t")


# Achados da revisão independente (2026-12-25): um projeto com problema não segura o outro, na VM nem no integrador.
def _ate(passo, n=8):
    feitos = []
    for _ in range(n):
        try:
            feitos.append(passo())
        except Exception as e:
            feitos.append(type(e).__name__)
    return feitos


@pytest.mark.parametrize("problema", ["docker", "canal"])
def test_erro_persistente_na_vm_nao_segura_o_outro_projeto(dois, problema):
    opcoes = {}
    if problema == "docker":
        def sem_docker(repo, tarefa):
            raise X.AmbienteIndisponivel("sem docker")
        dois.perfis[PROJETO_FILA] = X.Perfil(verificar=sem_docker)
    a = dois.pedir(PROJETO_FILA, "plano-a")
    mac, vm = dois.integrador(), dois.vm(perfis=dois.perfis, **opcoes)
    if problema == "canal":
        original = vm._entregar
        vm._entregar = lambda e, d: (_ for _ in ()).throw(ErroCanal("destino_desconhecido", "x")) \
            if e["reserva"]["projeto"] == PROJETO_FILA else original(e, d)
    assert mac.passo() == "enviado"
    b = dois.pedir(OUTRO, "c1")
    assert mac.passo() == "enviado"
    feitos = _ate(vm.ciclo)
    assert "devolvido" in feitos, feitos
    assert dois.amb.estado(a) == "reservado" and _ate(mac.passo, 2)[0] == "concluido"
    assert dois.amb.estado(b) == "concluido"


def test_cancelado_no_meio_da_preparacao_larga_a_reserva(dois):
    a = dois.pedir(PROJETO_FILA, "plano-a")
    mac, vm = dois.integrador(), dois.vm(perfis=dois.perfis)
    mac.passo()
    dois.canal_vm.falhas["associar_sessao"] = ["antes"] * 5
    _ate(vm.ciclo, 1)
    dois.amb.fila.cancelar(a, dois.amb.titular, "desisti")
    b = dois.pedir(OUTRO, "c1")
    mac.passo()
    assert _ate(vm.ciclo, 4)[:3] == ["reserva_perdida", "iniciado", "devolvido"]
    assert dois.amb.estado(a) == "cancelado" and dois.amb.estado(b) == "pendente"  # passado ao integrador


def test_teste_lento_e_vermelho_na_vm_roda_uma_vez_e_registra_a_falha(dois):
    rodadas = []

    def lento(repo, tarefa):
        rodadas.append(1)
        dois.amb.relogio.avancar(130)
        return False, "1 failed"
    dois.perfis[PROJETO_FILA] = X.Perfil(verificar=lento)
    a = dois.pedir(PROJETO_FILA, "plano-a")
    mac, vm = dois.integrador(), dois.vm(perfis=dois.perfis)
    mac.passo()
    feitos = _ate(vm.ciclo, 6)
    assert len(rodadas) == 1 and dois.amb.estado(a) == "falhou", feitos
    assert any("1 failed" in m for m in _motivo(dois, a))


def test_teste_da_vm_renova_as_reservas_e_espera_a_vaga(dois, monkeypatch):
    monkeypatch.setattr(X, "RENOVAR_S", 0.01)
    renovadas = []

    class Canal:
        def chamar(self, acao, **d):
            renovadas.append((acao, d["trabalho_id"]))
    vm = dois.vm(perfis=dois.perfis)
    vm._salvar({"trabalho_id": 7, "geracao": 1, "fase": "executando"})
    vm.canal = Canal()
    with vm._renovando():
        limite = time.time() + 5
        while not renovadas and time.time() < limite:
            time.sleep(0.01)
    assert ("renovar", 7) in renovadas
    with r.trava(r.ROOT / ".executor"):
        e = {"trabalho_id": 7, "geracao": 1, "reserva": {"projeto": OUTRO}}
        assert vm._entregar(e, r.ROOT / "fila-7-g1") == "aguardando_vaga"


@pytest.mark.parametrize("problema", [subprocess.CalledProcessError(128, "git"), FileNotFoundError("base")])
def test_base_ausente_no_integrador_vira_falha_e_nao_trava(dois, problema):
    a, b = dois.pedir(PROJETO_FILA, "plano-a"), dois.pedir(OUTRO, "c1")
    mac = dois.integrador()

    def sem_base(base):
        raise problema
    mac.fonte = sem_base
    assert _ate(mac.passo, 2) == ["recusado", "enviado"]
    assert dois.amb.estado(a) == "falhou" and dois.amb.estado(b) == "pendente"  # passado à VM
    assert any("base" in m for m in _motivo(dois, a))


def test_aceite_que_estoura_o_tempo_reprova(dois):
    a = dois.pedir(PROJETO_FILA, "plano-a")
    mac, vm = dois.integrador(), dois.vm(perfis=dois.perfis)
    mac.passo(), vm.ciclo(), vm.ciclo()

    def demorado(pasta):
        raise subprocess.TimeoutExpired("aceite", 1800)
    mac.teste = demorado
    assert mac.passo() == "teste_falhou" and dois.amb.estado(a) == "falhou"


def test_integrador_nao_reserva_projeto_que_nao_conhece(dois):
    b = dois.pedir(OUTRO, "c1")
    assert dois.mac().passo() == "ocioso"  # a base do segundo projeto não está montada
    assert dois.amb.estado(b) == "pendente"


@pytest.mark.parametrize("teste", [{}, {"testes": "x"}, {"imagem": "Inválida!"}, {"imagem": "ok:1", "pasta": "../x"}])
def test_perfil_com_teste_invalido_para_na_leitura(teste):
    with pytest.raises(u.UnidadeInvalida):
        X.ler_perfis({"perfis": {OUTRO: {"teste_vm": teste}}})
