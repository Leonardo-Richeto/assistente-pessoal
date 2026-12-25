"""Cliente da fila no Mac (P7): prepara a ida para a VM e recebe a volta, sempre pela porta do i7.

    python3 ferramentas/fila/cliente_mac.py --config ~/.config/fila/mac.json passo

Um `passo` faz no máximo uma coisa:
- Trabalho novo: reserva, confere titular, projeto, hash do plano e permissões, lê o commit base pelo git do Mac
  (`unidade.instantaneo_git`, nunca a pasta de trabalho), empacota a ida, envia o artefato e passa a reserva à VM.
- Trabalho devolvido pela VM: baixa a volta, confere hash, base, ida e árvore do resultado, escreve o resultado numa
  pasta nova de revisão (sem commit e sem tocar o repositório real), roda o teste local fixo da configuração e
  conclui com as evidências. Teste vermelho: `falhar` com o motivo (o trabalho não volta sozinho).
Cada etapa grava o estado local antes de chamar a porta, então uma queda antes ou depois da confirmação é retomada no
próximo `passo` com o mesmo pedido (as ações da fila são idempotentes). O teste vem da configuração local, nunca da
fila: nada de comando livre vindo de fora. Só biblioteca padrão; Python 3.9.
"""
from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import unidade as u  # noqa: E402
from canal import AmbienteIndisponivel, Canal, ErroCanal, ErroTransporte, ler_token, repetir  # noqa: E402

PERMITIDAS = frozenset({"ler_repositorio", "escrever_repositorio", "executar_testes"})
Fonte = Callable[[str], Tuple[bytes, u.Arquivos, u.Omitidos]]  # base_git → (commit, arquivos, omitidos)
Teste = Callable[[Path], Tuple[bool, str]]  # pasta de revisão → (passou, resumo curto)
PARADO = ("pausado", "aguardando")  # espera o titular: outro projeto pode seguir


def sha_plano(reserva: dict) -> str:
    p = reserva["plano"]
    obj = {"titular": reserva["titular"], "projeto": reserva["projeto"], "plano": p["plano"],
           "base_git": reserva["base_git"], "permissoes": sorted(p["permissoes"]), "conteudo": p["conteudo"]}
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _gravar(p: Path, dados: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=p.parent, delete=False) as f:
        f.write(dados)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, p)


