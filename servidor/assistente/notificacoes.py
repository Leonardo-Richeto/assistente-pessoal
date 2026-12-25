"""Caixa de saída e resumo proativo da fila (P8). Desligada por padrão.

- Regras fixas, sem modelo: aviso de entrega ou falha (trabalho_avisos), pendência aberta, contato incerto e um resumo
  diário. Cada regra vira uma linha em `notificacoes` com chave única (deduplicação), numa transação só, com
  `ON CONFLICT DO NOTHING`: dois geradores ao mesmo tempo gravam uma linha.
- Envio direto por um canal simples, independente de IA: webhook HTTP com token ou bot do Telegram (decisão de
  2026-12-19: Telegram direto, só para o chat do titular; o bot não lê mensagens recebidas). Uma linha por transação, travada
  com SKIP LOCKED; a chave vai no cabeçalho `Idempotency-Key` para o destino descartar repetição.
- Retry limitado: até 5 tentativas, com esperas de 5, 15, 30 e 60 s; depois, `falhou`. A meta é chegar em até 60 s
  quando o canal responde: primeira tentativa no ciclo seguinte (até 10 s); com duas falhas seguidas, a terceira
  sai até 40 s depois do aviso. Três ou mais falhas passam da meta e ficam registradas em `tentativas`.
- `trabalho_avisos` não é alterado: o estado de entrega mora em `notificacoes`.
- O envio nunca toca `trabalhos`: falha do canal não relança nem muda trabalho algum (Ficha 24, "Finalizar e avisar").
- Texto montado por regra com ids, contagens e estados; nada de texto do executor (pergunta, evidência, motivo).
- Entrega "pelo menos uma vez": se o processo cair depois do 2xx e antes do commit, a linha volta e sai de novo com
  a mesma chave. A linha fica travada durante o envio (prazo de 10 s); outros despachantes pulam para a seguinte.
  Auditoria em `gerar`, `enviar` e `falhou` (adiamentos ficam só em `tentativas`/`ultimo_erro`).
- Alertas da casa (Ficha 25, alertas.py): um aviso ao abrir e um ao resolver. Resolvido antes de o primeiro sair, vai
  um só aviso com os dois momentos. O aviso de alerta que esgotou as tentativas volta à fila depois de 1 h.
- Resumo da manhã (Ficha 13, manha.py): às 06:30, um por dia e por titular (chave `manha:<titular>:<data>`). A linha
  guarda só a data; o texto é montado no envio. A partir das 12:00, ou em outro dia, não sai mais.
- Revisão da semana (Ficha 25, metas.py): domingo às 19:00, uma por semana (chave `semana:<titular>:<ano>-<semana ISO>`),
  só com meta em vigor. Mesmo esquema do resumo da manhã, até as 23:00 do domingo.
- Envio externo desligado até o titular escolher o canal (Ficha 24): sem NOTIFICACOES_CANAL, `vigiar` não sobe.
"""

import argparse
import functools
import logging
import os
import re
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Protocol
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import String, and_, cast, exists, func, literal, or_, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from . import alertas, manha, metas
from .db import Bancos
from .modelos import Alerta, Auditoria, Meta, Notificacao, Trabalho, TrabalhoAviso, TrabalhoDecisao

log = logging.getLogger("assistente.notificacoes")

TENTATIVAS_MAX = 5
ESPERAS_S = (5, 15, 30, 60)
INTERVALO_S = 10
ESPERA_ALERTA = timedelta(hours=1)  # aviso de alerta que esgotou as tentativas volta à fila depois disto
ESPERA_DO_DIA = timedelta(minutes=10)  # resumo da manhã e revisão da semana tentam de novo depois disto, até o LIMITE_ENVIO
RESUMO_HORA = 20  # resumo do dia às 20 h (America/Sao_Paulo), uma vez por dia
FUSO = ZoneInfo("America/Sao_Paulo")
FERRAMENTA = "caixa_de_saida"
AUTOR = "caixa-de-saida"


class ErroEnvio(Exception):
    """O canal não confirmou a entrega."""


class Canal(Protocol):
    def enviar(self, chave: str, titulo: str, texto: str) -> None: ...


