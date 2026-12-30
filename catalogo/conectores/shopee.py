"""Conector oficial para a Shopee Affiliate Open API (GraphQL com assinatura SHA-256)."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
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


from ..relevancia import incompatibilidade_busca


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
    categorias: dict[tuple[str, str], list[int]] = field(default_factory=dict)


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
        porta = partes.port
    except ValueError:
        return ""
    host = (partes.hostname or "").lower()
    if (
        partes.scheme != "https"
        or partes.username is not None
        or partes.password is not None
        or porta is not None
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


def _inteiro(valor, limite=2_147_483_647):
    texto = str(valor).strip()
    if re.fullmatch(r"[0-9]{1,19}", texto) and int(texto) <= limite:
        return int(texto)
    return None


def _decimal(valor, maximo):
    try:
        numero = Decimal(str(valor))
        if numero.is_finite() and 0 <= numero <= maximo:
            return numero.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        pass
    return None


def buscar_ofertas_shopee(
    *,
    observado_em,
    keyword: str = "",
    categoria_shopee_id: int | None = None,
    produto: tuple[str, str] | None = None,
    avaliacao_minima: Decimal | None = None,
    vendas_minimas: int | None = None,
    desconto_minimo_percentual: int | None = None,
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

    for nome, valor, teto in (
        ("vendas", vendas_minimas, 2_147_483_647), ("desconto", desconto_minimo_percentual, 99),
        ("avaliação", avaliacao_minima, 5), ("comissão", comissao_minima_pct, 100),
    ):
        if valor is not None and not 0 < valor <= teto:
            raise ErroShopee(f"Filtro de {nome} fora do intervalo permitido.")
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
    if categoria_shopee_id is not None:
        if type(categoria_shopee_id) is not int or not 1 <= categoria_shopee_id <= 2_147_483_647:
            raise ErroShopee("ID de categoria Shopee inválido.")
        args_gql.append(f"productCatId: {categoria_shopee_id}")
    if produto:
        vendedor, anuncio = (_inteiro(v, 2**63 - 1) for v in produto)
        if not vendedor or not anuncio:
            raise ErroShopee("Identidade Shopee inválida para revalidação.")
        args_gql.extend([f"shopId: {vendedor}", f"itemId: {anuncio}"])

    campos = "itemId shopId productName priceMin commissionRate sales imageUrl productLink"
    opcionais = ["priceDiscountRate", "ratingStar", "priceMax", "productCatIds", "periodStartTime", "periodEndTime"]

    # Somente habilitar um campo de estoque se a conta tiver suporte no seu esquema.
    campo_estoque = os.environ.get("ACHADINHOS_SHOPEE_CAMPO_ESTOQUE", "").strip()
    if campo_estoque:
        if campo_estoque not in ("stock", "isAvailable"):
            raise ErroShopee("Campo de estoque da Shopee inválido.")
        campos += " " + campo_estoque

    def _executar_com_retry(q: str) -> dict:
        try:
            return consultar(q)
        except ErroShopee as erro:
            if erro.codigo != "10000":
                raise
            time.sleep(2)
            return consultar(q)

    while True:
        query = (
            "{ productOfferV2(" + ", ".join(args_gql) + ") { nodes { "
            + campos + " " + " ".join(opcionais) + " } pageInfo { hasNextPage } } }"
        )
        try:
            resposta = _executar_com_retry(query)
            break
        except ErroShopee as erro:
            # Algumas contas não expõem todos os campos opcionais.
            rejeitados = [campo for campo in opcionais if campo in str(erro)]
            if not rejeitados:
                raise
            opcionais = [campo for campo in opcionais if campo not in rejeitados]
    dados = resposta.get("data") if isinstance(resposta, dict) else None
    bloco = dados.get("productOfferV2") if isinstance(dados, dict) else None
    nodos = bloco.get("nodes") if isinstance(bloco, dict) else None
    if not isinstance(nodos, list):
        raise ErroShopee("Resposta de productOfferV2 sem lista de ofertas.")

    paginacao = bloco.get("pageInfo") or {}
    if not isinstance(paginacao, dict):
        raise ErroShopee("Paginação inválida da Shopee.")
    resultado = ResultadoColetaShopee(tem_proxima_pagina=bool(nodos and paginacao.get("hasNextPage")))
    vistos: set[tuple[str, str]] = set()

    for pos, nodo in enumerate(nodos, (pagina - 1) * limite + 1):
        if not isinstance(nodo, dict):
            resultado.ignorados.append(f"Posição {pos}: formato inesperado.")
            continue

        item_raw = _inteiro(nodo.get("itemId"), 2**63 - 1)
        shop_raw = _inteiro(nodo.get("shopId"), 2**63 - 1)
        if not item_raw or not shop_raw:
            resultado.ignorados.append(f"Posição {pos}: itemId ou shopId ausente/inválido.")
            continue
        anuncio_id = str(item_raw)
        vendedor_id = str(shop_raw)
        ref = f"ITEM {vendedor_id}/{anuncio_id}"

        if produto and (vendedor_id, anuncio_id) != produto:
            resultado.ignorados.append(f"{ref}: item diferente do solicitado.")
            continue
        if (anuncio_id, vendedor_id) in vistos:
            resultado.ignorados.append(f"{ref}: repetido na página {pagina}.")
            continue

        categorias = nodo.get("productCatIds")
        ids_categoria = [n for n in map(_inteiro, categorias) if n] if isinstance(categorias, list) else []
        if categoria_shopee_id and categorias and categoria_shopee_id not in ids_categoria:
            resultado.ignorados.append(f"{ref}: categoria diferente da solicitada.")
            continue

        inicio, fim = (_inteiro(nodo.get(c), 253402300799) for c in ("periodStartTime", "periodEndTime"))
        if any(nodo.get(c) not in (None, "") and v is None for c, v in (
            ("periodStartTime", inicio), ("periodEndTime", fim)
        )):
            resultado.ignorados.append(f"{ref}: período da oferta inválido.")
            continue
        if inicio and inicio > observado_em.timestamp():
            resultado.ignorados.append(f"{ref}: oferta ainda não iniciada.")
            continue
        if fim and fim <= observado_em.timestamp():
            resultado.ignorados.append(f"{ref}: oferta expirada.")
            continue
        # O contrato de productOfferV2 pode não retornar saldo de estoque.
        estoque = _inteiro(nodo.get("stock"))
        if campo_estoque and (
            (campo_estoque == "stock" and estoque is None)
            or (campo_estoque == "isAvailable" and type(nodo.get("isAvailable")) is not bool)
        ):
            resultado.ignorados.append(f"{ref}: estoque não confirmado pelo campo configurado.")
            continue
        if estoque == 0 or nodo.get("isAvailable") is False:
            resultado.ignorados.append(f"{ref}: produto sem estoque.")
            continue

        titulo = nodo.get("productName")
        titulo = titulo.strip() if isinstance(titulo, str) else ""
        if not titulo:
            resultado.ignorados.append(f"{ref}: título vazio.")
            continue
        titulo = titulo[:300]
        motivo = incompatibilidade_busca(kw_limpo, titulo)
        if motivo:
            resultado.ignorados.append(f"{ref}: {motivo}")
            continue

        url_prod = _validar_https_dominio(str(nodo.get("productLink") or ""), ("shopee.com.br",))
        ids_url = re.search(r"(?:/product/(\d+)/(\d+)|-i\.(\d+)\.(\d+))(?:/|$)", urlsplit(url_prod).path)
        if ids_url and tuple(v for v in ids_url.groups() if v) != (vendedor_id, anuncio_id):
            resultado.ignorados.append(f"{ref}: link pertence a outro produto.")
            continue
        if not ids_url:
            url_prod = f"https://shopee.com.br/product/{vendedor_id}/{anuncio_id}"

        preco_min = _decimal(nodo.get("priceMin"), 9_999_999_999)
        if not preco_min:
            resultado.ignorados.append(f"{ref}: preço inválido.")
            continue

        if preco_maximo is not None and preco_min > preco_maximo:
            resultado.ignorados.append(
                f"{ref}: preço R$ {preco_min} acima do teto R$ {preco_maximo}."
            )
            continue

        taxa_frac = nodo.get("commissionRate")
        try:
            taxa = Decimal(str(taxa_frac))
            taxa_pct = (taxa * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if (
                taxa.is_finite() and 0 < taxa <= 1
            ) else None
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

        preco_max = _decimal(nodo.get("priceMax"), 9_999_999_999)
        if nodo.get("priceMax") not in (None, "") and (not preco_max or preco_max < preco_min):
            resultado.ignorados.append(f"{ref}: faixa de preços inconsistente.")
            continue

        vendas = _inteiro(nodo.get("sales"))
        avaliacao = _decimal(nodo.get("ratingStar"), 5)
        desconto_pct = _inteiro(nodo.get("priceDiscountRate"), 99)
        if nodo.get("priceDiscountRate") not in (None, "") and desconto_pct is None:
            resultado.ignorados.append(f"{ref}: desconto inconsistente.")
            continue
        abaixo_do_minimo = False
        for rotulo, valor, minimo in (
            ("vendas", vendas, vendas_minimas),
            ("avaliação", avaliacao, avaliacao_minima),
            ("desconto (%)", desconto_pct, desconto_minimo_percentual),
        ):
            if minimo is not None and (valor is None or valor < minimo):
                detalhe = "sem informação" if valor is None else f"{valor} abaixo de {minimo}"
                resultado.ignorados.append(f"{ref}: {rotulo} — {detalhe}.")
                abaixo_do_minimo = True
                break
        if abaixo_do_minimo:
            continue

        img_url = _validar_https_dominio(
            str(nodo.get("imageUrl") or ""),
            ("shopee.com.br", "shopeemobile.com", "susercontent.com"),
        )

        resultado.categorias[vendedor_id, anuncio_id] = ids_categoria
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
                "preco_original": None,
                "desconto_loja_percentual": desconto_pct or None,
                "preco_minimo_shopee": True,
                "preco_maximo_shopee": preco_max,
                "estoque_confirmado": True if estoque or nodo.get("isAvailable") is True else None,
                "avaliacao": avaliacao,
                "oferta_ate": datetime.fromtimestamp(fim, timezone.utc) if fim else None,
                "disponivel": True,
                "posicao": pos if not produto else None,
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


@dataclass
class ResultadoConversoesShopee:
    registros: list[dict] = field(default_factory=list)
    ignorados: list[str] = field(default_factory=list)
    paginas_consultadas: int = 0
    truncado: bool = False


def extrair_sub_ids_utm(utm_content: str) -> list[str]:
    """Extrai Sub_ids preenchidos do campo utmContent (formato sub1-sub2-sub3-sub4-sub5)."""
    if not isinstance(utm_content, str):
        return []
    return [parte.strip()[:50] for parte in utm_content.strip().split("-") if parte.strip()]


def normalizar_status_conversao_shopee(status_bruto: str) -> str:
    codigo = (status_bruto or "").strip().upper()
    if codigo in {"COMPLETED", "APPROVED", "PAID", "CONFIRMED"}:
        return "aprovada"
    if codigo in {"PENDING", "UNCONFIRMED"}:
        return "pendente"
    if codigo in {"CANCELLED", "CANCELED", "UNPAID", "INVALID", "REJECTED"}:
        return "cancelada"
    return "outro"


def _decimal_precisao(valor, maximo, casas: str = "0.0001"):
    if valor in (None, ""):
        return None
    try:
        numero = Decimal(str(valor))
        if numero.is_finite() and abs(numero) <= maximo:
            return numero.quantize(Decimal(casas), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        pass
    return None


def _timestamp_utc(valor):
    segundos = _inteiro(valor, 253402300799)
    if not segundos:
        return None
    return datetime.fromtimestamp(segundos, timezone.utc)


def buscar_conversoes_shopee(
    *,
    inicio,
    fim,
    limite: int = 50,
    max_paginas: int = 20,
    app_id: str | None = None,
    secret: str | None = None,
    transporte=None,
) -> ResultadoConversoesShopee:
    """Consulta conversionReport na Shopee Open API com paginação scrollId e fallback defensivo."""
    if type(limite) is not int or not 1 <= limite <= 500:
        raise ErroShopee("O limite por página em conversionReport deve ficar entre 1 e 500.")
    if type(max_paginas) is not int or not 1 <= max_paginas <= 100:
        raise ErroShopee("O máximo de páginas de conversionReport deve ficar entre 1 e 100.")

    ts_inicio = int(inicio.timestamp()) if isinstance(inicio, datetime) else int(inicio)
    ts_fim = int(fim.timestamp()) if isinstance(fim, datetime) else int(fim)
    if ts_inicio <= 0 or ts_fim <= ts_inicio:
        raise ErroShopee("Informe um intervalo de datas válido para consultar conversões na Shopee.")

    if transporte is None:
        id_ef, sec_ef = obter_credenciais_shopee(app_id, secret)
        consultar = criar_transporte_shopee(app_id=id_ef, secret=sec_ef)
    else:
        consultar = transporte

    campos_base = "conversionId conversionStatus clickTime purchaseTime totalCommission utmContent"
    opcionais = [
        ("netCommission", "netCommission"),
        ("orders", "orders { orderId orderStatus items { itemId itemName actualAmount qty itemTotalCommission } }"),
    ]

    def _executar_com_retry(query: str) -> dict:
        try:
            return consultar(query)
        except ErroShopee as erro:
            if erro.codigo != "10000":
                raise
            time.sleep(2)
            return consultar(query)

    resultado = ResultadoConversoesShopee()
    vistos: set[str] = set()
    scroll_id = ""
    scrolls_vistos: set[str] = set()

    for pagina in range(1, max_paginas + 1):
        args = [f"limit: {limite}"]
        if scroll_id:
            args.append(f"scrollId: {json.dumps(scroll_id)}")
        else:
            args.extend([f"purchaseTimeStart: {ts_inicio}", f"purchaseTimeEnd: {ts_fim}"])

        while True:
            bloco_opcionais = " ".join(fragmento for _, fragmento in opcionais)
            campos_query = f"{campos_base} {bloco_opcionais}".strip()
            query = (
                "{ conversionReport(" + ", ".join(args) + ") { nodes { "
                + campos_query + " } pageInfo { scrollId hasNextPage } } }"
            )
            try:
                resposta = _executar_com_retry(query)
                break
            except ErroShopee as erro:
                texto_erro = str(erro)
                rejeitados = [
                    chave for chave, _ in opcionais
                    if chave in texto_erro or (chave == "orders" and "ConversionReportOrder" in texto_erro)
                ]
                if not rejeitados:
                    raise
                opcionais = [(chave, frag) for chave, frag in opcionais if chave not in rejeitados]

        dados = resposta.get("data") if isinstance(resposta, dict) else None
        bloco = dados.get("conversionReport") if isinstance(dados, dict) else None
        nodos = bloco.get("nodes") if isinstance(bloco, dict) else None
        if not isinstance(nodos, list):
            raise ErroShopee("Resposta de conversionReport sem lista de conversões.")

        resultado.paginas_consultadas += 1
        for idx, nodo in enumerate(nodos, 1):
            if not isinstance(nodo, dict):
                resultado.ignorados.append(f"Página {pagina}, item {idx}: formato inesperado.")
                continue
            conv_id = str(nodo.get("conversionId") or "").strip()
            if not conv_id or len(conv_id) > 64:
                resultado.ignorados.append(f"Página {pagina}, item {idx}: conversionId ausente ou inválido.")
                continue
            if conv_id in vistos:
                continue
            vistos.add(conv_id)

            status_bruto = str(nodo.get("conversionStatus") or "").strip()[:40]
            comissao_total = _decimal_precisao(nodo.get("totalCommission"), 9_999_999, "0.0001")
            if comissao_total is None:
                comissao_total = Decimal("0.0000")
            comissao_liquida = _decimal_precisao(nodo.get("netCommission"), 9_999_999, "0.0001")
            utm_content = str(nodo.get("utmContent") or "").strip()[:300]
            sub_ids = extrair_sub_ids_utm(utm_content)

            valor_pedido = Decimal("0.00")
            tem_valor_pedido = False
            qtd_itens = 0
            resumo_item = ""
            ordens = nodo.get("orders")
            if isinstance(ordens, list):
                for ordem in ordens:
                    if not isinstance(ordem, dict):
                        continue
                    itens = ordem.get("items")
                    if not isinstance(itens, list):
                        continue
                    for item in itens:
                        if not isinstance(item, dict):
                            continue
                        qtd = _inteiro(item.get("qty"), 100_000) or 1
                        qtd_itens += qtd
                        val = _decimal_precisao(item.get("actualAmount"), 9_999_999, "0.01")
                        if val is not None:
                            valor_pedido += val
                            tem_valor_pedido = True
                        if not resumo_item and isinstance(item.get("itemName"), str) and item["itemName"].strip():
                            resumo_item = item["itemName"].strip()[:300]

            resultado.registros.append(
                {
                    "conversion_id": conv_id,
                    "status_bruto": status_bruto,
                    "status": normalizar_status_conversao_shopee(status_bruto),
                    "sub_ids": sub_ids,
                    "sub_id_principal": sub_ids[0] if sub_ids else "",
                    "utm_content": utm_content,
                    "comissao_total": comissao_total,
                    "comissao_liquida": comissao_liquida,
                    "valor_pedido": valor_pedido.quantize(Decimal("0.01")) if tem_valor_pedido else None,
                    "quantidade_itens": qtd_itens,
                    "resumo_item": resumo_item,
                    "clicado_em": _timestamp_utc(nodo.get("clickTime")),
                    "comprado_em": _timestamp_utc(nodo.get("purchaseTime")),
                }
            )

        paginacao = bloco.get("pageInfo") if isinstance(bloco.get("pageInfo"), dict) else {}
        proximo_scroll = str(paginacao.get("scrollId") or "").strip()
        tem_proxima = bool(nodos and paginacao.get("hasNextPage") and proximo_scroll)
        if not tem_proxima:
            break
        if proximo_scroll in scrolls_vistos:
            resultado.truncado = True
            break
        if pagina == max_paginas:
            resultado.truncado = True
            break
        scrolls_vistos.add(proximo_scroll)
        scroll_id = proximo_scroll

    return resultado
