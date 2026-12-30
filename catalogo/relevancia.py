"""Sinais explícitos de intenção da busca e de produto incompatível."""
import re
from unicodedata import normalize


def normalizar(texto):
    sem_acentos = normalize("NFKD", texto.casefold()).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", sem_acentos))


_PET = re.compile(r"\b(?:pets?|petshop|pet shop|animais de estimacao)\b")
_ANIMAL = re.compile(
    r"\b(?:gatos?|gatinhos?|cachorros?|cachorrinhos?|cao|caes|canin[ao]s?|felin[ao]s?|"
    r"animais|animal|hamsters?|chinchilas?|passaros?|aves?|coelhos?|roedores|racao|racoes|comedouros?|"
    r"bebedouros?|coleiras?|mordedor(?:es)?|arranhador(?:es)?|catnip|petiscos?|veterinari[ao]s?)\b"
)
_EMBALAGEM = re.compile(
    r"\b(?:bombonas?|galao|galoes|garrafas?|garrafinhas?|frascos?|embalagem|embalagens|"
    r"vasilhames?|pre formas?|potes?|plastico|polietileno|reciclagem|reciclado|resina)\b"
)
_INFANTIL = re.compile(
    r"\b(?:bebes?|infantil|infantis|criancas?|meninos?|meninas?|kids|baby|recem nascid[oa]s?|"
    r"escolar|bonecas?|bonecos?|patrulha canina|pelucia infantil|brinquedo infantil|"
    r"montessori|pedagogic[oa]s?|didatic[oa]s?|chocalhos?)\b"
)
_USO_PET_EXPLICITO = re.compile(
    r"\b(?:(?:para|pra|de|uso)\s+(?:pets?|caes|cao|cachorros?|cachorrinhos?|gatos?|gatinhos?|animais)|"
    r"petshop|pet shop|mordedor(?:es)?\s+(?:pet|para|de)|arranhador(?:es)?|catnip|racao|racoes|"
    r"comedouros?|bebedouros?\s+(?:pet|para)|coleiras?|guia\s+pet|caminhas?\s+pet|tapete higienico|veterinari[ao]s?)\b"
)
_TOALHA_TECIDO = re.compile(r"\b(?:toalhas?\s+(?:de\s+)?(?:banho|rosto|praia|banhao|corpo)|jogo\s+(?:de\s+)?banho)\b")
_TOALHA_UMEDECIDA = re.compile(r"\b(?:toalhas?|lencos?)\s+umedecid[ao]s?\b")
_TERMO_ACESSORIO = re.compile(
    r"\b(?:capas?|capinhas?|cases?|peliculas?|refil|refis|reposicao|pecas?|suportes?|"
    r"estojos?|cabos?|tampas?|borrachas?|filtros?|adaptador(?:es)?|bolsas?|organizador(?:es)?|"
    r"porta|bases?|carregador(?:es)?|reparo)\b"
)
_INICIO_ACESSORIO_REPOSICAO = re.compile(
    r"^(?:kit\s+(?:com\s+)?\d+\s+)?(?:capas?|capinhas?|cases?|peliculas?|refil|refis|"
    r"pecas?\s+de\s+reposicao|estojos?|tampas?\s+avulsas?|filtros?\s+de\s+reposicao|"
    r"borrachas?\s+de\s+vedacao)\b.*\b(?:para|pra|de|compativel)\b"
)


def incompatibilidade_busca(termo, titulo):
    """Detecta divergências explícitas de material, público ou tipo sem exigir repetição literal."""
    consulta = normalizar(termo or "")
    if not consulta:
        return ""
    produto = normalizar(titulo or "")
    if not produto:
        return ""

    # 1. Plástico/embalagem PET em buscas por produtos para animais.
    if _PET.search(consulta) and not (_EMBALAGEM.search(consulta) and not _ANIMAL.search(consulta)):
        if not (_ANIMAL.search(produto) or re.search(r"\b(?:para|pra|de uso) pets?\b", produto)):
            if _EMBALAGEM.search(produto) and _PET.search(produto):
                return "PET no título indica material ou embalagem, sem indicação de uso para animais."

    # 2. Produto infantil/bebê em buscas voltadas para animais de estimação.
    if (_PET.search(consulta) or _ANIMAL.search(consulta)) and not _INFANTIL.search(consulta):
        if _INFANTIL.search(produto) and not _USO_PET_EXPLICITO.search(produto):
            return "Produto infantil ou de bebê incompatível com busca voltada para animais."

    # 3. Toalha ou lenço umedecido em buscas por toalha de banho/rosto.
    if _TOALHA_TECIDO.search(consulta) and not _TOALHA_UMEDECIDA.search(consulta) and not _INFANTIL.search(consulta):
        if _TOALHA_UMEDECIDA.search(produto):
            return "Toalha ou lenço umedecido incompatível com busca por toalha de banho."

    # 4. Acessório ou peça de reposição quando a consulta busca o produto principal.
    if not _TERMO_ACESSORIO.search(consulta) and _INICIO_ACESSORIO_REPOSICAO.search(produto):
        return "Acessório ou peça de reposição incompatível com busca pelo produto principal."

    return ""