class CanalWebhook:
    """POST JSON {chave, titulo, texto} com `Authorization: Bearer` e `Idempotency-Key`. 2xx = entregue."""

    def __init__(self, url: str, token: str, prazo_s: float = 10):
        import httpx2
        partes = urlsplit(url)
        local = partes.scheme == "http" and partes.hostname in ("127.0.0.1", "localhost", "::1")
        if not (partes.scheme == "https" and partes.hostname) and not local or partes.username or partes.password:
            raise SystemExit("NOTIFICACOES_URL precisa de https (ou endereço local para teste), sem credencial.")
        self._url, self._token = url, token
        self._http = httpx2.Client(timeout=prazo_s, follow_redirects=False)

    def enviar(self, chave: str, titulo: str, texto: str) -> None:
        import httpx2
        try:
            r = self._http.post(self._url, json={"chave": chave, "titulo": titulo, "texto": texto},
                                headers={"Authorization": f"Bearer {self._token}", "Idempotency-Key": chave})
        except httpx2.HTTPError as e:
            raise ErroEnvio(type(e).__name__) from None
        if not 200 <= r.status_code < 300:
            raise ErroEnvio(f"HTTP {r.status_code}")


class CanalTelegram:
    """sendMessage do Bot API para um chat fixo. 200 com `ok: true` = entregue.

    O Telegram não aceita chave de idempotência: a entrega continua "pelo menos uma vez" e a chave vai no fim do
    texto, para o titular reconhecer repetição. O token do bot vai na URL; por isso o log de pedidos do httpx2
    sobe para WARNING e nenhum erro carrega a URL.
    """

    API = "https://api.telegram.org"

    def __init__(self, token: str, chat: str, prazo_s: float = 10, api: str = API):
        import httpx2
        if not re.fullmatch(r"\d{5,}:[A-Za-z0-9_-]{30,}", token or ""):
            raise SystemExit("NOTIFICACOES_TOKEN não tem o formato de token de bot do Telegram.")
        if not re.fullmatch(r"-?\d{1,20}", chat or ""):
            raise SystemExit("NOTIFICACOES_CHAT precisa ser o id numérico do chat do titular.")
        partes = urlsplit(api)
        local = partes.scheme == "http" and partes.hostname in ("127.0.0.1", "localhost", "::1")
        if api != self.API and not local:
            raise SystemExit("A API do Telegram só pode ser trocada por endereço local (teste).")
        logging.getLogger("httpx2").setLevel(logging.WARNING)
        self._api, self._token, self._chat = api.rstrip("/"), token, int(chat)
        self._http = httpx2.Client(timeout=prazo_s, follow_redirects=False)

    def _chamar(self, metodo: str, corpo: dict) -> dict:
        import httpx2
        try:
            r = self._http.post(f"{self._api}/bot{self._token}/{metodo}", json=corpo)
        except httpx2.HTTPError as e:
            raise ErroEnvio(type(e).__name__) from None
        if not 200 <= r.status_code < 300:
            raise ErroEnvio(f"HTTP {r.status_code}")
        try:
            dados = r.json()
        except ValueError:
            raise ErroEnvio("resposta sem JSON") from None
        if not isinstance(dados, dict) or dados.get("ok") is not True:
            raise ErroEnvio("Telegram recusou")
        return dados

    def enviar(self, chave: str, titulo: str, texto: str) -> None:
        self._chamar("sendMessage", {"chat_id": self._chat, "text": f"{titulo}\n\n{texto}\n\n[{chave}]",
                                     "link_preview_options": {"is_disabled": True}})


def descobrir_chats(token: str, api: str = CanalTelegram.API) -> list[dict]:
    """Chats privados que mandaram mensagem ao bot (getUpdates). Uso único, para achar o NOTIFICACOES_CHAT."""
    canal = CanalTelegram(token, "0", api=api)
    vistos: dict[int, dict] = {}
    for u in canal._chamar("getUpdates", {"allowed_updates": ["message"]}).get("result", []):
        chat = (u.get("message") or {}).get("chat") or {}
        if chat.get("type") == "private" and isinstance(chat.get("id"), int):
            vistos[chat["id"]] = {"chat": chat["id"], "nome": str(chat.get("first_name", ""))[:40]}
    return list(vistos.values())


def _utc(momento: datetime | None) -> datetime | None:
    if momento is None:
        return None
    return momento if momento.tzinfo else momento.replace(tzinfo=timezone.utc)


