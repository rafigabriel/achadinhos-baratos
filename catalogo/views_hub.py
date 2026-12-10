"""Views e endpoints JSON do Achadinhos Hub — Central Web do Afiliado (Garimpo, Copy IA, WhatsApp e Métricas)."""

from datetime import datetime, time, timedelta
from decimal import Decimal
import json
import os
from urllib.request import urlopen

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import ValidationError
from django.db.models import Avg, Count, Q
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .apresentacao import (
    gemini_api_configurada,
    gerar_copy_conversao_oferta,
    limpar_titulo_seo_deterministico,
)
from .captura import (
    capturar_oferta_1clique,
    interpretar_decimal_br,
    shopee_api_configurada,
)
from .coleta import executar_coleta_shopee
from .conectores.mercado_livre import (
    CATEGORIAS_RADAR_ML,
    ErroColeta,
    consultar_radar_top20_ml,
)
from .conectores.shopee import ErroShopee, buscar_ofertas_shopee
from .curadoria import analisar_sinais_oferta, diagnosticar_publicacao, formatar_reais, montar_mensagem_oferta
from .cupons import selecionar_melhor_cupom
from .models import (
    BuscaSalva,
    CanalDestino,
    ConfiguracaoMotor,
    Cupom,
    EscopoCupom,
    EstadoPublicacao,
    EstiloMensagemCanal,
    ExecucaoColeta,
    ExecucaoMotor,
    LinkAfiliado,
    Observacao,
    Oferta,
    OrdenacaoColetaShopee,
    OrigemLink,
    Plataforma,
    Publicacao,
    TipoCanal,
    TipoDescontoCupom,
)
from .motor import (
    contar_envios_dia_canal,
    executar_ciclo_motor,
    obter_fuso_canal,
    planejar_fila_motor,
)
from .servicos import (
    PLACEHOLDER_LINK,
    aprovar_publicacao,
    atualizar_rascunho_publicacao,
    confirmar_envio_incerto,
    descartar_publicacao,
    encerrar_publicacao,
    liberar_reenvio_apos_incerteza,
    publicar_automatico_canal,
    publicar_manualmente,
)
from .telegram import obter_token_telegram
from .whatsapp import (
    ErroWhatsApp,
    desconectar_whatsapp,
    enviar_mensagem_whatsapp,
    iniciar_conexao_whatsapp,
    listar_grupos_whatsapp,
    obter_status_whatsapp,
)


NICHOS_RAPIDOS_SHOPEE: tuple[tuple[str, str], ...] = (
    ("Organizadores", "organizador casa mala"),
    ("Cozinha", "utensílios cozinha pote"),
    ("Moda Feminina", "conjunto feminino vestido"),
    ("Eletrônicos", "fone bluetooth carregador"),
    ("Beleza & Skincare", "skincare hidratante cabelo"),
    ("Casa & Limpeza", "mop aspirador limpeza"),
    ("Fitness", "garrafa térmica academia"),
)


def _status_rapido_whatsapp() -> dict:
    """Consulta rápida (timeout curto) para não atrasar a renderização da barra lateral."""
    def _abrir_rapido(req, timeout=4):
        return urlopen(req, timeout=0.6)

    return obter_status_whatsapp(cliente_http=_abrir_rapido)


def _ml_api_configurada() -> bool:
    return bool(
        os.environ.get("ACHADINHOS_ML_APP_ID", "").strip()
        and os.environ.get("ACHADINHOS_ML_SECRET", "").strip()
    )


def _contexto_base_hub(secao_ativa: str, *, status_wa: dict | None = None) -> dict:
    agora = timezone.now()
    cfg = ConfiguracaoMotor.obter()
    ultima_exec = ExecucaoMotor.objects.order_by("-iniciada_em", "-pk").first()
    wa_info = status_wa if status_wa is not None else _status_rapido_whatsapp()

    inicio_hoje = timezone.localtime(agora).replace(hour=0, minute=0, second=0, microsecond=0)
    contagens = {
        "aprovada": Publicacao.objects.filter(estado=EstadoPublicacao.APROVADA).count(),
        "em_revisao": Publicacao.objects.filter(estado=EstadoPublicacao.EM_REVISAO).count(),
        "envio_incerto": Publicacao.objects.filter(estado=EstadoPublicacao.ENVIO_INCERTO).count(),
        "publicadas_hoje": Publicacao.objects.filter(
            estado__in=[EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA],
            publicada_em__gte=inicio_hoje,
        ).count(),
    }

    return {
        "secao_ativa": secao_ativa,
        "cfg_motor": cfg,
        "ultima_exec": ultima_exec,
        "contagens_menu": contagens,
        "integracoes": {
            "shopee": shopee_api_configurada(),
            "mercado_livre": _ml_api_configurada(),
            "gemini": gemini_api_configurada(),
            "telegram": bool(obter_token_telegram()),
            "whatsapp": wa_info,
        },
    }


