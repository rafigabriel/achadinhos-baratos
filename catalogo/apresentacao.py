"""Layout configurável por canal, copy de conversão via Gemini IA (com fallback)."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
from http.client import HTTPException
import io
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PIL import Image


_SEM_IA = ContextVar("sem_ia_externa", default=False)


@contextmanager
def sem_ia_externa():
    token = _SEM_IA.set(True)
    try:
        yield
    finally:
        _SEM_IA.reset(token)


VARIAVEL_GEMINI_API_KEY = "ACHADINHOS_GEMINI_API_KEY"
VARIAVEL_GEMINI_MODEL = "ACHADINHOS_GEMINI_MODEL"
MODELO_GEMINI_PADRAO = "gemini-3.5-flash-lite"
DESCONTO_FORTE_PERCENTUAL = 40
EMOJIS_GANCHO = re.compile(r"[\u2600-\u27bf\ufe0f\u200d\U0001f1e6-\U0001f1ff\U0001f300-\U0001faff]+")
GANCHO_NEUTRALIZADOR = "Um aliado para controlar odores no dia a dia"
NEUTRALIZADOR_DE_ODORES = re.compile(r"\bneutraliza(?:dor(?:es)?|nte(?:s)?)\s+de\s+odor(?:es)?\b", re.IGNORECASE)
MENCAO_A_PET = re.compile(r"\b(?:pets?|cães|cão|cachorr[oa]s?|gat[oa]s?|felinos?|caninos?)\b", re.IGNORECASE)
PROMESSA_ABSOLUTA = re.compile(
    r"\b(?:nunca mais|para sempre|de uma vez por todas|garantid[oa]s?|infal[ií]vel|"
    r"zero (?:cheiro|odores?|riscos?|esforço)|sem (?:nenhum )?(?:risco|esforço)|"
    r"(?:elimina|remove) (?:todo|toda|todos|todas|qualquer)|acaba com|diga adeus)\b",
    re.IGNORECASE,
)
ORIENTACAO_GANCHO = (
    "Use português do Brasil e descreva uma utilidade concreta sustentada pelo título do produto. "
    "A categoria serve para orientar o tom, mas não comprova indicação de uso, público ou benefício. "
    "Sem promessas absolutas, exageros, superlativos ou construções com dupla negação. "
    "Se não houver um benefício claro, descreva o uso de forma simples. "
    "Exemplo para um neutralizador de odores: 'Um aliado para controlar odores no dia a dia'. "
    "Só mencione pets, locais de uso ou outras indicações específicas se constarem no título."
)


@dataclass(frozen=True)
class CopyConversao:
    gancho: str
    titulo_limpo: str
    usou_ia: bool = False


GANCHOS_CAIXA_ALTA_POR_CHAVE: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("mala", "viagem", "vácuo", "vacuo", "saco organizador", "necessaire"),
        (
            "PRA ORGANIZAR A MALA É UMA BELEZA 🛍️",
            "SÓ QUEM VIAJA SABE A FALTA QUE ISSO FAZ 🧳✨",
            "UM ACHADO PRA ORGANIZAR SUAS COISAS 🧳",
        ),
    ),
    (
        ("vestido", "conjunto", "saia", "blusa", "colete", "plus size", "feminino", "elegância", "calça", "moda"),
        (
            "PURA ELEGÂNCIA E VESTE SUPER BEM 👗✨",
            "LOOK LINDO PRA ARRASAR SEM GASTAR MUITO 👗💖",
            "UMA IDEIA PRA VARIAR O LOOK DO DIA ✨",
        ),
    ),
    (
        ("tênis", "tenis", "corrida", "academia", "treino", "dry fit", "esporte", "camiseta"),
        (
            "CONFORTO TOTAL PRO TREINO E PRO DIA A DIA 👟🔥",
            "UM ACHADINHO PRA ROTINA DE TREINO 🏃",
        ),
    ),
    (
        ("cozinha", "pote", "panela", "air fryer", "fritadeira", "chaleira", "balança", "garrafa", "térmica", "copo"),
        (
            "PRATICIDADE TOTAL NA SUA COZINHA 🍳✨",
            "QUEM TEM EM CASA NÃO FICA MAIS SEM 🏠🔥",
            "FACILITA DEMAIS A ROTINA NA COZINHA 🍽️✨",
        ),
    ),
    (
        ("organizador", "prateleira", "armário", "banheiro", "cesto", "cabide", "casa", "limpeza", "aspirador", "mop"),
        (
            "CASA ORGANIZADA É OUTRA VIDA 🏠✨",
            "UMA IDEIA PRA ORGANIZAR A CASA 🧺",
            "PRATICIDADE QUE FAZ TODA A DIFERENÇA EM CASA 🏡🛍️",
        ),
    ),
    (
        ("fone", "bluetooth", "carregador", "cabo", "caixa de som", "gamer", "mouse", "teclado", "smartwatch", "relógio"),
        (
            "QUALIDADE SURPREENDENTE PELO PREÇO 🎧⚡",
            "UPGRADE CERTEIRO PRO SEU DIA A DIA 📱🔥",
            "TECNOLOGIA BOA E BARATA DE VERDADE ⚡🛍️",
        ),
    ),
    (
        ("perfume", "hidratante", "skincare", "maquiagem", "cabelo", "secador", "escova", "beleza", "creme"),
        (
            "AUTOCUIDADO MARAVILHOSO CABENDO NO BOLSO ✨💖",
            "QUERIDINHO DE BELEZA COM PREÇO ESPECIAL 💄✨",
        ),
    ),
    (
        ("segurança", "camera", "câmera", "fechadura", "alarme", "cadeado", "sensor"),
        (
            "UM ACHADO PRA QUEM ESTÁ CUIDANDO DA CASA 🔒",
            "UMA OPÇÃO PRA CONFERIR NO SEU PROJETO DE SEGURANÇA 🏠",
        ),
    ),
)

GANCHOS_CAIXA_ALTA_GERAIS: tuple[str, ...] = (
    "ACHADINHO CERTEIRO PRA APROVEITAR HOJE 🛍️✨",
    "OLHA ESSE PREÇO QUE ACABOU DE APARECER 🔥🛍️",
    "CUSTO-BENEFÍCIO DIFÍCIL DE BATER 💥✨",
)

TERMOS_RUIDO_SEO_TITULO: tuple[str, ...] = (
    "envio imediato",
    "pronta entrega",
    "nota fiscal",
    "com nf",
    "promoção relâmpago",
    "promocao relampago",
    "super oferta",
    "oferta relâmpago",
    "oferta especial",
    "preço baixo",
    "preco baixo",
    "queima de estoque",
    "frete rápido",
    "frete rapido",
    "lançamento",
    "lancamento",
    "100% original",
    "alta qualidade",
    "melhor custo benefício",
    "melhor custo beneficio",
    "custo benefício",
    "custo beneficio",
    "cores disponíveis",
    "cores disponiveis",
    "várias cores",
    "varias cores",
    "produto novo",
)

GANCHOS_POR_PALAVRA_CHAVE: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("segurança", "camera", "câmera", "fechadura", "alarme", "cadeado"),
        (
            "Mais segurança pra sua casa gastando pouco!",
            "Proteção extra pro seu dia a dia com preço conferido!",
        ),
    ),
    (
        ("cozinha", "pote", "panela", "chaleira", "balança", "térmico", "termico", "garrafa", "copo"),
        (
            "Mais praticidade e organização na sua cozinha!",
            "Achadinho certeiro pra facilitar sua rotina em casa!",
            "Utensílio prático que faz diferença no dia a dia!",
        ),
    ),
    (
        ("banheiro", "organizador", "suporte", "prateleira", "armazenamento", "casa", "cobertor"),
        (
            "Casa mais organizada sem precisar gastar muito!",
            "Solução inteligente pra ganhar espaço em casa!",
            "Organização prática com ótimo custo-benefício!",
        ),
    ),
    (
        ("esporte", "corrida", "dry fit", "academia", "treino", "camiseta", "tênis", "tenis", "moda", "vestido"),
        (
            "Conforto e leveza pro seu dia a dia pagando pouco!",
            "Visual renovado sem pesar no bolso!",
            "Peça versátil com ótimo custo-benefício!",
        ),
    ),
    (
        ("fone", "bluetooth", "carregador", "cabo", "eletrônico", "eletronico", "gamer", "mouse", "teclado"),
        (
            "Tecnologia prática pro dia a dia por um ótimo preço!",
            "Upgrade certeiro nos seus acessórios sem gastar muito!",
        ),
    ),
    (
        ("perfume", "body splash", "beleza", "hidratante", "cabelo", "maquiagem", "skincare"),
        (
            "Autocuidado de qualidade cabendo no orçamento!",
            "Achadinho de beleza super procurado!",
        ),
    ),
)

GANCHOS_GERAIS: tuple[str, ...] = (
    "Achadinho com preço conferido pra aproveitar hoje!",
    "Ótima oportunidade pra economizar de verdade!",
    "Praticidade pro dia a dia pagando menos!",
)

DOMINIOS_IMAGEM_PERMITIDOS: tuple[str, ...] = (
    "shopee.com.br",
    "shopeemobile.com",
    "susercontent.com",
    "mlstatic.com",
    "mercadolivre.com.br",
    "mercadolibre.com",
)


class ErroMidiaOferta(RuntimeError):
    """Falha controlada ao obter ou processar a imagem do produto (aciona fallback de texto)."""


class _RedirecionamentoSeguroImagem(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not validar_url_imagem_segura(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def validar_url_imagem_segura(url: str) -> str:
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
    if not any(host == dom or host.endswith("." + dom) for dom in DOMINIOS_IMAGEM_PERMITIDOS):
        return ""
    return limpa


def gerar_gancho_deterministico(titulo: str, categoria: str, anuncio_id: str = "") -> str:
    """Seleciona de forma determinística uma abertura natural adequada ao tema da oferta."""
    if NEUTRALIZADOR_DE_ODORES.search(titulo or ""):
        return GANCHO_NEUTRALIZADOR
    contexto = titulo.lower()
    semente = f"{anuncio_id}:{titulo}:{categoria}".encode("utf-8")
    indice_hash = int.from_bytes(hashlib.sha256(semente).digest()[:4], "big")

    for chaves, opcoes in GANCHOS_POR_PALAVRA_CHAVE:
        if any(chave in contexto for chave in chaves):
            return opcoes[indice_hash % len(opcoes)]
    return GANCHOS_GERAIS[indice_hash % len(GANCHOS_GERAIS)]


# O nicho da busca não é evidência de uma função ou característica do produto.
_TEMAS_GANCHO = tuple(re.compile(p, re.I) for p in (
    r"\b(?:caf[eé]s?|cafeteiras?|espresso|expresso|cappuccino)\b",
    r"\b(?:fone[s]?|áudio|músicas?|ouvir|escutar|headphones?|som|ouvidos?)\b",
    r"\b(?:roupas?|lavanderia|lavadora[s]?)\b",
    r"\b(?:cozinha[r]?|panelas?|receitas?|refeições|alimentos?)\b",
    r"\b(?:viagem|viajar|malas?|bagagem)\b",
    r"\b(?:crianças?|bebês?|infantil)\b",
    r"\b(?:impermeável|à prova d['’ ]água)\b",
    r"\b(?:visão noturna|infravermelho)\b",
))
_MEDIDAS = re.compile(
    r"\d+(?:[.,]\d+)?\s*(?:volts?|v|watts?|kw|w|mah|ml|litros?|l|kg|mg|g|cm|mm|m|gb|tb|unidades?|un|peças?)\b",
    re.I,
)


def _especificacoes(texto):
    return [re.sub(r"\s+", "", m.lower()).replace(",", ".") for m in _MEDIDAS.findall(texto)]


def _sanitizar_gancho_ia(texto_bruto: str, titulo: str, *, limite_chars: int = 120) -> str:
    if not isinstance(texto_bruto, str) or not texto_bruto.strip():
        return ""
    linha = texto_bruto.strip().splitlines()[0].strip().strip("\"'“”‘’")
    linha = re.sub(r"\s+", " ", linha)
    # Bloqueia qualquer tentativa da IA de inventar preços, porcentagens, URLs ou códigos de cupom.
    if (
        not linha
        or len(linha) > limite_chars
        or len(linha) < 8
        or "http://" in linha.lower()
        or "https://" in linha.lower()
        or "r$" in linha.lower()
        or "%" in linha
        or "cupom" in linha.lower()
        or re.search(r"\d{2,}", linha)
        or PROMESSA_ABSOLUTA.search(linha)
        or any(tema.search(linha) and not tema.search(titulo or "") for tema in _TEMAS_GANCHO)
        or (MENCAO_A_PET.search(linha) and not MENCAO_A_PET.search(titulo or ""))
    ):
        return ""
    return linha


def gerar_gancho_oferta(
    *,
    titulo: str,
    categoria: str,
    anuncio_id: str = "",
    usar_ia: bool = False,
    api_key: str | None = None,
    modelo: str | None = None,
    cliente_http=None,
) -> str:
    """Gera o gancho criativo de 1 linha via Gemini API (se ativa) ou fallback determinístico."""
    fallback = gerar_gancho_deterministico(titulo, categoria, anuncio_id)
    if not usar_ia or _SEM_IA.get():
        return fallback

    chave = (os.environ.get(VARIAVEL_GEMINI_API_KEY, "") if api_key is None else api_key).strip()
    if not chave:
        return fallback

    modelo_efetivo = (
        os.environ.get(VARIAVEL_GEMINI_MODEL, MODELO_GEMINI_PADRAO) if modelo is None else modelo
    ).strip() or MODELO_GEMINI_PADRAO

    prompt = (
        "Escreva APENAS UMA frase curta e natural em português do Brasil (máximo 75 caracteres) "
        "destacando o benefício prático deste produto para abrir uma oferta de grupo. "
        "REGRAS ESTRITAS: NÃO cite preços, NÃO cite descontos ou porcentagens, NÃO cite cupons, "
        "NÃO use links nem aspas.\n"
        f"{ORIENTACAO_GANCHO}\n"
        f"Categoria: {categoria}\n"
        f"Produto: {titulo}"
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo_efetivo}:generateContent"
    corpo = json.dumps(
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.6,
                "maxOutputTokens": 45,
            },
        }
    ).encode("utf-8")
    req = Request(
        url,
        data=corpo,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "x-goog-api-key": chave,
        },
        method="POST",
    )
    executor = cliente_http or build_opener().open
    try:
        with executor(req, timeout=6) as resp:
            dados = json.loads(resp.read(200_000).decode("utf-8"))
        candidatos = dados.get("candidates") or []
        partes = (((candidatos[0] or {}).get("content") or {}).get("parts")) or []
        texto = str((partes[0] or {}).get("text") or "")
        limpo = _sanitizar_gancho_ia(texto, titulo)
        return limpo or fallback
    except Exception:
        return fallback


def gemini_api_configurada() -> bool:
    return bool(os.environ.get(VARIAVEL_GEMINI_API_KEY, "").strip())


_CAUDA_TRUNCADA_TITULO = re.compile(
    r"(?:\s+[-|•/,]+|\s+(?:[àa]\s+prova|de\s+alta|de\s+f[áa]cil|para\s+[oa]s?|para\s+seus?|para\s+suas?|"
    r"com\s+[oa]s?|sem\s+[oa]s?|para|pra|pro|com|sem|por|de|da|do|das|dos|em|no|na|nos|nas|e|ou|a|o|que|mais|super|ultra))+$",
    re.I,
)
_TOKENS_MODELO_TITULO = re.compile(
    r"\b(?:[a-z]{1,4}\d+[a-z0-9-]*|\d+[a-z]{1,4}|tws|bluetooth|usb|led|rgb|hd|4k|uhd|nfc|wifi|wi-fi|bivolt)\b",
    re.I,
)


def _tokens_criticos_titulo(texto: str) -> tuple[list[str], list[str], set[str]]:
    numeros = re.findall(r"\d+", texto)
    specs = _especificacoes(texto)
    modelos = {m.lower() for m in _TOKENS_MODELO_TITULO.findall(texto)}
    return numeros, specs, modelos


def _preserva_dados_titulo(candidato: str, referencia: str) -> bool:
    if len(candidato) < 12:
        return False
    num_c, spec_c, mod_c = _tokens_criticos_titulo(candidato)
    num_r, spec_r, mod_r = _tokens_criticos_titulo(referencia)
    return num_c == num_r and spec_c == spec_r and mod_r.issubset(mod_c)


def _remover_cauda_truncada(texto: str, referencia: str) -> str:
    limpo = texto.strip(" -|•/,.:;")
    for _ in range(3):
        proximo = _CAUDA_TRUNCADA_TITULO.sub("", limpo).strip(" -|•/,.:;")
        if not proximo or proximo == limpo or not _preserva_dados_titulo(proximo, referencia):
            break
        limpo = proximo
    return limpo


def limpar_titulo_seo_deterministico(titulo: str, *, limite_chars: int = 92) -> str:
    """Remove spam de SEO e caudas truncadas preservando medidas, kit, voltagem e modelo."""
    texto = re.sub(r"\s+", " ", (titulo or "").strip())
    if not texto:
        return ""
    for termo in TERMOS_RUIDO_SEO_TITULO:
        texto = re.sub(rf"(?i)\b{re.escape(termo)}\b", " ", texto)
    texto = re.sub(r"\s*[|•/\\-]{2,}\s*", " ", texto)
    texto = re.sub(r"\s*[|•]\s*", " ", texto)
    texto = re.sub(r"\s+", " ", texto).strip(" -|•/,.")

    # Remove palavras repetidas consecutivas ou duplicadas de cauda de SEO sem apagar números/unidades.
    palavras = texto.split(" ")
    vistas_longas: set[str] = set()
    filtradas: list[str] = []
    for p in palavras:
        chave = re.sub(r"[^\w]", "", p.lower())
        tem_digito = any(ch.isdigit() for ch in chave)
        if not tem_digito and len(chave) >= 5 and chave in vistas_longas:
            continue
        if len(chave) >= 5 and not tem_digito:
            vistas_longas.add(chave)
        filtradas.append(p)
    resultado = " ".join(filtradas).strip(" -|•/,.")
    if not resultado:
        resultado = re.sub(r"\s+", " ", (titulo or "").strip())

    # Se vier GRITANDO INTEIRO EM CAIXA ALTA, converte para Title Case preservando siglas curtas/unidades.
    letras = [c for c in resultado if c.isalpha()]
    if letras and sum(1 for c in letras if c.isupper()) / len(letras) > 0.85:
        minusculas_ligacao = {"a", "o", "as", "os", "de", "da", "do", "das", "dos", "e", "em", "com", "para", "por"}
        reconstruido: list[str] = []
        for idx, tok in enumerate(resultado.split(" ")):
            if re.fullmatch(r"(?i)(?:\d+[a-z]{1,4}|g[1-4]|xg|gg|pp|usb|led|rgb|hd|4k|tws|uv)", tok):
                reconstruido.append(tok.upper())
            elif idx > 0 and tok.lower() in minusculas_ligacao:
                reconstruido.append(tok.lower())
            else:
                reconstruido.append(tok.capitalize())
        resultado = " ".join(reconstruido)

    resultado = _remover_cauda_truncada(resultado, resultado)

    if len(resultado) > limite_chars:
        cortado = resultado[:limite_chars].rsplit(" ", 1)[0].strip(" -|•/,.")
        curto = cortado if len(cortado) >= 18 else resultado[:limite_chars].strip()
        curto = _remover_cauda_truncada(curto, resultado)
        if _preserva_dados_titulo(curto, resultado):
            resultado = curto
    return resultado


def _frase_gancho(gancho: str) -> str:
    frase = " ".join(EMOJIS_GANCHO.sub("", gancho).split())
    if frase.isupper():
        frase = frase.lower()
    return frase[:1].upper() + frase[1:]


def formatar_gancho_publicacao(gancho: str, *, identidade: str, desconto_pct: int | None, negrito: bool = False) -> str:
    frase = _frase_gancho(gancho)
    if not frase:
        return ""
    if desconto_pct is not None and desconto_pct >= DESCONTO_FORTE_PERCENTUAL:
        destaque = frase.upper()
        return f"🔥 *{destaque}*" if negrito else f"🔥 {destaque}"

    estilo = hashlib.sha256(identidade.encode("utf-8")).digest()[0] % 4
    if estilo == 3:
        return f"{frase.upper()} ✨"
    if estilo == 2:
        return f"{frase} 🛍️"
    return frase


def _gerar_gancho_conversao_deterministico(titulo: str, categoria: str, anuncio_id: str = "") -> str:
    """Seleciona uma abertura compatível com o produto."""
    if NEUTRALIZADOR_DE_ODORES.search(titulo or ""):
        return GANCHO_NEUTRALIZADOR
    contexto = titulo.lower()
    semente = f"caps:{anuncio_id}:{titulo}:{categoria}".encode("utf-8")
    indice_hash = int.from_bytes(hashlib.sha256(semente).digest()[:4], "big")

    for chaves, opcoes in GANCHOS_CAIXA_ALTA_POR_CHAVE:
        if any(chave in contexto for chave in chaves):
            return _frase_gancho(opcoes[indice_hash % len(opcoes)])
    return _frase_gancho(GANCHOS_CAIXA_ALTA_GERAIS[indice_hash % len(GANCHOS_CAIXA_ALTA_GERAIS)])


def _sanitizar_titulo_limpo_ia(titulo_ia: str, titulo_original: str) -> str:
    if not isinstance(titulo_ia, str) or not titulo_ia.strip():
        return ""
    linha = titulo_ia.strip().splitlines()[0].strip().strip("\"'“”‘’")
    linha = re.sub(r"\s+", " ", linha)
    baixo = linha.lower()
    if (
        not linha
        or len(linha) < 5
        or len(linha) > 130
        or "http://" in baixo
        or "https://" in baixo
        or "r$" in baixo
        or "%" in linha
        or "cupom" in baixo
    ):
        return ""
    original = titulo_original or ""
    if re.findall(r"\d+", linha) != re.findall(r"\d+", original) or _especificacoes(linha) != _especificacoes(original):
        return ""
    # O título pode ser enxugado, mas não introduzir outro produto ou modelo.
    def palavras(texto):
        return [p.removesuffix("s") for p in re.findall(r"[^\W\d_]+", texto.casefold()) if len(p) > 2]

    base = palavras(limpar_titulo_seo_deterministico(original, limite_chars=300))
    proposta = palavras(linha)
    if not base or not proposta or base[0] not in proposta or not set(proposta).issubset(base):
        return ""
    return linha


def _extrair_json_ia(texto: str) -> dict | None:
    if not isinstance(texto, str) or not texto.strip():
        return None
    limpo = texto.strip()
    limpo = re.sub(r"^```(?:json)?\s*", "", limpo, flags=re.IGNORECASE)
    limpo = re.sub(r"\s*```$", "", limpo)
    inicio = limpo.find("{")
    fim = limpo.rfind("}")
    if inicio < 0 or fim <= inicio:
        return None
    try:
        obj = json.loads(limpo[inicio : fim + 1])
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def gerar_copy_conversao_oferta(
    *,
    titulo: str,
    categoria: str,
    anuncio_id: str = "",
    usar_ia: bool = False,
    limpar_titulo: bool = True,
    api_key: str | None = None,
    modelo: str | None = None,
    cliente_http=None,
) -> CopyConversao:
    """Gera o texto do gancho e um título enxuto antes da formatação da publicação."""
    gancho_fb = _gerar_gancho_conversao_deterministico(titulo, categoria, anuncio_id)
    titulo_fb = limpar_titulo_seo_deterministico(titulo) if limpar_titulo else (titulo or "").strip()

    if not usar_ia or _SEM_IA.get():
        return CopyConversao(gancho=gancho_fb, titulo_limpo=titulo_fb, usou_ia=False)

    chave = (os.environ.get(VARIAVEL_GEMINI_API_KEY, "") if api_key is None else api_key).strip()
    if not chave:
        return CopyConversao(gancho=gancho_fb, titulo_limpo=titulo_fb, usou_ia=False)

    modelo_efetivo = (
        os.environ.get(VARIAVEL_GEMINI_MODEL, MODELO_GEMINI_PADRAO) if modelo is None else modelo
    ).strip() or MODELO_GEMINI_PADRAO

    prompt = (
        "Você é redator especialista em grupos brasileiros de achadinhos e promoções no WhatsApp.\n"
        "Retorne APENAS um objeto JSON válido com as chaves \"gancho\" e \"titulo_limpo\".\n"
        "Regras para \"gancho\":\n"
        "- Escreva como uma frase normal, com 22 a 65 caracteres, sem emojis nem Markdown.\n"
        f"- {ORIENTACAO_GANCHO}\n"
        "- PROIBIDO citar preços, R$, descontos, porcentagens (%), cupons, lojas ou links.\n"
        "Regras para \"titulo_limpo\":\n"
        "- Nome enxuto e legível do produto (máximo 82 caracteres), removendo spam de palavras repetidas de SEO.\n"
        "- PRESERVE fielmente kit/quantidade, modelo, tamanho, capacidade e voltagem presentes no título original. NUNCA invente números.\n\n"
        f"Categoria: {categoria}\n"
        f"Título original: {titulo}"
    )

    gen_cfg: dict = {
        "temperature": 0.7,
        "maxOutputTokens": 280,
        "responseMimeType": "application/json",
    }
    if "2.5" in modelo_efetivo:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo_efetivo}:generateContent"
    corpo = json.dumps(
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": gen_cfg,
        }
    ).encode("utf-8")
    req = Request(
        url,
        data=corpo,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "x-goog-api-key": chave,
        },
        method="POST",
    )
    executor = cliente_http or build_opener().open
    try:
        with executor(req, timeout=8) as resp:
            dados = json.loads(resp.read(250_000).decode("utf-8"))
        candidatos = dados.get("candidates") or []
        partes = (((candidatos[0] or {}).get("content") or {}).get("parts")) or []
        texto_ia = "".join(str((p or {}).get("text") or "") for p in partes if isinstance(p, dict))
        parsed = _extrair_json_ia(texto_ia)
        if not parsed:
            return CopyConversao(gancho=gancho_fb, titulo_limpo=titulo_fb)

        gancho_ok = _frase_gancho(_sanitizar_gancho_ia(parsed.get("gancho"), titulo, limite_chars=105))
        titulo_ok = (
            _sanitizar_titulo_limpo_ia(parsed.get("titulo_limpo"), titulo)
            if limpar_titulo
            else (titulo or "").strip()
        )
        return CopyConversao(
            gancho=gancho_ok or gancho_fb,
            titulo_limpo=titulo_ok or titulo_fb,
            usou_ia=bool(gancho_ok or (limpar_titulo and titulo_ok)),
        )
    except Exception:
        return CopyConversao(gancho=gancho_fb, titulo_limpo=titulo_fb, usou_ia=False)


def normalizar_imagem_oferta(
    imagem_bytes: bytes,
    *,
    lado_maximo: int = 1080,
) -> bytes:
    """Normaliza a imagem da oferta para JPEG RGB."""
    if not imagem_bytes or len(imagem_bytes) > 8_000_000:
        raise ErroMidiaOferta("Arquivo de imagem vazio ou acima de 8 MB.")

    try:
        with Image.open(io.BytesIO(imagem_bytes)) as aberta:
            aberta.load()
            largura, altura = aberta.size
            if largura < 40 or altura < 40 or largura * altura > 25_000_000:
                raise ErroMidiaOferta("Dimensões de imagem fora dos limites suportados.")
            if aberta.mode in ("RGBA", "LA") or (aberta.mode == "P" and "transparency" in aberta.info):
                fundo = Image.new("RGBA", aberta.size, (255, 255, 255, 255))
                rgba = aberta.convert("RGBA")
                base = Image.alpha_composite(fundo, rgba).convert("RGB")
            else:
                base = aberta.convert("RGB")
    except ErroMidiaOferta:
        raise
    except Exception as exc:
        raise ErroMidiaOferta("Conteúdo binário não pôde ser aberto como imagem válida.") from exc

    if max(base.size) > lado_maximo:
        base.thumbnail((lado_maximo, lado_maximo), Image.Resampling.LANCZOS)

    saida = io.BytesIO()
    base.save(saida, format="JPEG", quality=88, optimize=True)
    return saida.getvalue()


def baixar_e_preparar_foto_oferta(
    imagem_url: str,
    *,
    cliente_http=None,
    timeout: int = 10,
) -> bytes:
    """Baixa a foto HTTPS de domínio autorizado da loja e devolve o JPEG em memória."""
    url_segura = validar_url_imagem_segura(imagem_url)
    if not url_segura:
        raise ErroMidiaOferta("A oferta não possui URL HTTPS de imagem em domínio oficial suportado.")

    req = Request(
        url_segura,
        headers={
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            "User-Agent": "AchadinhosCuradoria/1.0",
        },
        method="GET",
    )
    executor = cliente_http or build_opener(_RedirecionamentoSeguroImagem()).open
    try:
        with executor(req, timeout=timeout) as resp:
            bruto = resp.read(5_000_001)
    except (HTTPError, URLError, HTTPException, TimeoutError, OSError) as exc:
        raise ErroMidiaOferta(f"Falha ao baixar imagem da oferta: {exc}") from None

    if len(bruto) > 5_000_000:
        raise ErroMidiaOferta("A imagem remota excedeu o limite de 5 MB.")

    return normalizar_imagem_oferta(bruto)