def montar(n: Notificacao) -> tuple[str, str]:
    """Texto por regra, só com ids, contagens e estados."""
    c = n.conteudo or {}
    tid = n.trabalho_id
    if n.tipo == "entrega":
        return (f"Trabalho {tid} entregue",
                f"O trabalho {tid} ({c.get('projeto')}) foi concluído com {c.get('evidencias', 0)} evidência(s). "
                "Confira em consultar_entrega.")
    if n.tipo == "falha":
        return f"Trabalho {tid} falhou", f"O trabalho {tid} terminou com falha. Veja o motivo em consultar_entrega."
    if n.tipo == "pendencia":
        return (f"Pendência no trabalho {tid}",
                f"O trabalho {tid} espera sua resposta (pendência {c.get('decisao_id')}). Use consultar_pendencias.")
    if n.tipo == "incerto":
        return (f"Contato incerto no trabalho {tid}",
                f"O executor do trabalho {tid} está sem contato desde a geração {c.get('geracao')}. "
                "Nada foi liberado sozinho.")
    partes = ", ".join(f"{c.get(k, 0)} {rotulo}" for k, rotulo in (
        ("concluidos", "concluído(s)"), ("falhas", "falha(s)"), ("pendencias", "pendência(s)"),
        ("incertos", "incerto(s)"), ("em_execucao", "em execução"), ("na_fila", "na fila")))
    return f"Resumo da fila em {c.get('data')}", f"Hoje: {partes}."


def _inserir(s: Session, linhas: list[dict]) -> list[int]:
    """Grava as notificações que ainda não existem (pela chave) e devolve os ids das novas."""
    inserir = postgresql.insert if s.get_bind().dialect.name == "postgresql" else sqlite.insert
    comando = inserir(Notificacao.__table__).values(linhas).on_conflict_do_nothing(
        index_elements=["chave"]).returning(Notificacao.__table__.c.id)
    return list(s.execute(comando).scalars())