@staff_member_required
@require_GET
def hub_dashboard(request: HttpRequest) -> HttpResponse:
    agora = timezone.now()
    ctx = _contexto_base_hub("dashboard")

    canais = list(CanalDestino.objects.filter(ativo=True).order_by("tipo", "nome"))
    canais_resumo = []
    for c in canais:
        tz = obter_fuso_canal(c)
        hoje_canal = agora.astimezone(tz).date()
        enviadas_hoje = contar_envios_dia_canal(c, hoje_canal)
        pct_cota = min(100, int((enviadas_hoje / max(1, c.limite_diario)) * 100))
        canais_resumo.append(
            {
                "obj": c,
                "enviadas_hoje": enviadas_hoje,
                "pct_cota": pct_cota,
                "prontas": Publicacao.objects.filter(canal=c, estado=EstadoPublicacao.APROVADA).count(),
                "revisao": Publicacao.objects.filter(canal=c, estado=EstadoPublicacao.EM_REVISAO).count(),
            }
        )

    proximos_disparos = planejar_fila_motor(agora=agora)[:6]
    ultimas_publicadas = list(
        Publicacao.objects.select_related("oferta", "canal", "link_afiliado", "cupom")
        .filter(estado__in=[EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA])
        .order_by("-publicada_em", "-pk")[:6]
    )

    cupons_ativos = Cupom.objects.filter(ativo=True).filter(
        Q(valido_ate__isnull=True) | Q(valido_ate__gte=agora)
    ).count()
    media_comissao = (
        Observacao.objects.filter(taxa_comissao__isnull=False, taxa_comissao__gt=0)
        .aggregate(m=Avg("taxa_comissao"))
        .get("m")
    )

    ctx.update(
        {
            "canais_resumo": canais_resumo,
            "proximos_disparos": proximos_disparos,
            "ultimas_publicadas": ultimas_publicadas,
            "kpis": {
                "enviadas_hoje": ctx["contagens_menu"]["publicadas_hoje"],
                "fila_pronta": ctx["contagens_menu"]["aprovada"],
                "em_revisao": ctx["contagens_menu"]["em_revisao"],
                "cupons_ativos": cupons_ativos,
                "total_ofertas": Oferta.objects.count(),
                "comissao_media": round(float(media_comissao), 1) if media_comissao else 0.0,
            },
        }
    )
    return render(request, "catalogo/hub/dashboard.html", ctx)


@staff_member_required
@require_GET
def hub_garimpo(request: HttpRequest) -> HttpResponse:
    aba = (request.GET.get("aba") or "shopee").strip().lower()
    if aba not in {"shopee", "radar_ml", "manual"}:
        aba = "shopee"

    ctx = _contexto_base_hub("garimpo")
    canais_ativos = list(CanalDestino.objects.filter(ativo=True).order_by("nome"))
    canais_shopee = [c for c in canais_ativos if c.aceita_shopee]
    canais_ml = [c for c in canais_ativos if c.aceita_mercado_livre]

    # Radar ML (carrega sob demanda quando a aba radar_ml estiver aberta)
    cat_ml = (request.GET.get("categoria_ml") or "MLB1574").strip().upper()
    nomes_cat_ml = dict(CATEGORIAS_RADAR_ML)
    if cat_ml not in nomes_cat_ml:
        cat_ml = "MLB1574"

    itens_radar_ml = []
    erro_radar_ml = ""
    if aba == "radar_ml":
        try:
            itens_radar_ml = consultar_radar_top20_ml(categoria_id=cat_ml, limite=20)
        except ErroColeta as exc:
            erro_radar_ml = str(exc)

    ctx.update(
        {
            "aba": aba,
            "nichos_shopee": NICHOS_RAPIDOS_SHOPEE,
            "ordenacoes_shopee": OrdenacaoColetaShopee.choices,
            "canais_ativos": canais_ativos,
            "canais_shopee": canais_shopee,
            "canais_ml": canais_ml,
            "categorias_radar_ml": CATEGORIAS_RADAR_ML,
            "categoria_ml_ativa": cat_ml,
            "categoria_ml_nome": nomes_cat_ml.get(cat_ml, cat_ml),
            "itens_radar_ml": itens_radar_ml,
            "erro_radar_ml": erro_radar_ml,
            "pre_url": (request.GET.get("url") or "").strip(),
            "pre_titulo": (request.GET.get("titulo") or "").strip(),
            "pre_preco": (request.GET.get("preco") or "").strip(),
            "pre_imagem": (request.GET.get("imagem_url") or "").strip(),
        }
    )
    return render(request, "catalogo/hub/garimpo.html", ctx)


@staff_member_required
@require_GET
def hub_fila(request: HttpRequest) -> HttpResponse:
    aba = (request.GET.get("aba") or EstadoPublicacao.EM_REVISAO).strip()
    abas_validas = {
        EstadoPublicacao.EM_REVISAO,
        EstadoPublicacao.APROVADA,
        EstadoPublicacao.PUBLICADA,
        EstadoPublicacao.ENVIO_INCERTO,
    }
    if aba not in abas_validas:
        # Se em_revisao estiver vazia mas houver aprovadas, mostra aprovadas por conveniência quando sem query explícita
        aba = EstadoPublicacao.EM_REVISAO

    if "aba" not in request.GET:
        if (
            not Publicacao.objects.filter(estado=EstadoPublicacao.EM_REVISAO).exists()
            and Publicacao.objects.filter(estado=EstadoPublicacao.APROVADA).exists()
        ):
            aba = EstadoPublicacao.APROVADA

    canal_filtro = (request.GET.get("canal") or "").strip()
    plat_filtro = (request.GET.get("plataforma") or "").strip()

    ctx = _contexto_base_hub("fila")
    qs = Publicacao.objects.select_related("oferta", "canal", "link_afiliado", "cupom").filter(estado=aba)
    if canal_filtro.isdigit():
        qs = qs.filter(canal_id=int(canal_filtro))
    if plat_filtro in {Plataforma.SHOPEE, Plataforma.MERCADO_LIVRE}:
        qs = qs.filter(oferta__plataforma=plat_filtro)

    if aba == EstadoPublicacao.PUBLICADA:
        qs = qs.order_by("-publicada_em", "-pk")
    else:
        qs = qs.order_by("-criada_em", "-pk")

    publicacoes = list(qs[:40])
    agora = timezone.now()
    itens_fila = []
    for pub in publicacoes:
        diag = (
            diagnosticar_publicacao(pub, agora=agora)
            if pub.estado in {EstadoPublicacao.EM_REVISAO, EstadoPublicacao.APROVADA}
            else None
        )
        obs_atual = (
            diag.ultima_observacao
            if diag and diag.ultima_observacao is not None
            else pub.oferta.observacoes.order_by("-observado_em").first()
        )
        preco_de = None
        if obs_atual and obs_atual.preco_original and obs_atual.preco_original > pub.preco_efetivo:
            preco_de = obs_atual.preco_original
        elif pub.preco_final and pub.preco_final < pub.preco_referencia:
            preco_de = pub.preco_referencia

        itens_fila.append(
            {
                "pub": pub,
                "diag": diag,
                "obs": obs_atual,
                "preco_de": preco_de,
                "preco_original_obs": str(obs_atual.preco_original) if (obs_atual and obs_atual.preco_original) else "",
                "marca_foto": pub.canal.marca_efetiva_foto(),
            }
        )

    contagens_abas = {
        EstadoPublicacao.EM_REVISAO: Publicacao.objects.filter(estado=EstadoPublicacao.EM_REVISAO).count(),
        EstadoPublicacao.APROVADA: Publicacao.objects.filter(estado=EstadoPublicacao.APROVADA).count(),
        EstadoPublicacao.PUBLICADA: Publicacao.objects.filter(estado=EstadoPublicacao.PUBLICADA).count(),
        EstadoPublicacao.ENVIO_INCERTO: Publicacao.objects.filter(estado=EstadoPublicacao.ENVIO_INCERTO).count(),
    }

    cupons_vigentes = list(
        Cupom.objects.filter(ativo=True)
        .filter(Q(valido_ate__isnull=True) | Q(valido_ate__gte=agora))
        .order_by("-criado_em")
    )

    ctx.update(
        {
            "aba": aba,
            "canal_filtro": canal_filtro,
            "plat_filtro": plat_filtro,
            "itens_fila": itens_fila,
            "contagens_abas": contagens_abas,
            "canais_todos": CanalDestino.objects.filter(ativo=True).order_by("nome"),
            "estilos_mensagem": EstiloMensagemCanal.choices,
            "cupons_vigentes": cupons_vigentes,
        }
    )
    return render(request, "catalogo/hub/fila.html", ctx)


