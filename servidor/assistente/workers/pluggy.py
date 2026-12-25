"""Worker do Pluggy (Ficha 10): lê as transações do banco pelo Meu Pluggy e grava os gastos.

    python -m assistente.workers.pluggy              # uma sincronização, gravando no banco
    python -m assistente.workers.pluggy --simular    # só mostra o que gravaria; não abre o banco

Lê `PLUGGY_CLIENT_ID`, `PLUGGY_CLIENT_SECRET` e `PLUGGY_ITEM_IDS` do ambiente (ou do `.env`). O que vem do Pluggy
é dado, nunca instrução. Não guarda CPF, número de conta nem o pacote bruto (regra 12).
"""

import argparse
import hashlib
import json
import logging
import re
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Callable, Iterator
from zoneinfo import ZoneInfo

import httpx2
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy import select

from ..alertas import conferir_itens
from ..db import Bancos
from ..modelos import Auditoria, Gasto, Sincronizacao
from ..segredos import achar_segredo

log = logging.getLogger("assistente.workers.pluggy")

WORKER = "pluggy"
AUTOR = "worker:pluggy"
URL_PLUGGY = "https://api.pluggy.ai"
DIAS_HISTORICO = 365  # primeira sincronização (regra 9)
DIAS_RELEITURA = 50  # sincronizações seguintes: uma fatura inteira e folga (regra 10, mudada em 2026-12-05)
# Pendente que não confirma em 45 dias é desfeito (regra 5). Menor que a releitura: a confirmação tardia ainda é lida
# e reativa o pendente que o worker desfez.
DIAS_PENDENTE = 45
MOTIVO_PENDENTE_VENCIDO = "pendente não confirmou no banco em 45 dias"
PREFIXO_PENDENTE = "pluggy-pendente:"
DIAS_DUPLICATA = 3  # gasto manual com o mesmo valor até 3 dias antes ou depois (regra 14)
DIAS_PARCELA_ATRASADA = 40  # parcela prevista que não chega até 40 dias depois da data é desfeita (regra 6)
TAMANHO_DESCRICAO = 200
TAMANHO_ERRO = 300
ESPERAS_5XX = (2, 5, 15)  # segundos entre as tentativas quando o Pluggy responde 5xx ou 429
DESCRICAO_RETIDA = "descrição retida (parecia senha ou chave)"


class ConfigPluggy(BaseSettings):
    # O .env da raiz do repo vale no Mac (rodando de servidor/); no container, as variáveis vêm do compose.
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

    pluggy_client_id: str = ""
    pluggy_client_secret: str = ""
    pluggy_item_ids: Annotated[list[str], NoDecode] = Field(default_factory=list)
    pluggy_url: str = URL_PLUGGY
    # Nome que vai na forma de pagamento ("pix Nubank"); o item do Meu Pluggy não diz o banco de um jeito estável.
    pluggy_nome_banco: str = "Nubank"
    database_url_escrita: str = ""
    fuso: str = "America/Sao_Paulo"

    @field_validator("pluggy_item_ids", mode="before")
    @classmethod
    def _separar(cls, v):
        if isinstance(v, str):
            return [x.strip() for x in v.split(",") if x.strip()]
        return v

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.fuso)

    def conferir(self) -> None:
        faltando = [n for n, v in (("PLUGGY_CLIENT_ID", self.pluggy_client_id),
                                   ("PLUGGY_CLIENT_SECRET", self.pluggy_client_secret),
                                   ("PLUGGY_ITEM_IDS", self.pluggy_item_ids)) if not v]
        if faltando:
            raise ErroPluggy(f"faltam no .env: {', '.join(faltando)} (docs/PLUGGY.md)")


class ErroPluggy(Exception):
    """Falha que vai para `sincronizacoes.erro`: texto curto, sem segredo nem dado do banco."""


# ---------------- Cliente da API ----------------


class ClientePluggy:
    """Só leitura: /auth, /items, /accounts, /categories e /v2/transactions."""

    def __init__(self, client_id: str, client_secret: str, url: str = URL_PLUGGY,
                 transporte: httpx2.BaseTransport | None = None):
        self._credenciais = {"clientId": client_id, "clientSecret": client_secret}
        self._http = httpx2.Client(base_url=url, timeout=30, transport=transporte)
        self._chave: str | None = None
        self._dormir = time.sleep

    def _entrar(self) -> None:
        try:
            r = self._http.post("/auth", json=self._credenciais)
        except httpx2.HTTPError as e:
            raise ErroPluggy(f"Pluggy fora do ar em /auth ({type(e).__name__})") from None
        if r.status_code != 200:
            raise ErroPluggy(f"Pluggy respondeu {r.status_code} em /auth: confira as chaves no .env")
        self._chave = r.json()["apiKey"]

    def _get(self, caminho: str, params: dict | None = None) -> dict:
        reentrou = False
        for espera in (*ESPERAS_5XX, None):
            if self._chave is None:
                self._entrar()
            try:
                r = self._http.get(caminho, params=params, headers={"X-API-KEY": self._chave})
            except httpx2.TransportError as e:
                if espera is None:
                    raise ErroPluggy(f"Pluggy fora do ar em {_rota(caminho)} ({type(e).__name__})") from None
                self._dormir(espera)
                continue
            if r.status_code in (401, 403) and not reentrou:  # a apiKey vale 2 horas
                self._chave, reentrou = None, True
                continue
            if r.status_code in (429, 500, 502, 503, 504) and espera is not None:  # o Pluggy dá 504 de vez em quando
                self._dormir(espera)
                continue
            if r.status_code != 200:
                raise ErroPluggy(f"Pluggy respondeu {r.status_code} em {_rota(caminho)}")
            return r.json()
        raise ErroPluggy(f"Pluggy não respondeu em {_rota(caminho)}")

    def item(self, item_id: str) -> dict:
        return self._get(f"/items/{item_id}")

    def itens(self) -> list[dict]:
        """GET /v2/items: a Pluggy deixa este desligado por padrão (opt-in por time); aí responde erro."""
        caminho, params, itens = "/v2/items", None, []
        while True:
            pagina = self._get(caminho, params)
            itens += pagina.get("results", [])
            proximo = pagina.get("next")
            if not (isinstance(proximo, str) and proximo.startswith("?")):
                return itens
            caminho = "/v2/items" + proximo

    def contas(self, item_id: str) -> list[dict]:
        return self._get("/accounts", {"itemId": item_id}).get("results", [])

    def categorias(self) -> list[dict]:
        return self._get("/categories").get("results", [])

    def transacoes(self, conta_id: str, desde: date, ate: date) -> Iterator[dict]:
        caminho, params = "/v2/transactions", {"accountId": conta_id, "dateFrom": desde.isoformat(),
                                                "dateTo": ate.isoformat()}
        while True:
            pagina = self._get(caminho, params)
            yield from pagina.get("results", [])
            proximo = pagina.get("next")
            if not proximo:
                return
            # `next` é a query pronta da página seguinte (docs da Pluggy: anexar ao caminho como veio).
            if not isinstance(proximo, str) or not proximo.startswith("?"):
                raise ErroPluggy("Pluggy devolveu um 'next' estranho em /v2/transactions")
            caminho, params = "/v2/transactions" + proximo, None

    def fechar(self) -> None:
        self._http.close()


