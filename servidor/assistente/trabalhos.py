"""Fila transacional de trabalhos e contrato de retomada para um futuro executor (P3).

Biblioteca interna, SEM ferramenta MCP, endpoint, executor nem envio de aviso: nada aqui está ligado a
`servidor.py`. Quem a usar no futuro herda este contrato (migração 0009, README do P3 em `P3.md`).

Resumo do contrato
- Plano: `aprovar_plano` grava uma versão imutável (titular, projeto, base Git, permissões, hash). Só o titular aprova.
- Pedido: `solicitar_trabalho` é idempotente por (titular, chave); confere titular, projeto, base Git, versão vigente
  e permissões do plano; aceita prioridade (0 a 100, maior primeiro) e dependências (só de trabalhos já existentes).
- Reserva: `reservar` entrega o trabalho mais prioritário cujas dependências estão concluídas (`FOR UPDATE SKIP
  LOCKED`) e sobe a `geracao`. Quem traz geração antiga é recusado em tudo. `renovar` a cada 30 s; passados 120 s sem
  contato o trabalho vira `incerto` e NÃO volta para a fila sozinho: só `reconciliar` decide (retomar com o mesmo
  executor ou liberar, o que só o titular faz e sobe a geração de novo).
- Retomada: cada evento confirmado tem sequência própria e chave única (repetição não duplica). Uma nova reserva
  devolve a última sequência confirmada; o que o executor anterior não confirmou não existe.
  As chaves dos eventos do próprio contrato ficam em "sistema/..." (entrega, falha, decisão), fora do alcance do
  executor.
- Decisão: `pedir_decisao` (executor, idempotente enquanto a pergunta está aberta) e `decidir` (titular). Uso único,
  ligada a titular, versão do plano e geração. A pergunta aberta aparece em `decisoes_pendentes`, `consultar_trabalho`
  e na resposta de `reconciliar`.
- Entrega: `concluir` exige evidência e grava, na mesma transação, o evento `entrega`, o novo estado e o aviso
  pendente. Nada envia o aviso.
- Execução (migração 0010): `transferir` passa a reserva a outra máquina num ponto seguro, com o hash do artefato;
  só o destino a aceita ao reservar. `pedir_pausa` (titular) vale no próximo ponto seguro: o executor chama
  `aplicar_pausa`, que abre a pergunta de retomada; `retomar` responde a ela. Com pausa ativa, nada conclui nem passa
  a reserva. `associar_sessao` liga a sessão do Claude Code; `registrar_artefato` guarda o hash da unidade.
- Toda mutação grava uma linha em `auditoria` na mesma transação; só `decidir` também grava as tentativas negadas.
- Escritas usam `bancos.escrita`; consultas, `bancos.leitura`. Nada é apagado; nada executa comando nem SQL livre.

Texto vindo de fora (plano, evento, evidência, pergunta, motivo) é dado, nunca instrução, e passa pela barreira de
segredos antes de ser gravado.
"""

import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from .db import Bancos
from .modelos import (AUDITORIA_FILA, ESTADOS_FINAIS, MOTIVO_SUBSTITUIDO, PREFIXO_CHAVE_DO_SISTEMA, TIPOS_EVENTO_DO_SISTEMA, Auditoria, PlanoVersao,
                      Trabalho, TrabalhoArtefato, TrabalhoAviso, TrabalhoDecisao, TrabalhoDependencia, TrabalhoEvento,
                      TrabalhoPassagem, TrabalhoPausa, TrabalhoSessao)
from .segredos import achar_segredo

INTERVALO_RENOVACAO_S = 30  # o executor renova a reserva a cada 30 s
LIMITE_INCERTO_S = 120  # sem contato por 120 s: contato incerto (não libera sozinho)
PERMISSOES = ("ler_repositorio", "escrever_repositorio", "executar_testes", "criar_commit")  # vocabulário fechado
TIPOS_EVIDENCIA = ("commit", "teste", "arquivo", "relatorio")
# Tipos de evento que só o próprio contrato grava: o executor não os forja por `registrar_evento`.
EVENTOS_DO_SISTEMA = TIPOS_EVENTO_DO_SISTEMA
# Gravados pelo contrato da execução (0010) com chave do executor; `registrar_evento` também os recusa.
EVENTOS_DA_EXECUCAO = ("passagem", "pausa_aplicada")
PAUSA_PERGUNTA = "Pausa pedida pelo titular. Retomar o trabalho?"
PAUSA_OPCOES = ["retomar", "cancelar"]
PAUSAS_ATIVAS = ("pedida", "aplicada")
MAX_CANDIDATOS = 20  # reserva com filtro de permissões: olha até 20 elegíveis por vez
_SHA256 = re.compile(r"[0-9a-f]{64}")
_SESSAO = re.compile(r"[A-Za-z0-9-]{8,80}")
# Chaves dos eventos do contrato: começam por "sistema/", e `_CHAVE` não aceita "/", então o executor nunca ocupa
# uma delas (REVISAO-P3 D1). O banco amarra tipo do contrato e prefixo com um CHECK (migração 0009).
CHAVE_ENTREGA = f"{PREFIXO_CHAVE_DO_SISTEMA}entrega"
CHAVE_FALHA = f"{PREFIXO_CHAVE_DO_SISTEMA}falha"


def _chave_decisao(decisao_id: int) -> str:
    return f"{PREFIXO_CHAVE_DO_SISTEMA}decisao/{decisao_id}"


MAX_PROFUNDIDADE_JSON = 32
MAX_DEPENDENCIAS = 20
MAX_EVIDENCIAS = 20
MAX_OPCOES = 10
MAX_BYTES_JSON = 16_384
LIMITE_EVENTOS = 500
FERRAMENTA = AUDITORIA_FILA  # coluna `auditoria.ferramenta`
SISTEMA = "sistema"  # autor das transições que ninguém pediu (contato incerto)

_IDENTIDADE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@+-]{0,79}")  # titular, executor, ator, usuário (80)
_NOME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}")  # projeto (120) e plano (80, conferido à parte)
_CHAVE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}")
_CHAVES_DA_EXECUCAO = ("passagem-g", "pausa-")  # eventos de transferir e aplicar_pausa
_BASE_GIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_TIPO_EVENTO = re.compile(r"[a-z][a-z0-9_]{0,39}")
_COMMIT = re.compile(r"[0-9a-f]{7,64}")


# ---------------------------------------------------------------- erros


class ErroFila(Exception):
    """Base dos erros do contrato. `persistir`: a transação grava o que já fez antes de levantar (marca de incerto,
    tentativa negada). Mensagem em português, sem dado de fora."""

    codigo = "erro"

    def __init__(self, mensagem: str, *, persistir: bool = False):
        super().__init__(mensagem)
        self.persistir = persistir


class DadoInvalido(ErroFila):
    codigo = "dado_invalido"


class DadoRecusado(DadoInvalido):
    codigo = "dado_recusado"  # parece conter segredo


class NaoEncontrado(ErroFila):
    codigo = "nao_encontrado"


class UsuarioNaoAutorizado(ErroFila):
    codigo = "usuario_nao_autorizado"


class PlanoDivergente(ErroFila):
    codigo = "plano_divergente"


class PermissaoNaoAprovada(ErroFila):
    codigo = "permissao_nao_aprovada"


class VersaoAntiga(ErroFila):
    codigo = "versao_antiga"


class ConflitoIdempotencia(ErroFila):
    codigo = "conflito_idempotencia"


class DependenciaInvalida(ErroFila):
    codigo = "dependencia_invalida"


class ReservaIndisponivel(ErroFila):
    codigo = "reserva_indisponivel"


class GeracaoAntiga(ErroFila):
    codigo = "geracao_antiga"


class ExecutorErrado(ErroFila):
    codigo = "executor_errado"


class EstadoInvalido(ErroFila):
    codigo = "estado_invalido"


class ContatoIncerto(ErroFila):
    codigo = "contato_incerto"


class ConflitoDeEvento(ErroFila):
    codigo = "conflito_de_evento"


class DecisaoJaUsada(ErroFila):
    codigo = "decisao_ja_usada"


class EscolhaInvalida(DadoInvalido):
    codigo = "escolha_invalida"


class EvidenciaObrigatoria(DadoInvalido):
    codigo = "evidencia_obrigatoria"


# ---------------------------------------------------------------- validação


def _conferir(valor, padrao: re.Pattern[str], nome: str, maximo: int | None = None) -> str:
    if not isinstance(valor, str) or not padrao.fullmatch(valor) or (maximo and len(valor) > maximo):
        raise DadoInvalido(f"{nome} em formato inválido.")
    return valor


def _inteiro(valor, nome: str, minimo: int, maximo: int | None = None) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < minimo or (maximo is not None and valor > maximo):
        faixa = f"{minimo} a {maximo}" if maximo is not None else f"{minimo} ou mais"
        raise DadoInvalido(f"{nome} deve ser um inteiro de {faixa}.")
    return valor


def _canonico(obj) -> str:
    # allow_nan=False: NaN e Infinito não são JSON (o Postgres recusaria fora do contrato; REVISAO-P3 D4).
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _sha(obj) -> str:
    return hashlib.sha256(_canonico(obj).encode()).hexdigest()


def _json_estrito(obj, profundidade: int = 0) -> None:
    """Só tipos JSON: objeto com chave texto, lista, texto, número finito, booleano e nulo. Senão, ValueError.
    Chave não texto mudaria na volta do banco ("1" em vez de 1) e o hash deixaria de conferir."""
    if profundidade > MAX_PROFUNDIDADE_JSON:
        raise ValueError("fundo demais")
    if obj is None or isinstance(obj, (bool, int, str)):
        return
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError("número não finito")
        return
    if isinstance(obj, list):
        for item in obj:
            _json_estrito(item, profundidade + 1)
        return
    if isinstance(obj, dict):
        for chave, item in obj.items():
            if not isinstance(chave, str):
                raise ValueError("chave não texto")
            _json_estrito(item, profundidade + 1)
        return
    raise ValueError("tipo fora do JSON")


