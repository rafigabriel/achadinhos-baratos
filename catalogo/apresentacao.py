"""Layout configurável por canal, gancho criativo via IA (com fallback) e carimbo @canal na foto (Etapa 6)."""

import hashlib
from http.client import HTTPException
import io
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PIL import Image, ImageDraw, ImageFont


VARIAVEL_GEMINI_API_KEY = "ACHADINHOS_GEMINI_API_KEY"
VARIAVEL_GEMINI_MODEL = "ACHADINHOS_GEMINI_MODEL"
MODELO_GEMINI_PADRAO = "gemini-2.5-flash"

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
    contexto = f"{categoria} {titulo}".lower()
    semente = f"{anuncio_id}:{titulo}:{categoria}".encode("utf-8")
    indice_hash = int.from_bytes(hashlib.sha256(semente).digest()[:4], "big")

    for chaves, opcoes in GANCHOS_POR_PALAVRA_CHAVE:
        if any(chave in contexto for chave in chaves):
            return opcoes[indice_hash % len(opcoes)]
    return GANCHOS_GERAIS[indice_hash % len(GANCHOS_GERAIS)]


def _sanitizar_gancho_ia(texto_bruto: str) -> str:
    if not isinstance(texto_bruto, str):
        return ""
    linha = texto_bruto.strip().splitlines()[0].strip().strip("\"'“”‘’")
    linha = re.sub(r"\s+", " ", linha)
    # Bloqueia qualquer tentativa da IA de inventar preços, porcentagens, URLs ou códigos de cupom.
    if (
        not linha
        or len(linha) > 120
        or len(linha) < 8
        or "http://" in linha.lower()
        or "https://" in linha.lower()
        or "r$" in linha.lower()
        or "%" in linha
        or "cupom" in linha.lower()
        or re.search(r"\d{2,}", linha)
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
    if not usar_ia:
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
        "NÃO use links, NÃO use aspas. Exemplo de tom: 'Mais segurança pra sua casa!'\n"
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
        limpo = _sanitizar_gancho_ia(texto)
        return limpo or fallback
    except Exception:
        return fallback


def _carregar_fonte_selo(tamanho: int):
    caminhos = (
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    )
    for caminho in caminhos:
        if os.path.exists(caminho):
            try:
                return ImageFont.truetype(caminho, size=tamanho)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=tamanho)
    except TypeError:
        return ImageFont.load_default()


def carimbar_imagem_canal(
    imagem_bytes: bytes,
    *,
    marca: str = "",
    aplicar_carimbo: bool = True,
    lado_maximo: int = 1080,
) -> bytes:
    """Normaliza a imagem para JPEG RGB limpo e aplica selo discreto @canal no canto superior direito."""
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

    texto_marca = (marca or "").strip()[:60]
    if aplicar_carimbo and texto_marca:
        camada = base.convert("RGBA")
        sobreposicao = Image.new("RGBA", camada.size, (0, 0, 0, 0))
        desenho = ImageDraw.Draw(sobreposicao)

        ref_dim = max(320, min(camada.size))
        tam_fonte = max(16, min(38, int(ref_dim * 0.042)))
        fonte = _carregar_fonte_selo(tam_fonte)

        bbox = desenho.textbbox((0, 0), texto_marca, font=fonte)
        larg_txt = max(1, bbox[2] - bbox[0])
        alt_txt = max(1, bbox[3] - bbox[1])

        pad_x = max(12, int(tam_fonte * 0.6))
        pad_y = max(7, int(tam_fonte * 0.35))
        margem = max(12, int(ref_dim * 0.028))

        larg_caixa = larg_txt + pad_x * 2
        alt_caixa = alt_txt + pad_y * 2
        x1 = max(margem, camada.size[0] - larg_caixa - margem)
        y1 = margem
        x2 = min(camada.size[0] - 4, x1 + larg_caixa)
        y2 = min(camada.size[1] - 4, y1 + alt_caixa)
        raio = max(8, alt_caixa // 2)

        desenho.rounded_rectangle(
            (x1, y1, x2, y2),
            radius=raio,
            fill=(17, 24, 39, 205),
            outline=(250, 204, 21, 235),
            width=2,
        )
        tx = x1 + pad_x - bbox[0]
        ty = y1 + pad_y - bbox[1]
        desenho.text((tx, ty), texto_marca, font=fonte, fill=(255, 255, 255, 255))

        base = Image.alpha_composite(camada, sobreposicao).convert("RGB")

    saida = io.BytesIO()
    base.save(saida, format="JPEG", quality=88, optimize=True)
    return saida.getvalue()


def baixar_e_preparar_foto_oferta(
    imagem_url: str,
    *,
    marca: str = "",
    aplicar_carimbo: bool = True,
    cliente_http=None,
    timeout: int = 10,
) -> bytes:
    """Baixa a foto HTTPS de domínio autorizado da loja e devolve o JPEG carimbado em memória."""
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

    return carimbar_imagem_canal(bruto, marca=marca, aplicar_carimbo=aplicar_carimbo)