def _rota(caminho: str) -> str:
    """Só o começo do caminho: id de item ou conta não vai para o log nem para o banco."""
    return "/" + caminho.strip("/").split("/")[0].split("?")[0]


# ---------------- Regras da Ficha 10 ----------------


def _normal(texto: str | None) -> str:
    texto = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return " ".join(texto.lower().split())


# A categoria do Pluggy vem em `categoryId`, um código hierárquico (GET /categories, conferido em 2026-10-26):
# "19050001" = Transporte > Serviços automotivos > Postos de gasolina. Vale o prefixo mais longo da tabela.
# Fica de fora (regra 4):
_FORA_PREFIXO = (("04", "entre contas próprias"), ("0510", "pagamento de fatura"), ("03", "investimento"),
                 ("0601", "saldo bloqueado"))
# Categoria sugerida (regra 7); o que não casa vai para "outros" (impostos, taxas, empréstimos, seguros, doações).
_CATEGORIA_PREFIXO = (
    ("19050001", "combustível"), ("10", "alimentação"), ("11", "alimentação"), ("19", "transporte"),
    ("18", "saúde"), ("0703", "saúde"), ("2003", "saúde"), ("17", "casa"), ("0701", "casa"), ("2002", "casa"),
    ("0901", "lazer"), ("09", "assinaturas"), ("0702", "educação"), ("0806", "educação"), ("21", "lazer"),
    ("12", "lazer"), ("14", "lazer"), ("0704", "lazer"), ("08", "compras"), ("05", "transferência"),
)
# Sem `categoryId`: pela descrição da categoria e da transação.
_FORA_DESCRICAO = ((re.compile(r"\bpagamento (de |da )?(fatura|cartao)\b|\bcredit card payment\b"), "pagamento de fatura"),
                   (re.compile(r"\bsame person\b|\bmesma titularidade\b"), "entre contas próprias"),
                   (re.compile(r"\b(aplicacao|resgate)\b|\bcaixinha\b|\brdb\b|\binvest"), "investimento"))
_CATEGORIA_DESCRICAO = (
    ("combustível", ("gas station", "posto")), ("alimentação", ("grocer", "food", "eating", "supermercado")),
    ("transporte", ("transport", "taxi", "parking", "toll")), ("saúde", ("health", "pharmac", "farmacia")),
    ("casa", ("housing", "rent", "utilit")), ("assinaturas", ("streaming", "digital service")),
    ("educação", ("education",)), ("lazer", ("leisure", "travel", "ticket")), ("compras", ("shopping",)),
    ("transferência", ("transfer", "pix")),
)
CATEGORIA_PADRAO = "outros"
# "Shopping" sem subcategoria não diz o que é: o Nubank real manda assim muita compra no débito em padaria e mercado, e
# a mesma loja no crédito vem "Groceries" (2026-10-30). Aí vale a mesma loja no histórico e, sem ela, o nome da loja.
_SHOPPING_GENERICO = "08000000"
_CATEGORIA_NOME_DA_LOJA = (
    ("alimentação", re.compile(r"padari|panif|supermerc|\bmercado\b(?!\s*(\*|livre|pago))|acougue|hortifruti|sacolao"
                               r"|emporio|atacadao|atacadista|restaurante|restau$|\brest\b|gastronom"
                               r"|lanchonete|lancheria|lanchet|\blanches?\b|burger|hamburg|pizzari|sorvete|lamen|churrasc|confeitari|doceri|\bdoces?\b")),
    ("combustível", re.compile(r"\bposto\b")),
    ("transporte", re.compile(r"estaciona|\bgaragem\b|\bparking\b")),
    ("saúde", re.compile(r"farmac|drogari")),
)
# Marketplace e intermediário de pagamento: o nome é o deles, e cada compra lá é uma coisa.
_MARKETPLACE = re.compile(r"mercado\s*livre|mercado\s*\*|mercado\s*pago|pagseguro|picpay|paypal|amazon|amzn|shopee")
_SEM_HISTORICO = ("compras", CATEGORIA_PADRAO)  # o que a sugestão antiga dava às lojas de "Shopping" genérico
_SUFIXO_EMPRESA = re.compile(r"\b(ltda|me|eireli|epp|sa)\b")
_LETRAS_MESMA_LOJA = 8  # o banco corta o nome (22 letras no débito): casa pelo começo, se sobrar o bastante
# Regra pelo nome (regra 7): vale antes da tradução do Pluggy. "Salão de festas" e estética de carro ou de dente não são
# serviço pessoal.
_CATEGORIA_REGRA_NOME = (
    ("impostos e taxas", re.compile(r"\biof\b")),
    ("cuidados pessoais", re.compile(r"barbearia|\bbarbeiro\b|\bbarber(\b|shop)|cabele?ireir|manicure"
                                     r"|\bsalao\b(?! d[eo]s? (festa|evento|jogos|automove))"
                                     r"|(?<!odonto )(?<!dental )\bestetica\b(?! (auto|car|veic|dent|odont))")),
)
# Descrição que não diz quem recebeu: seria a mesma "loja" para pagamentos sem relação nenhuma.
_SEM_NOME = re.compile(r"(transferencia( (enviada|recebida))?( (pelo |por |via )?pix)?|pix( enviado)?|ted( enviada)?"
                       r"|pagamento( de boleto)?( efetuado)?|boleto|debito automatico|compra( no (debito|credito))?"
                       r"|compra parcelada|sem descricao)")
