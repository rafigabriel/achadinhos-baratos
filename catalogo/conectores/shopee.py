"""Conector oficial para a Shopee Affiliate Open API (GraphQL com assinatura SHA-256)."""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
from http.client import HTTPException
import json
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ENDPOINT_SHOPEE_GRAPHQL = "https://open-api.affiliate.shopee.com.br/graphql"
VARIAVEL_SHOPEE_APP_ID = "ACHADINHOS_SHOPEE_APP_ID"
VARIAVEL_SHOPEE_SECRET = "ACHADINHOS_SHOPEE_SECRET"

ORDENACOES_SHOPEE_VALIDAS = {1, 2, 4, 5}


class ErroShopee(Exception):
    """Falha operacional de credencial, rede ou resposta da Shopee Open API."""

    def __init__(self, mensagem: str, *, codigo: str | None = None):
        super().__init__(mensagem)
        self.codigo = codigo


class _SemRedirecionamento(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


@dataclass
class ResultadoColetaShopee:
    registros: list[dict] = field(default_factory=list)
    ignorados: list[str] = field(default_factory=list)
    tem_proxima_pagina: bool = False


def obter_credenciais_shopee(
    app_id: str | None = None,
    secret: str | None = None,
) -> tuple[str, str]:
    id_efetivo = (os.environ.get(VARIAVEL_SHOPEE_APP_ID, "") if app_id is None else app_id).strip()
    segredo_efetivo = (os.environ.get(VARIAVEL_SHOPEE_SECRET, "") if secret is None else secret).strip()
    return id_efetivo, segredo_efetivo


def assinar_requisicao_shopee(
    *,
    app_id: str,
    secret: str,
    payload_json: str,
    timestamp: int | None = None,
) -> tuple[str, str]:
    """Gera o cabeçalho Authorization SHA256 oficial da Shopee Affiliate Open API."""
    ts = str(int(time.time()) if timestamp is None else int(timestamp))
    base = f"{app_id}{ts}{payload_json}{secret}".encode("utf-8")
    assinatura = hashlib.sha256(base).hexdigest()
    cabecalho = f"SHA256 Credential={app_id}, Timestamp={ts}, Signature={assinatura}"
    return cabecalho, ts


def criar_transporte_shopee(*, app_id: str, secret: str, endpoint: str = ENDPOINT_SHOPEE_GRAPHQL):
    if not app_id or not secret:
        raise ErroShopee(
            f"Configure {VARIAVEL_SHOPEE_APP_ID} e {VARIAVEL_SHOPEE_SECRET} para consultar a Shopee Open API."
        )
    opener = build_opener(_SemRedirecionamento())

    def consultar_graphql(query: str) -> dict:
        payload = json.dumps({"query": query}, separators=(",", ":"))
        cabecalho_auth, _ = assinar_requisicao_shopee(
            app_id=app_id,
            secret=secret,
            payload_json=payload,
        )
        requisicao = Request(
            endpoint,
            data=payload.encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": cabecalho_auth,
            },
            method="POST",
        )
        try:
            with opener.open(requisicao, timeout=15) as resposta:
                bruto = resposta.read(2_000_001)
        except HTTPError as exc:
            exc.close()
            raise ErroShopee(f"Shopee Open API retornou HTTP {exc.code}.") from None
        except (OSError, URLError, HTTPException):
            raise ErroShopee("Falha de conexão ou timeout ao consultar a Shopee Open API.") from None

        if len(bruto) > 2_000_000:
            raise ErroShopee("A resposta da Shopee Open API excedeu o tamanho máximo esperado.")
        try:
            dados = json.loads(bruto.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise ErroShopee("Resposta JSON inválida da Shopee Open API.") from None
        if not isinstance(dados, dict):
            raise ErroShopee("Formato inesperado na resposta da Shopee Open API.")
        erros = dados.get("errors")
        if erros:
            primeiro = erros[0] if isinstance(erros, list) else erros
            mensagem = str(primeiro)
            codigo = None
            if isinstance(primeiro, dict):
                mensagem = str(primeiro.get("message") or "Erro GraphQL sem descrição.")
                extensoes = primeiro.get("extensions")
                if isinstance(extensoes, dict) and extensoes.get("code") is not None:
                    codigo = str(extensoes["code"])
                # Algumas respostas trazem o código apenas no texto retornado pela Shopee.
                prefixo = re.match(r"error \[(\d+)\]:", mensagem)
                if prefixo:
                    codigo = codigo or prefixo[1]
                elif codigo:
                    mensagem = f"[{codigo}] {mensagem}"
            raise ErroShopee(f"Shopee Open API recusou a consulta: {mensagem}", codigo=codigo)
        return dados

    return consultar_graphql


def _validar_https_dominio(url: str, sufixos_permitidos: tuple[str, ...]) -> str:
    if not isinstance(url, str) or not url.strip() or len(url) > 2048 or "\\" in url:
        return ""
    limpa = url.strip()
    try:
        partes = urlsplit(limpa)
    except ValueError:
        return ""
    host = (partes.hostname or "").lower()
    if (
        partes.scheme != "https"
        or partes.username is not None
        or partes.password is not None
        or partes.port is not None
        or not partes.path.strip("/")
    ):
        return ""
    if not any(host == dom or host.endswith("." + dom) for dom in sufixos_permitidos):
        return ""
    return limpa


def _sanitizar_sub_ids(sub_ids: list[str] | tuple[str, ...] | None) -> list[str]:
    if not sub_ids:
        return []
    limpos: list[str] = []
    for item in sub_ids:
        if not isinstance(item, str):
            continue
        s = re.sub(r"[^a-zA-Z0-9]", "", item.strip())[:50]
        if s:
            limpos.append(s)
        if len(limpos) == 5:
            break
    return limpos


def buscar_ofertas_shopee(
    *,
    observado_em,
    keyword: str = "",
    categoria_destino: str = "Geral Shopee",
    sort_type: int = 2,
    limite: int = 20,
    pagina: int = 1,
    preco_maximo: Decimal | None = None,
    comissao_minima_pct: Decimal | None = None,
    app_id: str | None = None,
    secret: str | None = None,
    transporte=None,
) -> ResultadoColetaShopee:
    """Consulta productOfferV2 e normaliza ofertas elegíveis para registrar_observacao."""
    if sort_type not in ORDENACOES_SHOPEE_VALIDAS:
        raise ErroShopee("Critério de ordenação da Shopee inválido (use 1, 2, 4 ou 5).")
    if type(limite) is not int or not 1 <= limite <= 50:
        raise ErroShopee("O limite da coleta na Shopee deve ficar entre 1 e 50 itens.")
    if type(pagina) is not int or pagina < 1:
        raise ErroShopee("A página da Shopee deve ser um inteiro positivo.")

    cat_final = (categoria_destino or keyword or "Geral Shopee").strip()[:160] or "Geral Shopee"
    kw_limpo = (keyword or "").strip()

    if transporte is None:
        id_ef, sec_ef = obter_credenciais_shopee(app_id, secret)
        consultar = criar_transporte_shopee(app_id=id_ef, secret=sec_ef)
    else:
        consultar = transporte

    args_gql = ["listType: 0", f"sortType: {int(sort_type)}", f"limit: {int(limite)}", f"page: {pagina}"]
    if kw_limpo:
        args_gql.insert(0, f"keyword: {json.dumps(kw_limpo, ensure_ascii=False)}")
    assinatura_args = ", ".join(args_gql)

    query_com_desconto = (
        "{ productOfferV2("
        + assinatura_args
        + ") { nodes { itemId shopId productName priceMin priceDiscountRate commissionRate sales imageUrl productLink offerLink } "
        + "pageInfo { hasNextPage } } }"
    )
    query_basica = (
        "{ productOfferV2("
        + assinatura_args
        + ") { nodes { itemId shopId productName priceMin commissionRate sales imageUrl productLink offerLink } "
        + "pageInfo { hasNextPage } } }"
    )

    def _executar_com_retry(q: str) -> dict:
        try:
            return consultar(q)
        except ErroShopee as erro:
            if erro.codigo != "10000":
                raise
            time.sleep(2)
            return consultar(q)

    try:
        resposta = _executar_com_retry(query_com_desconto)
    except ErroShopee as erro:
        if "priceDiscountRate" not in str(erro):
            raise
        resposta = _executar_com_retry(query_basica)
    bloco = ((resposta.get("data") or {}).get("productOfferV2")) or {}
    nodos = bloco.get("nodes")
    if not isinstance(nodos, list):
        raise ErroShopee("Resposta de productOfferV2 sem lista de ofertas.")

    paginacao = bloco.get("pageInfo") or {}
    resultado = ResultadoColetaShopee(tem_proxima_pagina=bool(nodos and paginacao.get("hasNextPage")))
    vistos: set[tuple[str, str]] = set()

    for pos, nodo in enumerate(nodos, (pagina - 1) * limite + 1):
        if not isinstance(nodo, dict):
            resultado.ignorados.append(f"Posição {pos}: formato inesperado.")
            continue

        item_raw = nodo.get("itemId")
        shop_raw = nodo.get("shopId")
        if not str(item_raw or "").isdigit() or not str(shop_raw or "").isdigit():
            resultado.ignorados.append(f"Posição {pos}: itemId ou shopId ausente/inválido.")
            continue
        anuncio_id = str(item_raw)
        vendedor_id = str(shop_raw)
        ref = f"ITEM {vendedor_id}/{anuncio_id}"

        if (anuncio_id, vendedor_id) in vistos:
            continue

        titulo = str(nodo.get("productName") or "").strip()
        if not titulo:
            resultado.ignorados.append(f"{ref}: título vazio.")
            continue
        titulo = titulo[:300]

        url_prod = _validar_https_dominio(str(nodo.get("productLink") or ""), ("shopee.com.br",))
        if not url_prod:
            url_prod = f"https://shopee.com.br/product/{vendedor_id}/{anuncio_id}"

        try:
            preco_min = Decimal(str(nodo.get("priceMin"))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if not preco_min.is_finite() or preco_min <= Decimal("0.00"):
                raise InvalidOperation
        except (InvalidOperation, TypeError):
            resultado.ignorados.append(f"{ref}: preço inválido.")
            continue

        if preco_maximo is not None and preco_min > preco_maximo:
            resultado.ignorados.append(
                f"{ref}: preço R$ {preco_min} acima do teto R$ {preco_maximo}."
            )
            continue

        taxa_pct: Decimal | None = None
        bruto_taxa = nodo.get("commissionRate")
        if bruto_taxa is not None and str(bruto_taxa).strip() != "":
            try:
                taxa_frac = Decimal(str(bruto_taxa))
                # A Shopee devolve fração (ex.: "0.11" = 11.00% ou "0.185" = 18.50%)
                taxa_pct = (taxa_frac * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            except InvalidOperation:
                taxa_pct = None

        elegivel = bool(taxa_pct is not None and taxa_pct > Decimal("0.00"))
        if not elegivel:
            resultado.ignorados.append(f"{ref}: sem comissão ativa retornada pela API.")
            continue

        if comissao_minima_pct is not None and (taxa_pct is None or taxa_pct < comissao_minima_pct):
            resultado.ignorados.append(
                f"{ref}: comissão {taxa_pct}% abaixo do mínimo exigido ({comissao_minima_pct}%)."
            )
            continue

        vendas_raw = nodo.get("sales")
        vendas = int(vendas_raw) if isinstance(vendas_raw, int) and vendas_raw >= 0 else None

        desconto_pct: int | None = None
        preco_original: Decimal | None = None
        bruto_desc = nodo.get("priceDiscountRate")
        if bruto_desc is not None and str(bruto_desc).strip().isdigit():
            val_desc = int(str(bruto_desc).strip())
            if 1 <= val_desc <= 90:
                desconto_pct = val_desc
                candidato_orig = (
                    (preco_min * Decimal("100")) / Decimal(100 - val_desc)
                ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if candidato_orig > preco_min:
                    preco_original = candidato_orig

        img_url = _validar_https_dominio(
            str(nodo.get("imageUrl") or ""),
            ("shopee.com.br", "shopeemobile.com", "susercontent.com"),
        )

        vistos.add((anuncio_id, vendedor_id))
        resultado.registros.append(
            {
                "plataforma": "shopee",
                "anuncio_id": anuncio_id,
                "vendedor_id": vendedor_id,
                "variante": "padrao",
                "titulo": titulo,
                "categoria": cat_final,
                "url": url_prod,
                "imagem_url": img_url,
                "observado_em": observado_em,
                "preco": preco_min,
                "preco_original": preco_original,
                "desconto_loja_percentual": desconto_pct,
                "disponivel": True,
                "posicao": pos if sort_type == 2 else None,
                "elegivel": True,
                "taxa_comissao": taxa_pct,
                "vendas": vendas,
            }
        )

    return resultado


def gerar_link_curto_shopee(
    url_origem: str,
    *,
    sub_ids: list[str] | tuple[str, ...] | None = None,
    app_id: str | None = None,
    secret: str | None = None,
    transporte=None,
) -> str:
    """Emite um link curto oficial s.shopee.com.br atribuído à conta com até 5 Sub_ids."""
    url_valida = _validar_https_dominio(url_origem, ("shopee.com.br",))
    if not url_valida:
        raise ErroShopee("Informe uma URL HTTPS válida de shopee.com.br para gerar o link curto.")

    if transporte is None:
        id_ef, sec_ef = obter_credenciais_shopee(app_id, secret)
        consultar = criar_transporte_shopee(app_id=id_ef, secret=sec_ef)
    else:
        consultar = transporte

    subs = _sanitizar_sub_ids(sub_ids)
    partes_inp = [f"originUrl: {json.dumps(url_valida)}"]
    if subs:
        partes_inp.append(f"subIds: {json.dumps(subs)}")
    query = "mutation { generateShortLink(input: { " + ", ".join(partes_inp) + " }) { shortLink } }"

    resposta = consultar(query)
    curto = (((resposta.get("data") or {}).get("generateShortLink")) or {}).get("shortLink") or ""
    curto_valido = _validar_https_dominio(str(curto), ("s.shopee.com.br", "shope.ee", "shopee.com.br"))
    if not curto_valido:
        raise ErroShopee("A Shopee Open API não retornou um shortLink válido.")
    return curto_valido