class ClienteMac:
    def __init__(self, canal: Canal, titular: str, projeto: str, pasta: Path, fonte: Fonte, teste: Teste, *,
                 destino: str = "vm-dev", dormir: Callable[[float], None] = lambda s: None,
                 exigir_teste_vm: bool = False, outros: Optional[Dict[str, Tuple[Fonte, Teste]]] = None):
        self.canal, self.titular, self.projeto, self.fonte, self.teste = canal, titular, projeto, fonte, teste
        self.destino, self.dormir = destino, dormir
        self.exigir_teste_vm = exigir_teste_vm
        self.outros = dict(outros or {})  # demais projetos: cada um com a sua base e o seu aceite
        self.pasta = pasta
        self.pasta.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _chamar(self, acao, **dados):
        return repetir(lambda: self.canal.chamar(acao, **dados), dormir=self.dormir)

    def _estado(self, tid: int) -> Optional[dict]:
        p = self.pasta / f"{int(tid)}.json"
        return json.loads(p.read_text()) if p.exists() else None

    def _salvar(self, e: dict) -> None:
        _gravar(self.pasta / f"{int(e['trabalho_id'])}.json", json.dumps(e, ensure_ascii=False, indent=2).encode())

    def passo(self) -> str:
        vigentes = self._chamar("minhas_reservas")
        parado = erro = None
        for reserva in vigentes:
            try:
                feito = self._tratar(reserva)
            except Exception as e:  # um projeto com problema não segura o outro
                if isinstance(e, ErroTransporte) and not isinstance(e, AmbienteIndisponivel):
                    raise  # a porta está fora: vale para todos
                print(f"trabalho {reserva['trabalho_id']}: {getattr(e, 'codigo', None) or type(e).__name__}",
                      file=sys.stderr, flush=True)
                erro = erro or e
                continue
            if feito not in PARADO:
                return feito
            parado = parado or feito
        ocupados = {r["projeto"] for r in vigentes}
        # Só os projetos configurados aqui e livres, um por vez: reservar um desconhecido deixaria a reserva presa.
        for projeto in (p for p in (self.projeto, *self.outros) if p not in ocupados):
            try:
                reserva = self.canal.chamar("reservar", projeto=projeto)  # reservar não se repete às cegas
            except ErroTransporte:
                return "reserva_incerta"  # o próximo passo descobre por `minhas_reservas`
            except ErroCanal as e:
                if e.codigo == "projeto_fora":  # configurado aqui, ainda fora de FILA_PROJETOS
                    continue
                raise
            if reserva:
                return self._tratar(reserva)
        pendente = self._pendentes({r["trabalho_id"] for r in vigentes})
        if pendente:
            return pendente
        if erro:
            raise erro
        return parado or "ocioso"

    def _do_projeto(self, nome: str) -> Tuple[Fonte, Teste]:
        return (self.fonte, self.teste) if nome == self.projeto else self.outros[nome]

    def _tratar(self, reserva: dict) -> str:
        tid, g = reserva["trabalho_id"], reserva["geracao"]
        try:
            if reserva.get("estado") == "incerto":
                raise ErroCanal("contato_incerto", "reserva sem contato")
            if self._pausado(tid, g):
                return "pausado"
            try:
                self._conferir(reserva)
                return self._receber(reserva) if reserva.get("passagem") else self._enviar(reserva)
            except u.UnidadeInvalida as erro:  # não melhora sozinho: registra em vez de prender a reserva
                self._chamar("falhar", trabalho_id=tid, geracao=g, motivo=f"Conferência do integrador: {erro}"[:300])
                return "recusado"
        except ErroCanal as erro:
            if erro.codigo != "contato_incerto":
                raise
            # O Mac ficou mais de 120 s sem falar com a fila: confirma que segue vivo; o próximo passo continua.
            self._chamar("reconciliar", trabalho_id=tid, geracao=g, motivo="Mac retomou depois de perder contato")
            return "reconciliado"

    def _pausado(self, tid: int, g: int) -> bool:
        """Ponto seguro do Mac: renova e, se o titular pediu pausa, aplica e para até a resposta."""
        pausa = self._chamar("renovar", trabalho_id=tid, geracao=g).get("pausa")
        if pausa is None:
            return False
        if pausa["estado"] == "pedida":
            self._chamar("aplicar_pausa", trabalho_id=tid, geracao=g, pausa_id=pausa["pausa_id"])
        return True

    def _passar(self, e: dict) -> str:
        """Passa a reserva à VM. Se a porta recusar o destino, registra a falha em vez de repetir para sempre."""
        try:
            self._chamar("transferir", trabalho_id=e["trabalho_id"], geracao=e["geracao"], destino=self.destino,
                         artefato_sha256=e["ida_sha"])
        except ErroCanal as erro:
            if erro.codigo != "destino_incompativel":
                raise
            self._chamar("falhar", trabalho_id=e["trabalho_id"], geracao=e["geracao"],
                         motivo=f"A VM não aceita este plano: {erro}"[:300])
            e["fase"] = "falhou"
            self._salvar(e)
            return "destino_incompativel"
        e["fase"] = "na_vm"
        self._salvar(e)
        return "passagem_confirmada"

    def _pendentes(self, vigentes) -> Optional[str]:
        # Queda depois de gravar o estado e antes de confirmar a passagem: a reserva já não é do Mac.
        for p in sorted(self.pasta.glob("*.json")):
            e = json.loads(p.read_text())
            if e.get("fase") == "passando" and e["trabalho_id"] not in vigentes:
                return self._passar(e)
        return None

    def _conferir(self, reserva: dict) -> None:
        u.exigir(reserva["titular"] == self.titular and (reserva["projeto"] == self.projeto
                                                         or reserva["projeto"] in self.outros), "titular ou projeto")
        u.exigir(set(reserva["permissoes"]) <= PERMITIDAS, "permissão fora do piloto")
        u.exigir(sha_plano(reserva) == reserva["plano"]["sha256"], "o plano não confere com o hash aprovado")

    def _enviar(self, reserva: dict) -> str:
        tid, g = reserva["trabalho_id"], reserva["geracao"]
        e = self._estado(tid)
        if not e or e.get("geracao") != g:
            try:
                commit, arquivos, omitidos = self._do_projeto(reserva["projeto"])[0](reserva["base_git"])
            except (OSError, subprocess.SubprocessError) as erro:
                raise u.UnidadeInvalida(f"não li a base Git do plano ({type(erro).__name__}); atualize a base do projeto")
            bruto, sha = u.criar_ida(trabalho_id=tid, geracao=g, projeto=reserva["projeto"],
                                     plano_sha256=reserva["plano"]["sha256"], base_git=reserva["base_git"],
                                     commit=commit, arquivos=arquivos, omitidos=omitidos)
            _gravar(self.pasta / f"{tid}-ida.gz", bruto)
            e = {"trabalho_id": tid, "geracao": g, "ida_sha": sha, "fase": "enviando", "reserva": reserva}
            self._salvar(e)
        bruto = (self.pasta / f"{tid}-ida.gz").read_bytes()
        self._chamar("enviar_artefato", trabalho_id=tid, geracao=g, direcao="ida", sha256=e["ida_sha"],
                     conteudo_b64=base64.b64encode(bruto).decode())
        e["fase"] = "passando"
        self._salvar(e)
        r = self._passar(e)
        return "enviado" if r == "passagem_confirmada" else r

    def _receber(self, reserva: dict) -> str:
        tid, g = reserva["trabalho_id"], reserva["geracao"]
        e = self._estado(tid)
        u.exigir(e is not None and e.get("ida_sha"), "volta de um trabalho que este Mac não preparou")
        volta_sha = reserva["passagem"]["artefato_sha256"]
        ida_bruto = (self.pasta / f"{tid}-ida.gz").read_bytes()
        ida = u.abrir(ida_bruto, e["ida_sha"])
        base = u.conferir_ida(ida, trabalho_id=tid, projeto=reserva["projeto"], base_git=reserva["base_git"],
                              plano_sha256=reserva["plano"]["sha256"])
        if e.get("fase") not in ("recebido", "testado") or e.get("geracao_volta") != g:
            artefato = self._chamar("obter_artefato", trabalho_id=tid, sha256=volta_sha)
            bruto = base64.b64decode(artefato["conteudo_b64"])
            try:
                volta = u.abrir(bruto, volta_sha)
                arquivos, arvore = u.conferir_volta(volta, base=base, ida=ida, ida_sha256=e["ida_sha"])
                testes_vm = [item for item in volta.get("evidencias", []) if isinstance(item, dict)
                             and item.get("tipo") == "teste" and item.get("referencia") == "teste automático da VM"]
                u.exigir(not self.exigir_teste_vm or len(testes_vm) == 1, "falta evidência de teste automático da VM")
            except u.UnidadeInvalida as erro:
                self._chamar("falhar", trabalho_id=tid, geracao=g, motivo=f"Volta recusada no Mac: {erro}"[:300])
                return "volta_recusada"
            revisao = self.pasta / f"{tid}-g{g}-revisao"
            if revisao.exists():
                revisao = Path(tempfile.mkdtemp(prefix=f"{tid}-g{g}-revisao-", dir=self.pasta))
                revisao.rmdir()
            u.aplicar(arquivos, revisao)
            e.update(fase="recebido", geracao_volta=g, volta_sha=volta_sha, arvore=arvore,
                     revisao=str(revisao), testes_vm=testes_vm)
            self._salvar(e)
        if e["fase"] == "recebido":
            revisao = Path(e["revisao"])
            arquivos, _ = u.ler_copia(revisao)
            entradas = {**base.omitidos, **{c: (m, u.sha_blob(d)) for c, (m, d) in arquivos.items()}}
            if u.arvore(entradas)[0] != e["arvore"]:
                self._chamar("falhar", trabalho_id=tid, geracao=g, motivo="A revisão mudou antes do teste do Mac")
                return "volta_recusada"
            try:
                passou, resumo = self._do_projeto(reserva["projeto"])[1](revisao)
            except subprocess.TimeoutExpired:
                passou, resumo = False, "tempo limite excedido"
            e.update(fase="testado", teste_ok=bool(passou), teste_resumo=str(resumo)[:200])
            self._salvar(e)
        if not e["teste_ok"]:
            self._chamar("falhar", trabalho_id=tid, geracao=g, motivo=f"Teste do Mac falhou: {e['teste_resumo']}"[:300])
            e["fase"] = "falhou"
            self._salvar(e)
            return "teste_falhou"
        evidencias = [
            {"tipo": "arquivo", "referencia": f"volta-sha256:{volta_sha}", "resumo": f"árvore {e['arvore']}"},
            {"tipo": "teste", "referencia": "teste local do Mac", "resumo": e["teste_resumo"]},
        ]
        evidencias.extend(e.get("testes_vm", []))
        try:
            self._chamar("concluir", trabalho_id=tid, geracao=g, evidencias=evidencias)
        except ErroCanal as erro:
            if erro.codigo != "estado_invalido":
                raise
            # Só vale como entrega se a fila já mostra `concluido` (resposta perdida numa tentativa anterior).
            # Pausa pedida ou pergunta aberta também dão estado_invalido: o próximo passo tenta de novo.
            if self._chamar("estado", trabalho_id=tid)["estado"] != "concluido":
                return "aguardando"
        e["fase"] = "concluido"
        self._salvar(e)
        return "concluido"