CATEGORIAS = (tuple(dict.fromkeys(c for _, c in _CATEGORIA_PREFIXO))
              + tuple(c for c, _ in _CATEGORIA_REGRA_NOME) + (CATEGORIA_PADRAO,))


def _pelo_prefixo(codigo: str, tabela: tuple[tuple[str, str], ...]) -> str | None:
    achados = [(len(p), valor) for p, valor in tabela if codigo.startswith(p)]
    return max(achados)[1] if achados else None

_PARCELA_NA_DESCRICAO = re.compile(r"\s*[-–]?\s*(parcela\s*)?\(?\d{1,2}\s*/\s*\d{1,2}\)?\s*$", re.IGNORECASE)
_CONTROLE = re.compile(r"[\x00-\x1f\x7f]")


@dataclass
class GastoNovo:
    id_externo: str
    data: date
    valor: Decimal
    descricao: str
    categoria: str
    forma_pagamento: str
    # Só a parcela que veio do banco (ou a transação comum) pode ser conferida e virar duplicata; a projetada não.
    real: bool = True
    # O Pluggy disse só "Shopping": a categoria da mesma loja no histórico ganha da sugestão (regra 7).
    generica: bool = False
    # Ainda `PENDING` no banco (cartão até a fatura fechar): entra já e é confirmado depois (regra 5).
    pendente: bool = False
    # Só na parcela: data e valor total da compra, para achar o pendente de valor cheio que virou parcelas.
    compra: date | None = None
    total_compra: Decimal | None = None


def motivo_fora(conta: dict, t: dict) -> str | None:
    """Por que a transação não vira gasto (regras 3 e 4), ou None se vira. Qualquer status entra (regra 5)."""
    if t.get("type") != "DEBIT":
        return "entrada"
    codigo = str(t.get("categoryId") or "")
    if codigo and (motivo := _pelo_prefixo(codigo, _FORA_PREFIXO)):
        return motivo
    texto = f"{_normal(t.get('category'))} | {_normal(t.get('description'))}"
    for padrao, motivo in _FORA_DESCRICAO:
        if padrao.search(texto):
            return motivo
    pagamento = t.get("paymentData") or {}
    pagador = ((pagamento.get("payer") or {}).get("documentNumber") or {}).get("value")
    recebedor = ((pagamento.get("receiver") or {}).get("documentNumber") or {}).get("value")
    if pagador and recebedor and _so_digitos(pagador) == _so_digitos(recebedor):
        return "entre contas próprias"
    if conta.get("type") == "BANK" and conta.get("subtype") not in (None, "CHECKING_ACCOUNT"):
        return "conta que não é corrente"
    return None


def _so_digitos(texto: str) -> str:
    return re.sub(r"\D", "", texto)


def _parte_da_loja(descricao: str) -> str:
    descricao = descricao.split(" · ")[0]  # tira a mensagem do Pix
    descricao = descricao.split("|", 1)[-1]  # "Compra no débito|PADARIA X"
    return _PARCELA_NA_DESCRICAO.sub("", descricao)


def nome_da_loja(descricao: str) -> str:
    """Chave da loja: "PANIF X LTDA" no débito e "Panif X" no crédito dão a mesma."""
    texto = re.sub(r"[^a-z0-9]+", " ", _normal(_parte_da_loja(descricao)))
    return _SUFIXO_EMPRESA.sub(" ", texto).replace(" ", "")


def mesma_loja(a: str, b: str) -> bool:
    curto, longo = sorted((a, b), key=len)
    return bool(curto) and (curto == longo or (len(curto) >= _LETRAS_MESMA_LOJA and longo.startswith(curto)))


def loja_identificada(descricao: str) -> str | None:
    """O nome da loja ou do recebedor, ou None quando não dá para saber quem é: marketplace, intermediário, descrição
    genérica ou retida. Só o que tem nome herda a correção do dono e entra na conferência em lote."""
    nome = _parte_da_loja(descricao).strip()
    normal = _normal(nome)
    if descricao == DESCRICAO_RETIDA or _MARKETPLACE.match(normal) or _SEM_NOME.fullmatch(normal):
        return None
    return nome if nome_da_loja(descricao) else None


def _pela_regra_do_nome(descricao: str) -> str | None:
    texto = _normal(_parte_da_loja(descricao))
    return next((categoria for categoria, padrao in _CATEGORIA_REGRA_NOME if padrao.search(texto)), None)