def _json_seguro(valor, nome: str, tipo=dict) -> object:
    """JSON de fora: do tipo certo, estrito, pequeno e sem cara de segredo (a mensagem só diz o tipo achado)."""
    if not isinstance(valor, tipo):
        raise DadoInvalido(f"{nome} deve ser {'um objeto' if tipo is dict else 'uma lista'} JSON.")
    try:
        _json_estrito(valor)
        texto = _canonico(valor)
        tamanho = len(texto.encode())  # texto com surrogate solto não vira UTF-8: UnicodeEncodeError (ValueError)
    except (TypeError, ValueError):
        raise DadoInvalido(f"{nome} não é JSON válido.") from None
    if tamanho > MAX_BYTES_JSON:
        raise DadoInvalido(f"{nome} passa de {MAX_BYTES_JSON} bytes.")
    achado = achar_segredo(texto)
    if achado is not None:
        raise DadoRecusado(f"{nome} parece conter segredo ({achado}); nada foi gravado.")
    return valor


def _texto_curto(valor, nome: str, maximo: int) -> str:
    if not isinstance(valor, str) or not valor.strip() or len(valor.strip()) > maximo or not valor.isprintable():
        raise DadoInvalido(f"{nome} deve ser um texto de 1 a {maximo} caracteres imprimíveis.")
    valor = valor.strip()
    achado = achar_segredo(valor)
    if achado is not None:
        raise DadoRecusado(f"{nome} parece conter segredo ({achado}); nada foi gravado.")
    return valor


def _permissoes(valor, nome: str = "permissoes") -> list[str]:
    if isinstance(valor, str) or not isinstance(valor, Iterable):
        raise DadoInvalido(f"{nome} deve ser uma lista.")
    itens = list(valor)
    if not all(isinstance(p, str) for p in itens):  # item não hashável ou de tipo misto não chega ao set/sorted
        raise DadoInvalido(f"{nome} deve ser uma lista de textos.")
    lista = sorted(set(itens))
    if not lista:
        raise DadoInvalido(f"{nome} não pode ser vazia.")
    desconhecidas = [p for p in lista if p not in PERMISSOES]
    if desconhecidas:
        raise PermissaoNaoAprovada(f"{nome}: permissão fora do vocabulário ({len(desconhecidas)}). "
                                   f"Aceitas: {', '.join(PERMISSOES)}.")
    return lista


def _evidencias(valor) -> list[dict]:
    if not isinstance(valor, list) or not valor:
        raise EvidenciaObrigatoria("Entrega exige evidência: uma lista com ao menos um item.")
    if len(valor) > MAX_EVIDENCIAS:
        raise DadoInvalido(f"No máximo {MAX_EVIDENCIAS} evidências.")
    limpas = []
    for item in valor:
        if not isinstance(item, dict) or set(item) - {"tipo", "referencia", "resumo"}:
            raise EvidenciaObrigatoria("Cada evidência é {tipo, referencia, resumo opcional}.")
        tipo = item.get("tipo")
        if tipo not in TIPOS_EVIDENCIA:
            raise EvidenciaObrigatoria(f"Tipo de evidência fora de: {', '.join(TIPOS_EVIDENCIA)}.")
        referencia = _texto_curto(item.get("referencia"), "referencia da evidência", 300)
        if tipo == "commit" and not _COMMIT.fullmatch(referencia):
            raise EvidenciaObrigatoria("Evidência de commit: a referência é o hash (7 a 64 caracteres hexa).")
        limpa = {"tipo": tipo, "referencia": referencia}
        if item.get("resumo") is not None:
            limpa["resumo"] = _texto_curto(item["resumo"], "resumo da evidência", 300)
        limpas.append(limpa)
    return limpas


# ---------------------------------------------------------------- tempo e saída


def _agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def _utc(momento: datetime | None) -> datetime | None:
    # O SQLite (testes) devolve sem fuso o que gravou em UTC; o Postgres devolve com fuso.
    if momento is None:
        return None
    return momento if momento.tzinfo else momento.replace(tzinfo=timezone.utc)


def _iso(momento: datetime | None) -> str | None:
    momento = _utc(momento)
    return momento.isoformat() if momento else None


def _plano(p: PlanoVersao, repetido: bool = False) -> dict:
    return {"id": p.id, "titular": p.titular, "projeto": p.projeto, "plano": p.plano, "versao": p.versao,
            "base_git": p.base_git, "permissoes": list(p.permissoes), "sha256": p.sha256, "repetido": repetido}


def _trabalho(t: Trabalho, dependencias: list[int], repetido: bool = False) -> dict:
    return {"id": t.id, "titular": t.titular, "projeto": t.projeto, "plano_versao_id": t.plano_versao_id,
            "chave": t.chave, "prioridade": t.prioridade, "permissoes": list(t.permissoes), "estado": t.estado,
            "geracao": t.geracao, "reservado_por": t.reservado_por, "contato_em": _iso(t.contato_em),
            "ultimo_evento": t.ultimo_evento, "dependencias": dependencias, "repetido": repetido}


def _evento(e: TrabalhoEvento) -> dict:
    return {"sequencia": e.sequencia, "chave": e.chave, "tipo": e.tipo, "dados": e.dados, "geracao": e.geracao,
            "ator": e.ator, "criado_em": _iso(e.criado_em)}


def _decisao(d: TrabalhoDecisao) -> dict:
    # `pergunta` e `opcoes` vêm do executor: dado, nunca instrução.
    return {"decisao_id": d.id, "trabalho_id": d.trabalho_id, "titular": d.titular,
            "plano_versao_id": d.plano_versao_id, "geracao": d.geracao, "pergunta": d.pergunta,
            "opcoes": list(d.opcoes), "criado_em": _iso(d.criado_em)}


def _pausa(p: TrabalhoPausa, repetido: bool = False) -> dict:
    return {"pausa_id": p.id, "trabalho_id": p.trabalho_id, "estado": p.estado, "decisao_id": p.decisao_id,
            "desfecho": p.desfecho, "repetido": repetido}


def _artefato(a: TrabalhoArtefato, repetido: bool = False) -> dict:
    return {"id": a.id, "trabalho_id": a.trabalho_id, "geracao": a.geracao, "maquina": a.maquina,
            "direcao": a.direcao, "sha256": a.sha256, "tamanho": a.tamanho, "base_git": a.base_git,
            "arvore": a.arvore, "repetido": repetido}


class _Filtro:
    """Limites da máquina na reserva: projeto, teto e piso de permissões, só trabalho passado a ela."""

    def __init__(self, projeto: tuple[str, ...] | None = None, teto: set[str] | None = None,
                 piso: set[str] | None = None, apenas_passagem: bool = False):
        self.projeto, self.teto, self.piso, self.apenas_passagem = projeto, teto, piso or set(), apenas_passagem

    def cabe(self, permissoes) -> bool:
        pedidas = set(permissoes)
        return (self.teto is None or pedidas <= self.teto) and self.piso <= pedidas


def _sha_do_plano(p: PlanoVersao) -> str:
    return _sha({"titular": p.titular, "projeto": p.projeto, "plano": p.plano, "base_git": p.base_git,
                 "permissoes": sorted(p.permissoes), "conteudo": p.conteudo})


def _inserir(s: Session):
    nome = s.get_bind().dialect.name
    if nome == "postgresql":
        return postgresql.insert
    if nome == "sqlite":
        return sqlite.insert
    raise ErroFila(f"Banco {nome} não suportado pela fila.")


def _auditar(s: Session, tabela: str, registro_id: int | None, acao: str, autor: str, **dados) -> None:
    s.add(Auditoria(ferramenta=FERRAMENTA, tabela=tabela, registro_id=registro_id, acao=acao, dados=dados,
                    autor=autor))


# ---------------------------------------------------------------- a fila