class CaixaDeSaida:
    def __init__(self, bancos: Bancos, titular: str, agora: Callable[[], datetime] | None = None,
                 fuso: ZoneInfo = FUSO, resumo_hora: int = RESUMO_HORA,
                 resumo_manha: Callable[[datetime], tuple[str, str]] | None = None,
                 resumo_semana: Callable[[datetime], tuple[str, str] | None] | None = None):
        # Montam (título, texto) na hora do envio; None aqui não gera o aviso. Só saem no próprio dia, até o limite.
        self.resumo_manha, self.resumo_semana = resumo_manha, resumo_semana
        self._do_dia = {"manha": (resumo_manha, manha.LIMITE_ENVIO), "semana": (resumo_semana, metas.LIMITE_ENVIO)}
        self.bancos, self.titular, self.fuso, self.resumo_hora = bancos, titular, fuso, resumo_hora
        self._agora = agora or (lambda: datetime.now(timezone.utc))

    # -- regras --------------------------------------------------------

    def gerar(self) -> int:
        """Aplica as regras numa transação. Devolve quantas notificações novas entraram (repetidas não contam)."""
        agora = self._agora()
        with self.bancos.escrita.begin() as s:
            self._reenfileirar_alertas(s, agora)
            linhas = list(self._regras(s, agora))
            if not linhas:
                return 0
            novas = _inserir(s, linhas)
            for nid in novas:
                s.add(Auditoria(ferramenta=FERRAMENTA, tabela="notificacoes", registro_id=nid, acao="gerar",
                                dados={}, autor=AUTOR))
            return len(novas)

    def _regras(self, s: Session, agora: datetime):
        base = dict(titular=self.titular, estado="pendente", tentativas=0, proxima_em=agora, criado_em=agora)
        def sem_linha(prefixo: str, coluna, sufixo: str = ""):
            # Só o que ainda não virou notificação: o custo não cresce com o histórico.
            return ~exists().where(Notificacao.chave == literal(prefixo) + cast(coluna, String) + literal(sufixo))
        avisos = select(TrabalhoAviso).where(TrabalhoAviso.titular == self.titular,
                                             sem_linha("aviso:", TrabalhoAviso.id))
        for a in s.scalars(avisos):
            yield {**base, "chave": f"aviso:{a.id}", "tipo": a.tipo, "trabalho_id": a.trabalho_id,
                   "conteudo": {"aviso_id": a.id, "projeto": (a.conteudo or {}).get("projeto"),
                                "evidencias": (a.conteudo or {}).get("evidencias", 0)}}
        abertas = select(TrabalhoDecisao).join(Trabalho, Trabalho.id == TrabalhoDecisao.trabalho_id).where(
            TrabalhoDecisao.titular == self.titular, TrabalhoDecisao.estado == "pendente",
            TrabalhoDecisao.geracao == Trabalho.geracao, sem_linha("pendencia:", TrabalhoDecisao.id))
        for d in s.scalars(abertas):
            yield {**base, "chave": f"pendencia:{d.id}", "tipo": "pendencia", "trabalho_id": d.trabalho_id,
                   "conteudo": {"decisao_id": d.id, "geracao": d.geracao}}
        for t in s.scalars(select(Trabalho).where(Trabalho.titular == self.titular, Trabalho.estado == "incerto")):
            yield {**base, "chave": f"incerto:{t.id}:{t.geracao}", "tipo": "incerto", "trabalho_id": t.id,
                   "conteudo": {"geracao": t.geracao}}
        for a in s.scalars(select(Alerta).where(Alerta.resolvido_em.is_(None),
                                                sem_linha("alerta:", Alerta.id, ":aberto")).order_by(Alerta.id)):
            yield self._linha_do_alerta(base, a, "aberto")
        # Com o aviso de abertura ainda por sair, ele mesmo conta que o alerta já se resolveu (_enviar_uma).
        abertura_na_fila = exists().where(self._e_do_alerta("aberto"), Notificacao.estado == "pendente")
        for a in s.scalars(select(Alerta).where(Alerta.resolvido_em.is_not(None), ~abertura_na_fila,
                                                sem_linha("alerta:", Alerta.id, ":resolvido")).order_by(Alerta.id)):
            yield self._linha_do_alerta(base, a, "resolvido")
        local = agora.astimezone(self.fuso)
        if self.resumo_manha and manha.HORARIO <= local.time() < manha.LIMITE_ENVIO:
            dia = local.date().isoformat()
            yield {**base, "chave": f"manha:{self.titular}:{dia}", "tipo": "manha", "trabalho_id": None,
                   "conteudo": {"data": dia}}
        if (self.resumo_semana and local.weekday() == metas.DOMINGO
                and metas.HORARIO <= local.time() < metas.LIMITE_ENVIO
                and s.scalar(select(Meta.id).where(Meta.desfeito.is_(False)).limit(1)) is not None):
            ano, semana, _ = local.isocalendar()
            yield {**base, "chave": f"semana:{self.titular}:{ano}-{semana:02d}", "tipo": "semana", "trabalho_id": None,
                   "conteudo": {"data": local.date().isoformat()}}
        if local.hour >= self.resumo_hora:
            # titular tem até 80 caracteres: a chave inteira cabe nos 120 da coluna, sem cortar (sem colisão)
            yield {**base, "chave": f"resumo:{self.titular}:{local.date().isoformat()}", "tipo": "resumo",
                   "trabalho_id": None, "conteudo": self._resumo(s, local)}

    @staticmethod
    def _e_do_alerta(momento: str):
        return Notificacao.chave == literal("alerta:") + cast(Alerta.id, String) + literal(f":{momento}")

    @staticmethod
    def _linha_do_alerta(base: dict, a: Alerta, momento: str) -> dict:
        return {**base, "chave": f"alerta:{a.id}:{momento}", "tipo": "alerta", "trabalho_id": None,
                "conteudo": {"alerta_id": a.id, "momento": momento}}

    def _reenfileirar_alertas(self, s: Session, agora: datetime) -> None:
        """Canal fora do ar não perde o alerta: o aviso que esgotou as tentativas volta depois de 1 h (`proxima_em`,
        gravado na falha). O de abertura só volta com o alerta aberto; depois, o de resolução conta os dois momentos."""
        volta = exists().where(or_(and_(self._e_do_alerta("aberto"), Alerta.resolvido_em.is_(None)),
                                   self._e_do_alerta("resolvido")))
        for n in s.scalars(select(Notificacao).where(
                Notificacao.titular == self.titular, Notificacao.tipo == "alerta", Notificacao.estado == "falhou",
                Notificacao.proxima_em <= agora, volta).with_for_update(skip_locked=True)):
            n.estado = "pendente"
            s.add(Auditoria(ferramenta=FERRAMENTA, tabela="notificacoes", registro_id=n.id, acao="reenfileirar",
                            dados={"tentativas": n.tentativas}, autor=AUTOR))

    def _montar_alerta(self, s: Session, n: Notificacao) -> tuple[str, str, bool]:
        """Título, texto e se este aviso de abertura já conta que o alerta se resolveu."""
        a = s.get_one(Alerta, n.conteudo["alerta_id"])
        if n.conteudo["momento"] == "aberto":
            return *alertas.montar(a), a.resolvido_em is not None
        abertura = s.scalar(select(Notificacao.estado).where(Notificacao.chave == f"alerta:{a.id}:aberto"))
        return *alertas.montar(a, avisado=abertura == "enviada"), False

    def _resumo(self, s: Session, local: datetime) -> dict:
        inicio = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)

        def conta(*condicoes):
            return s.scalar(select(func.count(Trabalho.id)).where(Trabalho.titular == self.titular, *condicoes))
        return {"data": local.date().isoformat(),
                "concluidos": conta(Trabalho.estado == "concluido", Trabalho.encerrado_em >= inicio),
                "falhas": conta(Trabalho.estado == "falhou", Trabalho.encerrado_em >= inicio),
                "pendencias": s.scalar(select(func.count(TrabalhoDecisao.id)).join(
                    Trabalho, Trabalho.id == TrabalhoDecisao.trabalho_id).where(
                    TrabalhoDecisao.titular == self.titular, TrabalhoDecisao.estado == "pendente",
                    TrabalhoDecisao.geracao == Trabalho.geracao)),
                "incertos": conta(Trabalho.estado == "incerto"),
                "em_execucao": conta(Trabalho.estado.in_(("reservado", "aguardando_decisao"))),
                "na_fila": conta(Trabalho.estado == "pendente")}

    # -- envio ---------------------------------------------------------

    def enviar(self, canal: Canal, limite: int = 20) -> dict:
        """Envia até `limite` notificações vencidas, uma por transação. Nunca toca `trabalhos`."""
        resultado = {"enviadas": 0, "adiadas": 0, "falharam": 0}
        for _ in range(limite):
            desfecho = self._enviar_uma(canal)
            if desfecho is None:
                break
            resultado[desfecho] += 1
        return resultado

    def _enviar_uma(self, canal: Canal) -> str | None:
        agora = self._agora()
        with self.bancos.escrita.begin() as s:
            n = s.scalars(select(Notificacao).where(
                Notificacao.titular == self.titular, Notificacao.estado == "pendente",
                Notificacao.proxima_em <= agora).order_by(Notificacao.proxima_em, Notificacao.id)
                .limit(1).with_for_update(skip_locked=True)).first()
            if n is None:
                return None
            resolvido_junto = False
            if n.tipo in self._do_dia:
                resumo, limite = self._do_dia[n.tipo]
                local = agora.astimezone(self.fuso)
                no_horario = resumo and n.conteudo["data"] == local.date().isoformat() and local.time() < limite
                montado = resumo(agora) if no_horario else None
                if montado is None:  # sem texto no horário: as metas foram desfeitas depois de o aviso entrar na fila
                    n.estado, n.ultimo_erro = "falhou", "sem meta em vigor" if no_horario else "fora do horário"
                    s.add(Auditoria(ferramenta=FERRAMENTA, tabela="notificacoes", registro_id=n.id, acao="falhou",
                                    dados={"tentativas": n.tentativas, "erro": n.ultimo_erro}, autor=AUTOR))
                    return "falharam"
                titulo, texto = montado
            elif n.tipo == "alerta":
                titulo, texto, resolvido_junto = self._montar_alerta(s, n)
            else:
                titulo, texto = montar(n)
            n.tentativas += 1
            try:
                canal.enviar(n.chave, titulo, texto)
            except Exception as erro:  # noqa: BLE001 - qualquer falha do canal só adia; nunca derruba o laço
                n.ultimo_erro = (str(erro) if isinstance(erro, ErroEnvio) else type(erro).__name__)[:120]
                # Aviso de alerta que voltou à fila ganha outra série de tentativas; o total em `tentativas` não desce.
                na_serie = (n.tentativas - 1) % TENTATIVAS_MAX + 1
                if na_serie == TENTATIVAS_MAX and n.tipo in self._do_dia:  # tenta de novo até o limite do dia
                    n.proxima_em = agora + ESPERA_DO_DIA
                    return "adiadas"
                if na_serie == TENTATIVAS_MAX:
                    n.estado = "falhou"
                    if n.tipo == "alerta":
                        n.proxima_em = agora + ESPERA_ALERTA
                    s.add(Auditoria(ferramenta=FERRAMENTA, tabela="notificacoes", registro_id=n.id, acao="falhou",
                                    dados={"tentativas": n.tentativas, "erro": n.ultimo_erro}, autor=AUTOR))
                    return "falharam"
                n.proxima_em = agora + timedelta(seconds=ESPERAS_S[na_serie - 1])
                return "adiadas"
            n.estado, n.enviada_em, n.ultimo_erro = "enviada", agora, None
            s.add(Auditoria(ferramenta=FERRAMENTA, tabela="notificacoes", registro_id=n.id, acao="enviar",
                            dados={"tentativas": n.tentativas}, autor=AUTOR))
            if resolvido_junto:  # o dono já soube dos dois momentos: a linha `resolvido` nasce enviada
                _inserir(s, [dict(titular=self.titular, chave=f"alerta:{n.conteudo['alerta_id']}:resolvido",
                                  tipo="alerta", conteudo={**n.conteudo, "momento": "resolvido"}, estado="enviada",
                                  tentativas=0, criado_em=agora, proxima_em=agora, enviada_em=agora)])
            return "enviadas"

    def ciclo(self, canal: Canal) -> dict:
        return {"novas": self.gerar(), **self.enviar(canal)}

    def vigiar(self, canal: Canal, intervalo_s: float = INTERVALO_S, parar: Callable[[], bool] = lambda: False,
               dormir: Callable[[float], None] = time.sleep) -> None:
        while not parar():
            try:
                self.ciclo(canal)
            except Exception:  # noqa: BLE001 - banco fora do ar: tenta no próximo ciclo
                log.exception("caixa de saída: ciclo falhou")
            dormir(intervalo_s)