def _pelo_nome_da_loja(descricao: str) -> str | None:
    texto = _normal(_parte_da_loja(descricao))
    return next((categoria for categoria, padrao in _CATEGORIA_NOME_DA_LOJA if padrao.search(texto)), None)


def categoria_sugerida(t: dict) -> str:
    codigo = str(t.get("categoryId") or "")
    if regra := _pela_regra_do_nome(t.get("description") or ""):
        return regra
    if codigo == _SHOPPING_GENERICO:
        return _pelo_nome_da_loja(t.get("description") or "") or "compras"
    if codigo:
        return _pelo_prefixo(codigo, _CATEGORIA_PREFIXO) or CATEGORIA_PADRAO
    texto = _normal(t.get("category"))
    for categoria, chaves in _CATEGORIA_DESCRICAO:
        if any(chave in texto for chave in chaves):
            return categoria
    return CATEGORIA_PADRAO


def forma_de_pagamento(conta: dict, t: dict, banco: str) -> str:
    if conta.get("type") == "CREDIT":
        return f"cartão de crédito {banco}"
    tipo = _normal(t.get("operationType") or (t.get("paymentData") or {}).get("paymentMethod"))
    if "pix" in tipo:
        forma = "pix"
    elif "boleto" in tipo:
        forma = "boleto"
    elif any(x in tipo for x in ("ted", "doc", "tef", "transfer")):
        forma = "transferência"
    else:
        forma = "débito"
    return f"{forma} {banco}"


def _limpar(texto: str) -> str:
    return " ".join(_CONTROLE.sub(" ", texto).split())


def descricao_de(t: dict) -> str:
    """Descrição do banco e, se houver, a mensagem do Pix como pista (regra 8)."""
    descricao = _limpar(t.get("description") or t.get("descriptionRaw") or "sem descrição")
    mensagem = _limpar(((t.get("paymentData") or {}).get("reason")) or "")
    if mensagem and _normal(mensagem) not in _normal(descricao):
        descricao = f"{descricao} · {mensagem}"
    if achar_segredo(descricao):  # a mesma barreira das ferramentas (2b.3): texto de fora com cara de segredo
        return DESCRICAO_RETIDA
    return descricao[:TAMANHO_DESCRICAO]


def _data_local(texto: str, tz: ZoneInfo) -> date:
    momento = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    if momento.tzinfo is None:
        return momento.date()
    return momento.astimezone(tz).date()


def _mais_meses(d: date, meses: int) -> date:
    ano, mes = divmod(d.month - 1 + meses, 12)
    ano, mes = d.year + ano, mes + 1
    for dia in range(d.day, 0, -1):  # 31/01 + 1 mês = 28 ou 29/02
        try:
            return date(ano, mes, dia)
        except ValueError:
            continue
    raise AssertionError("inalcançável")


def converter(conta: dict, t: dict, banco: str, tz: ZoneInfo) -> tuple[list[GastoNovo], str | None]:
    """A transação vira gastos (mais de um quando é parcela: as futuras vêm junto, regra 6) ou um motivo de fora."""
    motivo = motivo_fora(conta, t)
    if motivo:
        return [], motivo
    valor = abs(Decimal(str(t.get("amountInAccountCurrency") or t["amount"]))).quantize(Decimal("0.01"))
    if valor == 0:
        return [], "valor zero"
    data = _data_local(t["date"], tz)
    categoria = categoria_sugerida(t)
    forma = forma_de_pagamento(conta, t, banco)
    generica = str(t.get("categoryId") or "") == _SHOPPING_GENERICO
    cartao = t.get("creditCardMetadata") or {}
    numero, total = cartao.get("installmentNumber"), cartao.get("totalInstallments")
    if not (isinstance(numero, int) and isinstance(total, int) and 1 <= numero <= total and total > 1):
        # A pendente tem id próprio: quando confirmar, o gasto dela troca para o id da confirmada (gravar).
        pendente = t.get("status") == "PENDING"
        id_externo = f"{PREFIXO_PENDENTE if pendente else 'pluggy:'}{t['id']}"
        return [GastoNovo(id_externo, data, valor, descricao_de(t), categoria, forma, generica=generica,
                          pendente=pendente)], None

    base = _PARCELA_NA_DESCRICAO.sub("", descricao_de(t)).strip() or "compra parcelada"
    compra = cartao.get("purchaseDate")
    inicio = _data_local(compra, tz) if compra else _mais_meses(data, -(numero - 1))
    # Com o valor da parcela em reais inteiros, para baixo: separa compras parceladas da mesma loja no mesmo dia (o
    # Nubank real tem três 12x no mesmo dia, 2026-10-27) e tolera os centavos de diferença entre as parcelas
    # (198,24 e 198,27). Sem o id da conta, que muda quando a conexão é refeita. Limite (Ficha 10, "Não faz"):
    # parcela que cruza o real inteiro (0,99 e 1,01) vira outra compra.
    chave = hashlib.sha256(f"{conta.get('type')}|{inicio.isoformat()}|{_normal(base)}|{total}|{int(valor)}".encode()).hexdigest()[:20]
    largura = max(2, len(str(total)))
    gastos = [
        GastoNovo(f"pluggy-parcela:{chave}:{k:0{largura}d}", _mais_meses(data, k - numero), valor,
                  f"{base} ({k:0{largura}d}/{total:0{largura}d})"[:TAMANHO_DESCRICAO], categoria, forma,
                  real=(k == numero), generica=generica, compra=inicio,
                  total_compra=Decimal(str(cartao.get("totalAmount") or valor * total)).quantize(Decimal("0.01")))
        for k in range(numero, total + 1)
    ]
    return gastos, None


