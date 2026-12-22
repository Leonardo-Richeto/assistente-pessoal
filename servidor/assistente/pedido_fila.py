"""Pedido único por versão do plano. Só o conector autorizado chama a confirmação."""

from dataclasses import dataclass

from sqlalchemy import func, select, text

from .modelos import PROJETO_FILA
from .modelos import ESTADOS_FINAIS, MOTIVO_SUBSTITUIDO, PlanoVersao, Trabalho
from .trabalhos import (ConflitoIdempotencia, DadoInvalido, EstadoInvalido, Fila, PermissaoNaoAprovada,
                        VersaoAntiga, _BASE_GIT, _IDENTIDADE, _NOME, _auditar, _conferir, _inteiro,
                        _json_seguro, _permissoes, _sha, _texto_curto)

PERMITIDAS = frozenset({"ler_repositorio", "escrever_repositorio", "executar_testes"})


@dataclass(frozen=True)
class Pedido:
    titular: str
    plano: str
    versao: int
    base_git: str
    escopo: str
    permissoes: tuple[str, ...]
    projeto: str = PROJETO_FILA

    def __post_init__(self):
        _conferir(self.titular, _IDENTIDADE, "titular")
        _conferir(self.projeto, _NOME, "projeto")
        _conferir(self.plano, _NOME, "plano", 80)
        _inteiro(self.versao, "versao", 1, 2147483647)
        _conferir(self.base_git, _BASE_GIT, "base_git")
        if self.escopo != _texto_curto(self.escopo, "escopo", 800):
            raise DadoInvalido("Remova os espaços nas extremidades do escopo.")
        if set(self.permissoes) - PERMITIDAS:
            raise PermissaoNaoAprovada("Permissão fora do piloto.")
        object.__setattr__(self, "permissoes", tuple(_permissoes(self.permissoes)))
        _json_seguro(self.conteudo, "conteudo")

    @property
    def conteudo(self):
        return {"escopo": self.escopo, "ambiente": "copia_isolada", "versao": self.versao}

    @property
    def assinatura(self):
        return _sha({"titular": self.titular, "projeto": self.projeto, "plano": self.plano, "base_git": self.base_git,
                     "permissoes": list(self.permissoes), "conteudo": self.conteudo})

    @property
    def chave(self):
        return "mcp:" + _sha([self.projeto, self.titular, self.plano, self.versao])

    def _conferir(self, s, fila):
        ultimo = s.scalar(select(PlanoVersao).where(
            PlanoVersao.titular == self.titular, PlanoVersao.projeto == self.projeto, PlanoVersao.plano == self.plano
        ).order_by(PlanoVersao.versao.desc()).limit(1))
        anterior = ultimo.versao if ultimo else 0
        if self.versao == anterior:
            fila._conferir_plano(ultimo)
            t = fila._existente(s, self.titular, self.chave)
            if (ultimo.sha256 != self.assinatura or not t or t.plano_versao_id != ultimo.id
                    or t.projeto != self.projeto or t.permissoes != list(self.permissoes)):
                raise ConflitoIdempotencia("Versão já usada com outro pedido.")
            return self._resposta(t.id, ultimo.id, True)
        if self.versao != anterior + 1:
            raise VersaoAntiga("Informe a próxima versão do plano.")
        return None

    def _resposta(self, tid, pid, repetido):
        return {"id": tid, "plano_versao_id": pid, "plano": self.plano, "versao": self.versao,
                "projeto": self.projeto, "base_git": self.base_git, "permissoes": list(self.permissoes),
                "sha256": self.assinatura, "repetido": repetido,
                "confirmacao": f"Trabalho {tid} já registrado." if repetido else f"Trabalho {tid} enfileirado."}

    def previa(self, fila: Fila):
        with fila.bancos.leitura() as s:
            return self._conferir(s, fila)

    def confirmar(self, fila: Fila):
        """Só após o aceite. Revalidar versão e serializar inclusive a primeira criação."""
        with fila.bancos.escrita.begin() as s:
            if s.get_bind().dialect.name == "postgresql":
                chave = int(_sha([self.titular, self.projeto, self.plano])[:15], 16)
                s.execute(select(func.pg_advisory_xact_lock(chave)))
            else:
                s.execute(text("BEGIN IMMEDIATE"))
            existente = self._conferir(s, fila)
            if existente:
                return existente
            if self.versao > 1:
                self._suspender(s, fila)
            plano = fila._aprovar(s, self.titular, self.projeto, self.plano, self.base_git, list(self.permissoes),
                                  self.conteudo, self.assinatura)
            if plano["versao"] != self.versao:
                raise VersaoAntiga("A versão mudou durante a aprovação.")
            t = fila._solicitar(s, self.titular, self.projeto, plano["id"], self.chave, 0, [],
                                list(self.permissoes), self.base_git)
            return self._resposta(t["id"], plano["id"], t["repetido"])

    def _suspender(self, s, fila):
        anteriores = select(Trabalho).join(PlanoVersao).where(
            Trabalho.titular == self.titular, Trabalho.projeto == self.projeto,
            PlanoVersao.titular == self.titular, PlanoVersao.projeto == self.projeto,
            PlanoVersao.plano == self.plano, Trabalho.estado.not_in(ESTADOS_FINAIS)
        ).order_by(Trabalho.id).with_for_update(of=Trabalho)
        for t in s.scalars(anteriores):
            if t.estado in ("reservado", "incerto") or fila._expirou(t, fila._agora()):
                raise EstadoInvalido("Aguarde um ponto seguro ou reconcilie a reserva anterior.")
            if t.motivo == MOTIVO_SUBSTITUIDO:
                continue
            fila._invalidar_decisoes(s, t.id)
            t.estado, t.motivo = "pendente", MOTIVO_SUBSTITUIDO
            t.geracao += 1
            t.reservado_por = t.reservado_em = t.contato_em = None
            t.atualizado_em = fila._agora()
            _auditar(s, "trabalhos", t.id, "suspender", self.titular, motivo=t.motivo, geracao=t.geracao)
