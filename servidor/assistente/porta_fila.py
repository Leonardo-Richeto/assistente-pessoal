"""Porta da fila (i7): o único caminho das máquinas executoras (VM, Mac) até a fila. Desligada por padrão.

Regras (Ficha 24, "Executar e renovar"):
- Canal privado: socket Unix (dono só, pasta 0700), alcançado pela VM por um túnel SSH aberto PELO i7 (a VM continua
  sem rota para o host), ou uma linha por conexão SSH com `command=` forçado (`stdio --maquina`).
- Máquina autenticada pelo token dela (comparação em tempo constante). A identidade vem do token, nunca do pedido;
  no modo `stdio`, o token tem de ser da máquina fixada no `authorized_keys`.
- Ações tipadas e fixas (`ACOES`); nada de comando livre nem SQL. Titular e projetos (FILA_PROJETOS) são fixos na
  configuração; um trabalho fora deles parece inexistente. `reservar` pode restringir a um projeto da lista.
- Permissões: a máquina só reserva trabalho cujas permissões cabem no papel dela e incluem o que ela não consegue
  desligar (a VM sempre lê, edita e testa: plano com menos que isso é recusado). `criar_commit` nunca cabe.
- Limites: tamanho do pedido e do artefato, artefatos por trabalho, reservas simultâneas por máquina, prazo de leitura.
- Artefato privado: guardado por hash numa pasta 0700, conferido ao gravar e ao ler; só a reserva vigente ou o destino
  da passagem aberta o baixa.
- Auditoria: toda resposta (ok, negado, erro) vira uma linha `porta_fila` sem conteúdo; as mutações da fila ainda
  gravam a própria linha na mesma transação (trabalhos.py).
"""

import argparse
import base64
import binascii
import gzip
import hashlib
import hmac
import io
import json
import logging
import os
import socketserver
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from . import trabalhos as T
from .db import Bancos
from .modelos import PROJETO_FILA, Auditoria, PlanoVersao, Trabalho, TrabalhoArtefato

log = logging.getLogger("assistente.porta_fila")

FERRAMENTA = "porta_fila"
# Só leem: as máquinas perguntam a cada 10 s, e auditar isso dava 35 mil linhas por dia (2026-12-25). Reserva sem
# trabalho também não vira linha. Toda recusa e tudo que muda a fila continuam auditados.
CONSULTAS = frozenset({"minhas_reservas", "estado"})
MAX_ARTEFATO = 32 * 1024 * 1024
MAX_PEDIDO = MAX_ARTEFATO * 4 // 3 + 64 * 1024  # base64 do maior artefato e folga para o envelope
MAX_ARTEFATOS_POR_TRABALHO = 20
PRAZO_LEITURA_S = 30
TOKEN_MINIMO = 32
TODAS = frozenset({"ler_repositorio", "escrever_repositorio", "executar_testes"})
# Papel → (permitidas, obrigatorias, só passagem). A VM roda o Claude com leitura, edição e testes fixos
# (retomada.py): não consegue desligar nenhum, então o plano tem de aprovar os três.
PAPEIS = {
    "executor": (TODAS, TODAS, True),
    "integrador": (TODAS, frozenset({"ler_repositorio"}), False),
}


class Recusa(Exception):
    """Pedido recusado pela porta antes da fila. `codigo` vai para a auditoria e para a resposta."""

    def __init__(self, codigo: str, mensagem: str):
        super().__init__(mensagem)
        self.codigo = codigo


@dataclass(frozen=True)
class Maquina:
    nome: str
    token: str = field(repr=False)
    papel: str

    @property
    def permitidas(self):
        return PAPEIS[self.papel][0]

    @property
    def obrigatorias(self):
        return PAPEIS[self.papel][1]

    @property
    def apenas_passagem(self):
        return PAPEIS[self.papel][2]