# ---------------- Sincronização ----------------


@dataclass
class Resultado:
    novos: int
    ja_existiam: int
    fora: dict[str, int]
    primeira: bool
    previstas_desfeitas: int = 0
    pendentes_desfeitos: int = 0


def ler(cliente: ClientePluggy, item_ids: list[str], desde: date, ate: date, banco: str,
        tz: ZoneInfo, ao_ler_itens: Callable[[list[dict]], None] | None = None) -> tuple[list[GastoNovo], Counter]:
    gastos: list[GastoNovo] = []
    fora: Counter = Counter()
    # Todos os itens antes das contas: os alertas de conexão (Ficha 25) só valem com a lista inteira lida.
    itens = [(item_id, cliente.item(item_id)) for item_id in item_ids]
    if ao_ler_itens:
        ao_ler_itens([item for _, item in itens])
    for item_id, item in itens:
        if item.get("status") == "LOGIN_ERROR":
            raise ErroPluggy("a conexão do banco caiu (LOGIN_ERROR): renove no Meu Pluggy")
        for conta in cliente.contas(item_id):
            if conta.get("type") not in ("BANK", "CREDIT"):
                continue
            for t in cliente.transacoes(conta["id"], desde, ate):
                novos, motivo = converter(conta, t, banco, tz)
                if motivo:
                    fora[motivo] += 1
                gastos.extend(novos)
    # A mesma parcela pode vir duas vezes (a 3/10 projeta a 4/10, que também chega): fica a real, se houver.
    unicos: dict[str, GastoNovo] = {}
    for g in gastos:
        if g.id_externo not in unicos or (g.real and not unicos[g.id_externo].real):
            unicos[g.id_externo] = g
    return list(unicos.values()), fora


def gravar(bancos: Bancos, gastos: list[GastoNovo], primeira: bool) -> tuple[int, int]:
    """Grava os gastos novos com auditoria; o que já tem `id_externo` no banco fica como está (regra 11).

    A parcela real que chega no lugar da prevista tira a marca `previsto` e acerta a data e o valor (auditoria
    "confirmar", com os anteriores).
    """
    ids = [g.id_externo for g in gastos]
    novos = 0
    with bancos.escrita.begin() as s:
        existentes: dict[str, Gasto] = {}
        for i in range(0, len(ids), 500):
            existentes |= {g.id_externo: g for g in s.scalars(select(Gasto).where(Gasto.id_externo.in_(ids[i:i + 500])))}
        usados: set[int] = set()
        correcoes = _correcoes_do_dono(s)
        # Pendentes gravados e ainda não confirmados. Pelo mesmo id, vale também o desfeito (pelo dono: fica desfeito;
        # pelo worker por vencimento: volta). Por loja e forma, só os vivos que o banco não manda mais como pendentes.
        ainda_pendentes = {g.id_externo for g in gastos if g.pendente}
        todos_pendentes = list(s.scalars(select(Gasto).where(
            Gasto.id_externo.startswith(PREFIXO_PENDENTE, autoescape=True))))
        por_id = {p.id_externo: p for p in todos_pendentes}
        pendentes = [p for p in todos_pendentes if not p.desfeito and p.id_externo not in ainda_pendentes]
        lojas = (_historico_das_lojas(s, gastos, existentes)
                 if any(g.generica and g.id_externo not in existentes for g in gastos) else [])
        for g in gastos:
            if (atual := existentes.get(g.id_externo)) is not None:
                if g.real and atual.previsto:  # a previsão vira o fato: data e valor passam a ser os do banco
                    dados: dict = {"previsto": False}
                    if atual.data != g.data:
                        dados.update(data=g.data.isoformat(), data_anterior=atual.data.isoformat())
                        atual.data = g.data
                    if atual.valor != g.valor:
                        dados.update(valor=str(g.valor), valor_anterior=str(atual.valor))
                        atual.valor = g.valor
                    atual.previsto = False
                    s.add(Auditoria(ferramenta="worker_pluggy", tabela="gastos", registro_id=atual.id, acao="confirmar",
                                    dados=dados, autor=AUTOR))
                continue
            if not g.pendente and g.id_externo.startswith("pluggy:"):
                par = por_id.get(PREFIXO_PENDENTE + g.id_externo.removeprefix("pluggy:")) or _pendente_do_par(pendentes, g)
                if par is not None:
                    _confirmar_pendente(s, par, g)
                    if par in pendentes:
                        pendentes.remove(par)
                    continue
            if g.pendente and (antigo := _pendente_do_par(pendentes, g, mesmo_valor=True)) is not None:
                _trocar_id_do_pendente(s, antigo, g)  # o banco deu id novo ao mesmo pendente
                pendentes.remove(antigo)
                continue
            if g.real and g.total_compra is not None:
                for cheio in _pendentes_que_viraram_parcelas(pendentes, g):
                    cheio.desfeito = True
                    s.add(Auditoria(ferramenta="worker_pluggy", tabela="gastos", registro_id=cheio.id, acao="desfazer",
                                    dados={"motivo": "pendente virou compra parcelada", "id_externo": g.id_externo},
                                    autor=AUTOR))
                    pendentes.remove(cheio)
            categoria = (_correcao_da_loja(correcoes, g.descricao)
                         or (g.generica and _categoria_da_loja(lojas, g.descricao)) or g.categoria)
            conferido = primeira or not g.real
            duplicata = _duplicata(s, g, usados, primeira) if g.real else None
            if duplicata is not None:
                conferido = False  # mesmo na primeira: o dono decide se repete
            registro = Gasto(data=g.data, valor=g.valor, descricao=g.descricao, categoria=categoria,
                             forma_pagamento=g.forma_pagamento, origem=WORKER, id_externo=g.id_externo,
                             conferido=conferido, duplicata_de=duplicata, previsto=not g.real)
            s.add(registro)
            s.flush()
            s.add(Auditoria(ferramenta="worker_pluggy", tabela="gastos", registro_id=registro.id, acao="criar",
                            dados={"data": g.data.isoformat(), "valor": str(g.valor), "descricao": g.descricao,
                                   "categoria": categoria, "forma_pagamento": g.forma_pagamento,
                                   "id_externo": g.id_externo, "conferido": conferido, "duplicata_de": duplicata,
                                   "previsto": not g.real},
                            autor=AUTOR))
            novos += 1
    return novos, len(gastos) - novos


