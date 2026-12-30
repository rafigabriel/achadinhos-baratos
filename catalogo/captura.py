"""Serviços de captura em 1 clique (Extensão Chrome e Painel Mobile) e importação rápida de cupons."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import os
import re
from urllib.parse import parse_qs, urlsplit, urlunsplit

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware, make_aware

from .coleta import emitir_link_shopee_para_canal, garantir_conta_shopee_ativa
from .conectores.shopee import ErroShopee
from .cupons import selecionar_melhor_cupom
from .preferencias import restricao_grupo
from .models import (
    ESTADOS_PUBLICACAO_ABERTA,
    CanalDestino,
    ConfiguracaoMotor,
    ContaAfiliado,
    Cupom,
    EscopoCupom,
    EstadoPublicacao,
    Oferta,
    OrigemLink,
    Plataforma,
    Publicacao,
    TipoDescontoCupom,
    _validar_estrutura_https,
    validar_url_produto,
    validar_url_afiliado,
)
from .servicos import (
    aprovar_publicacao,
    atualizar_rascunho_publicacao,
    enfileirar_para_curadoria,
    registrar_link_afiliado,
    registrar_observacao,
)


@dataclass
class ItemPublicacaoCapturada:
    publicacao_id: int
    canal_id: int
    canal_nome: str
    estado: str
    estado_rotulo: str
    preco_referencia: str
    preco_final: str
    codigo_cupom: str
    url_afiliado: str
    texto_mensagem: str


@dataclass
class ResultadoCaptura:
    oferta_id: int
    plataforma: str
    anuncio_id: str
    titulo: str
    preco: Decimal
    observacao_nova: bool
    cupom_id: int | None = None
    cupom_codigo: str = ""
    publicacoes: list[ItemPublicacaoCapturada] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)


def shopee_api_configurada() -> bool:
    return bool(
        os.environ.get("ACHADINHOS_SHOPEE_APP_ID", "").strip()
        and os.environ.get("ACHADINHOS_SHOPEE_SECRET", "").strip()
    )


def interpretar_decimal_br(valor, campo: str, *, permitir_zero: bool = False) -> Decimal:
    """Converte strings como 'R$ 1.289,90', '28,99' ou '28.99' para Decimal(0.01) exato."""
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        raise ValidationError({campo: "Informe um valor numérico."})

    if isinstance(valor, bool):
        raise ValidationError({campo: "Informe um valor numérico válido."})

    if isinstance(valor, (int, Decimal)):
        texto = str(valor)
    elif isinstance(valor, float):
        texto = f"{valor:.2f}"
    else:
        bruto = str(valor).strip()
        bruto = re.sub(r"[R$\s\u00a0]", "", bruto, flags=re.IGNORECASE)
        if "," in bruto and "." in bruto:
            if bruto.rfind(",") > bruto.rfind("."):
                texto = bruto.replace(".", "").replace(",", ".")
            else:
                texto = bruto.replace(",", "")
        elif "," in bruto:
            texto = bruto.replace(",", ".")
        else:
            texto = bruto

    try:
        numero = Decimal(texto).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        raise ValidationError({campo: "Formato de valor inválido (ex.: 28,99)."}) from None

    if not numero.is_finite():
        raise ValidationError({campo: "Informe um valor numérico finito."})
    if permitir_zero:
        if numero < Decimal("0.00"):
            raise ValidationError({campo: "O valor não pode ser negativo."})
    elif numero <= Decimal("0.00"):
        raise ValidationError({campo: "O valor deve ser maior que zero."})
    return numero


def _normalizar_id_mlb(bruto: str) -> str:
    limpo = re.sub(r"[^A-Za-z0-9]", "", (bruto or "").strip()).upper()
    if re.fullmatch(r"MLBU?\d{4,24}", limpo):
        return limpo
    return (bruto or "").strip()[:120]


def extrair_identidade_url_oferta(
    url_bruta: str,
    *,
    plataforma_informada: str = "",
    anuncio_id_informado: str = "",
    vendedor_id_informado: str = "",
    variante_informada: str = "",
) -> dict[str, str]:
    """Extrai (plataforma, url, anuncio_id, vendedor_id, variante) de URLs do ML e da Shopee."""
    if not isinstance(url_bruta, str) or not url_bruta.strip():
        raise ValidationError({"url": "Informe a URL da página do produto."})

    partes_orig = urlsplit(url_bruta.strip())
    # Remove fragmento (#...) mantendo caminho e query úteis
    url_sem_frag = urlunsplit(
        (partes_orig.scheme.lower(), (partes_orig.netloc or "").lower(), partes_orig.path, partes_orig.query, "")
    )

    host = (partes_orig.hostname or "").lower()
    plat = (plataforma_informada or "").strip().lower()
    if not plat:
        if host == "mercadolivre.com.br" or host.endswith(".mercadolivre.com.br"):
            plat = Plataforma.MERCADO_LIVRE
        elif host == "shopee.com.br" or host.endswith(".shopee.com.br"):
            plat = Plataforma.SHOPEE
        elif host in {"amazon.com.br", "www.amazon.com.br"}:
            plat = Plataforma.AMAZON
        else:
            raise ValidationError(
                {"url": "Use o endereço completo do produto na Shopee, no Mercado Livre ou na Amazon Brasil."}
            )

    if plat not in Plataforma.values:
        raise ValidationError({"plataforma": "Escolha uma das lojas disponíveis."})

    validar_url_produto(plat, url_sem_frag)
    variante = (variante_informada or "").strip()[:160] or "padrao"
    anuncio_inf = (anuncio_id_informado or "").strip()
    vendedor_inf = (vendedor_id_informado or "").strip()

    if plat == Plataforma.AMAZON:
        match = re.search(r"/(?:dp|gp/product)/([a-z0-9]{10})(?:/|$)", partes_orig.path, flags=re.IGNORECASE)
        if not match:
            raise ValidationError({"url": "Cole o endereço completo do produto na Amazon Brasil."})
        asin = match[1].upper()
        return {
            "plataforma": plat, "url": f"https://www.amazon.com.br/dp/{asin}",
            "anuncio_id": asin, "vendedor_id": "amazon_br", "variante": variante,
        }

    if plat == Plataforma.SHOPEE:
        caminho = partes_orig.path or ""
        m_slug = re.search(r"-i\.(\d+)\.(\d+)(?:$|[/?])", caminho)
        m_prod = re.search(r"/product/(\d+)/(\d+)(?:$|[/?])", caminho)
        shop_id = ""
        item_id = ""
        if m_slug:
            shop_id, item_id = m_slug.group(1), m_slug.group(2)
        elif m_prod:
            shop_id, item_id = m_prod.group(1), m_prod.group(2)

        anuncio_id = anuncio_inf or item_id
        vendedor_id = vendedor_inf or shop_id
        if not anuncio_id:
            raise ValidationError(
                {
                    "anuncio_id": (
                        "Não foi possível extrair o itemId da URL da Shopee. "
                        "Abra a página completa do produto ou informe o ID do anúncio."
                    )
                }
            )
        if not vendedor_id:
            existente = (
                Oferta.objects.filter(plataforma=plat, anuncio_id=anuncio_id, variante=variante)
                .order_by("pk")
                .first()
            )
            vendedor_id = existente.vendedor_id if existente else "shopee_loja"

        if vendedor_id.isdigit() and anuncio_id.isdigit():
            url_final = f"https://shopee.com.br/product/{vendedor_id}/{anuncio_id}"
        else:
            url_final = url_sem_frag

        return {
            "plataforma": plat,
            "url": url_final,
            "anuncio_id": anuncio_id[:120],
            "vendedor_id": vendedor_id[:120],
            "variante": variante,
        }

    # Mercado Livre
    caminho = partes_orig.path or ""
    query_str = partes_orig.query or ""
    qs = parse_qs(query_str)

    item_query = ""
    m_item_q = re.search(r"item_id[:=](MLB-?\d{5,24})", query_str, flags=re.IGNORECASE)
    if m_item_q:
        item_query = _normalizar_id_mlb(m_item_q.group(1))
    elif "wid" in qs and qs["wid"]:
        cand_wid = _normalizar_id_mlb(qs["wid"][0])
        if cand_wid.startswith("MLB"):
            item_query = cand_wid

    m_up = re.search(r"/up/(MLBU\d{4,24})", caminho, flags=re.IGNORECASE)
    up_id = _normalizar_id_mlb(m_up.group(1)) if m_up else ""

    m_cat = re.search(r"/p/(MLB\d{4,24})", caminho, flags=re.IGNORECASE)
    cat_id = _normalizar_id_mlb(m_cat.group(1)) if m_cat else ""

    caminho_sem_cat = re.sub(r"/p/MLB\d{4,24}", "", caminho, flags=re.IGNORECASE)
    m_path_mlb = re.search(r"(MLB-?\d{6,24})", caminho_sem_cat, flags=re.IGNORECASE)
    path_mlb = _normalizar_id_mlb(m_path_mlb.group(1)) if m_path_mlb else ""

    anuncio_id = (
        _normalizar_id_mlb(anuncio_inf)
        if anuncio_inf
        else (item_query or path_mlb or up_id or cat_id)
    )
    if not anuncio_id:
        raise ValidationError(
            {
                "anuncio_id": (
                    "Não foi possível identificar o código MLB na URL do Mercado Livre. "
                    "Abra a página do produto ou preencha o ID do anúncio."
                )
            }
        )

    if vendedor_inf:
        vendedor_id = vendedor_inf[:120]
    else:
        existente = (
            Oferta.objects.filter(plataforma=plat, anuncio_id=anuncio_id, variante=variante)
            .order_by("pk")
            .first()
        )
        if existente:
            vendedor_id = existente.vendedor_id
        elif up_id:
            vendedor_id = up_id
        elif cat_id:
            vendedor_id = f"catalogo_{cat_id}"
        else:
            vendedor_id = "ml_afiliado"

    url_limpa_ml = urlunsplit((partes_orig.scheme.lower(), (partes_orig.netloc or "").lower(), caminho, "", ""))
    if item_query and item_query not in caminho.upper():
        url_limpa_ml = f"{url_limpa_ml}?pdp_filters=item_id:{item_query}"

    return {
        "plataforma": plat,
        "url": url_limpa_ml,
        "anuncio_id": anuncio_id[:120],
        "vendedor_id": vendedor_id[:120],
        "variante": variante,
    }


def garantir_conta_afiliado_padrao(plataforma: str, conta_id: int | None = None) -> ContaAfiliado:
    if conta_id is not None:
        conta = ContaAfiliado.objects.filter(pk=conta_id, plataforma=plataforma, ativa=True).first()
        if conta is None:
            raise ValidationError({"conta_id": "Conta de afiliado inválida ou inativa para esta plataforma."})
        return conta

    existente = ContaAfiliado.objects.filter(plataforma=plataforma, ativa=True).order_by("pk").first()
    if existente is not None:
        return existente

    if plataforma == Plataforma.SHOPEE and shopee_api_configurada():
        return garantir_conta_shopee_ativa()

    nome_padrao = f"Conta Pessoal {Plataforma(plataforma).label}"
    conta, _ = ContaAfiliado.objects.get_or_create(
        nome=nome_padrao,
        defaults={
            "plataforma": plataforma,
            "ativa": True,
        },
    )
    if not conta.ativa:
        conta.ativa = True
        conta.save(update_fields=["ativa"])
    return conta


def registrar_cupom_capturado(
    dados_cupom: dict,
    *,
    plataforma: str,
    anuncio_id: str = "",
    categoria: str = "",
    agora=None,
) -> Cupom:
    """Cadastra ou atualiza um cupom capturado pela extensão ou painel rápido."""
    if not isinstance(dados_cupom, dict):
        raise ValidationError({"cupom": "Dados do cupom em formato inválido."})

    instante = agora or timezone.now()
    plat = (dados_cupom.get("plataforma") or plataforma or "").strip().lower()
    if plat not in {Plataforma.MERCADO_LIVRE, Plataforma.SHOPEE}:
        raise ValidationError({"plataforma": "Informe uma plataforma válida para o cupom."})

    codigo = str(dados_cupom.get("codigo") or "").strip().upper()
    obs_condicao = str(dados_cupom.get("observacao_condicao") or "").strip()[:160]
    if not codigo and not obs_condicao:
        obs_condicao = "Resgate no anúncio"

    tipo = str(dados_cupom.get("tipo_desconto") or TipoDescontoCupom.PERCENTUAL).strip().lower()
    if tipo not in {TipoDescontoCupom.PERCENTUAL, TipoDescontoCupom.FIXO}:
        raise ValidationError({"tipo_desconto": "Escolha 'percentual' ou 'fixo'."})

    valor = interpretar_decimal_br(dados_cupom.get("valor_desconto"), "valor_desconto")
    teto_raw = dados_cupom.get("teto_desconto")
    teto = (
        interpretar_decimal_br(teto_raw, "teto_desconto")
        if teto_raw not in (None, "")
        else None
    )
    minimo_raw = dados_cupom.get("pedido_minimo")
    pedido_minimo = (
        interpretar_decimal_br(minimo_raw, "pedido_minimo", permitir_zero=True)
        if minimo_raw not in (None, "")
        else Decimal("0.00")
    )

    escopo_padrao = EscopoCupom.LISTA_ANUNCIOS if anuncio_id else EscopoCupom.PLATAFORMA
    escopo = str(dados_cupom.get("escopo") or escopo_padrao).strip().lower()
    if escopo not in {EscopoCupom.PLATAFORMA, EscopoCupom.CATEGORIA, EscopoCupom.LISTA_ANUNCIOS}:
        raise ValidationError({"escopo": "Abrangência do cupom inválida."})

    cat_cupom = str(dados_cupom.get("categoria") or categoria or "").strip()[:160]
    ids_brutos = str(dados_cupom.get("anuncios_ids") or anuncio_id or "").strip()

    valido_ate: datetime | None = None
    horas_raw = dados_cupom.get("valido_ate_horas")
    valido_ate_raw = dados_cupom.get("valido_ate")
    if horas_raw not in (None, ""):
        try:
            horas = float(horas_raw)
            if horas <= 0 or horas > 8760:
                raise ValueError
            valido_ate = instante + timedelta(hours=horas)
        except (TypeError, ValueError):
            raise ValidationError({"valido_ate_horas": "Informe a validade em horas como número positivo."}) from None
    elif isinstance(valido_ate_raw, str) and valido_ate_raw.strip():
        dt_parsed = parse_datetime(valido_ate_raw.strip())
        if dt_parsed is None:
            raise ValidationError({"valido_ate": "Data de validade inválida (use formato ISO-8601)."})
        valido_ate = dt_parsed if is_aware(dt_parsed) else make_aware(dt_parsed)

    rotulo_valor = f"{valor}%" if tipo == TipoDescontoCupom.PERCENTUAL else f"R$ {valor}"
    nome_informado = str(dados_cupom.get("nome") or "").strip()[:160]
    nome_final = nome_informado or f"Cupom {codigo or 'Anúncio'} ({rotulo_valor})"

    somente_pix = bool(dados_cupom.get("somente_pix", False))
    somente_1a = bool(dados_cupom.get("somente_primeira_compra", False))

    if codigo:
        existente = (
            Cupom.objects.filter(plataforma=plat, codigo=codigo, ativo=True)
            .order_by("-pk")
            .first()
        )
        if existente is not None:
            existente.tipo_desconto = tipo
            existente.valor_desconto = valor
            existente.teto_desconto = teto
            existente.pedido_minimo = pedido_minimo
            existente.somente_pix = somente_pix
            existente.somente_primeira_compra = somente_1a
            if obs_condicao:
                existente.observacao_condicao = obs_condicao
            if valido_ate is not None:
                existente.valido_ate = valido_ate
            if existente.escopo == EscopoCupom.LISTA_ANUNCIOS and anuncio_id:
                atuais = existente.anuncios_conjunto()
                atuais.add(anuncio_id.strip().upper())
                existente.anuncios_ids = ", ".join(sorted(atuais))
            existente.full_clean()
            existente.save()
            return existente

    cupom = Cupom(
        nome=nome_final,
        codigo=codigo,
        plataforma=plat,
        tipo_desconto=tipo,
        valor_desconto=valor,
        teto_desconto=teto,
        pedido_minimo=pedido_minimo,
        escopo=escopo,
        categoria=cat_cupom if escopo == EscopoCupom.CATEGORIA else "",
        anuncios_ids=ids_brutos if escopo == EscopoCupom.LISTA_ANUNCIOS else "",
        somente_pix=somente_pix,
        somente_primeira_compra=somente_1a,
        observacao_condicao=obs_condicao,
        valido_ate=valido_ate,
        ativo=True,
        criado_em=instante,
    )
    cupom.full_clean()
    cupom.save()
    return cupom


def importar_cupons_1clique(lista_cupons: list[dict], *, agora=None) -> list[Cupom]:
    if not isinstance(lista_cupons, list) or not lista_cupons:
        raise ValidationError({"cupons": "Envie uma lista com ao menos um cupom para importar."})
    if len(lista_cupons) > 50:
        raise ValidationError({"cupons": "Importe no máximo 50 cupons por lote."})

    instante = agora or timezone.now()
    salvos: list[Cupom] = []
    for item in lista_cupons:
        if not isinstance(item, dict):
            raise ValidationError({"cupons": "Cada item do lote deve ser um objeto JSON."})
        plat = str(item.get("plataforma") or "").strip().lower()
        anuncio_id = str(item.get("anuncio_id") or "").strip()
        categoria = str(item.get("categoria") or "").strip()
        salvos.append(
            registrar_cupom_capturado(
                item,
                plataforma=plat,
                anuncio_id=anuncio_id,
                categoria=categoria,
                agora=instante,
            )
        )
    return salvos


def _resolver_canais_captura(plataforma: str, dados: dict) -> list[CanalDestino]:
    selecionados = dados.get("canais_ids", [dados.get("canal_id")])
    if not isinstance(selecionados, list) or not selecionados:
        raise ValidationError({"canais_ids": "Escolha pelo menos um grupo para a oferta."})
    ids = set()
    for valor in selecionados:
        if not str(valor).isascii() or not str(valor).isdigit() or len(str(valor)) > 18 or int(valor) < 1:
            raise ValidationError({"canais_ids": "Escolha um grupo válido para a oferta."})
        ids.add(int(valor))
    canais = list(CanalDestino.objects.filter(pk__in=ids, ativo=True, excluido_em__isnull=True).order_by("pk"))
    if len(canais) != len(ids) or any(not c.aceita_plataforma(plataforma) for c in canais):
        raise ValidationError({"canais_ids": "Confira se todos os grupos estão ativos e aceitam esta loja."})
    return canais


def capturar_oferta_1clique(
    dados: dict,
    *,
    origem_link: str = OrigemLink.EXTENSAO_CHROME,
    agora=None,
    transporte_shopee=None,
    observacao_shopee=None,
) -> ResultadoCaptura:
    """Registra observação, cupom opcional, link por canal e enfileira/aprova em 1 chamada."""
    if not isinstance(dados, dict):
        raise ValidationError("Envie os dados da captura em formato de objeto.")

    instante = agora or timezone.now()
    avisos: list[str] = []

    ident = extrair_identidade_url_oferta(
        str(dados.get("url") or ""),
        plataforma_informada=str(dados.get("plataforma") or ""),
        anuncio_id_informado=str(dados.get("anuncio_id") or ""),
        vendedor_id_informado=str(dados.get("vendedor_id") or ""),
        variante_informada=str(dados.get("variante") or ""),
    )
    plataforma = ident["plataforma"]

    titulo = str(dados.get("titulo") or "").strip()[:300]
    if not titulo:
        raise ValidationError({"titulo": "Informe o título do produto."})

    preco = interpretar_decimal_br(dados.get("preco"), "preco")
    categoria = str(dados.get("categoria") or "").strip()[:160] or {
        Plataforma.MERCADO_LIVRE: "Achadinhos ML", Plataforma.SHOPEE: "Achadinhos Shopee",
        Plataforma.AMAZON: "Amazon",
    }[plataforma]

    img_bruta = str(dados.get("imagem_url") or "").strip()
    if img_bruta.startswith("http://"):
        img_bruta = "https://" + img_bruta[7:]
    imagem_url = ""
    if img_bruta:
        if _validar_estrutura_https(img_bruta):
            imagem_url = img_bruta[:2048]
        else:
            avisos.append("A URL da foto não era HTTPS válida e foi ignorada (o post sairá em texto caso não haja foto anterior).")

    taxa_comissao = (
        interpretar_decimal_br(dados["taxa_comissao"], "taxa_comissao", permitir_zero=True)
        if dados.get("taxa_comissao") not in (None, "")
        else None
    )
    vendas_raw = dados.get("vendas")
    vendas: int | None = None
    if vendas_raw not in (None, ""):
        try:
            v_int = int(vendas_raw)
            if v_int >= 0:
                vendas = v_int
        except (TypeError, ValueError):
            pass

    canais = _resolver_canais_captura(plataforma, dados)

    conta_id_raw = dados.get("conta_id")
    conta_id = int(conta_id_raw) if conta_id_raw not in (None, "") else None
    url_afiliado_manual = str(dados.get("url_afiliado") or "").strip()
    if plataforma == Plataforma.AMAZON:
        url_afiliado_manual = url_afiliado_manual or str(dados.get("url") or "").strip()
        validar_url_afiliado(plataforma, url_afiliado_manual)
        link_ident = extrair_identidade_url_oferta(url_afiliado_manual)
        if link_ident["anuncio_id"] != ident["anuncio_id"]:
            raise ValidationError("O link de associado deve abrir o mesmo produto da Amazon.")
    etiqueta_manual = str(dados.get("etiqueta") or "").strip()[:120]
    aprovar_direto = dados.get("aprovar_direto", False)
    if not isinstance(aprovar_direto, bool):
        raise ValidationError({"aprovar_direto": "Informe a aprovação como verdadeiro ou falso."})

    preco_original = None
    if dados.get("preco_original") not in (None, ""):
        try:
            cand_orig = interpretar_decimal_br(dados["preco_original"], "preco_original")
            if cand_orig > preco:
                preco_original = cand_orig
        except ValidationError:
            preco_original = None

    desconto_loja_pct = None
    if dados.get("desconto_loja_percentual") not in (None, ""):
        try:
            d_int = int(dados["desconto_loja_percentual"])
            if 1 <= d_int <= 95:
                desconto_loja_pct = d_int
        except (TypeError, ValueError):
            pass

    if observacao_shopee:
        observacao, obs_nova = registrar_observacao(**observacao_shopee)
    else:
        observacao, obs_nova = registrar_observacao(
            plataforma=plataforma, anuncio_id=ident["anuncio_id"], vendedor_id=ident["vendedor_id"],
            variante=ident["variante"], titulo=titulo, categoria=categoria, url=ident["url"],
            imagem_url=imagem_url, observado_em=instante, preco=preco, preco_original=preco_original,
            desconto_loja_percentual=desconto_loja_pct, disponivel=True, elegivel=True,
            taxa_comissao=taxa_comissao, vendas=vendas,
        )
    oferta = observacao.oferta

    cupom_salvo: Cupom | None = None
    bloco_cupom = dados.get("cupom")
    if isinstance(bloco_cupom, dict) and bloco_cupom.get("valor_desconto") not in (None, ""):
        cupom_salvo = registrar_cupom_capturado(
            bloco_cupom,
            plataforma=plataforma,
            anuncio_id=oferta.anuncio_id,
            categoria=categoria,
            agora=instante,
        )

    if any(c.termos_excluidos or c.preco_minimo_grupo or c.preco_maximo_grupo or c.ganho_minimo_shopee for c in canais):
        atual = oferta.observacoes.first()
        calculo = selecionar_melhor_cupom(oferta, preco_bruto=atual.preco, categoria_atual=atual.categoria, agora=instante)
        permitidos = []
        for canal in canais:
            motivo = restricao_grupo(canal, plataforma, atual.titulo, calculo.preco_final, atual.taxa_comissao)
            if motivo:
                avisos.append(f"[{canal.nome}] {motivo}")
            else:
                permitidos.append(canal)
        if not permitidos:
            raise ValidationError(avisos)
        canais = permitidos

    conta_af = garantir_conta_afiliado_padrao(plataforma, conta_id=conta_id)
    itens_pub: list[ItemPublicacaoCapturada] = []

    for canal in canais:
        link_canal = None
        if url_afiliado_manual:
            etiqueta_ef = etiqueta_manual or (
                canal.sub_id_shopee() if plataforma == Plataforma.SHOPEE else canal.sub_id_padrao
            )
            link_canal, _ = registrar_link_afiliado(
                oferta=oferta,
                conta=conta_af,
                canal=canal,
                url_original=oferta.url,
                url_afiliado=url_afiliado_manual,
                etiqueta=etiqueta_ef,
                origem=origem_link,
                gerado_em=instante,
                substituir_ativo=True,
                confirmar_elegibilidade=True,
            )
        elif plataforma == Plataforma.SHOPEE and (shopee_api_configurada() or transporte_shopee is not None):
            try:
                link_canal, _ = emitir_link_shopee_para_canal(
                    oferta,
                    canal,
                    etiqueta_extra=etiqueta_manual,
                    agora=instante,
                    transporte=transporte_shopee,
                )
            except (ErroShopee, ValidationError) as exc:
                avisos.append(
                    f"[{canal.nome}] Não foi possível gerar shortLink automático da Shopee ({exc}); oferta mantida em revisão."
                )

        pub, criada = enfileirar_para_curadoria(
            oferta=oferta,
            canal=canal,
            criada_em=instante,
        )
        if not criada and pub.estado in {EstadoPublicacao.EM_REVISAO, EstadoPublicacao.APROVADA}:
            pub = atualizar_rascunho_publicacao(pub, agora=instante)
        elif cupom_salvo is not None and pub.cupom_id != cupom_salvo.pk:
            pub = atualizar_rascunho_publicacao(pub, agora=instante)

        tem_link = bool(pub.link_afiliado_id or link_canal is not None)
        if aprovar_direto and tem_link and pub.estado != EstadoPublicacao.ENVIO_INCERTO:
            try:
                pub = aprovar_publicacao(pub, agora=instante)
            except ValidationError as exc:
                motivo = " ".join(exc.messages)
                avisos.append(f"[{canal.nome}] Mantida em revisão: {motivo}")
                pub.refresh_from_db()
        elif aprovar_direto and not tem_link:
            avisos.append(
                f"[{canal.nome}] Salva em revisão porque nenhum link de afiliado foi informado ainda."
            )

        url_af_efetiva = pub.link_afiliado.url_afiliado if pub.link_afiliado_id else ""
        itens_pub.append(
            ItemPublicacaoCapturada(
                publicacao_id=pub.pk,
                canal_id=canal.pk,
                canal_nome=canal.nome,
                estado=pub.estado,
                estado_rotulo=pub.get_estado_display(),
                preco_referencia=str(pub.preco_referencia),
                preco_final=str(pub.preco_efetivo),
                codigo_cupom=pub.codigo_cupom_aplicado,
                url_afiliado=url_af_efetiva,
                texto_mensagem=pub.texto_mensagem,
            )
        )

    return ResultadoCaptura(
        oferta_id=oferta.pk,
        plataforma=plataforma,
        anuncio_id=oferta.anuncio_id,
        titulo=oferta.titulo,
        preco=preco,
        observacao_nova=obs_nova,
        cupom_id=cupom_salvo.pk if cupom_salvo else None,
        cupom_codigo=cupom_salvo.codigo if cupom_salvo else "",
        publicacoes=itens_pub,
        avisos=avisos,
    )


def obter_contexto_operacao() -> dict:
    """Resumo compacto para o popup da Extensão Chrome."""
    cfg = ConfiguracaoMotor.obter()
    canais = [
        {
            "id": c.pk,
            "nome": c.nome,
            "tipo": c.tipo,
            "identificador_externo": c.identificador_externo,
            "aceita_mercado_livre": c.aceita_mercado_livre,
            "aceita_shopee": c.aceita_shopee,
            "pausado": c.pausado,
            "sub_id_padrao": c.sub_id_padrao,
        }
        for c in CanalDestino.objects.filter(ativo=True).order_by("nome", "pk")
    ]
    contas = [
        {
            "id": ct.pk,
            "nome": ct.nome,
            "plataforma": ct.plataforma,
            "identificador_externo": ct.identificador_externo,
        }
        for ct in ContaAfiliado.objects.filter(ativa=True).order_by("plataforma", "nome")
    ]
    abertas = Publicacao.objects.filter(estado__in=ESTADOS_PUBLICACAO_ABERTA)
    return {
        "ok": True,
        "motor": {
            "pausa_global": cfg.pausa_global,
            "motivo_pausa": cfg.motivo_pausa,
        },
        "shopee_api_configurada": shopee_api_configurada(),
        "fila": {
            "aprovadas": abertas.filter(estado=EstadoPublicacao.APROVADA).count(),
            "em_revisao": abertas.filter(estado=EstadoPublicacao.EM_REVISAO).count(),
            "envio_incerto": abertas.filter(estado=EstadoPublicacao.ENVIO_INCERTO).count(),
        },
        "canais": canais,
        "contas": contas,
    }