def _canal_do_ambiente() -> Canal:
    tipo = os.environ.get("NOTIFICACOES_CANAL", "")
    if tipo == "webhook":
        return CanalWebhook(os.environ["NOTIFICACOES_URL"], os.environ["NOTIFICACOES_TOKEN"])
    if tipo == "telegram":
        return CanalTelegram(os.environ.get("NOTIFICACOES_TOKEN", ""), os.environ.get("NOTIFICACOES_CHAT", ""))
    raise SystemExit("Envio externo desligado (NOTIFICACOES_CANAL vazio): os avisos ficam só no banco.")


def main(argv=None) -> int:  # pragma: no cover - serviço
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    analisador = argparse.ArgumentParser(prog="python -m assistente.notificacoes")
    analisador.add_argument("comando", choices=["vigiar", "testar", "descobrir-chat"])
    comando = analisador.parse_args(argv).comando
    if comando == "descobrir-chat":
        for c in descobrir_chats(os.environ.get("NOTIFICACOES_TOKEN", "")):
            print(f"chat {c['chat']} ({c['nome']})")
        return 0
    canal = _canal_do_ambiente()
    if comando == "testar":
        canal.enviar(f"teste:{datetime.now(FUSO):%Y%m%d%H%M%S}", "Teste do canal de avisos",
                     "Se esta mensagem chegou, o canal da fila funciona. Nada foi enfileirado.")
        print("enviado")
        return 0
    titular = os.environ.get("FILA_TITULAR", "").strip().lower()
    if not titular:
        raise SystemExit("Falta FILA_TITULAR.")
    bancos = Bancos.de_urls(os.environ["DATABASE_URL_LEITURA"], os.environ["DATABASE_URL_ESCRITA"])
    resumo = functools.partial(manha.montar, bancos, titular, os.environ.get("VAULT_PATH", ""))
    CaixaDeSaida(bancos, titular, resumo_manha=resumo,
                 resumo_semana=functools.partial(metas.montar, bancos)).vigiar(canal)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