@dataclass
class ConfigPorta:
    titular: str
    maquinas: dict[str, Maquina]
    artefatos: Path
    max_reservas: int = 1  # por máquina e por projeto: um projeto parado não segura o outro
    projetos: tuple[str, ...] = (PROJETO_FILA,)

    @classmethod
    def do_ambiente(cls, env=os.environ) -> "ConfigPorta":
        """PORTA_FILA_ATIVA=true, FILA_TITULAR, PORTA_FILA_MAQUINAS='vm-dev=executor:<token>,mac=integrador:<token>',
        PORTA_FILA_ARTEFATOS e FILA_PROJETOS (opcional, vírgula; padrão o agente WhatsApp). Qualquer falta: não sobe."""
        if env.get("PORTA_FILA_ATIVA", "false").lower() != "true":
            raise SystemExit("Porta da fila desligada (PORTA_FILA_ATIVA diferente de true).")
        titular = env.get("FILA_TITULAR", "").strip().lower()
        if not titular:
            raise SystemExit("Falta FILA_TITULAR.")
        maquinas = interpretar_maquinas(env.get("PORTA_FILA_MAQUINAS", ""))
        pasta = env.get("PORTA_FILA_ARTEFATOS", "")
        if not pasta:
            raise SystemExit("Falta PORTA_FILA_ARTEFATOS.")
        projetos = tuple(x.strip() for x in env.get("FILA_PROJETOS", PROJETO_FILA).split(",") if x.strip())
        if not projetos or len(set(projetos)) != len(projetos) or not all(T._NOME.fullmatch(x) for x in projetos):
            raise SystemExit("FILA_PROJETOS inválida: nomes separados por vírgula, sem repetir.")
        return cls(titular, maquinas, Path(pasta), int(env.get("PORTA_FILA_MAX_RESERVAS", "1")), projetos)


def interpretar_maquinas(texto: str) -> dict[str, Maquina]:
    maquinas: dict[str, Maquina] = {}
    for item in filter(None, (x.strip() for x in texto.split(","))):
        nome, _, resto = item.partition("=")
        papel, _, token = resto.partition(":")
        if not T._IDENTIDADE.fullmatch(nome) or papel not in PAPEIS or len(token) < TOKEN_MINIMO:
            raise SystemExit("PORTA_FILA_MAQUINAS inválida: use nome=papel:token (token de 32+ caracteres).")
        if nome in maquinas or any(hmac.compare_digest(m.token, token) for m in maquinas.values()):
            raise SystemExit("PORTA_FILA_MAQUINAS repete nome ou token.")
        maquinas[nome] = Maquina(nome, token, papel)
    if not maquinas:
        raise SystemExit("PORTA_FILA_MAQUINAS vazia.")
    return maquinas


# ---------------------------------------------------------------- ações tipadas