@staff_member_required
@require_GET
def hub_canais(request: HttpRequest) -> HttpResponse:
    status_wa = obter_status_whatsapp()
    ctx = _contexto_base_hub("canais", status_wa=status_wa)
    grupos_wa = []
    if status_wa.get("connected"):
        try:
            grupos_wa = listar_grupos_whatsapp()
        except ErroWhatsApp:
            grupos_wa = []

    agora = timezone.now()
    canais = list(CanalDestino.objects.order_by("-ativo", "tipo", "nome"))
    canais_detalhe = []
    for c in canais:
        tz = obter_fuso_canal(c)
        enviadas_hoje = contar_envios_dia_canal(c, agora.astimezone(tz).date())
        canais_detalhe.append(
            {
                "obj": c,
                "enviadas_hoje": enviadas_hoje,
                "intervalo_min": max(1, round(c.intervalo_minimo_segundos / 60, 1)),
            }
        )

    ctx.update(
        {
            "status_wa": status_wa,
            "grupos_wa": grupos_wa,
            "canais_detalhe": canais_detalhe,
            "estilos_mensagem": EstiloMensagemCanal.choices,
        }
    )
    return render(request, "catalogo/hub/canais.html", ctx)


@staff_member_required
@require_GET
def hub_automacao(request: HttpRequest) -> HttpResponse:
    agora = timezone.now()
    ctx = _contexto_base_hub("automacao")
    cupons = list(Cupom.objects.order_by("-ativo", "-criado_em")[:40])
    buscas = list(
        BuscaSalva.objects.select_related("canal_destino")
        .prefetch_related("canais_extras")
        .order_by("-abastecer_fila", "nome")
    )
    canais_ativos = list(CanalDestino.objects.filter(ativo=True).order_by("nome"))

    ctx.update(
        {
            "agora": agora,
            "cupons": cupons,
            "buscas": buscas,
            "canais_ativos": canais_ativos,
            "ordenacoes_shopee": OrdenacaoColetaShopee.choices,
        }
    )
    return render(request, "catalogo/hub/automacao.html", ctx)


@staff_member_required
@require_GET
def hub_metricas(request: HttpRequest) -> HttpResponse:
    agora = timezone.now()
    ctx = _contexto_base_hub("metricas")
    sete_dias = agora - timedelta(days=7)
    trinta_dias = agora - timedelta(days=30)

    pubs_enviadas = Publicacao.objects.filter(
        estado__in=[EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA]
    )
    total_30d = pubs_enviadas.filter(publicada_em__gte=trinta_dias).count()
    total_7d = pubs_enviadas.filter(publicada_em__gte=sete_dias).count()
    com_cupom_30d = pubs_enviadas.filter(
        publicada_em__gte=trinta_dias
    ).exclude(codigo_cupom_aplicado="").count()

    por_plataforma = list(
        pubs_enviadas.values("oferta__plataforma")
        .annotate(total=Count("pk"), ticket_medio=Avg("preco_referencia"))
        .order_by("-total")
    )
    por_canal = list(
        pubs_enviadas.values("canal__nome", "canal__tipo", "canal__sub_id_padrao")
        .annotate(total=Count("pk"))
        .order_by("-total")
    )
    top_categorias = list(
        pubs_enviadas.values("oferta__categoria")
        .annotate(total=Count("pk"))
        .order_by("-total")[:8]
    )
    etiquetas_ativas = list(
        LinkAfiliado.objects.filter(ativo=True)
        .exclude(etiqueta="")
        .values("oferta__plataforma", "etiqueta", "canal__nome")
        .annotate(total_links=Count("pk"))
        .order_by("-total_links")[:12]
    )

    media_comissao_sh = (
        Observacao.objects.filter(
            oferta__plataforma=Plataforma.SHOPEE,
            taxa_comissao__isnull=False,
            taxa_comissao__gt=0,
        )
        .aggregate(m=Avg("taxa_comissao"))
        .get("m")
    )

    ctx.update(
        {
            "metricas": {
                "total_7d": total_7d,
                "total_30d": total_30d,
                "com_cupom_30d": com_cupom_30d,
                "taxa_cupom_pct": int((com_cupom_30d / total_30d) * 100) if total_30d else 0,
                "comissao_media_shopee": round(float(media_comissao_sh), 2) if media_comissao_sh else 0.0,
                "links_ativos": LinkAfiliado.objects.filter(ativo=True).count(),
                "coletas_concluidas": ExecucaoColeta.objects.filter(
                    estado=ExecucaoColeta.Estado.CONCLUIDA
                ).count(),
            },
            "por_plataforma": por_plataforma,
            "por_canal": por_canal,
            "top_categorias": top_categorias,
            "etiquetas_ativas": etiquetas_ativas,
        }
    )
    return render(request, "catalogo/hub/metricas.html", ctx)


