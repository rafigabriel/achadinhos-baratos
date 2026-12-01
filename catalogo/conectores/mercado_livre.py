"""Coleta de anúncios a partir do ranking oficial brasileiro do Mercado Livre."""

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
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