Id = Annotated[int, Field(ge=1, le=2_147_483_647)]
Geracao = Annotated[int, Field(ge=0, le=2_147_483_647)]
Sha = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _Pedido(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Vazio(_Pedido):
    pass


class Reserva(_Pedido):
    projeto: Annotated[str, Field(max_length=120)] | None = None  # só este projeto; sem ele, qualquer da lista


class DoTrabalho(_Pedido):
    trabalho_id: Id


class ComReserva(DoTrabalho):
    geracao: Geracao


class Evento(ComReserva):
    chave: Annotated[str, Field(max_length=80)]
    tipo: Annotated[str, Field(max_length=40)]
    dados: dict = Field(default_factory=dict)


class Pergunta(ComReserva):
    pergunta: Annotated[str, Field(max_length=500)]
    opcoes: Annotated[list[Annotated[str, Field(max_length=80)]], Field(min_length=2, max_length=10)]


class Pausa(ComReserva):
    pausa_id: Id


class Sessao(ComReserva):
    sessao: Annotated[str, Field(max_length=80)]


class EnvioArtefato(ComReserva):
    direcao: Literal["ida", "volta"]
    sha256: Sha
    conteudo_b64: Annotated[str, Field(max_length=MAX_PEDIDO)]


class PedidoArtefato(DoTrabalho):
    sha256: Sha


class Passagem(ComReserva):
    destino: Annotated[str, Field(max_length=80)]
    artefato_sha256: Sha


class Conclusao(ComReserva):
    evidencias: Annotated[list[dict], Field(min_length=1, max_length=T.MAX_EVIDENCIAS)]


class Motivo(ComReserva):
    motivo: Annotated[str, Field(max_length=300)]


ACOES: dict[str, type[_Pedido]] = {
    "reservar": Reserva, "renovar": ComReserva, "evento": Evento, "pedir_decisao": Pergunta,
    "aplicar_pausa": Pausa, "associar_sessao": Sessao, "enviar_artefato": EnvioArtefato,
    "obter_artefato": PedidoArtefato, "transferir": Passagem, "concluir": Conclusao, "falhar": Motivo,
    "reconciliar": Motivo, "estado": DoTrabalho, "minhas_reservas": Vazio,
}


# ---------------------------------------------------------------- a porta


class Porta:
    """Atende um pedido por vez (o servidor abre uma thread por conexão; a fila serializa no banco)."""

    def __init__(self, bancos: Bancos, cfg: ConfigPorta, fila: T.Fila | None = None):
        self.bancos, self.cfg = bancos, cfg
        self.fila = fila or T.Fila(bancos)
        cfg.artefatos.mkdir(mode=0o700, parents=True, exist_ok=True)
        modo = cfg.artefatos.stat()
        if stat.S_IMODE(modo.st_mode) & 0o077 or cfg.artefatos.is_symlink():
            raise SystemExit("A pasta de artefatos precisa ser 0700, do próprio usuário e sem link.")

    # -- envelope ----------------------------------------------------

    def atender(self, linha: bytes, maquina_fixa: str | None = None) -> bytes:
        """Um pedido JSON numa linha → uma resposta JSON numa linha. Nunca devolve detalhe interno."""
        maquina, acao, trabalho_id = None, None, None
        try:
            if len(linha) > MAX_PEDIDO:
                raise Recusa("pedido_grande", "Pedido maior que o limite.")
            try:
                pedido = json.loads(linha)
            except (ValueError, UnicodeDecodeError):
                raise Recusa("pedido_invalido", "Pedido não é JSON.") from None
            if not isinstance(pedido, dict) or set(pedido) - {"acao", "token", "dados"}:
                raise Recusa("pedido_invalido", "Envelope inválido.")
            maquina = self._autenticar(pedido.get("token"), maquina_fixa)
            acao = pedido.get("acao")
            if acao not in ACOES:
                acao = None
                raise Recusa("acao_desconhecida", "Ação fora da lista fixa.")
            try:
                dados = ACOES[acao].model_validate(pedido.get("dados") or {})
            except ValidationError:
                raise Recusa("dados_invalidos", "Dados fora do formato da ação.") from None
            trabalho_id = getattr(dados, "trabalho_id", None)
            resultado = getattr(self, f"_{acao}")(maquina, dados)
            if not (acao in CONSULTAS or (acao == "reservar" and resultado is None)):
                self._auditar(maquina, acao, "ok", "autorizado", trabalho_id)
            return _linha({"ok": True, "dados": resultado})
        except Recusa as r:
            return self._negar(maquina, acao, r.codigo, str(r), trabalho_id)
        except T.ErroFila as e:
            return self._negar(maquina, acao, e.codigo, str(e), trabalho_id)
        except SQLAlchemyError:
            log.exception("porta da fila: falha de banco")
            return _linha({"ok": False, "erro": "indisponivel", "mensagem": "Fila indisponível. Repita depois."})

    def _negar(self, maquina, acao, codigo, mensagem, trabalho_id) -> bytes:
        try:
            self._auditar(maquina, acao, "negado", codigo, trabalho_id)
        except SQLAlchemyError:
            log.exception("porta da fila: falha ao auditar recusa")
        return _linha({"ok": False, "erro": codigo, "mensagem": mensagem})

    def _autenticar(self, token, maquina_fixa: str | None) -> Maquina:
        if not isinstance(token, str) or not token:
            raise Recusa("nao_autenticado", "Máquina não autenticada.")
        achada = None
        for m in self.cfg.maquinas.values():  # percorre todas: o tempo não revela qual token chegou perto
            if hmac.compare_digest(m.token.encode(), token.encode()):
                achada = m
        if achada is None or (maquina_fixa is not None and achada.nome != maquina_fixa):
            raise Recusa("nao_autenticado", "Máquina não autenticada.")
        return achada

    def _auditar(self, maquina: Maquina | None, acao: str | None, resultado: str, motivo: str, trabalho_id) -> None:
        with self.bancos.escrita.begin() as s:
            s.add(Auditoria(ferramenta=FERRAMENTA, tabela="trabalhos", registro_id=trabalho_id, acao=resultado,
                            autor=maquina.nome if maquina else "desconhecido",
                            dados={"acao": acao, "motivo": motivo, "projetos": list(self.cfg.projetos)}))

    # -- escopo ------------------------------------------------------

    def _do_escopo(self, trabalho_id: int) -> Trabalho:
        with self.bancos.leitura() as s:
            t = s.get(Trabalho, trabalho_id)
            if t is None or t.titular != self.cfg.titular or t.projeto not in self.cfg.projetos:
                raise Recusa("nao_encontrado", f"Trabalho {trabalho_id} não existe.")
            return t

    def _reservas_da_maquina(self, maquina: Maquina) -> dict[str, int]:
        with self.bancos.leitura() as s:
            # A porta só reserva no escopo dela (titular e projetos fixos), então só esse escopo conta.
            return dict(s.execute(select(Trabalho.projeto, func.count(Trabalho.id)).where(
                Trabalho.reservado_por == maquina.nome, Trabalho.titular == self.cfg.titular,
                Trabalho.projeto.in_(self.cfg.projetos),
                Trabalho.estado.in_(("reservado", "aguardando_decisao", "incerto"))).group_by(Trabalho.projeto)).all())

    def _arquivo(self, sha: str) -> Path:
        return self.cfg.artefatos / sha

    # -- ações -------------------------------------------------------

    def _reservar(self, m: Maquina, d: Reserva):
        if d.projeto is not None and d.projeto not in self.cfg.projetos:
            raise Recusa("projeto_fora", "Projeto fora da fila.")
        seguras = self._reservas_da_maquina(m)
        projetos = tuple(p for p in ((d.projeto,) if d.projeto else self.cfg.projetos)
                         if seguras.get(p, 0) < self.cfg.max_reservas)
        if not projetos:
            raise Recusa("limite_concorrencia", "A máquina já segura o máximo de reservas. Termine ou passe antes.")
        return self.fila.reservar(m.nome, titular=self.cfg.titular, projeto=projetos,
                                  permitidas=m.permitidas, obrigatorias=m.obrigatorias,
                                  apenas_passagem=m.apenas_passagem)

    def _renovar(self, m, d: ComReserva):
        self._do_escopo(d.trabalho_id)
        return self.fila.renovar(d.trabalho_id, d.geracao, m.nome)

    def _evento(self, m, d: Evento):
        self._do_escopo(d.trabalho_id)
        return self.fila.registrar_evento(d.trabalho_id, d.geracao, m.nome, d.chave, d.tipo, d.dados)

    def _pedir_decisao(self, m, d: Pergunta):
        self._do_escopo(d.trabalho_id)
        return self.fila.pedir_decisao(d.trabalho_id, d.geracao, m.nome, d.pergunta, list(d.opcoes))

    def _aplicar_pausa(self, m, d: Pausa):
        self._do_escopo(d.trabalho_id)
        return self.fila.aplicar_pausa(d.trabalho_id, d.geracao, m.nome, d.pausa_id)

    def _associar_sessao(self, m, d: Sessao):
        self._do_escopo(d.trabalho_id)
        return self.fila.associar_sessao(d.trabalho_id, d.geracao, m.nome, d.sessao)

    def _enviar_artefato(self, m, d: EnvioArtefato):
        t = self._do_escopo(d.trabalho_id)
        if t.reservado_por != m.nome or t.geracao != d.geracao or t.estado not in ("reservado", "aguardando_decisao"):
            raise Recusa("sem_reserva", "Só a reserva vigente envia artefato.")
        try:
            conteudo = base64.b64decode(d.conteudo_b64, validate=True)
        except (binascii.Error, ValueError):
            raise Recusa("artefato_invalido", "Conteúdo não é base64.") from None
        if not conteudo or len(conteudo) > MAX_ARTEFATO:
            raise Recusa("artefato_grande", f"Artefato vazio ou maior que {MAX_ARTEFATO} bytes.")
        if hashlib.sha256(conteudo).hexdigest() != d.sha256:
            raise Recusa("artefato_alterado", "O hash não confere com o conteúdo.")
        with self.bancos.leitura() as s:
            base = s.scalar(select(PlanoVersao.base_git).where(PlanoVersao.id == t.plano_versao_id))
            quantos = s.scalar(select(func.count(TrabalhoArtefato.id)).where(TrabalhoArtefato.trabalho_id == t.id))
        cabecalho = _cabecalho(conteudo)
        if (cabecalho.get("trabalho_id") != t.id or cabecalho.get("direcao") != d.direcao
                or cabecalho.get("base_git") != base or cabecalho.get("projeto") != t.projeto):
            raise Recusa("artefato_divergente", "O manifesto não é deste trabalho, direção, projeto ou base.")
        if quantos >= MAX_ARTEFATOS_POR_TRABALHO:
            raise Recusa("limite_artefatos", "Limite de artefatos deste trabalho atingido.")
        destino = self._arquivo(d.sha256)
        if not destino.exists():
            temporario = destino.with_suffix(".parcial")
            fd = os.open(temporario, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(conteudo)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporario, destino)
        arvore = cabecalho.get("arvore_resultado") if d.direcao == "volta" else None
        return self.fila.registrar_artefato(t.id, d.geracao, m.nome, d.direcao, d.sha256, len(conteudo), arvore)

    def _obter_artefato(self, m, d: PedidoArtefato):
        self._do_escopo(d.trabalho_id)
        registro = self.fila.artefato_autorizado(d.trabalho_id, d.sha256, m.nome)
        if registro is None:
            raise Recusa("sem_acesso", "Artefato indisponível para esta máquina.")
        try:
            conteudo = self._arquivo(d.sha256).read_bytes()
        except OSError:
            raise Recusa("artefato_ausente", "Artefato registrado, mas ausente no disco.") from None
        if hashlib.sha256(conteudo).hexdigest() != d.sha256:
            raise Recusa("artefato_alterado", "O artefato guardado não confere com o hash.")
        return {**registro, "conteudo_b64": base64.b64encode(conteudo).decode()}

    def _transferir(self, m, d: Passagem):
        t = self._do_escopo(d.trabalho_id)
        if d.destino not in self.cfg.maquinas:
            raise Recusa("destino_desconhecido", "O destino não é uma máquina configurada.")
        destino = self.cfg.maquinas[d.destino]
        pedidas = set(t.permissoes)
        # Mesmo filtro da reserva no destino: sem ele, a passagem ficaria aberta para quem nunca a aceita.
        if not (pedidas <= destino.permitidas and destino.obrigatorias <= pedidas):
            raise Recusa("destino_incompativel", "As permissões do trabalho não cabem na máquina de destino.")
        if not self._arquivo(d.artefato_sha256).is_file():
            raise Recusa("artefato_ausente", "Envie o artefato antes de passar a reserva.")
        return self.fila.transferir(d.trabalho_id, d.geracao, m.nome, d.destino, d.artefato_sha256)

    def _concluir(self, m, d: Conclusao):
        self._do_escopo(d.trabalho_id)
        return self.fila.concluir(d.trabalho_id, d.geracao, m.nome, list(d.evidencias))

    def _falhar(self, m, d: Motivo):
        self._do_escopo(d.trabalho_id)
        return self.fila.falhar(d.trabalho_id, d.geracao, m.nome, d.motivo)

    def _reconciliar(self, m, d: Motivo):
        # A máquina só confirma que segue viva; liberar a reserva é do titular (pelo MCP).
        self._do_escopo(d.trabalho_id)
        return self.fila.reconciliar(d.trabalho_id, d.geracao, m.nome, "retomar", d.motivo)

    def _minhas_reservas(self, m, d: Vazio):
        # Recuperação: a resposta do `reservar` se perdeu ou a máquina reiniciou. Só as do titular e dos projetos.
        return [r for r in self.fila.reserva_vigente(m.nome)
                if r["titular"] == self.cfg.titular and r["projeto"] in self.cfg.projetos]

    def _estado(self, m, d: DoTrabalho):
        t = self._do_escopo(d.trabalho_id)
        if t.reservado_por != m.nome:
            raise Recusa("nao_encontrado", f"Trabalho {d.trabalho_id} não existe.")
        atual = self.fila.consultar_trabalho(t.id)
        return {k: atual[k] for k in ("id", "estado", "geracao", "ultimo_evento", "decisao_aberta")}


def _cabecalho(conteudo: bytes) -> dict:
    """Campos de identificação do manifesto (gzip de JSON). A conferência completa é do destino (unidade.py)."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(conteudo)) as f:
            bruto = f.read(MAX_ARTEFATO * 4 + 1)
        if len(bruto) > MAX_ARTEFATO * 4:
            raise Recusa("artefato_grande", "Manifesto descompactado grande demais.")
        manifesto = json.loads(bruto)
    except (OSError, EOFError, ValueError, UnicodeDecodeError):
        raise Recusa("artefato_invalido", "Artefato não é um manifesto de unidade.") from None
    if not isinstance(manifesto, dict) or manifesto.get("formato") != "unidade-fila/1":
        raise Recusa("artefato_invalido", "Formato de unidade desconhecido.")
    return manifesto


def _linha(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


# ---------------------------------------------------------------- transportes


def ler_linha(arquivo, limite: int = MAX_PEDIDO) -> bytes:
    linha = arquivo.readline(limite + 2)
    if len(linha) > limite + 1:
        return b"x" * (limite + 1)  # passa do limite: `atender` recusa sem ler o resto
    return linha


def servidor_unix(porta: Porta, caminho: Path) -> socketserver.ThreadingUnixStreamServer:
    """Socket Unix 0600 numa pasta 0700 do próprio usuário. Cada conexão: uma linha de pedido, uma de resposta."""
    pasta = caminho.parent
    info = pasta.stat()
    if stat.S_IMODE(info.st_mode) & 0o077 or info.st_uid != os.getuid() or pasta.is_symlink():
        raise SystemExit("A pasta do socket precisa ser 0700, do próprio usuário e sem link.")
    if caminho.exists() or caminho.is_symlink():
        if not stat.S_ISSOCK(caminho.lstat().st_mode):
            raise SystemExit("O caminho do socket existe e não é socket.")
        caminho.unlink()

    class Atendente(socketserver.StreamRequestHandler):
        timeout = PRAZO_LEITURA_S

        def handle(self):
            try:
                linha = ler_linha(self.rfile)
            except OSError:
                return
            self.wfile.write(porta.atender(linha))

    antigo = os.umask(0o177)
    try:
        servidor = socketserver.ThreadingUnixStreamServer(str(caminho), Atendente)
    finally:
        os.umask(antigo)
    servidor.daemon_threads = True
    return servidor


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="python -m assistente.porta_fila")
    sub = p.add_subparsers(dest="modo", required=True)
    u = sub.add_parser("unix", help="Serviço no socket Unix (túnel SSH aberto pelo i7).")
    u.add_argument("--socket", default=os.environ.get("PORTA_FILA_SOCKET", "/run/fila/porta.sock"))
    e = sub.add_parser("stdio", help="Uma linha pela entrada padrão (command= forçado no authorized_keys).")
    e.add_argument("--maquina", required=True)
    args = p.parse_args(argv)
    cfg = ConfigPorta.do_ambiente()
    bancos = Bancos.de_urls(os.environ["DATABASE_URL_LEITURA"], os.environ["DATABASE_URL_ESCRITA"])
    porta = Porta(bancos, cfg)
    if args.modo == "stdio":
        if args.maquina not in cfg.maquinas:
            raise SystemExit("Máquina desconhecida.")
        sys.stdout.buffer.write(porta.atender(ler_linha(sys.stdin.buffer), maquina_fixa=args.maquina))
        sys.stdout.flush()
        return 0
    servidor = servidor_unix(porta, Path(args.socket))
    log.info("porta da fila ouvindo no socket (máquinas: %s)", ", ".join(sorted(cfg.maquinas)))
    servidor.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