def _pendente_do_par(pendentes: list[Gasto], g: GastoNovo, mesmo_valor: bool = False) -> Gasto | None:
    """O gasto pendente (vivo, que o banco não manda mais) desta transação: a mesma forma de pagamento e loja até 3 dias
    antes ou depois, com o mesmo valor antes e a data mais perto depois (o valor pode mudar na confirmação, como na
    compra em moeda estrangeira). O par pelo mesmo id do Pluggy é feito antes, em gravar."""
    loja = nome_da_loja(g.descricao)
    candidatos = [p for p in pendentes if p.forma_pagamento == g.forma_pagamento
                  and abs((p.data - g.data).days) <= DIAS_DUPLICATA and mesma_loja(loja, nome_da_loja(p.descricao))
                  and (not mesmo_valor or p.valor == g.valor)]
    candidatos.sort(key=lambda p: (p.valor != g.valor, abs((p.data - g.data).days), p.id))
    return candidatos[0] if candidatos else None


def _pendentes_que_viraram_parcelas(pendentes: list[Gasto], g: GastoNovo) -> list[Gasto]:
    """Pendente de valor cheio (sem os dados da parcela) que o banco confirmou como compra parcelada: mesma forma e loja,
    até 3 dias da data da compra e o valor total com até R$ 1 de diferença."""
    loja = nome_da_loja(g.descricao)
    return [p for p in pendentes if p.forma_pagamento == g.forma_pagamento and g.compra is not None
            and abs((p.data - g.compra).days) <= DIAS_DUPLICATA and abs(p.valor - g.total_compra) <= 1
            and mesma_loja(loja, nome_da_loja(p.descricao))][:1]


def _trocar_id_do_pendente(s, atual: Gasto, g: GastoNovo) -> None:
    s.add(Auditoria(ferramenta="worker_pluggy", tabela="gastos", registro_id=atual.id, acao="confirmar",
                    dados={"pendente": True, "id_externo": g.id_externo, "id_externo_anterior": atual.id_externo},
                    autor=AUTOR))
    atual.id_externo = g.id_externo


def _desfeito_por_vencimento(s, atual: Gasto) -> bool:
    ultima = s.scalar(select(Auditoria).where(Auditoria.tabela == "gastos", Auditoria.registro_id == atual.id,
                                              Auditoria.acao == "desfazer").order_by(Auditoria.id.desc()).limit(1))
    return ultima is not None and ultima.autor == AUTOR and (ultima.dados or {}).get("motivo") == MOTIVO_PENDENTE_VENCIDO


def _confirmar_pendente(s, atual: Gasto, g: GastoNovo) -> None:
    """A pendente vira a confirmada: id, data e valor passam a ser os do banco (auditoria "confirmar", com os
    anteriores). Categoria e conferência do dono ficam, menos quando o valor muda (volta a conferir). Desfeita pelo
    dono continua desfeita; desfeita pelo worker por vencimento volta."""
    dados: dict = {"pendente": False, "id_externo": g.id_externo, "id_externo_anterior": atual.id_externo}
    if atual.desfeito and _desfeito_por_vencimento(s, atual):
        atual.desfeito = False
        dados["desfeito"] = False
    if atual.data != g.data:
        dados.update(data=g.data.isoformat(), data_anterior=atual.data.isoformat())
        atual.data = g.data
    if atual.valor != g.valor:
        dados.update(valor=str(g.valor), valor_anterior=str(atual.valor))
        atual.valor = g.valor
        if atual.conferido:
            atual.conferido = False
            dados["conferido"] = False
    atual.id_externo = g.id_externo
    s.add(Auditoria(ferramenta="worker_pluggy", tabela="gastos", registro_id=atual.id, acao="confirmar", dados=dados,
                    autor=AUTOR))


def desfazer_pendentes_vencidos(bancos: Bancos, hoje: date) -> int:
    """Pendente que o banco não confirmou em 45 dias (compra cancelada, pré-autorização que caiu): desfeito, com
    auditoria (regra 5). Nada é apagado."""
    limite = hoje - timedelta(days=DIAS_PENDENTE)
    desfeitos = 0
    with bancos.escrita.begin() as s:
        for g in s.scalars(select(Gasto).where(Gasto.id_externo.startswith(PREFIXO_PENDENTE, autoescape=True),
                                               Gasto.desfeito.is_(False), Gasto.data < limite)):
            g.desfeito = True
            s.add(Auditoria(ferramenta="worker_pluggy", tabela="gastos", registro_id=g.id, acao="desfazer",
                            dados={"motivo": MOTIVO_PENDENTE_VENCIDO}, autor=AUTOR))
            desfeitos += 1
    return desfeitos