# ---------------------------------------------------------------------------
# Endpoints JSON Interativos do Hub (AJAX / Fetch)
# ---------------------------------------------------------------------------


def _ler_json_hub(request: HttpRequest) -> dict:
    try:
        bruto = request.body.decode("utf-8") if request.body else "{}"
        dados = json.loads(bruto or "{}")
    except (UnicodeDecodeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


@staff_member_required
@require_POST
def hub_api_garimpar_shopee(request: HttpRequest) -> JsonResponse:
    """Consulta interativa na Shopee Open API com filtros escolhidos pelo usuário no navegador."""
    if not shopee_api_configurada():
        return JsonResponse(
            {
                "ok": False,
                "erro": "Credenciais ACHADINHOS_SHOPEE_APP_ID / SECRET não encontradas no .env.",
            },
            status=400,
        )

    dados = _ler_json_hub(request)
    keyword = str(dados.get("keyword") or "").strip()[:120]
    categoria = str(dados.get("categoria") or keyword or "Achadinhos Shopee").strip()[:160]
    try:
        sort_type = int(dados.get("sort_type") or 2)
    except (TypeError, ValueError):
        sort_type = 2
    if sort_type not in {1, 2, 4, 5}:
        sort_type = 2

    try:
        limite = max(1, min(50, int(dados.get("limite") or 18)))
    except (TypeError, ValueError):
        limite = 18

    preco_maximo = None
    if dados.get("preco_maximo") not in (None, ""):
        try:
            preco_maximo = interpretar_decimal_br(dados["preco_maximo"], "preco_maximo")
        except ValidationError:
            return JsonResponse({"ok": False, "erro": "Preço máximo inválido (ex.: 89,90)."}, status=400)

    comissao_minima = None
    if dados.get("comissao_minima") not in (None, ""):
        try:
            comissao_minima = interpretar_decimal_br(dados["comissao_minima"], "comissao_minima")
        except ValidationError:
            return JsonResponse({"ok": False, "erro": "Comissão mínima inválida (ex.: 8)."}, status=400)

    agora = timezone.now()
    res = None
    ultimo_erro_sh = None
    for tentativa_hub in range(2):
        try:
            res = buscar_ofertas_shopee(
                observado_em=agora,
                keyword=keyword,
                categoria_destino=categoria,
                sort_type=sort_type,
                limite=limite,
                preco_maximo=preco_maximo,
                comissao_minima_pct=comissao_minima,
            )
            break
        except ErroShopee as exc:
            ultimo_erro_sh = exc
            if exc.codigo != "10000" or tentativa_hub == 1:
                return JsonResponse({"ok": False, "erro": str(exc)}, status=502)

    itens_json = []
    for item in res.registros:
        preco = item["preco"]
        taxa = item.get("taxa_comissao") or Decimal("0.00")
        ganho_est = ((preco * taxa) / Decimal("100")).quantize(Decimal("0.01"))
        preco_orig = item.get("preco_original")
        titulo_limpo = limpar_titulo_seo_deterministico(item["titulo"])
        itens_json.append(
            {
                "anuncio_id": item["anuncio_id"],
                "vendedor_id": item["vendedor_id"],
                "titulo": item["titulo"],
                "titulo_limpo": titulo_limpo,
                "categoria": item["categoria"],
                "url": item["url"],
                "imagem_url": item["imagem_url"],
                "preco": str(preco),
                "preco_fmt": formatar_reais(preco),
                "preco_original": str(preco_orig) if preco_orig else "",
                "preco_original_fmt": formatar_reais(preco_orig) if preco_orig else "",
                "desconto_pct": item.get("desconto_loja_percentual") or 0,
                "taxa_comissao": str(taxa),
                "ganho_estimado_fmt": formatar_reais(ganho_est),
                "vendas": item.get("vendas") or 0,
            }
        )

    return JsonResponse(
        {
            "ok": True,
            "total": len(itens_json),
            "ignorados_total": len(res.ignorados),
            "ofertas": itens_json,
        }
    )


@staff_member_required
@require_POST
def hub_api_enviar_card_fila(request: HttpRequest) -> JsonResponse:
    """Envia um card do Garimpo Shopee ou Radar ML direto para a fila (gerando link + copy IA)."""
    dados = _ler_json_hub(request)
    canal_id = dados.get("canal_id")
    canais_ids = [int(canal_id)] if str(canal_id or "").isdigit() else None

    carga = {
        "url": dados.get("url"),
        "plataforma": dados.get("plataforma") or "",
        "anuncio_id": dados.get("anuncio_id") or "",
        "vendedor_id": dados.get("vendedor_id") or "",
        "titulo": dados.get("titulo"),
        "preco": dados.get("preco"),
        "preco_original": dados.get("preco_original") or "",
        "desconto_loja_percentual": dados.get("desconto_pct") or "",
        "taxa_comissao": dados.get("taxa_comissao") or "",
        "vendas": dados.get("vendas") or "",
        "categoria": dados.get("categoria") or "",
        "imagem_url": dados.get("imagem_url") or "",
        "url_afiliado": dados.get("url_afiliado") or "",
        "canais_ids": canais_ids,
        "aprovar_direto": bool(dados.get("aprovar_direto", True)),
    }
    try:
        resultado = capturar_oferta_1clique(
            carga,
            origem_link=OrigemLink.PORTAL_MANUAL,
            agora=timezone.now(),
        )
    except ValidationError as exc:
        detalhe = "; ".join(exc.messages)
        return JsonResponse({"ok": False, "erro": detalhe}, status=400)

    resumo_canais = ", ".join(f"{p.canal_nome} ({p.estado_rotulo})" for p in resultado.publicacoes)
    return JsonResponse(
        {
            "ok": True,
            "mensagem": f"Oferta enviada para: {resumo_canais}",
            "publicacoes": [
                {
                    "id": p.publicacao_id,
                    "canal": p.canal_nome,
                    "estado": p.estado,
                    "texto": p.texto_mensagem,
                }
                for p in resultado.publicacoes
            ],
            "avisos": resultado.avisos,
        }
    )


@staff_member_required
@require_POST
def hub_api_salvar_regra_shopee(request: HttpRequest) -> JsonResponse:
    """Transforma o filtro atual do Garimpo Shopee em uma BuscaSalva automática 24h."""
    dados = _ler_json_hub(request)
    keyword = str(dados.get("keyword") or "").strip()[:120]
    if not keyword:
        return JsonResponse(
            {"ok": False, "erro": "Informe uma palavra-chave ou nicho para salvar no Piloto 24h."},
            status=400,
        )

    canal_id = dados.get("canal_id")
    if str(canal_id or "").isdigit():
        canal = CanalDestino.objects.filter(pk=int(canal_id), ativo=True).first()
    else:
        canal = CanalDestino.objects.filter(ativo=True, aceita_shopee=True).order_by("pk").first()

    if canal is None:
        return JsonResponse(
            {"ok": False, "erro": "Ative ao menos um canal habilitado para Shopee antes de salvar a regra."},
            status=400,
        )

    preco_max = None
    if dados.get("preco_maximo") not in (None, ""):
        try:
            preco_max = interpretar_decimal_br(dados["preco_maximo"], "preco_maximo")
        except ValidationError:
            return JsonResponse({"ok": False, "erro": "Preço máximo inválido."}, status=400)

    comissao_min = None
    if dados.get("comissao_minima") not in (None, ""):
        try:
            comissao_min = interpretar_decimal_br(dados["comissao_minima"], "comissao_minima")
        except ValidationError:
            return JsonResponse({"ok": False, "erro": "Comissão mínima inválida."}, status=400)

    try:
        sort_type = int(dados.get("sort_type") or 2)
    except (TypeError, ValueError):
        sort_type = 2

    nome_base = f"Shopee 24h · {keyword.title()}"[:140]
    nome_final = nome_base
    suf = 2
    while BuscaSalva.objects.filter(nome=nome_final).exists():
        nome_final = f"{nome_base} ({suf})"
        suf += 1

    busca = BuscaSalva(
        nome=nome_final,
        plataforma=Plataforma.SHOPEE,
        termo=keyword,
        categoria=keyword.title()[:160],
        preco_maximo=preco_max,
        comissao_minima_percentual=comissao_min,
        ordenacao_shopee=sort_type if sort_type in {1, 2, 4, 5} else 2,
        apenas_disponiveis=True,
        apenas_elegiveis=True,
        canal_destino=canal,
        abastecer_fila=True,
        auto_aprovar=bool(dados.get("auto_aprovar", True)),
        coletar_shopee_automaticamente=True,
        intervalo_coleta_minutos=60,
    )
    try:
        busca.full_clean()
        busca.save()
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": "; ".join(exc.messages)}, status=400)

    return JsonResponse(
        {
            "ok": True,
            "mensagem": f"Piloto 24h '{busca.nome}' ativado para o canal {canal.nome}!",
            "busca_id": busca.pk,
        }
    )


def _enriquecer_preco_original_shopee_se_ausente(oferta: Oferta, obs: Observacao | None) -> None:
    """Busca automaticamente o priceDiscountRate real na Shopee para ofertas antigas sem preco_original."""
    if obs is None or obs.preco_original is not None:
        return
    if oferta.plataforma != Plataforma.SHOPEE or not shopee_api_configurada():
        return
    palavras = [p for p in (oferta.titulo or "").split() if len(p) >= 3][:5]
    termo = " ".join(palavras)
    if not termo:
        return
    try:
        lote = buscar_ofertas_shopee(
            observado_em=timezone.now(),
            keyword=termo,
            sort_type=2,
            limite=15,
        )
    except ErroShopee:
        return
    for reg in lote.registros:
        if str(reg.get("anuncio_id")) == str(oferta.anuncio_id):
            p_orig = reg.get("preco_original")
            d_pct = reg.get("desconto_loja_percentual")
            if p_orig and p_orig > obs.preco:
                obs.preco_original = p_orig
                obs.desconto_loja_percentual = d_pct
                obs.save(update_fields=["preco_original", "desconto_loja_percentual"])
            break


@staff_member_required
@require_POST
def hub_api_regerar_copy_ia(request: HttpRequest, pub_id: int) -> JsonResponse:
    """Regera a copy de uma publicação com Gemini IA (permitindo trocar template/cupom/preço De ao vivo)."""
    pub = get_object_or_404(
        Publicacao.objects.select_related("oferta", "canal", "link_afiliado", "cupom"),
        pk=pub_id,
    )
    dados = _ler_json_hub(request)
    estilo = str(dados.get("estilo") or "").strip()
    salvar_estilo_no_canal = bool(dados.get("salvar_estilo_canal", False))
    cupom_id_raw = dados.get("cupom_id")
    obs_atual = pub.oferta.observacoes.order_by("-observado_em").first()

    if "preco_original" in dados and obs_atual is not None:
        bruto_orig = str(dados.get("preco_original") or "").strip()
        if bruto_orig:
            try:
                val_orig = interpretar_decimal_br(bruto_orig, "preco_original")
            except ValidationError:
                return JsonResponse({"ok": False, "erro": "Preço 'De' inválido (use ex.: 89,90)."}, status=400)
            if val_orig > obs_atual.preco:
                obs_atual.preco_original = val_orig
                obs_atual.save(update_fields=["preco_original"])
            else:
                return JsonResponse(
                    {"ok": False, "erro": f"O preço 'De' precisa ser maior que o preço atual (R$ {obs_atual.preco})."},
                    status=400,
                )
        else:
            _enriquecer_preco_original_shopee_se_ausente(pub.oferta, obs_atual)
    else:
        _enriquecer_preco_original_shopee_se_ausente(pub.oferta, obs_atual)

    if estilo and estilo in set(EstiloMensagemCanal.values) and salvar_estilo_no_canal:
        pub.canal.estilo_mensagem = estilo
        pub.canal.save(update_fields=["estilo_mensagem"])

    if cupom_id_raw == "nenhum":
        pub.cupom = None
        pub.save(update_fields=["cupom"])
    elif str(cupom_id_raw or "").isdigit():
        cupom_obj = Cupom.objects.filter(pk=int(cupom_id_raw), plataforma=pub.oferta.plataforma).first()
        if cupom_obj:
            pub.cupom = cupom_obj
            pub.save(update_fields=["cupom"])

    try:
        atualizada = atualizar_rascunho_publicacao(
            pub,
            agora=timezone.now(),
            forcar_ia=True,
            estilo_override=estilo if estilo in set(EstiloMensagemCanal.values) else None,
        )
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": "; ".join(exc.messages)}, status=400)

    obs_refrescada = pub.oferta.observacoes.order_by("-observado_em").first()
    return JsonResponse(
        {
            "ok": True,
            "gancho": atualizada.gancho_criativo,
            "titulo_exibicao": atualizada.titulo_exibicao,
            "texto_mensagem": atualizada.texto_mensagem,
            "preco_final": str(atualizada.preco_efetivo),
            "preco_original": str(obs_refrescada.preco_original) if (obs_refrescada and obs_refrescada.preco_original) else "",
            "codigo_cupom": atualizada.codigo_cupom_aplicado,
            "gemini_ativo": gemini_api_configurada(),
        }
    )


@staff_member_required
@require_POST
def hub_api_salvar_texto_pub(request: HttpRequest, pub_id: int) -> JsonResponse:
    """Salva o texto editado no Estúdio de Copy e opcionalmente aprova ou dispara na hora."""
    pub = get_object_or_404(
        Publicacao.objects.select_related("oferta", "canal", "link_afiliado", "cupom"),
        pk=pub_id,
    )
    dados = _ler_json_hub(request)
    novo_texto = str(dados.get("texto_mensagem") or "").strip()
    acao_pos = str(dados.get("acao") or "salvar").strip()

    if not novo_texto:
        return JsonResponse({"ok": False, "erro": "O texto da mensagem não pode ficar vazio."}, status=400)

    try:
        if acao_pos in {"aprovar", "disparar"}:
            pub = aprovar_publicacao(pub, texto_mensagem=novo_texto, agora=timezone.now())
            if acao_pos == "disparar":
                pub, _ = publicar_automatico_canal(pub, agora=timezone.now())
                return JsonResponse(
                    {"ok": True, "mensagem": f"Oferta disparada com sucesso em {pub.canal.nome}!"}
                )
            return JsonResponse({"ok": True, "mensagem": "Copy salva e oferta aprovada na fila!"})

        pub.texto_mensagem = novo_texto
        pub.full_clean()
        pub.save(update_fields=["texto_mensagem"])
        return JsonResponse({"ok": True, "mensagem": "Texto atualizado com sucesso."})
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": "; ".join(exc.messages)}, status=400)


@staff_member_required
@require_GET
def hub_api_whatsapp_status(request: HttpRequest) -> JsonResponse:
    status = obter_status_whatsapp()
    grupos = []
    if status.get("connected") and request.GET.get("incluir_grupos") == "1":
        try:
            grupos = listar_grupos_whatsapp()
        except ErroWhatsApp:
            grupos = []
    return JsonResponse({"ok": True, "whatsapp": status, "grupos": grupos})


@staff_member_required
@require_POST
def hub_api_whatsapp_acao(request: HttpRequest) -> JsonResponse:
    dados = _ler_json_hub(request)
    acao = str(dados.get("acao") or "").strip()
    try:
        if acao == "conectar":
            res = iniciar_conexao_whatsapp()
            return JsonResponse({"ok": True, "resultado": res, "whatsapp": obter_status_whatsapp()})
        if acao == "desconectar":
            desconectar_whatsapp()
            return JsonResponse({"ok": True, "whatsapp": obter_status_whatsapp()})
        if acao == "testar_envio":
            jid = str(dados.get("jid") or "").strip()
            msg_id = enviar_mensagem_whatsapp(
                jid=jid,
                texto="✅ *Achadinhos Hub conectado!* Teste de disparo automático concluído com sucesso.",
            )
            return JsonResponse({"ok": True, "mensagem": f"Mensagem de teste entregue (ID {msg_id})!"})
    except ErroWhatsApp as exc:
        return JsonResponse({"ok": False, "erro": str(exc)}, status=400)
    return JsonResponse({"ok": False, "erro": "Ação desconhecida."}, status=400)


# ---------------------------------------------------------------------------
# Ações POST Rápidas com Redirect + Toast (Formulários do Hub)
# ---------------------------------------------------------------------------


@staff_member_required
@require_POST
def hub_acao_post(request: HttpRequest) -> HttpResponse:
    acao = (request.POST.get("acao") or "").strip()
    proximo = (request.POST.get("next") or reverse("hub_dashboard")).strip()
    if not proximo.startswith("/"):
        proximo = reverse("hub_dashboard")
    agora = timezone.now()

    try:
        if acao == "alternar_pausa_global":
            cfg = ConfiguracaoMotor.obter()
            cfg.pausa_global = not cfg.pausa_global
            cfg.motivo_pausa = "Pausado pelo operador no Hub" if cfg.pausa_global else ""
            cfg.save()
            messages.success(
                request,
                "Motor 24h pausado." if cfg.pausa_global else "Motor 24h ativado e pronto para disparos!",
            )

        elif acao == "rodar_ciclo_agora":
            simular = request.POST.get("modo") == "simular"
            exec_res = executar_ciclo_motor(simular=simular, agora=agora, max_por_ciclo=5)
            if simular:
                messages.info(
                    request,
                    f"Simulação concluída: {exec_res.prontas_agora} pronta(s), {exec_res.retidas} aguardando horário/cadência.",
                )
            else:
                messages.success(
                    request,
                    f"Ciclo executado: {exec_res.enviadas} enviada(s), {exec_res.abastecidas} abastecida(s) pelas buscas, {exec_res.retidas} na fila.",
                )

        elif acao == "alternar_pausa_canal":
            canal = get_object_or_404(CanalDestino, pk=int(request.POST.get("canal_id") or 0))
            canal.pausado = not canal.pausado
            canal.save(update_fields=["pausado"])
            messages.success(
                request,
                f"Canal '{canal.nome}' {'pausado' if canal.pausado else 'retomado'}.",
            )

        elif acao == "salvar_canal":
            canal_id = (request.POST.get("canal_id") or "").strip()
            if canal_id.isdigit():
                canal = get_object_or_404(CanalDestino, pk=int(canal_id))
            else:
                canal = CanalDestino()

            tipo = (request.POST.get("tipo") or TipoCanal.WHATSAPP).strip()
            canal.nome = (request.POST.get("nome") or "").strip()
            canal.tipo = tipo if tipo in {TipoCanal.WHATSAPP, TipoCanal.TELEGRAM} else TipoCanal.WHATSAPP
            ident = (request.POST.get("identificador_externo") or "").strip()
            grupo_select = (request.POST.get("grupo_whatsapp_jid") or "").strip()
            if canal.tipo == TipoCanal.WHATSAPP and grupo_select:
                ident = grupo_select
            canal.identificador_externo = ident
            canal.publico = True
            canal.aceita_shopee = request.POST.get("aceita_shopee") == "1"
            canal.aceita_mercado_livre = request.POST.get("aceita_mercado_livre") == "1"
            if not canal.aceita_shopee and not canal.aceita_mercado_livre:
                canal.aceita_shopee = True
                canal.aceita_mercado_livre = True

            estilo = (request.POST.get("estilo_mensagem") or EstiloMensagemCanal.VITRINE_DESCONTO).strip()
            if estilo in set(EstiloMensagemCanal.values):
                canal.estilo_mensagem = estilo

            canal.usar_gancho_ia = request.POST.get("usar_gancho_ia") == "1"
            canal.limpar_titulo_ia = request.POST.get("limpar_titulo_ia") == "1"
            canal.enviar_foto = request.POST.get("enviar_foto") == "1"
            canal.carimbar_marca_foto = request.POST.get("carimbar_marca_foto") == "1"
            canal.texto_marca_foto = (request.POST.get("texto_marca_foto") or "").strip()[:60]
            canal.sub_id_padrao = (request.POST.get("sub_id_padrao") or "").strip()[:50]

            if canal.tipo == TipoCanal.WHATSAPP:
                canal.envio_automatico_whatsapp = request.POST.get("envio_automatico_whatsapp") == "1"
            else:
                canal.envio_automatico_whatsapp = False

            intervalo_min = max(1, int(request.POST.get("intervalo_minutos") or (4 if canal.tipo == TipoCanal.WHATSAPP else 2)))
            canal.intervalo_minimo_segundos = max(60, intervalo_min * 60)
            canal.variacao_maxima_segundos = 45 if canal.tipo == TipoCanal.WHATSAPP else 20
            canal.limite_diario = max(1, min(500, int(request.POST.get("limite_diario") or 30)))
            canal.operar_24h = request.POST.get("operar_24h") == "1"

            h_ini = (request.POST.get("janela_inicio") or "08:00").strip()
            h_fim = (request.POST.get("janela_fim") or "22:00").strip()
            try:
                p_i = [int(x) for x in h_ini.split(":")[:2]]
                p_f = [int(x) for x in h_fim.split(":")[:2]]
                canal.janela_inicio = time(p_i[0], p_i[1])
                canal.janela_fim = time(p_f[0], p_f[1])
            except (ValueError, IndexError):
                pass

            canal.ativo = True
            canal.full_clean()
            canal.save()
            messages.success(request, f"Canal '{canal.nome}' salvo com sucesso!")

        elif acao in {"aprovar_pub", "disparar_agora", "descartar_pub", "encerrar_pub", "voltar_revisao", "confirmar_manual", "confirmar_incerto", "liberar_incerto"}:
            pub = get_object_or_404(
                Publicacao.objects.select_related("oferta", "canal"),
                pk=int(request.POST.get("pub_id") or 0),
            )
            if acao == "aprovar_pub":
                aprovar_publicacao(pub, agora=agora)
                messages.success(request, f"Oferta aprovada na fila de {pub.canal.nome}.")
            elif acao == "disparar_agora":
                if pub.estado == EstadoPublicacao.EM_REVISAO:
                    pub = aprovar_publicacao(pub, agora=agora)
                publicar_automatico_canal(pub, agora=agora)
                messages.success(request, f"Disparo enviado para {pub.canal.nome}!")
            elif acao == "confirmar_manual":
                publicar_manualmente(pub, agora=agora)
                messages.success(request, f"Publicação manual registrada para {pub.canal.nome}.")
            elif acao == "descartar_pub":
                descartar_publicacao(pub, motivo="Descartado no Hub", agora=agora)
                messages.info(request, "Oferta descartada.")
            elif acao == "encerrar_pub":
                atualizar_remoto = pub.canal.tipo == TipoCanal.TELEGRAM or pub.canal.envio_automatico_whatsapp
                encerrar_publicacao(pub, motivo="Encerrada no Hub", atualizar_telegram=atualizar_remoto, agora=agora)
                messages.info(request, "Oferta marcada como encerrada.")
            elif acao == "voltar_revisao":
                if pub.estado == EstadoPublicacao.APROVADA:
                    pub.estado = EstadoPublicacao.EM_REVISAO
                    pub.save(update_fields=["estado"])
                    messages.info(request, "Devolvida para revisão.")
            elif acao == "confirmar_incerto":
                confirmar_envio_incerto(pub, agora=agora)
                messages.success(request, "Envio confirmado como entregue no canal.")
            elif acao == "liberar_incerto":
                liberar_reenvio_apos_incerteza(pub, agora=agora)
                messages.info(request, "Reserva incerta limpa; oferta liberada para novo envio.")

        elif acao == "capturar_manual":
            carga = {
                "url": request.POST.get("url"),
                "titulo": request.POST.get("titulo"),
                "preco": request.POST.get("preco"),
                "preco_original": request.POST.get("preco_original"),
                "categoria": request.POST.get("categoria"),
                "url_afiliado": request.POST.get("url_afiliado"),
                "imagem_url": request.POST.get("imagem_url"),
                "aprovar_direto": request.POST.get("modo_fila") != "revisao",
            }
            canal_especifico = (request.POST.get("canal_id") or "").strip()
            if canal_especifico.isdigit():
                carga["canais_ids"] = [int(canal_especifico)]
            if (request.POST.get("cupom_valor") or "").strip():
                carga["cupom"] = {
                    "codigo": request.POST.get("cupom_codigo"),
                    "tipo_desconto": request.POST.get("cupom_tipo") or "percentual",
                    "valor_desconto": request.POST.get("cupom_valor"),
                    "teto_desconto": request.POST.get("cupom_teto"),
                    "somente_pix": request.POST.get("cupom_pix") == "1",
                }
            res = capturar_oferta_1clique(carga, origem_link=OrigemLink.PORTAL_MANUAL, agora=agora)
            destinos = ", ".join(f"{p.canal_nome} ({p.estado_rotulo})" for p in res.publicacoes)
            messages.success(request, f"Oferta '{res.titulo[:50]}' salva para: {destinos}")

        elif acao == "salvar_cupom":
            codigo = (request.POST.get("codigo") or "").strip().upper()
            nome = (request.POST.get("nome") or codigo or "Cupom Hub").strip()[:160]
            plat = (request.POST.get("plataforma") or Plataforma.SHOPEE).strip()
            tipo_desc = (request.POST.get("tipo_desconto") or TipoDescontoCupom.PERCENTUAL).strip()
            valor = interpretar_decimal_br(request.POST.get("valor_desconto"), "valor_desconto")
            teto = (
                interpretar_decimal_br(request.POST.get("teto_desconto"), "teto_desconto")
                if (request.POST.get("teto_desconto") or "").strip()
                else None
            )
            minimo = (
                interpretar_decimal_br(request.POST.get("pedido_minimo"), "pedido_minimo", permitir_zero=True)
                if (request.POST.get("pedido_minimo") or "").strip()
                else Decimal("0.00")
            )
            horas_val = (request.POST.get("validade_horas") or "").strip()
            valido_ate = agora + timedelta(hours=int(horas_val)) if horas_val.isdigit() and int(horas_val) > 0 else None

            cupom = Cupom(
                nome=nome,
                codigo=codigo,
                plataforma=plat,
                tipo_desconto=tipo_desc,
                valor_desconto=valor,
                teto_desconto=teto,
                pedido_minimo=minimo,
                escopo=EscopoCupom.PLATAFORMA,
                somente_pix=request.POST.get("somente_pix") == "1",
                observacao_condicao=(request.POST.get("observacao_condicao") or ("Resgate no anúncio" if not codigo else "")).strip(),
                valido_ate=valido_ate,
                ativo=True,
            )
            cupom.full_clean()
            cupom.save()
            messages.success(request, f"Cupom '{cupom.nome}' ativado e pronto para abatimento automático!")

        elif acao == "alternar_cupom":
            cupom = get_object_or_404(Cupom, pk=int(request.POST.get("cupom_id") or 0))
            cupom.ativo = not cupom.ativo
            cupom.save(update_fields=["ativo"])
            messages.info(request, f"Cupom '{cupom.nome}' {'ativado' if cupom.ativo else 'desativado'}.")

        elif acao == "alternar_busca":
            busca = get_object_or_404(BuscaSalva, pk=int(request.POST.get("busca_id") or 0))
            busca.abastecer_fila = not busca.abastecer_fila
            if not busca.abastecer_fila:
                busca.auto_aprovar = False
            else:
                busca.auto_aprovar = True
            busca.save(update_fields=["abastecer_fila", "auto_aprovar"])
            messages.success(
                request,
                f"Regra '{busca.nome}' {'ativada no Piloto 24h' if busca.abastecer_fila else 'pausada'}.",
            )

        elif acao == "coletar_busca_agora":
            busca = get_object_or_404(BuscaSalva, pk=int(request.POST.get("busca_id") or 0))
            canais = busca.canais_alvo_ativos()
            coleta_id = f"hub-b{busca.pk}-{int(agora.timestamp())}"
            res = executar_coleta_shopee(
                coleta_id=coleta_id,
                keyword=busca.termo or busca.categoria,
                categoria_destino=busca.categoria or busca.termo or "Shopee Hub",
                sort_type=int(busca.ordenacao_shopee or 2),
                limite=15,
                preco_maximo=busca.preco_maximo,
                comissao_minima_pct=busca.comissao_minima_percentual,
                canais_para_link=canais,
                etiqueta_busca=f"busca{busca.pk}",
                simular=False,
                agora=agora,
            )
            busca.ultima_coleta_remota_em = agora
            busca.save(update_fields=["ultima_coleta_remota_em"])
            messages.success(
                request,
                f"Garimpo concluído: {res.novas} nova(s) observação(ões) e {res.links_gerados} link(s) curto(s) emitido(s)!",
            )

    except (ValidationError, ErroColeta, ErroShopee, ErroWhatsApp, ValueError) as exc:
        detalhe = "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        messages.error(request, detalhe)

    return redirect(proximo)
