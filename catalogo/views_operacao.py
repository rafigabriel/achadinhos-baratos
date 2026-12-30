"""Endpoints JSON da Extensão Chrome 1-Clique e views do Painel Mobile + Radar ML (Etapa 7)."""

from dataclasses import asdict
import hmac
import json
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from .captura import (
    capturar_oferta_1clique,
    importar_cupons_1clique,
    obter_contexto_operacao,
    shopee_api_configurada,
)
from .conectores.mercado_livre import (
    CATEGORIAS_RADAR_ML,
    ErroColeta,
    consultar_radar_top20_ml,
)
from .models import (
    CanalDestino,
    ConfiguracaoMotor,
    EstadoPublicacao,
    ExecucaoMotor,
    OrigemLink,
    Plataforma,
    Publicacao,
    TipoCanal,
)
from .motor import enviar_publicacao_planejada
from .servicos import (
    aprovar_publicacao,
    descartar_publicacao,
    encerrar_publicacao,
)


def _aplicar_cors_extensao(request: HttpRequest, response: HttpResponse) -> HttpResponse:
    origem = (request.headers.get("Origin") or "").strip()
    if origem.startswith("chrome-extension://") and (
        not settings.PRODUCAO or (settings.EXTENSAO_ID and origem == f"chrome-extension://{settings.EXTENSAO_ID}")
    ):
        response["Access-Control-Allow-Origin"] = origem
        response["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response["Access-Control-Allow-Headers"] = (
            "Content-Type, X-Achadinhos-Token, Authorization, X-Requested-With"
        )
        response["Vary"] = "Origin"
    return response


def _json_extensao(request: HttpRequest, payload: dict, *, status: int = 200) -> HttpResponse:
    resp = JsonResponse(payload, status=status, json_dumps_params={"ensure_ascii": False})
    return _aplicar_cors_extensao(request, resp)