def _correcoes_do_dono(s) -> list[tuple[str, str]]:
    """(loja, categoria) de cada correção feita na conferência, a mais recente antes (regra 7). Não conta a de gasto
    desfeito nem a que só se espalhou para as parcelas seguintes."""
    linhas = s.execute(select(Gasto.descricao, Auditoria.dados).join(Gasto, Gasto.id == Auditoria.registro_id).where(
        Auditoria.tabela == "gastos", Auditoria.ferramenta == "conferir_gastos", Auditoria.acao == "conferir",
        Gasto.desfeito.is_(False)).order_by(Auditoria.id.desc()))
    return [(nome_da_loja(descricao), dados["categoria"]) for descricao, dados in linhas
            if "categoria" in dados and "parcela_de" not in dados and loja_identificada(descricao)]


def _correcao_da_loja(correcoes: list[tuple[str, str]], descricao: str) -> str | None:
    if not loja_identificada(descricao):
        return None
    loja = nome_da_loja(descricao)
    return next((categoria for outra, categoria in correcoes if mesma_loja(loja, outra)), None)


def _historico_das_lojas(s, gastos: list[GastoNovo], existentes: dict) -> list[tuple[str, str]]:
    """(loja, categoria), mais recentes antes: os desta leva com categoria específica do Pluggy que ainda não estão no
    banco, depois os gravados (com a correção do dono). Uma compra é um voto: parcela prevista não conta. Fica de fora o
    que a sugestão antiga dava ao "Shopping" genérico."""
    gravados = s.execute(select(Gasto.descricao, Gasto.categoria).where(
        Gasto.origem == WORKER, Gasto.desfeito.is_(False), Gasto.previsto.is_(False),
        Gasto.categoria.not_in(_SEM_HISTORICO)).order_by(Gasto.id.desc()))
    da_leva = [(g.descricao, g.categoria) for g in reversed(gastos) if g.real and not g.generica
               and g.id_externo not in existentes and g.categoria not in _SEM_HISTORICO]
    pares = da_leva + [(d, c) for d, c in gravados]
    return [(nome_da_loja(d), c) for d, c in pares]


def _categoria_da_loja(lojas: list[tuple[str, str]], descricao: str) -> str | None:
    """A categoria que a mesma loja mais recebeu (empate: a primeira da lista, a mais recente). Marketplace fica de fora."""
    loja = nome_da_loja(descricao)
    if _MARKETPLACE.match(_normal(_parte_da_loja(descricao))):
        return None
    contagem = Counter(c for outra, c in lojas if mesma_loja(loja, outra))
    return contagem.most_common(1)[0][0] if contagem else None


def _duplicata(s, g: GastoNovo, usados: set[int], primeira: bool) -> int | None:
    """O gasto que este parece repetir (regra 14), ainda sem par: primeiro um manual com o mesmo valor até 3 dias antes
    ou depois; depois um do banco igual (data, valor, descrição e forma) com outro `id_externo`, como acontece quando a
    conexão é refeita e o Pluggy dá ids novos. Na primeira sincronização, só o segundo caso."""
    ja_ligados = select(Gasto.duplicata_de).where(Gasto.duplicata_de.is_not(None), Gasto.desfeito.is_(False))
    base = select(Gasto.id).where(Gasto.desfeito.is_(False), Gasto.previsto.is_(False), Gasto.valor == g.valor,
                                  Gasto.id.not_in(ja_ligados), Gasto.id.not_in(usados or {0}))
    candidato = None
    if not primeira:
        candidato = s.scalar(base.where(
            Gasto.origem == "manual", Gasto.data >= g.data - timedelta(days=DIAS_DUPLICATA),
            Gasto.data <= g.data + timedelta(days=DIAS_DUPLICATA)).order_by(Gasto.data, Gasto.id).limit(1))
    if candidato is None:
        candidato = s.scalar(base.where(
            Gasto.origem == WORKER, Gasto.data == g.data, Gasto.descricao == g.descricao,
            Gasto.forma_pagamento == g.forma_pagamento, Gasto.id_externo != g.id_externo).order_by(Gasto.id).limit(1))
    if candidato is not None:
        usados.add(candidato)
    return candidato


def desfazer_previstas_vencidas(bancos: Bancos, hoje: date) -> int:
    """Parcela prevista que não chegou do banco até 40 dias depois da data: a compra foi estornada ou cancelada.
    Desfaz ela e as seguintes da mesma compra, com auditoria (Ficha 10, regra 6). Nada é apagado."""
    limite = hoje - timedelta(days=DIAS_PARCELA_ATRASADA)
    desfeitas = 0
    with bancos.escrita.begin() as s:
        vencidas = s.scalars(select(Gasto).where(Gasto.origem == WORKER, Gasto.previsto.is_(True),
                                                 Gasto.desfeito.is_(False), Gasto.data < limite)).all()
        compras = {g.id_externo.rsplit(":", 1)[0] + ":" for g in vencidas if g.id_externo}
        for prefixo in sorted(compras):
            primeira_vencida = min(g.data for g in vencidas if g.id_externo.startswith(prefixo))
            for g in s.scalars(select(Gasto).where(Gasto.id_externo.startswith(prefixo, autoescape=True),
                                                   Gasto.previsto.is_(True), Gasto.desfeito.is_(False),
                                                   Gasto.data >= primeira_vencida)):
                g.desfeito = True
                s.add(Auditoria(ferramenta="worker_pluggy", tabela="gastos", registro_id=g.id, acao="desfazer",
                                dados={"motivo": "parcela prevista não chegou do banco"}, autor=AUTOR))
                desfeitas += 1
    return desfeitas


def _ultima_boa(bancos: Bancos) -> datetime | None:
    with bancos.escrita() as s:
        return s.scalar(select(Sincronizacao.inicio).where(Sincronizacao.worker == WORKER, Sincronizacao.ok.is_(True))
                        .order_by(Sincronizacao.inicio.desc()).limit(1))