def main(argv=None) -> int:  # pragma: no cover - uso real no Mac, com git e SSH
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, default=Path.home() / ".config" / "fila" / "mac.json")
    p.add_argument("acao", choices=["passo"])
    args = p.parse_args(argv)
    cfg = json.loads(args.config.read_text())
    token = ler_token(Path(cfg["token"]).expanduser())
    canal = Canal(token, comando=cfg["ssh"]) if cfg.get("ssh") else Canal(token, socket_path=Path(cfg["socket"]))

    def do_projeto(p: dict) -> Tuple[Fonte, Teste]:
        repo = Path(p["repo"]).expanduser()
        comando = list(p["teste"])  # comando fixo, escrito pelo próprio Leonardo (nunca vem da fila)

        def teste(pasta: Path):
            r = subprocess.run(comando, cwd=pasta, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1800)
            if r.returncode == 125:
                raise AmbienteIndisponivel("ambiente de teste do Mac indisponível")
            return r.returncode == 0, f"saída {r.returncode}"
        return (lambda base: u.instantaneo_git(repo, base)), teste

    # "projetos": {nome: {"repo", "teste"}}; sem ele, o formato antigo com um projeto só.
    projetos = cfg.get("projetos") or {cfg.get("projeto", "agente-whatsapp"): cfg}
    todos = {nome: do_projeto(p) for nome, p in projetos.items()}
    principal = next(iter(todos))
    fonte, teste = todos.pop(principal)
    cliente = ClienteMac(canal, cfg["titular"], principal, Path(cfg.get("pasta", "~/.local/state/fila")).expanduser(),
                         fonte, teste, destino=cfg.get("destino", "vm-dev"),
                         exigir_teste_vm=cfg.get("exigir_teste_vm", False), outros=todos)
    with (cliente.pasta / ".cliente.lock").open("a") as trava:
        try:
            fcntl.flock(trava.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("ocupado")
        else:
            print(cliente.passo())
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