def _extrair_token_requisicao(request: HttpRequest) -> str:
    direto = (request.headers.get("X-Achadinhos-Token") or "").strip()
    if direto:
        return direto
    auth = (request.headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def _autorizar_api_extensao(request: HttpRequest) -> tuple[bool, str]:
    token_configurado = os.environ.get("ACHADINHOS_EXTENSAO_TOKEN", "").strip()
    token_enviado = _extrair_token_requisicao(request)

    if settings.PRODUCAO:
        origem = request.headers.get("Origin", "").strip()
        if not settings.EXTENSAO_ID or (origem and origem != f"chrome-extension://{settings.EXTENSAO_ID}"):
            return False, "Extensão não autorizada."
        if not token_configurado or not token_enviado:
            return False, "Token da extensão obrigatório."
    if token_configurado and token_enviado:
        if hmac.compare_digest(token_enviado.encode("utf-8"), token_configurado.encode("utf-8")):
            return True, ""
        return False, "Token da extensão inválido. Confira ACHADINHOS_EXTENSAO_TOKEN no seu .env."

    # Fallback seguro por sessão staff apenas com cabeçalho explícito anti-CSRF
    usuario = getattr(request, "user", None)
    if (
        usuario is not None
        and usuario.is_authenticated
        and usuario.is_staff
        and request.headers.get("X-Requested-With") == "AchadinhosExtensao"
    ):
        origem = (request.headers.get("Origin") or "").strip()
        host_atual = request.get_host()
        origens_locais = {f"http://{host_atual}", f"https://{host_atual}"}
        if not origem or origem.startswith("chrome-extension://") or origem in origens_locais:
            return True, ""

    if not token_configurado:
        return (
            False,
            "Defina ACHADINHOS_EXTENSAO_TOKEN no arquivo .env e informe o mesmo token na extensão.",
        )
    return False, "Informe o token ACHADINHOS_EXTENSAO_TOKEN no popup da extensão."


def _ler_json_corpo(request: HttpRequest) -> dict:
    bruto = request.body or b""
    if len(bruto) > 256_000:
        raise ValidationError("Payload JSON excedeu o limite permitido (256 KB).")
    if not bruto.strip():
        raise ValidationError("Corpo JSON vazio.")
    try:
        dados = json.loads(bruto.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValidationError("JSON malformado na requisição.") from None
    if not isinstance(dados, dict):
        raise ValidationError("O corpo JSON deve ser um objeto.")
    return dados


def _formatar_erro_validacao(exc: ValidationError) -> tuple[str, dict]:
    if hasattr(exc, "message_dict"):
        detalhes = exc.message_dict
        partes = []
        for campo, msgs in detalhes.items():
            texto = " ".join(str(m) for m in msgs)
            partes.append(f"{campo}: {texto}" if campo != "__all__" else texto)
        return " | ".join(partes), detalhes
    return " ".join(str(m) for m in exc.messages), {}


@csrf_exempt
def api_extensao_contexto(request: HttpRequest) -> HttpResponse:
    if request.method == "OPTIONS":
        return _aplicar_cors_extensao(request, HttpResponse(status=204))
    if request.method != "GET":
        return _json_extensao(request, {"ok": False, "erro": "Método não permitido."}, status=405)

    autorizado, motivo = _autorizar_api_extensao(request)
    if not autorizado:
        return _json_extensao(request, {"ok": False, "erro": motivo}, status=401)

    return _json_extensao(request, obter_contexto_operacao())


@csrf_exempt
def api_extensao_capturar(request: HttpRequest) -> HttpResponse:
    if request.method == "OPTIONS":
        return _aplicar_cors_extensao(request, HttpResponse(status=204))
    if request.method != "POST":
        return _json_extensao(request, {"ok": False, "erro": "Método não permitido."}, status=405)

    autorizado, motivo = _autorizar_api_extensao(request)
    if not autorizado:
        return _json_extensao(request, {"ok": False, "erro": motivo}, status=401)

    try:
        dados = _ler_json_corpo(request)
        resultado = capturar_oferta_1clique(dados, origem_link=OrigemLink.EXTENSAO_CHROME)
    except ValidationError as exc:
        msg, detalhes = _formatar_erro_validacao(exc)
        return _json_extensao(
            request,
            {"ok": False, "erro": msg, "campos": detalhes},
            status=400,
        )

    return _json_extensao(
        request,
        {
            "ok": True,
            "oferta_id": resultado.oferta_id,
            "plataforma": resultado.plataforma,
            "anuncio_id": resultado.anuncio_id,
            "titulo": resultado.titulo,
            "preco": str(resultado.preco),
            "observacao_nova": resultado.observacao_nova,
            "cupom_id": resultado.cupom_id,
            "cupom_codigo": resultado.cupom_codigo,
            "publicacoes": [asdict(p) for p in resultado.publicacoes],
            "avisos": resultado.avisos,
        },
    )


@csrf_exempt
def api_extensao_cupons(request: HttpRequest) -> HttpResponse:
    if request.method == "OPTIONS":
        return _aplicar_cors_extensao(request, HttpResponse(status=204))
    if request.method != "POST":
        return _json_extensao(request, {"ok": False, "erro": "Método não permitido."}, status=405)

    autorizado, motivo = _autorizar_api_extensao(request)
    if not autorizado:
        return _json_extensao(request, {"ok": False, "erro": motivo}, status=401)

    try:
        dados = _ler_json_corpo(request)
        lista = dados.get("cupons") if "cupons" in dados else [dados]
        salvos = importar_cupons_1clique(lista)
    except ValidationError as exc:
        msg, detalhes = _formatar_erro_validacao(exc)
        return _json_extensao(
            request,
            {"ok": False, "erro": msg, "campos": detalhes},
            status=400,
        )

    return _json_extensao(
        request,
        {
            "ok": True,
            "importados": len(salvos),
            "cupons": [
                {
                    "id": c.pk,
                    "nome": c.nome,
                    "codigo": c.codigo,
                    "plataforma": c.plataforma,
                    "tipo_desconto": c.tipo_desconto,
                    "valor_desconto": str(c.valor_desconto),
                    "escopo": c.escopo,
                }
                for c in salvos
            ],
        },
    )


def _inicio_dia_canal(canal: CanalDestino, agora):
    try:
        fuso = ZoneInfo(canal.fuso_horario)
    except (ZoneInfoNotFoundError, ValueError):
        fuso = timezone.get_current_timezone()
    local = agora.astimezone(fuso)
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


@staff_member_required
@require_GET
def painel_controle_mobile(request: HttpRequest) -> HttpResponse:
    agora = timezone.now()
    cfg = ConfiguracaoMotor.obter()
    ultima_exec = ExecucaoMotor.objects.order_by("-iniciada_em", "-pk").first()

    aba = (request.GET.get("aba") or EstadoPublicacao.APROVADA).strip().lower()
    abas_validas = {
        EstadoPublicacao.APROVADA,
        EstadoPublicacao.EM_REVISAO,
        EstadoPublicacao.PUBLICADA,
        EstadoPublicacao.ENVIO_INCERTO,
    }
    if aba not in abas_validas:
        aba = EstadoPublicacao.APROVADA

    canais_cards = []
    for canal in CanalDestino.objects.filter(ativo=True).order_by("nome", "pk"):
        inicio_hoje = _inicio_dia_canal(canal, agora)
        pubs_canal = canal.publicacoes
        canais_cards.append(
            {
                "obj": canal,
                "enviadas_hoje": pubs_canal.filter(
                    estado__in=[EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA],
                    publicada_em__gte=inicio_hoje,
                ).count(),
                "aprovadas": pubs_canal.filter(estado=EstadoPublicacao.APROVADA).count(),
                "em_revisao": pubs_canal.filter(estado=EstadoPublicacao.EM_REVISAO).count(),
                "envio_incerto": pubs_canal.filter(estado=EstadoPublicacao.ENVIO_INCERTO).count(),
            }
        )

    contagens_abas = {
        "aprovada": Publicacao.objects.filter(estado=EstadoPublicacao.APROVADA).count(),
        "em_revisao": Publicacao.objects.filter(estado=EstadoPublicacao.EM_REVISAO).count(),
        "envio_incerto": Publicacao.objects.filter(estado=EstadoPublicacao.ENVIO_INCERTO).count(),
        "publicada": Publicacao.objects.filter(estado=EstadoPublicacao.PUBLICADA).count(),
    }

    qs_pubs = Publicacao.objects.select_related("oferta", "canal", "link_afiliado", "cupom").filter(
        estado=aba
    )
    if aba == EstadoPublicacao.PUBLICADA:
        qs_pubs = qs_pubs.order_by("-publicada_em", "-pk")[:25]
    else:
        qs_pubs = qs_pubs.order_by("criada_em", "pk")[:30]

    pre_url = (request.GET.get("pre_url") or "").strip()
    pre_titulo = (request.GET.get("pre_titulo") or "").strip()
    pre_preco = (request.GET.get("pre_preco") or "").strip()

    contexto = {
        "cfg": cfg,
        "ultima_exec": ultima_exec,
        "canais_cards": canais_cards,
        "aba": aba,
        "contagens_abas": contagens_abas,
        "publicacoes": list(qs_pubs),
        "shopee_automatica": shopee_api_configurada(),
        "pre_url": pre_url,
        "pre_titulo": pre_titulo,
        "pre_preco": pre_preco,
        "abrir_captura": bool(pre_url or pre_titulo),
    }
    return render(request, "catalogo/controle_mobile.html", contexto)


@staff_member_required
@require_POST
def acao_controle_mobile(request: HttpRequest) -> HttpResponse:
    acao = (request.POST.get("acao") or "").strip()
    aba_retorno = (request.POST.get("aba") or EstadoPublicacao.APROVADA).strip()
    destino = f"{reverse('painel_controle_mobile')}?aba={aba_retorno}"

    try:
        if acao == "alternar_pausa_global":
            cfg = ConfiguracaoMotor.obter()
            cfg.pausa_global = not cfg.pausa_global
            cfg.motivo_pausa = "Pausado pelo Controle Mobile" if cfg.pausa_global else ""
            cfg.save(update_fields=["pausa_global", "motivo_pausa", "atualizado_em"])
            estado_txt = "PAUSADO" if cfg.pausa_global else "RETOMADO"
            messages.success(request, f"Motor global {estado_txt} com sucesso.")

        elif acao == "alternar_pausa_canal":
            canal = get_object_or_404(CanalDestino, pk=request.POST.get("canal_id"))
            if canal.requer_confirmacao_whatsapp:
                raise ValidationError("Confirme a nova conexão do WhatsApp em Grupos no Hub.")
            canal.pausado = not canal.pausado
            canal.save(update_fields=["pausado"])
            estado_txt = "pausado" if canal.pausado else "retomado"
            messages.success(request, f"Canal '{canal.nome}' {estado_txt}.")

        elif acao == "aprovar_pub":
            pub = get_object_or_404(Publicacao, pk=request.POST.get("pub_id"))
            aprovar_publicacao(pub)
            messages.success(request, f"Oferta '{pub.oferta.titulo[:45]}' aprovada na fila!")

        elif acao == "voltar_revisao":
            pub = get_object_or_404(Publicacao, pk=request.POST.get("pub_id"))
            if Publicacao.objects.filter(
                pk=pub.pk, estado=EstadoPublicacao.APROVADA, envio_reservado_em__isnull=True,
            ).update(estado=EstadoPublicacao.EM_REVISAO, destino_aprovado=""):
                messages.info(request, f"Oferta '{pub.oferta.titulo[:45]}' movida para revisão.")
            else:
                messages.warning(request, "Esta publicação não pode voltar para revisão agora.")

        elif acao == "descartar_pub":
            pub = get_object_or_404(Publicacao, pk=request.POST.get("pub_id"))
            descartar_publicacao(pub, motivo="Descartada pelo Controle Mobile")
            messages.info(request, f"Oferta '{pub.oferta.titulo[:45]}' descartada.")

        elif acao == "disparar_agora":
            pub = get_object_or_404(Publicacao, pk=request.POST.get("pub_id"))
            if pub.canal.tipo != TipoCanal.TELEGRAM:
                raise ValidationError("Disparo direto automático é exclusivo para canais Telegram.")
            resultado = enviar_publicacao_planejada(pub)
            messages.success(request, resultado.detalhe)

        elif acao == "encerrar_pub":
            pub = get_object_or_404(Publicacao, pk=request.POST.get("pub_id"))
            eh_tg = pub.canal.tipo == TipoCanal.TELEGRAM and bool(pub.id_mensagem_externa)
            encerrar_publicacao(
                pub,
                motivo="Encerrada pelo Controle Mobile",
                atualizar_telegram=eh_tg,
            )
            extra = " e editada no Telegram com [OFERTA ENCERRADA]" if eh_tg else ""
            messages.success(request, f"Publicação #{pub.pk} marcada como encerrada{extra}.")

        else:
            messages.error(request, "Ação desconhecida.")

    except ValidationError as exc:
        msg, _ = _formatar_erro_validacao(exc)
        messages.error(request, msg)

    return redirect(destino)


@staff_member_required
@require_POST
def capturar_controle_mobile(request: HttpRequest) -> HttpResponse:
    canais_marcados = request.POST.getlist("canais_ids")
    dados: dict = {
        "url": request.POST.get("url", ""),
        "titulo": request.POST.get("titulo", ""),
        "preco": request.POST.get("preco", ""),
        "categoria": request.POST.get("categoria", ""),
        "imagem_url": request.POST.get("imagem_url", ""),
        "url_afiliado": request.POST.get("url_afiliado", ""),
        "aprovar_direto": request.POST.get("modo_fila", "revisao") == "aprovar",
    }
    if canais_marcados:
        dados["canais_ids"] = canais_marcados

    valor_cupom = (request.POST.get("cupom_valor") or "").strip()
    if valor_cupom:
        dados["cupom"] = {
            "codigo": request.POST.get("cupom_codigo", ""),
            "tipo_desconto": request.POST.get("cupom_tipo", "percentual"),
            "valor_desconto": valor_cupom,
            "teto_desconto": request.POST.get("cupom_teto", ""),
            "pedido_minimo": request.POST.get("cupom_minimo", ""),
            "somente_pix": bool(request.POST.get("cupom_pix")),
        }

    try:
        res = capturar_oferta_1clique(dados, origem_link=OrigemLink.PORTAL_MANUAL)
    except ValidationError as exc:
        msg, _ = _formatar_erro_validacao(exc)
        messages.error(request, f"Não foi possível capturar: {msg}")
        return redirect("painel_controle_mobile")

    resumo_canais = ", ".join(f"{p.canal_nome} ({p.estado_rotulo})" for p in res.publicacoes)
    messages.success(request, f"Capturada: {res.titulo[:50]} → {resumo_canais}.")
    for av in res.avisos:
        messages.warning(request, av)

    aba_destino = (
        EstadoPublicacao.APROVADA
        if any(p.estado == EstadoPublicacao.APROVADA for p in res.publicacoes)
        else EstadoPublicacao.EM_REVISAO
    )
    return redirect(f"{reverse('painel_controle_mobile')}?aba={aba_destino}")


@staff_member_required
@require_GET
def radar_mercado_livre_view(request: HttpRequest) -> HttpResponse:
    cat_escolhida = (request.GET.get("categoria") or "MLB1574").strip().upper()
    limite_raw = request.GET.get("limite") or "12"
    try:
        limite = max(1, min(20, int(limite_raw)))
    except ValueError:
        limite = 12

    consultar_agora = request.GET.get("consultar") == "1"
    resultado = None
    erro_radar = ""

    ml_credenciais_ok = bool(
        (os.environ.get("ACHADINHOS_ML_APP_ID", "").strip() and os.environ.get("ACHADINHOS_ML_SECRET", "").strip())
        or os.environ.get("ACHADINHOS_ML_ACCESS_TOKEN", "").strip()
    )

    if consultar_agora:
        try:
            resultado = consultar_radar_top20_ml(cat_escolhida, limite=limite)
        except ErroColeta as exc:
            erro_radar = str(exc)

    mapa_nomes = dict(CATEGORIAS_RADAR_ML)
    contexto = {
        "categorias_preset": CATEGORIAS_RADAR_ML,
        "categoria_atual": cat_escolhida,
        "categoria_nome": mapa_nomes.get(cat_escolhida, cat_escolhida),
        "limite": limite,
        "consultar_agora": consultar_agora,
        "resultado": resultado,
        "erro_radar": erro_radar,
        "ml_credenciais_ok": ml_credenciais_ok,
        "plataforma_ml": Plataforma.MERCADO_LIVRE,
    }
    return render(request, "catalogo/radar_ml.html", contexto)