def sincronizar(bancos: Bancos, cliente: ClientePluggy, cfg: ConfigPluggy, agora: datetime | None = None) -> Resultado:
    """Uma rodada: lê, grava e anota em `sincronizacoes` (ok ou o erro). Erro sobe depois de anotado."""
    tz = cfg.tz
    inicio = agora or datetime.now(tz)
    try:
        cfg.conferir()
        ultima = _ultima_boa(bancos)
        primeira = ultima is None
        hoje = inicio.astimezone(tz).date()
        if primeira:
            desde = hoje - timedelta(days=DIAS_HISTORICO)
        else:  # parado mais de 7 dias: lê desde a última boa, com 1 dia de folga (regra 10)
            if ultima.tzinfo is None:  # o SQLite (testes) devolve sem fuso o que gravou em UTC
                ultima = ultima.replace(tzinfo=timezone.utc)
            desde = min(hoje - timedelta(days=DIAS_RELEITURA), ultima.astimezone(tz).date() - timedelta(days=1))
        gastos, fora = ler(cliente, cfg.pluggy_item_ids, desde, hoje, cfg.pluggy_nome_banco, tz,
                           ao_ler_itens=lambda itens: conferir_itens(bancos, itens, inicio))
        novos, ja = gravar(bancos, gastos, primeira)
        desfeitas = desfazer_previstas_vencidas(bancos, hoje)
        pendentes_desfeitos = desfazer_pendentes_vencidos(bancos, hoje)
    except Exception as e:
        erro = str(e) if isinstance(e, ErroPluggy) else f"falha inesperada ({type(e).__name__})"
        _anotar(bancos, inicio, ok=False, novos=0, erro=erro[:TAMANHO_ERRO])
        raise
    _anotar(bancos, inicio, ok=True, novos=novos, erro=None)
    log.info("pluggy: %d novos, %d já existiam, %d parcelas previstas desfeitas, %d pendentes desfeitos, fora: %s%s",
             novos, ja, desfeitas, pendentes_desfeitos, dict(fora), " (primeira)" if primeira else "")
    return Resultado(novos=novos, ja_existiam=ja, fora=dict(fora), primeira=primeira, previstas_desfeitas=desfeitas,
                     pendentes_desfeitos=pendentes_desfeitos)


def _anotar(bancos: Bancos, inicio: datetime, ok: bool, novos: int, erro: str | None) -> None:
    try:
        with bancos.escrita.begin() as s:
            s.add(Sincronizacao(worker=WORKER, inicio=inicio, fim=datetime.now(timezone.utc), ok=ok, novos=novos,
                                erro=erro))
    except Exception as e:  # banco fora do ar: o log é o que sobra
        log.error("pluggy: não consegui anotar a sincronização (%s)", type(e).__name__)


# ---------------- Linha de comando ----------------


def simular(cliente: ClientePluggy, cfg: ConfigPluggy, dias: int) -> dict:
    """O que a primeira sincronização gravaria, sem banco. Sai com dado real: não vai para o repo nem para o log.
    A categoria é a de `converter`: sem o histórico de lojas que o `gravar` aplica ao "Shopping" genérico."""
    cfg.conferir()
    hoje = datetime.now(cfg.tz).date()
    gastos, fora = ler(cliente, cfg.pluggy_item_ids, hoje - timedelta(days=dias), hoje, cfg.pluggy_nome_banco, cfg.tz)
    return {"gastos": [{**asdict(g), "data": g.data.isoformat(), "valor": str(g.valor)} for g in gastos],
            "fora": dict(fora), "por_categoria": dict(Counter(g.categoria for g in gastos))}


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)  # o INFO dele loga a URL, com id de item e de conta
    p = argparse.ArgumentParser(prog="python -m assistente.workers.pluggy", description=__doc__.split("\n")[0])
    p.add_argument("--simular", action="store_true", help="só mostra (JSON) o que gravaria; não abre o banco")
    p.add_argument("--dias", type=int, default=DIAS_HISTORICO, help="com --simular: quantos dias para trás")
    p.add_argument("--item", action="append", default=[],
                   help="confere se este id é uma conexão da aplicação (repita para testar vários); não grava nada")
    p.add_argument("--listar-itens", action="store_true", help="lista as conexões pelo /v2/items, se o time tiver ligado")
    args = p.parse_args(argv)
    cfg = ConfigPluggy()
    cliente = ClientePluggy(cfg.pluggy_client_id, cfg.pluggy_client_secret, cfg.pluggy_url)
    try:
        if args.listar_itens or args.item:
            if not (cfg.pluggy_client_id and cfg.pluggy_client_secret):
                raise ErroPluggy("faltam no .env: PLUGGY_CLIENT_ID e PLUGGY_CLIENT_SECRET (docs/PLUGGY.md)")
            if args.listar_itens:
                itens = cliente.itens()
            else:
                itens = []
                for item_id in args.item:
                    try:
                        itens.append(cliente.item(item_id))
                    except ErroPluggy as e:
                        itens.append({"id": item_id, "erro": str(e)})
            for i in itens:
                print(json.dumps({"id": i.get("id"), "conector": (i.get("connector") or {}).get("name"),
                                  "status": i.get("status"), "erro": i.get("erro")}, ensure_ascii=False))
            return 0
        if args.simular:
            json.dump(simular(cliente, cfg, args.dias), sys.stdout, ensure_ascii=False, indent=1)
            print()
            return 0
        if not cfg.database_url_escrita:
            raise ErroPluggy("falta DATABASE_URL_ESCRITA")
        bancos = Bancos.de_urls(cfg.database_url_escrita, cfg.database_url_escrita)
        sincronizar(bancos, cliente, cfg)
        return 0
    except ErroPluggy as e:
        log.error("pluggy: %s", e)
        return 1
    finally:
        cliente.fechar()


if __name__ == "__main__":
    sys.exit(main())
