"""Coleta de anúncios e Radar Top 20 a partir do ranking oficial brasileiro do Mercado Livre."""

import json
import os
import re
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ErroColeta(Exception):
    """Falha operacional: não persistir uma coleta incompleta."""


class ErroHTTP(ErroColeta):
    def __init__(self, codigo):
        self.codigo = codigo
        super().__init__(f"API Mercado Livre retornou HTTP {codigo}.")


class CandidatoIncompleto(Exception):
    """Um resultado não pôde ser ligado a uma oferta comparável."""


class SemRedirecionamento(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # Authorization deve permanecer exclusivamente no host da API.


_CACHE_TOKEN_ML: dict[str, tuple[str, float]] = {}

CATEGORIAS_RADAR_ML: tuple[tuple[str, str], ...] = (
    ("MLB1574", "Casa, Móveis e Decoração"),
    ("MLB5726", "Eletrodomésticos"),
    ("MLB1051", "Celulares e Telefones"),
    ("MLB1648", "Informática"),
    ("MLB1000", "Eletrônicos, Áudio e Vídeo"),
    ("MLB1246", "Beleza e Cuidado Pessoal"),
    ("MLB1276", "Esportes e Fitness"),
    ("MLB1430", "Calçados, Roupas e Bolsas"),
    ("MLB1132", "Brinquedos e Hobbies"),
    ("MLB263532", "Ferramentas"),
)


def limpar_cache_token_ml() -> None:
    _CACHE_TOKEN_ML.clear()


def obter_token_ml_automatico(
    *,
    app_id: str | None = None,
    secret: str | None = None,
    access_token_fixo: str | None = None,
    forcar_renovacao: bool = False,
    transporte_oauth=None,
) -> str:
    """Obtém e guarda em memória um access_token via client_credentials (APP_ID + SECRET), sem login manual."""
    id_ef = (os.environ.get("ACHADINHOS_ML_APP_ID", "") if app_id is None else app_id).strip()
    sec_ef = (os.environ.get("ACHADINHOS_ML_SECRET", "") if secret is None else secret).strip()
    fixo_ef = (
        os.environ.get("ACHADINHOS_ML_ACCESS_TOKEN", "")
        if access_token_fixo is None
        else access_token_fixo
    ).strip()

    if id_ef and sec_ef:
        agora_mono = time.monotonic()
        em_cache = _CACHE_TOKEN_ML.get(id_ef)
        if not forcar_renovacao and em_cache and em_cache[1] > agora_mono:
            return em_cache[0]

        if transporte_oauth is not None:
            dados = transporte_oauth(id_ef, sec_ef)
        else:
            corpo = urlencode(
                {
                    "grant_type": "client_credentials",
                    "client_id": id_ef,
                    "client_secret": sec_ef,
                }
            ).encode("utf-8")
            req = Request(
                "https://api.mercadolibre.com/oauth/token",
                data=corpo,
                method="POST",
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
            )
            cliente = build_opener(SemRedirecionamento())
            try:
                with cliente.open(req, timeout=12) as resp:
                    bruto = resp.read(200_000)
            except HTTPError as erro:
                erro.close()
                if fixo_ef:
                    return fixo_ef
                raise ErroColeta(
                    f"Falha ao gerar token automático do Mercado Livre (HTTP {erro.code}). Confira ACHADINHOS_ML_APP_ID e ACHADINHOS_ML_SECRET."
                ) from None
            except (OSError, URLError, HTTPException):
                if fixo_ef:
                    return fixo_ef
                raise ErroColeta("Falha de conexão ao solicitar token automático ao Mercado Livre.") from None

            try:
                dados = json.loads(bruto)
            except (UnicodeError, ValueError):
                raise ErroColeta("Resposta JSON inválida ao solicitar token do Mercado Livre.") from None

        token_novo = str((dados or {}).get("access_token") or "").strip()
        if not token_novo:
            if fixo_ef:
                return fixo_ef
            raise ErroColeta("O Mercado Livre não retornou access_token para as credenciais informadas.")

        try:
            expira_seg = int((dados or {}).get("expires_in") or 21600)
        except (TypeError, ValueError):
            expira_seg = 21600
        ttl = max(60, expira_seg - 300)
        _CACHE_TOKEN_ML[id_ef] = (token_novo, time.monotonic() + ttl)
        return token_novo

    if fixo_ef:
        return fixo_ef

    raise ErroColeta(
        "Configure ACHADINHOS_ML_APP_ID e ACHADINHOS_ML_SECRET (ou ACHADINHOS_ML_ACCESS_TOKEN) no arquivo .env."
    )


def _transporte_http(token):
    if not isinstance(token, str) or not token.strip():
        raise ErroColeta("Informe o token de acesso à API do Mercado Livre.")
    if not all(33 <= ord(c) <= 126 for c in token):
        raise ErroColeta("Token de acesso com formato inválido.")
    cliente = build_opener(SemRedirecionamento())

    def consultar(caminho):
        requisicao = Request(
            "https://api.mercadolibre.com" + caminho,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        try:
            with cliente.open(requisicao, timeout=12) as resposta:
                bruto = resposta.read(2_000_001)
        except HTTPError as erro:
            erro.close()
            raise ErroHTTP(erro.code) from None
        except (OSError, URLError, HTTPException):
            raise ErroColeta("Falha de conexão ou tempo excedido ao consultar a API.") from None
        if len(bruto) > 2_000_000:
            raise ErroColeta("A resposta da API excedeu o tamanho esperado.")
        try:
            dados = json.loads(bruto, parse_float=Decimal)
        except (UnicodeError, ValueError, RecursionError):
            raise ErroColeta("Resposta JSON inválida da API.") from None
        if not isinstance(dados, dict):
            raise ErroColeta("Formato inesperado na resposta da API.")
        return dados

    return consultar


@dataclass
class ResultadoColeta:
    registros: list[dict] = field(default_factory=list)
    ignorados: list[str] = field(default_factory=list)


def _id_mlb(valor, *, usuario=False):
    prefixo = "MLBU" if usuario else "MLB"
    return isinstance(valor, str) and re.fullmatch(prefixo + r"[0-9]{1,24}", valor)


def _numero_id(valor):
    if type(valor) not in (int, str) or not re.fullmatch(r"[1-9][0-9]{0,23}", str(valor)):
        raise CandidatoIncompleto("ID de vendedor ou variante ausente ou inválido")
    return str(valor)


def _resolver_anuncio(tipo, identificador, consultar):
    """Resolve o destaque para um ID de item e, quando conhecido, seu vendedor."""
    if tipo == "ITEM":
        return identificador, None
    if tipo == "PRODUCT":
        produto = consultar(f"/products/{identificador}")
        vencedor = produto.get("buy_box_winner")
        if produto.get("id") != identificador or not isinstance(vencedor, dict):
            raise CandidatoIncompleto("produto sem anúncio vencedor confirmado")
        vendedor = vencedor.get("seller_id")
        return vencedor.get("item_id"), _numero_id(vendedor) if vendedor is not None else None

    produto = consultar(f"/user-products/{identificador}")
    if produto.get("id") != identificador:
        raise CandidatoIncompleto("produto do vendedor divergente")
    vendedor = _numero_id(produto.get("user_id"))
    busca = consultar(
        f"/users/{vendedor}/items/search?user_product_id={identificador}&status=active&limit=1"
    )
    itens = busca.get("results")
    if not isinstance(itens, list) or not itens:
        raise CandidatoIncompleto("produto do vendedor sem anúncio ativo retornado")
    return itens[0], vendedor


def _url_produto(url):
    if not isinstance(url, str) or len(url) > 2048 or "\\" in url or any(c.isspace() for c in url):
        raise CandidatoIncompleto("endereço do anúncio inválido")
    try:
        partes = urlsplit(url)
        host = partes.hostname or ""
        permitido = (
            (host == "mercadolivre.com.br" or host.endswith(".mercadolivre.com.br"))
            and partes.scheme in {"http", "https"} and partes.path.strip("/")
            and partes.password is None and partes.username is None and partes.port is None
        )
    except ValueError:
        permitido = False
    if not permitido:
        raise CandidatoIncompleto("endereço do anúncio não corresponde ao marketplace brasileiro")
    return partes._replace(scheme="https").geturl()


def _selecionar_variantes(item, tipo, destaque):
    variacoes = item.get("variations")
    if not isinstance(variacoes, list):
        raise CandidatoIncompleto("variante ou preço por variante não confirmado")

    chave_vinculo = (
        ("user_product_id" if tipo == "USER_PRODUCT" else "catalog_product_id")
        if tipo in {"USER_PRODUCT", "PRODUCT"}
        else None
    )

    if not variacoes:
        if chave_vinculo and item.get(chave_vinculo) != destaque:
            raise CandidatoIncompleto("anúncio sem vínculo confirmado com o produto do ranking")
        variante = item.get("user_product_id") or "padrao"
        if variante != "padrao" and not _id_mlb(variante, usuario=True):
            raise CandidatoIncompleto("identificador do produto de vendedor inválido")
        quantidade = item.get("available_quantity")
        if type(quantidade) is not int or quantidade < 0:
            raise CandidatoIncompleto("estoque ou estado do anúncio desconhecido")
        return [(variante, quantidade)]

    validadas = []
    precos_nominais = set()
    for var in variacoes:
        if not isinstance(var, dict):
            raise CandidatoIncompleto("variante inválida")
        var_id = _numero_id(var.get("id"))
        quantidade = var.get("available_quantity")
        if type(quantidade) is not int or quantidade < 0:
            raise CandidatoIncompleto("estoque ou estado do anúncio desconhecido")
        if var.get("price") is not None:
            try:
                preco_var = Decimal(str(var["price"]))
                if not preco_var.is_finite() or preco_var <= 0:
                    raise CandidatoIncompleto("preço por variante inválido")
                precos_nominais.add(preco_var.quantize(Decimal("0.01")))
            except InvalidOperation:
                raise CandidatoIncompleto("preço por variante inválido") from None
        validadas.append((var_id, quantidade, var))

    if len(variacoes) > 1 and len(precos_nominais) > 1:
        raise CandidatoIncompleto("preço divergente entre variações não confirmado em sale_price")

    if chave_vinculo:
        vinculadas = [
            (var_id, qtd)
            for var_id, qtd, var in validadas
            if var.get(chave_vinculo) == destaque
        ]
        if vinculadas:
            return vinculadas
        if item.get(chave_vinculo) != destaque:
            raise CandidatoIncompleto("anúncio sem vínculo confirmado com o produto do ranking")

    return [(var_id, qtd) for var_id, qtd, _ in validadas]


def _medir_item(item, tipo, destaque, categoria, anuncio, vendedor_esperado, posicao,
                observado_em, consultar):
    if item.get("id") != anuncio or item.get("site_id") != "MLB" or not _id_mlb(item.get("category_id")):
        raise CandidatoIncompleto("anúncio, site ou categoria de origem inválidos")
    vendedor = _numero_id(item.get("seller_id"))
    if vendedor_esperado and vendedor != vendedor_esperado:
        raise CandidatoIncompleto("vendedor divergente")
    if item.get("status") not in {"active", "paused", "closed"}:
        raise CandidatoIncompleto("estoque ou estado do anúncio desconhecido")
    pares_variantes = _selecionar_variantes(item, tipo, destaque)
    titulo = item.get("title")
    if not isinstance(titulo, str) or not titulo.strip() or len(titulo) > 300:
        raise CandidatoIncompleto("título inválido")
    url = _url_produto(item.get("permalink"))
    preco_venda = consultar(f"/items/{anuncio}/sale_price?context=channel_marketplace")
    try:
        preco = Decimal(str(preco_venda.get("amount")))
        if (preco_venda.get("currency_id") != "BRL" or not preco.is_finite()
                or not 0 < preco < 10**10 or preco != preco.quantize(Decimal("0.01"))):
            raise CandidatoIncompleto("preço em reais não confirmado")
    except InvalidOperation:
        raise CandidatoIncompleto("preço de venda inválido") from None
    preco_final = preco.quantize(Decimal("0.01"))
    ativo = item["status"] == "active"
    return [
        dict(
            plataforma="mercado_livre",
            anuncio_id=anuncio,
            vendedor_id=vendedor,
            variante=variante,
            titulo=titulo.strip(),
            url=url,
            categoria=categoria,
            observado_em=observado_em,
            preco=preco_final,
            disponivel=ativo and quantidade > 0,
            posicao=posicao if tipo == "ITEM" else None,
            elegivel=None,
        )
        for variante, quantidade in pares_variantes
    ]


def coletar_categoria(categoria_id, *, token, observado_em, limite=20, transporte=None):
    """Até 20 posições, com no máximo quatro consultas adicionais por candidato."""
    if not _id_mlb(categoria_id) or type(limite) is not int or not 1 <= limite <= 20:
        raise ErroColeta("Informe uma categoria MLB numérica e limite entre 1 e 20.")
    consultar = transporte if transporte is not None else _transporte_http(token)
    ranking = consultar(f"/highlights/MLB/category/{categoria_id}")
    consulta = ranking.get("query_data")
    lista = ranking.get("content")
    if (not isinstance(consulta, dict) or consulta.get("id") != categoria_id
            or consulta.get("highlight_type") != "BEST_SELLER" or consulta.get("criteria") != "CATEGORY"
            or not isinstance(lista, list) or len(lista) > 20):
        raise ErroColeta("Resposta de ranking incompatível com a categoria consultada.")
    resultado = ResultadoColeta()
    unicos = {}
    for candidato in lista[:limite]:
        referencia = "Candidato"
        try:
            if not isinstance(candidato, dict):
                raise CandidatoIncompleto("formato inesperado")
            tipo = candidato.get("type")
            ident = candidato.get("id")
            if tipo not in ("ITEM", "PRODUCT", "USER_PRODUCT") or not _id_mlb(ident, usuario=tipo == "USER_PRODUCT"):
                raise CandidatoIncompleto("tipo ou ID não reconhecido")
            referencia = f"{tipo} {ident}"
            posicao = candidato.get("position")
            if type(posicao) is not int or not 1 <= posicao <= 20:
                posicao = None
            anuncio, vendedor = _resolver_anuncio(tipo, ident, consultar)
            if not _id_mlb(anuncio):
                raise CandidatoIncompleto("identificador do anúncio inválido")
            item = consultar(f"/items/{anuncio}")
            registros_item = _medir_item(
                item, tipo, ident, categoria_id, anuncio, vendedor, posicao,
                observado_em, consultar,
            )
            for registro in registros_item:
                chave = (anuncio, registro["vendedor_id"], registro["variante"])
                if chave not in unicos or tipo == "ITEM":
                    unicos[chave] = registro
        except ErroHTTP as erro:
            if erro.codigo not in {403, 404, 410}:
                raise
            resultado.ignorados.append(f"{referencia}: detalhe indisponível (HTTP {erro.codigo}).")
        except CandidatoIncompleto as erro:
            resultado.ignorados.append(f"{referencia}: {erro}.")
    resultado.registros = list(unicos.values())
    return resultado


@dataclass(frozen=True)
class ItemRadarML:
    posicao: int
    tipo: str
    identificador: str
    titulo: str
    url: str
    imagem_url: str = ""
    dominio_catalogo: str = ""
    preco: Decimal | None = None
    detalhe_restrito: bool = False


@dataclass
class ResultadoRadarML:
    categoria_id: str
    itens: list[ItemRadarML] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)


def _https_imagem_ml(url: str) -> str:
    if not isinstance(url, str) or not url.strip():
        return ""
    limpa = url.strip()
    if limpa.startswith("http://"):
        limpa = "https://" + limpa[7:]
    try:
        partes = urlsplit(limpa)
        host = (partes.hostname or "").lower()
    except ValueError:
        return ""
    if partes.scheme != "https" or not (
        host.endswith(".mlstatic.com") or host == "mlstatic.com"
    ):
        return ""
    return limpa


def consultar_radar_top20_ml(
    categoria_id: str,
    *,
    token: str | None = None,
    limite: int = 20,
    transporte=None,
) -> ResultadoRadarML:
    """Lista o Top 20 mais vendidos de uma categoria MLB para abrir no Chrome e capturar em 1 clique."""
    if not _id_mlb(categoria_id) or type(limite) is not int or not 1 <= limite <= 20:
        raise ErroColeta("Informe uma categoria MLB válida (ex.: MLB1574) e limite entre 1 e 20.")

    if transporte is not None:
        consultar = transporte
    else:
        credencial = token.strip() if isinstance(token, str) and token.strip() else obter_token_ml_automatico()
        consultar = _transporte_http(credencial)

    ranking = consultar(f"/highlights/MLB/category/{categoria_id}")
    consulta = ranking.get("query_data")
    lista = ranking.get("content")
    if (
        not isinstance(consulta, dict)
        or consulta.get("id") != categoria_id
        or consulta.get("highlight_type") != "BEST_SELLER"
        or not isinstance(lista, list)
    ):
        raise ErroColeta("Resposta de ranking incompatível com a categoria consultada.")

    radar = ResultadoRadarML(categoria_id=categoria_id)
    for indice, candidato in enumerate(lista[:limite], 1):
        if not isinstance(candidato, dict):
            continue
        tipo = str(candidato.get("type") or "").strip().upper()
        ident = str(candidato.get("id") or "").strip().upper()
        if tipo not in {"PRODUCT", "ITEM", "USER_PRODUCT"} or not _id_mlb(
            ident, usuario=(tipo == "USER_PRODUCT")
        ):
            radar.avisos.append(f"Posição #{indice}: candidato {tipo or '?'} inválido ignorado.")
            continue
        pos = candidato.get("position")
        posicao = pos if type(pos) is int and 1 <= pos <= 20 else indice

        if tipo == "PRODUCT":
            url_padrao = f"https://www.mercadolivre.com.br/p/{ident}"
            try:
                prod = consultar(f"/products/{ident}")
                titulo = str(prod.get("name") or "").strip() or f"Produto de Catálogo #{posicao} ({ident})"
                permalink = str(prod.get("permalink") or "").strip()
                try:
                    url_final = _url_produto(permalink) if permalink else url_padrao
                except CandidatoIncompleto:
                    url_final = url_padrao
                fotos = prod.get("pictures")
                img = ""
                if isinstance(fotos, list) and fotos and isinstance(fotos[0], dict):
                    img = _https_imagem_ml(str(fotos[0].get("url") or ""))
                dominio = str(prod.get("domain_id") or "").strip()
                preco_bb: Decimal | None = None
                vencedor = prod.get("buy_box_winner")
                if isinstance(vencedor, dict) and vencedor.get("price") is not None:
                    try:
                        p = Decimal(str(vencedor["price"])).quantize(Decimal("0.01"))
                        if p > 0:
                            preco_bb = p
                    except InvalidOperation:
                        preco_bb = None
                radar.itens.append(
                    ItemRadarML(
                        posicao=posicao,
                        tipo=tipo,
                        identificador=ident,
                        titulo=titulo[:300],
                        url=url_final,
                        imagem_url=img,
                        dominio_catalogo=dominio,
                        preco=preco_bb,
                        detalhe_restrito=False,
                    )
                )
            except ErroHTTP as erro:
                if erro.codigo not in {403, 404, 410}:
                    raise
                radar.itens.append(
                    ItemRadarML(
                        posicao=posicao,
                        tipo=tipo,
                        identificador=ident,
                        titulo=f"Produto Mais Vendido #{posicao} ({ident})",
                        url=url_padrao,
                        detalhe_restrito=True,
                    )
                )
        elif tipo == "ITEM":
            url_padrao = f"https://produto.mercadolivre.com.br/MLB-{ident[3:]}"
            try:
                item = consultar(f"/items/{ident}")
                titulo = str(item.get("title") or "").strip() or f"Anúncio #{posicao} ({ident})"
                permalink = str(item.get("permalink") or "").strip()
                try:
                    url_final = _url_produto(permalink) if permalink else url_padrao
                except CandidatoIncompleto:
                    url_final = url_padrao
                img = _https_imagem_ml(str(item.get("secure_thumbnail") or item.get("thumbnail") or ""))
                fotos = item.get("pictures")
                if isinstance(fotos, list) and fotos and isinstance(fotos[0], dict):
                    img = _https_imagem_ml(str(fotos[0].get("secure_url") or fotos[0].get("url") or "")) or img
                preco_it: Decimal | None = None
                if item.get("price") is not None:
                    try:
                        p = Decimal(str(item["price"])).quantize(Decimal("0.01"))
                        if p > 0:
                            preco_it = p
                    except InvalidOperation:
                        preco_it = None
                radar.itens.append(
                    ItemRadarML(
                        posicao=posicao,
                        tipo=tipo,
                        identificador=ident,
                        titulo=titulo[:300],
                        url=url_final,
                        imagem_url=img,
                        preco=preco_it,
                        detalhe_restrito=False,
                    )
                )
            except ErroHTTP as erro:
                if erro.codigo not in {403, 404, 410}:
                    raise
                radar.itens.append(
                    ItemRadarML(
                        posicao=posicao,
                        tipo=tipo,
                        identificador=ident,
                        titulo=f"Anúncio Mais Vendido #{posicao} ({ident} · abra no Chrome p/ ver preço)",
                        url=url_padrao,
                        detalhe_restrito=True,
                    )
                )
        else:  # USER_PRODUCT
            url_padrao = f"https://www.mercadolivre.com.br/up/{ident}"
            try:
                up = consultar(f"/user-products/{ident}")
                titulo = str(up.get("name") or "").strip() or f"Produto #{posicao} ({ident})"
                radar.itens.append(
                    ItemRadarML(
                        posicao=posicao,
                        tipo=tipo,
                        identificador=ident,
                        titulo=titulo[:300],
                        url=url_padrao,
                        dominio_catalogo=str(up.get("domain_id") or "").strip(),
                        detalhe_restrito=False,
                    )
                )
            except ErroHTTP as erro:
                if erro.codigo not in {403, 404, 410}:
                    raise
                radar.itens.append(
                    ItemRadarML(
                        posicao=posicao,
                        tipo=tipo,
                        identificador=ident,
                        titulo=f"Mais Vendido #{posicao} ({ident} · abra no Chrome p/ capturar)",
                        url=url_padrao,
                        detalhe_restrito=True,
                    )
                )

    return radar