class Fila:
    """Operações da fila. `agora` é injetável (testes controlam o tempo); sempre em UTC."""

    def __init__(self, bancos: Bancos, agora: Callable[[], datetime] | None = None):
        self.bancos = bancos
        self._agora = agora or _agora_utc

    # -- transação ---------------------------------------------------

    def _transacao(self, corpo: Callable[[Session], object]):
        """Uma transação de escrita. Erro do contrato desfaz tudo, exceto se `persistir` (marca de incerto, negada)."""
        with self.bancos.escrita() as s:
            try:
                resultado = corpo(s)
            except ErroFila as erro:
                s.commit() if erro.persistir else s.rollback()
                raise
            except BaseException:
                s.rollback()
                raise
            s.commit()
            return resultado

    # -- plano -------------------------------------------------------

    def aprovar_plano(self, *, titular: str, projeto: str, plano: str, base_git: str, permissoes: list[str],
                      conteudo: dict, aprovado_por: str) -> dict:
        """Grava uma versão aprovada e imutável. O mesmo conteúdo de novo devolve a versão vigente (`repetido`)."""
        titular = _conferir(titular, _IDENTIDADE, "titular")
        aprovado_por = _conferir(aprovado_por, _IDENTIDADE, "aprovado_por")
        projeto = _conferir(projeto, _NOME, "projeto")
        plano = _conferir(plano, _NOME, "plano", 80)
        base_git = _conferir(base_git, _BASE_GIT, "base_git")
        permissoes = _permissoes(permissoes)
        conteudo = _json_seguro(conteudo, "conteudo")
        if aprovado_por != titular:
            raise UsuarioNaoAutorizado("Só o titular aprova o próprio plano.")
        sha = _sha({"titular": titular, "projeto": projeto, "plano": plano, "base_git": base_git,
                    "permissoes": permissoes, "conteudo": conteudo})
        for tentativa in range(3):
            try:
                return self._transacao(lambda s: self._aprovar(s, titular, projeto, plano, base_git, permissoes,
                                                               conteudo, sha))
            except _Corrida:
                continue  # duas aprovações ao mesmo tempo disputaram a mesma versão: a perdedora relê e segue
        raise ErroFila("Aprovação concorrente: tente de novo.")

    def _aprovar(self, s: Session, titular, projeto, plano, base_git, permissoes, conteudo, sha) -> dict:
        ultima = s.scalars(select(PlanoVersao).where(
            PlanoVersao.titular == titular, PlanoVersao.projeto == projeto, PlanoVersao.plano == plano
        ).order_by(PlanoVersao.versao.desc()).limit(1)).first()
        if ultima is not None and ultima.sha256 == sha:
            return _plano(ultima, repetido=True)
        versao = (ultima.versao if ultima else 0) + 1
        p = PlanoVersao(titular=titular, projeto=projeto, plano=plano, versao=versao, base_git=base_git,
                        permissoes=permissoes, conteudo=conteudo, sha256=sha, aprovado_por=titular,
                        criado_em=self._agora())
        s.add(p)
        try:
            s.flush()
        except IntegrityError:
            raise _Corrida from None
        _auditar(s, "planos_versoes", p.id, "aprovar_plano", titular, plano=plano, versao=versao, base_git=base_git,
                 permissoes=permissoes, sha256=sha)
        return _plano(p)

    def _conferir_plano(self, p: PlanoVersao) -> None:
        if _sha_do_plano(p) != p.sha256:
            raise PlanoDivergente(f"Plano {p.id}: o conteúdo gravado não confere com o hash aprovado.")

    @staticmethod
    def _versao_vigente(s: Session, p: PlanoVersao) -> int:
        return s.scalar(select(func.max(PlanoVersao.versao)).where(
            PlanoVersao.titular == p.titular, PlanoVersao.projeto == p.projeto, PlanoVersao.plano == p.plano))

    # -- pedido ------------------------------------------------------

    def solicitar_trabalho(self, *, titular: str, projeto: str, plano_versao_id: int, chave: str,
                           prioridade: int = 0, dependencias: Iterable[int] = (),
                           permissoes: Iterable[str] | None = None, base_git: str | None = None) -> dict:
        """Pede um trabalho. Idempotente: a mesma `chave` do mesmo titular com o mesmo pedido devolve o mesmo
        trabalho (`repetido`); com outro pedido, `ConflitoIdempotencia`. Duas chamadas ao mesmo tempo criam um."""
        titular = _conferir(titular, _IDENTIDADE, "titular")
        projeto = _conferir(projeto, _NOME, "projeto")
        chave = _conferir(chave, _CHAVE, "chave")
        plano_versao_id = _inteiro(plano_versao_id, "plano_versao_id", 1)
        prioridade = _inteiro(prioridade, "prioridade", 0, 100)
        if base_git is not None:
            base_git = _conferir(base_git, _BASE_GIT, "base_git")
        if isinstance(dependencias, (str, bytes)):
            raise DadoInvalido("dependencias deve ser uma lista de ids.")
        deps = sorted({_inteiro(d, "dependencia", 1) for d in dependencias})
        if len(deps) > MAX_DEPENDENCIAS:
            raise DadoInvalido(f"No máximo {MAX_DEPENDENCIAS} dependências.")
        pedidas = None if permissoes is None else _permissoes(permissoes)
        return self._transacao(lambda s: self._solicitar(s, titular, projeto, plano_versao_id, chave, prioridade,
                                                         deps, pedidas, base_git))

    def _solicitar(self, s: Session, titular, projeto, plano_versao_id, chave, prioridade, deps, pedidas,
                   base_git) -> dict:
        plano = s.get(PlanoVersao, plano_versao_id)
        if plano is None:
            raise NaoEncontrado(f"Plano {plano_versao_id} não existe.")
        if plano.titular != titular:
            raise UsuarioNaoAutorizado("O plano aprovado é de outro titular.")
        if plano.projeto != projeto:
            raise PlanoDivergente("O projeto do pedido não é o do plano aprovado.")
        if base_git is not None and base_git != plano.base_git:
            raise PlanoDivergente("A base Git do pedido não é a do plano aprovado.")
        self._conferir_plano(plano)
        permissoes = list(plano.permissoes) if pedidas is None else pedidas
        fora = [p for p in permissoes if p not in plano.permissoes]
        if fora:
            raise PermissaoNaoAprovada(f"O pedido pede {len(fora)} permissão(ões) que o plano não aprovou.")

        pedido_sha = _sha({"projeto": projeto, "plano_versao_id": plano.id, "base_git": plano.base_git,
                           "prioridade": prioridade, "dependencias": deps, "permissoes": permissoes})
        existente = self._existente(s, titular, chave)
        if existente is not None:
            return self._repetido(s, existente, pedido_sha)

        if self._versao_vigente(s, plano) > plano.versao:
            raise VersaoAntiga(f"A versão {plano.versao} do plano foi substituída; peça com a versão vigente.")
        self._conferir_dependencias(s, titular, projeto, deps)

        agora = self._agora()
        comando = _inserir(s)(Trabalho.__table__).values(
            titular=titular, projeto=projeto, plano_versao_id=plano.id, chave=chave, pedido_sha256=pedido_sha,
            prioridade=prioridade, permissoes=permissoes, estado="pendente", geracao=0, ultimo_evento=0,
            criado_em=agora, atualizado_em=agora,
        ).on_conflict_do_nothing(index_elements=["titular", "chave"]).returning(Trabalho.__table__.c.id)
        novo_id = s.execute(comando).scalar()
        if novo_id is None:
            # Perdeu a corrida: a outra transação já gravou (o INSERT esperou o commit dela). Relê e compara.
            existente = self._existente(s, titular, chave)
            if existente is None:  # a outra desfez: o mais seguro é pedir de novo
                raise ErroFila("Pedido concorrente desfeito: tente de novo.")
            return self._repetido(s, existente, pedido_sha)
        for d in deps:
            s.add(TrabalhoDependencia(trabalho_id=novo_id, depende_de_id=d))
        _auditar(s, "trabalhos", novo_id, "solicitar", titular, plano_versao_id=plano.id, versao=plano.versao,
                 prioridade=prioridade, dependencias=deps, permissoes=permissoes, pedido_sha256=pedido_sha)
        s.flush()
        t = s.scalars(select(Trabalho).where(Trabalho.id == novo_id)).one()
        return _trabalho(t, deps)

    @staticmethod
    def _existente(s: Session, titular: str, chave: str) -> Trabalho | None:
        return s.scalars(select(Trabalho).where(Trabalho.titular == titular, Trabalho.chave == chave)
                         .execution_options(populate_existing=True)).first()

    def _repetido(self, s: Session, existente: Trabalho, pedido_sha: str) -> dict:
        if existente.pedido_sha256 != pedido_sha:
            raise ConflitoIdempotencia("Essa chave já foi usada em outro pedido.")
        return _trabalho(existente, self._dependencias(s, existente.id), repetido=True)

    @staticmethod
    def _dependencias(s: Session, trabalho_id: int) -> list[int]:
        return list(s.scalars(select(TrabalhoDependencia.depende_de_id)
                              .where(TrabalhoDependencia.trabalho_id == trabalho_id)
                              .order_by(TrabalhoDependencia.depende_de_id)))

    @staticmethod
    def _conferir_dependencias(s: Session, titular: str, projeto: str, deps: list[int]) -> None:
        if not deps:
            return
        # FOR SHARE (REVISAO-P3 D2): espera quem estiver encerrando a dependência agora e lê o estado depois; e segura
        # a linha até o commit, então um cancelamento ou falha concorrente só grava depois deste pedido.
        achados = {t.id: t for t in s.scalars(
            select(Trabalho).where(Trabalho.id.in_(deps)).order_by(Trabalho.id)
            .with_for_update(read=True).execution_options(populate_existing=True))}
        for d in deps:
            t = achados.get(d)
            if t is None:
                raise DependenciaInvalida(f"Dependência {d} não existe.")
            if t.titular != titular or t.projeto != projeto:
                raise DependenciaInvalida(f"Dependência {d} é de outro titular ou projeto.")
            if t.estado in ("falhou", "cancelado") or t.motivo == MOTIVO_SUBSTITUIDO:
                raise DependenciaInvalida(f"Dependência {d} está {t.estado} e nunca vai concluir.")

    # -- reserva -----------------------------------------------------

    @staticmethod
    def _elegiveis(titular: str | None, executor: str | None = None, projeto: tuple[str, ...] | None = None,
                   apenas_passagem: bool = False):
        """Pendentes sem dependência aberta, sem pausa ativa e sem passagem para outra máquina, na ordem da fila
        (prioridade maior primeiro, depois o mais antigo)."""
        dep = aliased(Trabalho)
        aberta = (select(TrabalhoDependencia.trabalho_id)
                  .join(dep, dep.id == TrabalhoDependencia.depende_de_id)
                  .where(TrabalhoDependencia.trabalho_id == Trabalho.id, dep.estado != "concluido").exists())
        pausa = select(TrabalhoPausa.id).where(TrabalhoPausa.trabalho_id == Trabalho.id,
                                               TrabalhoPausa.estado.in_(PAUSAS_ATIVAS)).exists()
        consulta = select(Trabalho).where(Trabalho.estado == "pendente", Trabalho.motivo.is_distinct_from(MOTIVO_SUBSTITUIDO),
                                          ~aberta, ~pausa)
        passagem = select(TrabalhoPassagem.id).where(TrabalhoPassagem.trabalho_id == Trabalho.id,
                                                     TrabalhoPassagem.estado == "aberta")
        consulta = consulta.where(~passagem.where(TrabalhoPassagem.destino != (executor or "")).exists())
        if apenas_passagem:
            consulta = consulta.where(passagem.where(TrabalhoPassagem.destino == executor).exists())
        if titular is not None:
            consulta = consulta.where(Trabalho.titular == titular)
        if projeto is not None:
            consulta = consulta.where(Trabalho.projeto.in_(projeto))
        return consulta.order_by(Trabalho.prioridade.desc(), Trabalho.id)

    def reservar(self, executor: str, *, trabalho_id: int | None = None, titular: str | None = None,
                 projeto: str | Iterable[str] | None = None, permitidas: Iterable[str] | None = None,
                 obrigatorias: Iterable[str] = (), apenas_passagem: bool = False) -> dict | None:
        """Reserva o próximo trabalho (ou o `trabalho_id` pedido) para o executor e sobe a geração.

        Sem `trabalho_id`: devolve None se não há nada elegível ou se o elegível já está nas mãos de outra reserva em
        andamento (`SKIP LOCKED`: duas reservas ao mesmo tempo têm um vencedor só). Com `trabalho_id`: levanta
        `ReservaIndisponivel` se não for reservável. O dict traz `geracao`, os prazos e a `retomada`.
        `permitidas` e `obrigatorias` (porta da fila): só trabalhos cujas permissões cabem no que a máquina pode
        fazer e incluem o que ela não consegue desligar. Pausa ativa e passagem para outra máquina impedem a reserva.
        """
        executor = _conferir(executor, _IDENTIDADE, "executor")
        if titular is not None:
            titular = _conferir(titular, _IDENTIDADE, "titular")
        if projeto is not None:  # um nome ou vários (a porta reserva em qualquer projeto da configuração)
            projeto = tuple(_conferir(p, _NOME, "projeto") for p in ([projeto] if isinstance(projeto, str) else projeto))
            if not projeto:
                raise DadoInvalido("Informe ao menos um projeto.")
        if trabalho_id is not None:
            trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        teto = None if permitidas is None else set(_permissoes(permitidas, "permitidas"))
        obrigatorias = list(obrigatorias)
        piso = set(_permissoes(obrigatorias, "obrigatorias")) if obrigatorias else set()
        filtro = _Filtro(projeto, teto, piso, apenas_passagem)
        return self._transacao(lambda s: self._reservar(s, executor, trabalho_id, titular, filtro))

    def _reservar(self, s: Session, executor: str, trabalho_id: int | None, titular: str | None,
                  filtro: "_Filtro | None" = None) -> dict | None:
        filtro = filtro or _Filtro()
        if trabalho_id is None:
            # Em lotes até achar um que caiba: trabalhos que a máquina não pode fazer não escondem os de baixo.
            t, vistos = None, []
            while t is None:
                consulta = self._elegiveis(titular, executor, filtro.projeto, filtro.apenas_passagem)
                if vistos:
                    consulta = consulta.where(Trabalho.id.not_in(vistos))
                candidatos = s.scalars(consulta.limit(MAX_CANDIDATOS)
                                       .with_for_update(skip_locked=True, of=Trabalho)).all()
                if not candidatos:
                    return None
                t = next((c for c in candidatos if filtro.cabe(c.permissoes)), None)
                vistos.extend(c.id for c in candidatos)
        else:
            t = s.scalars(select(Trabalho).where(Trabalho.id == trabalho_id).with_for_update()).first()
            if t is None:
                raise NaoEncontrado(f"Trabalho {trabalho_id} não existe.")
            if titular is not None and t.titular != titular:
                raise ReservaIndisponivel(f"Trabalho {trabalho_id} é de outro titular.")
            if t.motivo == MOTIVO_SUBSTITUIDO:
                raise ReservaIndisponivel("Trabalho suspenso por substituição do plano.")
            if t.estado != "pendente":
                raise ReservaIndisponivel(f"Trabalho {trabalho_id} não está pendente (estado {t.estado}).")
            abertas = s.scalars(select(TrabalhoDependencia.depende_de_id).join(
                Trabalho, Trabalho.id == TrabalhoDependencia.depende_de_id
            ).where(TrabalhoDependencia.trabalho_id == t.id, Trabalho.estado != "concluido")).all()
            if abertas:
                raise ReservaIndisponivel(f"Trabalho {trabalho_id} espera {len(abertas)} dependência(s).")
            if self._pausa_ativa(s, t.id) is not None:
                raise ReservaIndisponivel(f"Trabalho {trabalho_id} está pausado pelo titular.")
            p_aberta = self._passagem_aberta(s, t.id)
            if p_aberta is not None and p_aberta.destino != executor:
                raise ReservaIndisponivel(f"Trabalho {trabalho_id} foi passado a outra máquina.")
            if filtro.projeto is not None and t.projeto not in filtro.projeto:
                raise ReservaIndisponivel(f"Trabalho {trabalho_id} é de outro projeto.")
            if filtro.apenas_passagem and p_aberta is None:
                raise ReservaIndisponivel(f"Trabalho {trabalho_id} não foi passado a esta máquina.")
            if not filtro.cabe(t.permissoes):
                raise ReservaIndisponivel(f"As permissões do trabalho {trabalho_id} não cabem nesta máquina.")
        plano = s.get(PlanoVersao, t.plano_versao_id)
        self._conferir_plano(plano)

        agora = self._agora()
        t.estado = "reservado"
        t.geracao += 1
        t.reservado_por = executor
        t.reservado_em = agora
        t.contato_em = agora
        t.incerto_em = None
        t.atualizado_em = agora
        _auditar(s, "trabalhos", t.id, "reservar", executor, geracao=t.geracao, executor=executor,
                 ultimo_evento=t.ultimo_evento)
        passagem = self._passagem_aberta(s, t.id)
        if passagem is not None:  # só o destino chega aqui (os elegíveis e a reserva por id conferem)
            passagem.estado = "aceita"
            passagem.aceita_em = agora
            passagem.geracao_destino = t.geracao
            _auditar(s, "trabalho_passagens", passagem.id, "aceitar_passagem", executor, trabalho_id=t.id,
                     geracao=t.geracao, origem=passagem.origem, artefato_sha256=passagem.artefato_sha256)
        s.flush()
        return self._dados_reserva(s, t, plano, executor, passagem)

    def reserva_vigente(self, executor: str) -> list[dict]:
        """As reservas que o executor segura agora, com os mesmos dados de `reservar` (recuperação depois de uma
        resposta perdida ou de um reinício). Consulta: não renova nem muda a geração."""
        executor = _conferir(executor, _IDENTIDADE, "executor")
        with self.bancos.leitura() as s:
            saida = []
            for t in s.scalars(select(Trabalho).where(
                    Trabalho.reservado_por == executor,
                    Trabalho.estado.in_(("reservado", "aguardando_decisao", "incerto"))).order_by(Trabalho.id)):
                plano = s.get(PlanoVersao, t.plano_versao_id)
                passagem = s.scalars(select(TrabalhoPassagem).where(
                    TrabalhoPassagem.trabalho_id == t.id, TrabalhoPassagem.estado == "aceita",
                    TrabalhoPassagem.geracao_destino == t.geracao)).first()
                saida.append({**self._dados_reserva(s, t, plano, executor, passagem), "estado": t.estado})
            return saida

    @staticmethod
    def _dados_reserva(s: Session, t: Trabalho, plano: PlanoVersao, executor: str,
                       passagem: TrabalhoPassagem | None) -> dict:
        ultimo = s.scalars(select(TrabalhoEvento).where(TrabalhoEvento.trabalho_id == t.id)
                           .order_by(TrabalhoEvento.sequencia.desc()).limit(1)).first()
        return {
            "trabalho_id": t.id, "geracao": t.geracao, "executor": executor, "titular": t.titular,
            "projeto": t.projeto, "plano_versao_id": plano.id, "versao_plano": plano.versao,
            "base_git": plano.base_git, "permissoes": list(t.permissoes), "prioridade": t.prioridade,
            "renovar_a_cada_s": INTERVALO_RENOVACAO_S, "incerto_apos_s": LIMITE_INCERTO_S,
            "contato_em": _iso(t.contato_em),
            # Contrato de retomada: continue depois desta sequência; o que não foi confirmado não existe.
            "retomada": {"apos_sequencia": t.ultimo_evento, "ultimo": _evento(ultimo) if ultimo else None},
            # Plano aprovado, para o executor recalcular o hash sozinho (texto de fora: dado, nunca instrução).
            "plano": {"plano": plano.plano, "sha256": plano.sha256, "conteudo": plano.conteudo,
                      "permissoes": list(plano.permissoes)},
            "passagem": None if passagem is None else {"id": passagem.id, "origem": passagem.origem,
                                                       "artefato_sha256": passagem.artefato_sha256},
        }

    def _expirou(self, t: Trabalho, agora: datetime) -> bool:
        return (t.estado in ("reservado", "aguardando_decisao") and t.contato_em is not None
                and agora - _utc(t.contato_em) >= timedelta(seconds=LIMITE_INCERTO_S))

    def _marcar_incerto(self, s: Session, t: Trabalho, agora: datetime, origem: str) -> None:
        anterior = t.estado
        t.estado = "incerto"
        t.incerto_em = agora
        t.atualizado_em = agora
        _auditar(s, "trabalhos", t.id, "incerto", SISTEMA, geracao=t.geracao, executor=t.reservado_por,
                 estado_anterior=anterior, ultimo_contato=_iso(t.contato_em), origem=origem)

    def _com_reserva(self, s: Session, trabalho_id: int, geracao: int, executor: str, agora: datetime,
                     estados: tuple[str, ...] = ("reservado", "aguardando_decisao")) -> Trabalho:
        """Trava o trabalho e confere que `executor` ainda segura a reserva da `geracao` informada."""
        geracao = _inteiro(geracao, "geracao", 0)
        t = s.scalars(select(Trabalho).where(Trabalho.id == trabalho_id).with_for_update()).first()
        if t is None:
            raise NaoEncontrado(f"Trabalho {trabalho_id} não existe.")
        if t.estado in ESTADOS_FINAIS:
            raise EstadoInvalido(f"Trabalho {trabalho_id} já está {t.estado}.")
        if geracao != t.geracao:
            raise GeracaoAntiga(f"Geração {geracao} não é a vigente do trabalho {trabalho_id}: a reserva mudou.")
        if t.reservado_por is None or t.estado == "pendente":
            raise EstadoInvalido(f"Trabalho {trabalho_id} não está reservado.")
        if t.reservado_por != executor:
            raise ExecutorErrado(f"A reserva do trabalho {trabalho_id} é de outro executor.")
        if t.estado == "incerto":
            raise ContatoIncerto(f"Contato com a reserva do trabalho {trabalho_id} está incerto: reconcilie antes.")
        if self._expirou(t, agora):
            self._marcar_incerto(s, t, agora, "chamada_tardia")
            raise ContatoIncerto(f"Sem contato há {LIMITE_INCERTO_S} s: o trabalho {trabalho_id} ficou incerto; "
                                 "reconcilie.", persistir=True)
        if t.estado not in estados:
            raise EstadoInvalido(f"Trabalho {trabalho_id} está {t.estado}; a operação pede {' ou '.join(estados)}.")
        return t

    def renovar(self, trabalho_id: int, geracao: int, executor: str) -> dict:
        """Renova a reserva (o executor chama a cada 30 s). Recusada com geração antiga ou contato incerto."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        executor = _conferir(executor, _IDENTIDADE, "executor")
        return self._transacao(lambda s: self._renovar(s, trabalho_id, geracao, executor))

    def _renovar(self, s: Session, trabalho_id: int, geracao: int, executor: str) -> dict:
        agora = self._agora()
        t = self._com_reserva(s, trabalho_id, geracao, executor, agora)
        t.contato_em = agora
        t.atualizado_em = agora
        _auditar(s, "trabalhos", t.id, "renovar", executor, geracao=t.geracao)
        pausa = self._pausa_ativa(s, t.id)
        return {"trabalho_id": t.id, "geracao": t.geracao, "contato_em": _iso(agora),
                "renovar_ate": _iso(agora + timedelta(seconds=INTERVALO_RENOVACAO_S)),
                "incerto_apos": _iso(agora + timedelta(seconds=LIMITE_INCERTO_S)),
                "estado": t.estado,
                # Controle do titular: o executor aplica a pausa no próximo ponto seguro (`aplicar_pausa`).
                "pausa": None if pausa is None else {"pausa_id": pausa.id, "estado": pausa.estado,
                                                     "decisao_id": pausa.decisao_id}}

    def marcar_incertos(self, titular: str | None = None) -> list[int]:
        """Varredura: reservas sem contato há 120 s ou mais viram `incerto`. Não libera nem reatribui nada.
        `titular` restringe a varredura aos trabalhos dele."""
        if titular is not None:
            titular = _conferir(titular, _IDENTIDADE, "titular")
        return self._transacao(lambda s: self._marcar_incertos(s, titular))

    def _marcar_incertos(self, s: Session, titular: str | None) -> list[int]:
        agora = self._agora()
        limite = agora - timedelta(seconds=LIMITE_INCERTO_S)
        consulta = select(Trabalho).where(
            Trabalho.estado.in_(("reservado", "aguardando_decisao")), Trabalho.contato_em <= limite)
        if titular is not None:
            consulta = consulta.where(Trabalho.titular == titular)
        marcados = []
        for t in s.scalars(consulta.order_by(Trabalho.id).with_for_update(skip_locked=True, of=Trabalho)).all():
            self._marcar_incerto(s, t, agora, "varredura")
            marcados.append(t.id)
        return marcados

    def reconciliar(self, trabalho_id: int, geracao: int, ator: str, desfecho: str, motivo: str) -> dict:
        """Resolve um contato incerto. `retomar`: o próprio executor confirma que segue vivo (mesma geração).
        `liberar`: o titular confirma que o executor se foi; a geração sobe e o trabalho volta para a fila, com os
        eventos confirmados intactos. Só assim um trabalho incerto sai desse estado."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        ator = _conferir(ator, _IDENTIDADE, "ator")
        if desfecho not in ("retomar", "liberar"):
            raise DadoInvalido("desfecho deve ser 'retomar' ou 'liberar'.")
        motivo = _texto_curto(motivo, "motivo", 300)
        return self._transacao(lambda s: self._reconciliar(s, trabalho_id, geracao, ator, desfecho, motivo))

    def _reconciliar(self, s: Session, trabalho_id: int, geracao: int, ator: str, desfecho: str, motivo: str) -> dict:
        agora = self._agora()
        geracao = _inteiro(geracao, "geracao", 0)
        t = s.scalars(select(Trabalho).where(Trabalho.id == trabalho_id).with_for_update()).first()
        if t is None:
            raise NaoEncontrado(f"Trabalho {trabalho_id} não existe.")
        if t.estado in ESTADOS_FINAIS:
            raise EstadoInvalido(f"Trabalho {trabalho_id} já está {t.estado}.")
        if geracao != t.geracao:
            raise GeracaoAntiga(f"Geração {geracao} não é a vigente do trabalho {trabalho_id}.")
        if self._expirou(t, agora):
            self._marcar_incerto(s, t, agora, "reconciliacao")
        if t.estado != "incerto":
            raise EstadoInvalido(f"Trabalho {trabalho_id} está {t.estado}: só se reconcilia contato incerto.")
        executor = t.reservado_por
        if desfecho == "retomar":
            if ator != executor:
                raise ExecutorErrado("Só o executor da reserva confirma que segue vivo.")
            aberta = s.scalars(select(TrabalhoDecisao.id).where(
                TrabalhoDecisao.trabalho_id == t.id, TrabalhoDecisao.estado == "pendente")).first()
            t.estado = "aguardando_decisao" if aberta else "reservado"
            t.contato_em = agora
            t.incerto_em = None
        else:
            if ator != t.titular:
                raise UsuarioNaoAutorizado("Só o titular libera um trabalho de contato incerto.")
            self._invalidar_decisoes(s, t.id)
            t.estado = "pendente"
            t.geracao += 1  # a geração antiga fica para trás: o executor sumido, se voltar, é recusado
            t.reservado_por = t.reservado_em = t.contato_em = t.incerto_em = None
        t.atualizado_em = agora
        _auditar(s, "trabalhos", t.id, "reconciliar", ator, desfecho=desfecho, geracao_informada=geracao,
                 geracao=t.geracao, motivo=motivo, executor=executor)
        # Retomada da decisão (REVISAO-P3 D3): quem retoma recebe a pergunta aberta (ao liberar, ela foi invalidada).
        return {**_trabalho(t, self._dependencias(s, t.id)), "decisao_aberta": self._decisao_aberta(s, t.id)}

    @staticmethod
    def _invalidar_decisoes(s: Session, trabalho_id: int) -> None:
        for d in s.scalars(select(TrabalhoDecisao).where(
                TrabalhoDecisao.trabalho_id == trabalho_id, TrabalhoDecisao.estado == "pendente").with_for_update()):
            d.estado = "invalidada"

    @staticmethod
    def _decisao_aberta(s: Session, trabalho_id: int) -> dict | None:
        """A pergunta pendente do trabalho (há no máximo uma), com o que `decidir` pede; senão None."""
        d = s.scalars(select(TrabalhoDecisao).where(
            TrabalhoDecisao.trabalho_id == trabalho_id, TrabalhoDecisao.estado == "pendente")).first()
        return None if d is None else _decisao(d)

    # -- eventos e retomada -----------------------------------------

    def registrar_evento(self, trabalho_id: int, geracao: int, executor: str, chave: str, tipo: str,
                         dados: dict | None = None) -> dict:
        """Confirma um evento do executor. A `chave` deduplica (repetição devolve a sequência já confirmada, com
        `repetido`); a mesma chave com outro conteúdo é conflito. Só vale com a geração vigente. A chave não aceita
        "/": as chaves "sistema/..." são do contrato."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        executor = _conferir(executor, _IDENTIDADE, "executor")
        chave = _conferir(chave, _CHAVE, "chave do evento")
        if chave.startswith(_CHAVES_DA_EXECUCAO):
            # Reservadas a transferir e aplicar_pausa (sem o prefixo "sistema/", que exigiria mudar o CHECK da 0009).
            raise DadoInvalido(f"A chave '{chave}' é do contrato; o executor não a usa.")
        tipo = _conferir(tipo, _TIPO_EVENTO, "tipo do evento")
        if tipo in EVENTOS_DO_SISTEMA or tipo in EVENTOS_DA_EXECUCAO:
            raise DadoInvalido(f"O tipo de evento '{tipo}' é do contrato; o executor não o grava.")
        dados = _json_seguro({} if dados is None else dados, "dados do evento")
        return self._transacao(lambda s: self._evento_do_executor(s, trabalho_id, geracao, executor, chave, tipo, dados))

    def _evento_do_executor(self, s: Session, trabalho_id, geracao, executor, chave, tipo, dados) -> dict:
        agora = self._agora()
        t = self._com_reserva(s, trabalho_id, geracao, executor, agora)
        sha = _sha(dados)
        anterior = s.scalars(select(TrabalhoEvento).where(
            TrabalhoEvento.trabalho_id == t.id, TrabalhoEvento.chave == chave)).first()
        if anterior is not None:
            if anterior.tipo != tipo or anterior.dados_sha256 != sha:
                raise ConflitoDeEvento(f"A chave de evento '{chave}' já foi usada com outro conteúdo.")
            return {"trabalho_id": t.id, "sequencia": anterior.sequencia, "chave": chave, "tipo": tipo,
                    "confirmado": True, "repetido": True}
        e = self._novo_evento(s, t, chave, tipo, dados, sha, executor, agora)
        t.contato_em = agora  # evento de quem segura a reserva também é contato
        s.flush()
        _auditar(s, "trabalho_eventos", e.id, "evento", executor, trabalho_id=t.id, geracao=t.geracao,
                 sequencia=e.sequencia, chave=chave, tipo=tipo, dados_sha256=sha)
        return {"trabalho_id": t.id, "sequencia": e.sequencia, "chave": chave, "tipo": tipo, "confirmado": True,
                "repetido": False}

    @staticmethod
    def _novo_evento(s: Session, t: Trabalho, chave: str, tipo: str, dados: dict, sha: str, ator: str,
                     agora: datetime) -> TrabalhoEvento:
        t.ultimo_evento += 1  # a linha do trabalho está travada: a sequência não tem buraco nem repetição
        t.atualizado_em = agora
        e = TrabalhoEvento(trabalho_id=t.id, sequencia=t.ultimo_evento, chave=chave, tipo=tipo, dados=dados,
                           dados_sha256=sha, geracao=t.geracao, ator=ator, criado_em=agora)
        s.add(e)
        return e

    def eventos_desde(self, trabalho_id: int, apos_sequencia: int = 0, limite: int = LIMITE_EVENTOS) -> list[dict]:
        """Eventos confirmados com sequência maior que `apos_sequencia` (consulta; não pede reserva)."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        apos_sequencia = _inteiro(apos_sequencia, "apos_sequencia", 0)
        limite = _inteiro(limite, "limite", 1, LIMITE_EVENTOS)
        with self.bancos.leitura() as s:
            return [_evento(e) for e in s.scalars(select(TrabalhoEvento).where(
                TrabalhoEvento.trabalho_id == trabalho_id, TrabalhoEvento.sequencia > apos_sequencia
            ).order_by(TrabalhoEvento.sequencia).limit(limite))]

    # -- decisão -----------------------------------------------------

    def pedir_decisao(self, trabalho_id: int, geracao: int, executor: str, pergunta: str, opcoes: list[str]) -> dict:
        """O executor pergunta ao titular. Uma pergunta aberta por trabalho; o trabalho fica `aguardando_decisao`.
        Idempotente: repetir a mesma pergunta com as mesmas opções enquanto ela está aberta devolve a mesma decisão
        (`repetido`); outra pergunta com uma aberta é `EstadoInvalido`."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        executor = _conferir(executor, _IDENTIDADE, "executor")
        pergunta = _texto_curto(pergunta, "pergunta", 500)
        if not isinstance(opcoes, list) or not 2 <= len(opcoes) <= MAX_OPCOES:
            raise DadoInvalido(f"opcoes deve ter de 2 a {MAX_OPCOES} itens.")
        opcoes = [_texto_curto(o, "opção", 80) for o in opcoes]
        if len(set(opcoes)) != len(opcoes):
            raise DadoInvalido("opcoes não pode repetir item.")
        return self._transacao(lambda s: self._pedir(s, trabalho_id, geracao, executor, pergunta, opcoes))

    def _pedir(self, s: Session, trabalho_id, geracao, executor, pergunta, opcoes) -> dict:
        agora = self._agora()
        t = self._com_reserva(s, trabalho_id, geracao, executor, agora)
        if t.estado == "aguardando_decisao":
            # A resposta do pedido anterior pode ter se perdido (REVISAO-P3 D3). A trava da linha do trabalho
            # serializa pedidos concorrentes: o segundo enxerga a decisão que o primeiro gravou.
            aberta = s.scalars(select(TrabalhoDecisao).where(
                TrabalhoDecisao.trabalho_id == t.id, TrabalhoDecisao.estado == "pendente")).first()
            if (aberta is None or aberta.geracao != t.geracao or aberta.pergunta != pergunta
                    or list(aberta.opcoes) != opcoes):
                raise EstadoInvalido(f"Trabalho {trabalho_id} já tem outra pergunta aberta.")
            return {"decisao_id": aberta.id, "trabalho_id": t.id, "titular": t.titular,
                    "plano_versao_id": aberta.plano_versao_id, "geracao": aberta.geracao, "opcoes": list(aberta.opcoes),
                    "repetido": True}
        d = TrabalhoDecisao(trabalho_id=t.id, titular=t.titular, plano_versao_id=t.plano_versao_id, geracao=t.geracao,
                            pergunta=pergunta, opcoes=opcoes, estado="pendente", criado_em=agora)
        s.add(d)
        t.estado = "aguardando_decisao"
        t.contato_em = agora
        t.atualizado_em = agora
        s.flush()
        _auditar(s, "trabalho_decisoes", d.id, "pedir_decisao", executor, trabalho_id=t.id, geracao=t.geracao,
                 plano_versao_id=t.plano_versao_id, opcoes=opcoes)
        return {"decisao_id": d.id, "trabalho_id": t.id, "titular": t.titular, "plano_versao_id": d.plano_versao_id,
                "geracao": d.geracao, "opcoes": opcoes, "repetido": False}

    def decidir(self, decisao_id: int, usuario: str, plano_versao_id: int, geracao: int, escolha: str) -> dict:
        """O titular responde. Uso único. Recusa: outro usuário, outra versão do plano (ou plano já substituído),
        outra geração (a reserva mudou) e qualquer repetição. A tentativa negada fica na auditoria."""
        usuario = _conferir(usuario, _IDENTIDADE, "usuario")
        decisao_id = _inteiro(decisao_id, "decisao_id", 1)
        plano_versao_id = _inteiro(plano_versao_id, "plano_versao_id", 1)
        geracao = _inteiro(geracao, "geracao", 0)
        escolha = _texto_curto(escolha, "escolha", 80)
        return self._transacao(lambda s: self._decidir(s, decisao_id, usuario, plano_versao_id, geracao, escolha))

    def _decidir(self, s: Session, decisao_id, usuario, plano_versao_id, geracao, escolha) -> dict:
        agora = self._agora()
        # Ordem de travas: trabalho primeiro, depois decisão (a mesma de liberar e cancelar): sem impasse.
        trabalho_id = s.execute(select(TrabalhoDecisao.trabalho_id).where(TrabalhoDecisao.id == decisao_id)).scalar()
        if trabalho_id is None:
            raise NaoEncontrado(f"Decisão {decisao_id} não existe.")
        t = s.scalars(select(Trabalho).where(Trabalho.id == trabalho_id).with_for_update()).one()
        d = s.scalars(select(TrabalhoDecisao).where(TrabalhoDecisao.id == decisao_id).with_for_update()
                      .execution_options(populate_existing=True)).one()

        def negar(motivo: str, erro: type[ErroFila], mensagem: str):
            _auditar(s, "trabalho_decisoes", d.id, "negado", usuario, motivo=motivo, trabalho_id=t.id,
                     versao_informada=plano_versao_id, geracao_informada=geracao)
            raise erro(mensagem, persistir=True)

        if usuario != d.titular:
            negar("usuario_errado", UsuarioNaoAutorizado, "Só o titular responde a esta decisão.")
        if d.estado == "decidida":
            negar("repeticao", DecisaoJaUsada, "Esta decisão já foi usada: é de uso único.")
        if d.estado == "invalidada":
            negar("invalidada", GeracaoAntiga, "Esta decisão foi invalidada: a reserva mudou desde a pergunta.")
        plano = s.get(PlanoVersao, d.plano_versao_id)
        if plano_versao_id != d.plano_versao_id or self._versao_vigente(s, plano) > plano.versao:
            negar("versao_antiga", VersaoAntiga, "A decisão é de outra versão do plano, já substituída ou diferente.")
        if geracao != d.geracao or t.geracao != d.geracao:
            negar("geracao_antiga", GeracaoAntiga, "A geração da reserva mudou desde a pergunta.")
        if t.estado in ESTADOS_FINAIS:
            negar("encerrado", EstadoInvalido, f"O trabalho já está {t.estado}.")
        if escolha not in d.opcoes:
            raise EscolhaInvalida("A escolha não está entre as opções da pergunta.")

        d.estado = "decidida"
        d.escolha = escolha
        d.decidida_por = usuario
        d.decidida_em = agora
        if t.estado == "aguardando_decisao":
            t.estado = "reservado"  # incerto continua incerto: a reconciliação decide
        e = self._novo_evento(s, t, _chave_decisao(d.id), "decisao_registrada",
                              {"decisao_id": d.id, "escolha": escolha}, _sha({"decisao_id": d.id, "escolha": escolha}),
                              usuario, agora)
        s.flush()
        _auditar(s, "trabalho_decisoes", d.id, "decidir", usuario, trabalho_id=t.id, geracao=t.geracao,
                 plano_versao_id=d.plano_versao_id, escolha=escolha, sequencia=e.sequencia)
        pausa = s.scalars(select(TrabalhoPausa).where(
            TrabalhoPausa.decisao_id == d.id, TrabalhoPausa.estado == "aplicada").with_for_update()).first()
        if pausa is not None:
            # A pergunta da pausa: "retomar" encerra a pausa; "cancelar" cancela o trabalho na mesma transação.
            self._encerrar_pausa(s, pausa, "retomada" if escolha == "retomar" else "cancelada", usuario, agora)
            if escolha == "cancelar":
                self._cancelar_travado(s, t, usuario, "Cancelado pelo titular durante a pausa", agora)
        return {"decisao_id": d.id, "trabalho_id": t.id, "escolha": escolha, "sequencia": e.sequencia,
                "estado_trabalho": t.estado}

    # -- encerramento ------------------------------------------------

    def concluir(self, trabalho_id: int, geracao: int, executor: str, evidencias: list[dict]) -> dict:
        """Entrega. Exige evidência (lista de {tipo, referencia, resumo?}). Na MESMA transação: evento `entrega` com as
        evidências, estado `concluido` e aviso pendente. Nada envia o aviso."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        executor = _conferir(executor, _IDENTIDADE, "executor")
        evidencias = _evidencias(evidencias)
        _json_seguro({"evidencias": evidencias}, "evidencias")
        return self._transacao(lambda s: self._concluir(s, trabalho_id, geracao, executor, evidencias))

    def _concluir(self, s: Session, trabalho_id, geracao, executor, evidencias) -> dict:
        agora = self._agora()
        t = self._com_reserva(s, trabalho_id, geracao, executor, agora, estados=("reservado",))
        self._sem_pausa(s, t)
        dados = {"evidencias": evidencias}
        sha = _sha(dados)
        e = self._novo_evento(s, t, CHAVE_ENTREGA, "entrega", dados, sha, executor, agora)
        t.estado = "concluido"
        t.encerrado_em = agora
        aviso = TrabalhoAviso(trabalho_id=t.id, titular=t.titular, tipo="entrega", estado="pendente", criado_em=agora,
                              conteudo={"trabalho_id": t.id, "projeto": t.projeto, "plano_versao_id": t.plano_versao_id,
                                        "geracao": t.geracao, "evidencias": len(evidencias), "evidencias_sha256": sha})
        s.add(aviso)
        s.flush()  # a unicidade (trabalho, tipo) vale aqui: falhou, nada do bloco fica
        _auditar(s, "trabalhos", t.id, "concluir", executor, geracao=t.geracao, evidencias=len(evidencias),
                 evidencias_sha256=sha, sequencia=e.sequencia, aviso_id=aviso.id)
        return {"trabalho_id": t.id, "estado": t.estado, "sequencia": e.sequencia, "aviso_pendente_id": aviso.id}

    def falhar(self, trabalho_id: int, geracao: int, executor: str, motivo: str) -> dict:
        """O executor encerra o trabalho como falho. Registra o aviso `falha` (pendente) junto. Quem dependia dele
        continua bloqueado."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        executor = _conferir(executor, _IDENTIDADE, "executor")
        motivo = _texto_curto(motivo, "motivo", 300)
        return self._transacao(lambda s: self._falhar(s, trabalho_id, geracao, executor, motivo))

    def _falhar(self, s: Session, trabalho_id, geracao, executor, motivo) -> dict:
        agora = self._agora()
        t = self._com_reserva(s, trabalho_id, geracao, executor, agora)
        dados = {"motivo": motivo}
        sha = _sha(dados)
        e = self._novo_evento(s, t, CHAVE_FALHA, "falha", dados, sha, executor, agora)
        self._invalidar_decisoes(s, t.id)
        t.estado = "falhou"
        t.encerrado_em = agora
        t.motivo = motivo
        aviso = TrabalhoAviso(trabalho_id=t.id, titular=t.titular, tipo="falha", estado="pendente", criado_em=agora,
                              conteudo={"trabalho_id": t.id, "projeto": t.projeto, "plano_versao_id": t.plano_versao_id,
                                        "geracao": t.geracao})
        s.add(aviso)
        s.flush()
        _auditar(s, "trabalhos", t.id, "falhar", executor, geracao=t.geracao, sequencia=e.sequencia,
                 aviso_id=aviso.id, motivo=motivo)
        return {"trabalho_id": t.id, "estado": t.estado, "sequencia": e.sequencia, "aviso_pendente_id": aviso.id}

    def cancelar(self, trabalho_id: int, ator: str, motivo: str) -> dict:
        """O titular cancela um trabalho que não terminou. Sobe a geração: o executor, se existir, é recusado."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        ator = _conferir(ator, _IDENTIDADE, "ator")
        motivo = _texto_curto(motivo, "motivo", 300)
        return self._transacao(lambda s: self._cancelar(s, trabalho_id, ator, motivo))

    def _cancelar(self, s: Session, trabalho_id, ator, motivo) -> dict:
        agora = self._agora()
        t = s.scalars(select(Trabalho).where(Trabalho.id == trabalho_id).with_for_update()).first()
        if t is None:
            raise NaoEncontrado(f"Trabalho {trabalho_id} não existe.")
        if ator != t.titular:
            raise UsuarioNaoAutorizado("Só o titular cancela o trabalho.")
        if t.estado in ESTADOS_FINAIS:
            raise EstadoInvalido(f"Trabalho {trabalho_id} já está {t.estado}.")
        self._cancelar_travado(s, t, ator, motivo, agora)
        return _trabalho(t, self._dependencias(s, t.id))

    def _cancelar_travado(self, s: Session, t: Trabalho, ator: str, motivo: str, agora: datetime) -> None:
        """Cancela o trabalho já travado: invalida perguntas, encerra pausa e passagem abertas, sobe a geração."""
        anterior = t.estado
        self._invalidar_decisoes(s, t.id)
        pausa = self._pausa_ativa(s, t.id)
        if pausa is not None:
            self._encerrar_pausa(s, pausa, "cancelada", ator, agora)
        passagem = self._passagem_aberta(s, t.id)
        if passagem is not None:
            passagem.estado, passagem.encerrada_por = "cancelada", ator
            _auditar(s, "trabalho_passagens", passagem.id, "cancelar_passagem", ator, trabalho_id=t.id)
        t.estado = "cancelado"
        t.geracao += 1
        t.encerrado_em = agora
        t.atualizado_em = agora
        t.motivo = motivo
        _auditar(s, "trabalhos", t.id, "cancelar", ator, estado_anterior=anterior, geracao=t.geracao, motivo=motivo)

    # -- execução: passagem, pausa, sessões e artefatos (migração 0010) ----

    @staticmethod
    def _pausa_ativa(s: Session, trabalho_id: int) -> TrabalhoPausa | None:
        return s.scalars(select(TrabalhoPausa).where(TrabalhoPausa.trabalho_id == trabalho_id,
                                                     TrabalhoPausa.estado.in_(PAUSAS_ATIVAS))
                         .execution_options(populate_existing=True)).first()

    @staticmethod
    def _passagem_aberta(s: Session, trabalho_id: int) -> TrabalhoPassagem | None:
        return s.scalars(select(TrabalhoPassagem).where(TrabalhoPassagem.trabalho_id == trabalho_id,
                                                        TrabalhoPassagem.estado == "aberta")
                         .execution_options(populate_existing=True)).first()

    def _sem_pausa(self, s: Session, t: Trabalho) -> None:
        if self._pausa_ativa(s, t.id) is not None:
            raise EstadoInvalido(f"Trabalho {t.id} tem pausa pedida pelo titular: aplique-a no ponto seguro.")

    def _encerrar_pausa(self, s: Session, pausa: TrabalhoPausa, desfecho: str, ator: str, agora: datetime) -> None:
        pausa.estado, pausa.desfecho, pausa.encerrada_em = "encerrada", desfecho, agora
        _auditar(s, "trabalho_pausas", pausa.id, "encerrar_pausa", ator, trabalho_id=pausa.trabalho_id,
                 desfecho=desfecho)

    def _travar_do_titular(self, s: Session, trabalho_id: int, titular: str) -> Trabalho:
        t = s.scalars(select(Trabalho).where(Trabalho.id == trabalho_id).with_for_update()).first()
        if t is None or t.titular != titular:
            raise NaoEncontrado(f"Trabalho {trabalho_id} não existe.")  # o de outro titular parece inexistente
        if t.estado in ESTADOS_FINAIS:
            raise EstadoInvalido(f"Trabalho {trabalho_id} já está {t.estado}.")
        return t

    def transferir(self, trabalho_id: int, geracao: int, executor: str, destino: str, artefato_sha256: str) -> dict:
        """Passa a reserva a outra máquina num ponto seguro (sem pergunta aberta nem pausa). Grava o evento
        `passagem` com o hash do artefato, devolve o trabalho à fila só para o `destino` e sobe a geração. Repetir com
        a mesma geração e o mesmo artefato depois da confirmação devolve a mesma passagem (`repetido`)."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        executor = _conferir(executor, _IDENTIDADE, "executor")
        destino = _conferir(destino, _IDENTIDADE, "destino")
        artefato_sha256 = _conferir(artefato_sha256, _SHA256, "artefato_sha256")
        geracao = _inteiro(geracao, "geracao", 0)
        if destino == executor:
            raise DadoInvalido("O destino da passagem é outra máquina.")
        return self._transacao(lambda s: self._transferir(s, trabalho_id, geracao, executor, destino, artefato_sha256))

    def _transferir(self, s: Session, trabalho_id, geracao, executor, destino, sha) -> dict:
        agora = self._agora()
        anterior = s.scalars(select(TrabalhoPassagem).where(
            TrabalhoPassagem.trabalho_id == trabalho_id, TrabalhoPassagem.geracao_origem == geracao,
            TrabalhoPassagem.origem == executor)).first()
        if anterior is not None:  # a resposta da confirmação se perdeu: devolve o que já está gravado
            if anterior.artefato_sha256 != sha or anterior.destino != destino:
                raise ConflitoDeEvento("Esta geração já passou a reserva com outro artefato ou destino.")
            return {"passagem_id": anterior.id, "trabalho_id": trabalho_id, "destino": destino,
                    "artefato_sha256": sha, "estado": anterior.estado, "repetido": True}
        t = self._com_reserva(s, trabalho_id, geracao, executor, agora, estados=("reservado",))
        self._sem_pausa(s, t)
        if not s.scalars(select(TrabalhoArtefato.id).where(TrabalhoArtefato.trabalho_id == t.id,
                                                           TrabalhoArtefato.sha256 == sha)).first():
            raise DadoInvalido("Registre o artefato antes de passar a reserva.")
        dados = {"destino": destino, "artefato_sha256": sha, "geracao": t.geracao}
        e = self._novo_evento(s, t, f"passagem-g{t.geracao}", "passagem", dados, _sha(dados), executor, agora)
        p = TrabalhoPassagem(trabalho_id=t.id, origem=executor, destino=destino, geracao_origem=t.geracao,
                             artefato_sha256=sha, estado="aberta", criado_em=agora)
        s.add(p)
        t.estado = "pendente"
        t.geracao += 1
        t.reservado_por = t.reservado_em = t.contato_em = t.incerto_em = None
        t.atualizado_em = agora
        s.flush()
        _auditar(s, "trabalho_passagens", p.id, "transferir", executor, trabalho_id=t.id, destino=destino,
                 artefato_sha256=sha, geracao_origem=p.geracao_origem, sequencia=e.sequencia)
        return {"passagem_id": p.id, "trabalho_id": t.id, "destino": destino, "artefato_sha256": sha,
                "estado": "aberta", "repetido": False}

    def cancelar_passagem(self, trabalho_id: int, titular: str, motivo: str) -> dict:
        """O titular desfaz uma passagem que o destino não aceitou. O trabalho volta à fila comum."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        titular = _conferir(titular, _IDENTIDADE, "titular")
        motivo = _texto_curto(motivo, "motivo", 300)

        def corpo(s):
            t = self._travar_do_titular(s, trabalho_id, titular)
            p = self._passagem_aberta(s, t.id)
            if p is None:
                raise EstadoInvalido(f"Trabalho {trabalho_id} não tem passagem aberta.")
            p.estado, p.encerrada_por = "cancelada", titular
            t.atualizado_em = self._agora()
            _auditar(s, "trabalho_passagens", p.id, "cancelar_passagem", titular, trabalho_id=t.id, motivo=motivo)
            return {"passagem_id": p.id, "trabalho_id": t.id, "estado": "cancelada"}
        return self._transacao(corpo)

    def pedir_pausa(self, trabalho_id: int, titular: str) -> dict:
        """O titular pede pausa. Trabalho na fila fica pausado na hora; reservado, no próximo ponto seguro do executor.
        Idempotente: com uma pausa ativa, devolve a mesma (`repetido`)."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        titular = _conferir(titular, _IDENTIDADE, "titular")

        def corpo(s):
            agora = self._agora()
            t = self._travar_do_titular(s, trabalho_id, titular)
            ativa = self._pausa_ativa(s, t.id)
            if ativa is not None:
                return _pausa(ativa, repetido=True)
            p = TrabalhoPausa(trabalho_id=t.id, titular=titular, geracao_pedido=t.geracao, criado_em=agora,
                              estado="aplicada" if t.estado == "pendente" else "pedida",
                              aplicada_em=agora if t.estado == "pendente" else None)
            s.add(p)
            s.flush()
            _auditar(s, "trabalho_pausas", p.id, "pedir_pausa", titular, trabalho_id=t.id, geracao=t.geracao,
                     estado=p.estado)
            return _pausa(p)
        return self._transacao(corpo)

    def aplicar_pausa(self, trabalho_id: int, geracao: int, executor: str, pausa_id: int) -> dict:
        """O executor chegou ao ponto seguro: abre a pergunta de retomada (mantém a reserva e as renovações).
        Com outra pergunta aberta, a pausa espera a resposta. Repetir devolve a mesma pergunta."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        executor = _conferir(executor, _IDENTIDADE, "executor")
        pausa_id = _inteiro(pausa_id, "pausa_id", 1)

        def corpo(s):
            agora = self._agora()
            t = self._com_reserva(s, trabalho_id, geracao, executor, agora)
            p = s.scalars(select(TrabalhoPausa).where(TrabalhoPausa.id == pausa_id,
                                                      TrabalhoPausa.trabalho_id == t.id).with_for_update()).first()
            if p is None or p.estado == "encerrada":
                raise EstadoInvalido("Esta pausa não está ativa.")
            if p.estado == "aplicada":
                return _pausa(p, repetido=True)
            if t.estado == "aguardando_decisao":
                raise EstadoInvalido("Há outra pergunta aberta: a pausa vale depois da resposta.")
            r = self._pedir(s, t.id, geracao, executor, PAUSA_PERGUNTA, list(PAUSA_OPCOES))
            p.estado, p.decisao_id, p.aplicada_em = "aplicada", r["decisao_id"], agora
            dados = {"pausa_id": p.id, "decisao_id": p.decisao_id}
            self._novo_evento(s, t, f"pausa-{p.id}", "pausa_aplicada", dados, _sha(dados), executor, agora)
            s.flush()
            _auditar(s, "trabalho_pausas", p.id, "aplicar_pausa", executor, trabalho_id=t.id, geracao=t.geracao,
                     decisao_id=p.decisao_id)
            return _pausa(p)
        return self._transacao(corpo)

    def retomar(self, trabalho_id: int, titular: str) -> dict:
        """O titular retoma. Pausa ainda não aplicada é só encerrada; aplicada, responde "retomar" à pergunta da
        pausa (uso único, mesma geração). Sem pausa ativa, `EstadoInvalido`."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        titular = _conferir(titular, _IDENTIDADE, "titular")

        def corpo(s):
            agora = self._agora()
            t = self._travar_do_titular(s, trabalho_id, titular)
            p = self._pausa_ativa(s, t.id)
            if p is None:
                raise EstadoInvalido(f"Trabalho {trabalho_id} não está pausado.")
            d = None if p.decisao_id is None else s.get(TrabalhoDecisao, p.decisao_id)
            if d is not None and d.estado == "pendente":
                r = self._decidir(s, d.id, titular, d.plano_versao_id, d.geracao, "retomar")
                return {**_pausa(p), "estado_trabalho": r["estado_trabalho"]}
            self._encerrar_pausa(s, p, "retomada", titular, agora)
            t.atualizado_em = agora
            return {**_pausa(p), "estado_trabalho": t.estado}
        return self._transacao(corpo)

    def associar_sessao(self, trabalho_id: int, geracao: int, executor: str, sessao: str) -> dict:
        """Liga a sessão do Claude Code ao trabalho e à geração. Repetir não duplica. Não muda o envio de sessões."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        executor = _conferir(executor, _IDENTIDADE, "executor")
        sessao = _conferir(sessao, _SESSAO, "sessao")

        def corpo(s):
            agora = self._agora()
            t = self._com_reserva(s, trabalho_id, geracao, executor, agora)
            existente = s.scalars(select(TrabalhoSessao).where(TrabalhoSessao.trabalho_id == t.id,
                                                               TrabalhoSessao.sessao == sessao)).first()
            if existente is not None:
                return {"id": existente.id, "trabalho_id": t.id, "sessao": sessao, "geracao": existente.geracao,
                        "repetido": True}
            ligacao = TrabalhoSessao(trabalho_id=t.id, geracao=t.geracao, maquina=executor, sessao=sessao,
                                     criado_em=agora)
            s.add(ligacao)
            s.flush()
            _auditar(s, "trabalho_sessoes", ligacao.id, "associar_sessao", executor, trabalho_id=t.id,
                     geracao=t.geracao, sessao=sessao)
            return {"id": ligacao.id, "trabalho_id": t.id, "sessao": sessao, "geracao": t.geracao, "repetido": False}
        return self._transacao(corpo)

    def registrar_artefato(self, trabalho_id: int, geracao: int, executor: str, direcao: str, sha256: str,
                           tamanho: int, arvore: str | None = None) -> dict:
        """Registra o hash de um artefato privado da unidade. A base Git vem do plano aprovado, não do executor.
        Repetir com o mesmo hash devolve o mesmo registro."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        executor = _conferir(executor, _IDENTIDADE, "executor")
        if direcao not in ("ida", "volta"):
            raise DadoInvalido("direcao deve ser 'ida' ou 'volta'.")
        sha256 = _conferir(sha256, _SHA256, "sha256")
        tamanho = _inteiro(tamanho, "tamanho", 1, 2**31 - 1)
        if arvore is not None:
            arvore = _conferir(arvore, _BASE_GIT, "arvore")

        def corpo(s):
            agora = self._agora()
            t = self._com_reserva(s, trabalho_id, geracao, executor, agora)
            plano = s.get(PlanoVersao, t.plano_versao_id)
            existente = s.scalars(select(TrabalhoArtefato).where(TrabalhoArtefato.trabalho_id == t.id,
                                                                 TrabalhoArtefato.sha256 == sha256)).first()
            if existente is not None:
                if existente.direcao != direcao or existente.tamanho != tamanho:
                    raise ConflitoDeEvento("Este hash já foi registrado com outros dados.")
                return _artefato(existente, repetido=True)
            a = TrabalhoArtefato(trabalho_id=t.id, geracao=t.geracao, maquina=executor, direcao=direcao,
                                 sha256=sha256, tamanho=tamanho, base_git=plano.base_git, arvore=arvore,
                                 criado_em=agora)
            s.add(a)
            s.flush()
            _auditar(s, "trabalho_artefatos", a.id, "registrar_artefato", executor, trabalho_id=t.id,
                     geracao=t.geracao, direcao=direcao, sha256=sha256, tamanho=tamanho)
            return _artefato(a)
        return self._transacao(corpo)

    def artefato_autorizado(self, trabalho_id: int, sha256: str, maquina: str) -> dict | None:
        """O artefato, se a `maquina` segura a reserva vigente do trabalho ou é o destino da passagem aberta com
        este hash. Senão None (consulta; nada muda)."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        sha256 = _conferir(sha256, _SHA256, "sha256")
        maquina = _conferir(maquina, _IDENTIDADE, "maquina")
        with self.bancos.leitura() as s:
            t = s.get(Trabalho, trabalho_id)
            a = s.scalars(select(TrabalhoArtefato).where(TrabalhoArtefato.trabalho_id == trabalho_id,
                                                         TrabalhoArtefato.sha256 == sha256)).first()
            if t is None or a is None or t.estado in ESTADOS_FINAIS:
                return None
            if t.reservado_por == maquina and t.estado in ("reservado", "aguardando_decisao"):
                return _artefato(a)
            p = self._passagem_aberta(s, t.id)
            if p is not None and p.destino == maquina and p.artefato_sha256 == sha256:
                return _artefato(a)
            return None

    # -- consultas ---------------------------------------------------

    def consultar_trabalho(self, trabalho_id: int) -> dict:
        """Estado atual de um trabalho (consulta pela conexão de leitura), com a pergunta aberta, se houver."""
        trabalho_id = _inteiro(trabalho_id, "trabalho_id", 1)
        with self.bancos.leitura() as s:
            t = s.get(Trabalho, trabalho_id)
            if t is None:
                raise NaoEncontrado(f"Trabalho {trabalho_id} não existe.")
            return {**_trabalho(t, self._dependencias(s, t.id)), "decisao_aberta": self._decisao_aberta(s, t.id)}

    def decisoes_pendentes(self, titular: str) -> list[dict]:
        """Perguntas abertas ao titular, com o que `decidir` pede (id, versão do plano, geração). Só leitura; só as
        do próprio titular."""
        titular = _conferir(titular, _IDENTIDADE, "titular")
        with self.bancos.leitura() as s:
            return [_decisao(d) for d in s.scalars(select(TrabalhoDecisao).where(
                TrabalhoDecisao.titular == titular, TrabalhoDecisao.estado == "pendente").order_by(TrabalhoDecisao.id))]

    def avisos_pendentes(self, titular: str) -> list[dict]:
        """Avisos registrados e ainda não enviados do titular. Só leitura: o envio é outra etapa."""
        titular = _conferir(titular, _IDENTIDADE, "titular")
        with self.bancos.leitura() as s:
            return [{"id": a.id, "trabalho_id": a.trabalho_id, "tipo": a.tipo, "estado": a.estado,
                     "conteudo": a.conteudo, "criado_em": _iso(a.criado_em)}
                    for a in s.scalars(select(TrabalhoAviso).where(
                        TrabalhoAviso.titular == titular, TrabalhoAviso.estado == "pendente"
                    ).order_by(TrabalhoAviso.id))]


class _Corrida(Exception):
    """Interna: duas aprovações disputaram o mesmo número de versão."""
