"""Views e endpoints JSON do Achadinhos Hub — Central Web do Afiliado (Garimpo, Copy IA, WhatsApp e Métricas)."""

from datetime import datetime, timedelta
from decimal import Decimal
from functools import wraps
import json
import os
from secrets import token_hex

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.paginator import Paginator
from django.core.exceptions import PermissionDenied
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Avg, Count, Max, Q, Sum
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from .apresentacao import (
    gemini_api_configurada,
    limpar_titulo_seo_deterministico,
)
from .editorial import TextoEditorial, perfil, modelo_do_grupo
from .entregas import enviar_teste
from .automacao_hub import (
    ativar_automacao_hub, executar_ciclo_painel, pausar_automacao_hub, processar_solicitacao_busca,
)
from .servico_motor import motor_externo, servico_recente
from .captura import (
    capturar_oferta_1clique,
    extrair_identidade_url_oferta,
    garantir_conta_afiliado_padrao,
    interpretar_decimal_br,
    shopee_api_configurada,
)
from .conectores.mercado_livre import (
    CATEGORIAS_RADAR_ML,
    ErroColeta,
    consultar_radar_top20_ml,
)
from .conciliacao import sincronizar_conversoes_shopee
from .conectores.shopee import ErroShopee, buscar_ofertas_shopee
from .curadoria import diagnosticar_lote, diagnosticar_publicacao, formatar_reais, ultimas_observacoes
from .operacao import proxima_coleta
from .coleta import filtrar_precos_shopee
from .pontuacao import classificar_publicacoes, classificar_shopee
from .preferencias import prever_grupos_shopee
from .forms_hub import BuscaHubForm, FiltrosShopeeForm, GrupoHubForm
from .models import (
    BuscaSalva,
    CanalDestino,
    ConsumoIA,
    ConfiguracaoMotor,
    ConversaoShopee,
    Cupom,
    EscopoCupom,
    EstadoPublicacao,
    EstiloMensagemCanal,
    ExecucaoColeta,
    ExecucaoMotor,
    LinkAfiliado,
    ModoEntregaPublicacao,
    Observacao,
    Oferta,
    OrdenacaoColetaShopee,
    OrigemLink,
    Plataforma,
    Publicacao,
    StatusConversaoShopee,
    TipoCanal,
    TipoDescontoCupom,
)
from .motor import (
    contar_envios_dia_canal,
    enviar_publicacao_planejada,
    obter_fuso_canal,
    planejar_fila_motor,
)
from .servicos import (
    aprovar_publicacao,
    preparar_rascunho,
    confirmar_envio_incerto,
    descartar_publicacao,
    encerrar_publicacao,
    enfileirar_para_curadoria,
    excluir_busca_automatica,
    excluir_grupo,
    liberar_reenvio_apos_incerteza,
    indicar_duvida_manual,
    publicar_manualmente,
    registrar_link_afiliado,
)
from .telegram import (
    ErroTelegram, identificar_bot_telegram, localizar_grupo_telegram,
    obter_token_telegram, verificar_destino_telegram,
)
from .whatsapp import (
    ErroWhatsApp,
    desconectar_whatsapp,
    identidade_provedor,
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


def operador_hub_required(view):
    @login_required(login_url="hub_login")
    @wraps(view)
    def autorizado(request, *args, **kwargs):
        if not request.user.is_active or not (
            request.user.is_staff or request.user.has_perm("catalogo.operar_hub")
        ):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return autorizado


def _status_rapido_whatsapp() -> dict:
    """Consulta rápida (timeout curto) para não atrasar a renderização da barra lateral."""
    return obter_status_whatsapp(timeout=0.6)


def _ml_api_configurada() -> bool:
    return bool(
        os.environ.get("ACHADINHOS_ML_APP_ID", "").strip()
        and os.environ.get("ACHADINHOS_ML_SECRET", "").strip()
    )


def _contexto_base_hub(secao_ativa: str, *, status_wa: dict | None = None) -> dict:
    agora = timezone.now()
    cfg = ConfiguracaoMotor.obter()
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
        "motor_externo": motor_externo(),
        "servico_ativo": servico_recente(cfg, agora),
        "pode_pausar": not cfg.pausa_global and (servico_recente(cfg, agora) or motor_externo()),
        "contagens_menu": contagens,
        "integracoes": {
            "shopee": shopee_api_configurada(),
            "mercado_livre": _ml_api_configurada(),
            "gemini": gemini_api_configurada(),
            "telegram": bool(obter_token_telegram()),
            "whatsapp": wa_info,
        },
    }


@operador_hub_required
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

    proximos_disparos = sorted(
        (d for d in planejar_fila_motor(agora=agora) if d.horario_previsto),
        key=lambda d: d.horario_previsto,
    )[:6]
    por_loja = {
        linha["oferta__plataforma"]: linha["total"]
        for linha in Publicacao.objects.filter(estado=EstadoPublicacao.APROVADA)
        .values("oferta__plataforma").annotate(total=Count("pk"))
    }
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
            "aviso_whatsapp": any(c.tipo == TipoCanal.WHATSAPP and c.envio_automatico_whatsapp and not c.pausado for c in canais) and not ctx["integracoes"]["whatsapp"].get("connected"),
            "aviso_telegram": any(c.tipo == TipoCanal.TELEGRAM and not c.pausado for c in canais) and not ctx["integracoes"]["telegram"],
            "proximos_disparos": proximos_disparos,
            "ultimas_publicadas": ultimas_publicadas,
            "lojas_fila": [(loja, rotulo, por_loja.get(loja, 0)) for loja, rotulo in Plataforma.choices],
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


@operador_hub_required
@require_GET
def hub_api_automacao(request: HttpRequest) -> JsonResponse:
    cfg = ConfiguracaoMotor.obter()
    agora = timezone.now()
    return JsonResponse({
        "ok": True, "pausada": cfg.pausa_global,
        "motor_externo": motor_externo(),
        "servico_ativo": servico_recente(cfg, agora),
        "falhas_motor": cfg.falhas_motor,
        "retomar_motor_em": cfg.retomar_motor_em,
        "iniciando": bool(not motor_externo() and cfg.servico_id and not cfg.servico_visto_em
                          and not cfg.pausa_global and cfg.atualizado_em > agora - timedelta(minutes=5)),
    })


@operador_hub_required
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
    sugestoes_ml = []
    erro_radar_ml = ""
    if aba == "radar_ml":
        try:
            radar = consultar_radar_top20_ml(categoria_id=cat_ml, limite=20)
            itens_radar_ml = radar.itens
        except ErroColeta:
            erro_radar_ml = "O radar do Mercado Livre está indisponível. Use uma sugestão salva ou adicione um produto pelo link."
        sugestoes_ml = list(
            Oferta.objects.com_ultima_observacao().filter(
                plataforma=Plataforma.MERCADO_LIVRE, categoria=cat_ml, ultima_coleta__isnull=False,
            ).order_by("-ultima_coleta", "posicao_atual", "pk")[:12]
        )

    ctx.update(
        {
            "aba": aba,
            "nichos_shopee": NICHOS_RAPIDOS_SHOPEE,
            "ordenacoes_shopee": OrdenacaoColetaShopee.choices,
            "ordem_padrao": OrdenacaoColetaShopee.PONTUACAO,
            "canais_ativos": canais_ativos,
            "canais_shopee": canais_shopee,
            "canais_ml": canais_ml,
            "categorias_radar_ml": CATEGORIAS_RADAR_ML,
            "categoria_ml_ativa": cat_ml,
            "categoria_ml_nome": nomes_cat_ml.get(cat_ml, cat_ml),
            "itens_radar_ml": itens_radar_ml,
            "sugestoes_ml": sugestoes_ml,
            "erro_radar_ml": erro_radar_ml,
            "pre_url": (request.GET.get("url") or "").strip(),
            "pre_titulo": (request.GET.get("titulo") or "").strip(),
            "pre_preco": (request.GET.get("preco") or "").strip(),
            "pre_imagem": (request.GET.get("imagem_url") or "").strip(),
        }
    )
    return render(request, "catalogo/hub/garimpo.html", ctx)


@operador_hub_required
@require_GET
def hub_historico(request: HttpRequest) -> HttpResponse:
    ctx = _contexto_base_hub("dashboard")
    modo = request.GET.get("modo")
    if modo not in ExecucaoMotor.Modo.values:
        modo = ExecucaoMotor.Modo.EXECUCAO
    registros = ExecucaoMotor.objects.filter(modo=modo).order_by("-pk")
    pagina = Paginator(registros.defer("decisoes", "resumo_erro"), 20).get_page(request.GET.get("pagina"))
    # Expor somente campos de diagnóstico, sem respostas externas, credenciais ou texto das mensagens.
    for ciclo in pagina:
        if str(ciclo.pk) == request.GET.get("ciclo"):
            ciclo.itens = [
                {"id": d.get("publicacao_id"), "grupo": d.get("canal_nome"),
                 "acao": d.get("acao", "").replace("_", " "),
                 "motivo": d.get("codigo_motivo", "").replace("_", " ")}
                for d in ciclo.decisoes
            ]
    ctx.update({
        "pagina": pagina, "modo": modo,
        "recusas": CanalDestino.objects.filter(excluido_em__isnull=True, recusas_envio__gt=0),
        "fontes_com_falha": BuscaSalva.objects.filter(excluida_em__isnull=True, falhas_coleta__gt=0),
    })
    return render(request, "catalogo/hub/historico.html", ctx)


@operador_hub_required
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
    qs = Publicacao.objects.select_related("oferta", "canal", "busca_origem", "link_afiliado", "cupom").filter(estado=aba)
    if canal_filtro.isdigit():
        qs = qs.filter(canal_id=int(canal_filtro))
    if plat_filtro in Plataforma.values:
        qs = qs.filter(oferta__plataforma=plat_filtro)

    if aba == EstadoPublicacao.PUBLICADA:
        qs = qs.order_by("-publicada_em", "-pk")
    else:
        # Um lote compartilha o instante de criação. Preserve a ordem de entrada nos empates.
        qs = qs.order_by("-criada_em", "pk")

    pagina = Paginator(qs, 40).get_page(request.GET.get("pagina"))
    publicacoes = list(pagina)
    agora = timezone.now()
    itens_fila = []
    diagnosticos = {}
    observacoes = {}
    if aba in {EstadoPublicacao.EM_REVISAO, EstadoPublicacao.APROVADA}:
        diagnosticos = diagnosticar_lote(publicacoes, agora)
    else:
        observacoes = ultimas_observacoes({pub.oferta_id for pub in publicacoes})
    publicacoes, notas, motivos_grupo = classificar_publicacoes(publicacoes, diagnosticos, agora)
    for pub in publicacoes:
        diag = diagnosticos.get(pub.pk)
        obs_atual = diag.ultima_observacao if diag else observacoes.get(pub.oferta_id)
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
                "nota": notas.get(pub.pk),
                "motivo_grupo": motivos_grupo.get(pub.pk, ""),
                "versao_estudio": signing.dumps(_versao_estudio(pub), salt=_SALT_PREVIA + ".base", compress=True)
                if diag is not None else "",
                "preco_original_obs": str(obs_atual.preco_original) if (obs_atual and obs_atual.preco_original) else "",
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
            "pagina": pagina,
            "itens_fila": itens_fila,
            "contagens_abas": contagens_abas,
            "canais_todos": CanalDestino.objects.filter(
                Q(ativo=True) | Q(excluido_em__isnull=False, publicacoes__estado=aba),
            ).order_by("nome").distinct(),
            "estilos_mensagem": EstiloMensagemCanal.choices,
            "cupons_vigentes": cupons_vigentes,
        }
    )
    return render(request, "catalogo/hub/fila.html", ctx)


def _buscas_afetadas_pela_exclusao(canal):
    buscas = (
        BuscaSalva.objects.filter(excluida_em__isnull=True)
        .filter(Q(canal_destino=canal) | Q(canais_extras=canal))
        .select_related("canal_destino")
        .order_by("nome", "pk")
        .distinct()
    )
    return [
        {
            "id": busca.pk,
            "nome": busca.nome,
            "plataforma": busca.plataforma,
            "outros_grupos": [
                {"id": grupo.pk, "nome": grupo.nome, "pausado": grupo.pausado}
                for grupo in busca.canais_alvo_ativos()
                if grupo.pk != canal.pk and (not busca.plataforma or grupo.aceita_plataforma(busca.plataforma))
            ],
        }
        for busca in buscas
    ]


def _substitutos_para_exclusao(canal, afetadas):
    lojas = {busca["plataforma"] for busca in afetadas}
    if "" in lojas:
        lojas.remove("")
        lojas.update(loja for loja in Plataforma.values if canal.aceita_plataforma(loja))
    candidatos = (
        CanalDestino.objects.filter(ativo=True, tipo__in=[TipoCanal.WHATSAPP, TipoCanal.TELEGRAM])
        .exclude(pk=canal.pk)
        .exclude(identificador_externo="")
        .order_by("nome", "pk")
    )
    return [grupo for grupo in candidatos if all(grupo.aceita_plataforma(loja) for loja in lojas)]


def _substituir_destino_das_buscas(canal, substituto, afetadas):
    ids = [busca["id"] for busca in afetadas]
    for busca in BuscaSalva.objects.select_for_update().filter(pk__in=ids, excluida_em__isnull=True).order_by("pk"):
        busca.canais_extras.remove(canal)
        if busca.canal_destino_id == canal.pk:
            busca.canais_extras.remove(substituto)
            busca.canal_destino = substituto
            busca.save(update_fields=["canal_destino"])
        elif busca.canal_destino_id != substituto.pk:
            busca.canais_extras.add(substituto)


assinador_exclusao_grupo = signing.Signer(salt="catalogo.hub.exclusao_grupo")


@operador_hub_required
@require_http_methods(["GET", "POST"])
@never_cache
def hub_canais(request: HttpRequest, canal_id: int | None = None) -> HttpResponse:
    grupos = CanalDestino.objects.filter(tipo__in=[TipoCanal.WHATSAPP, TipoCanal.TELEGRAM])
    visiveis = grupos.filter(excluido_em__isnull=True)
    grupo_excluir = request.GET.get("excluir", "")
    if request.method == "GET" and grupo_excluir:
        grupo = get_object_or_404(visiveis, pk=int(grupo_excluir) if grupo_excluir.isdecimal() else None)
        afetadas = _buscas_afetadas_pela_exclusao(grupo)
        em_dialogo = request.GET.get("popup") == "1"
        template = "exclusao_grupo_conteudo.html" if em_dialogo else "confirmar_exclusao_grupo.html"
        return render(request, f"catalogo/hub/{template}", {
            "secao_ativa": "canais",
            "grupo": grupo,
            "em_dialogo": em_dialogo,
            "buscas_afetadas": afetadas,
            "grupos_substitutos": _substitutos_para_exclusao(grupo, afetadas) if afetadas else [],
            "confirmacao": assinador_exclusao_grupo.sign_object([grupo.pk, grupo.nome, afetadas]),
        })
    canal = get_object_or_404(visiveis, pk=canal_id) if canal_id else None
    status_wa = obter_status_whatsapp()
    ctx = _contexto_base_hub("canais", status_wa=status_wa)
    grupos_wa = []
    if status_wa.get("connected"):
        try:
            grupos_wa = listar_grupos_whatsapp()
        except ErroWhatsApp as exc:
            status_wa["last_error"] = str(exc)
    form = GrupoHubForm(request.POST if request.method == "POST" else None, instance=canal)
    if request.method == "POST" and form.is_valid():
        grupo = form.save(commit=False)
        destino_anterior = (
            CanalDestino.objects.values_list("tipo", "identificador_externo").get(pk=canal.pk)
            if canal else None
        )
        destino_alterado = destino_anterior != (grupo.tipo, grupo.identificador_externo)
        if destino_alterado:
            if grupo.tipo == TipoCanal.WHATSAPP:
                encontrado = next((g for g in grupos_wa if g["jid"] == grupo.identificador_externo), None)
                if encontrado is None:
                    form.add_error("identificador_externo", "Conecte o WhatsApp e escolha um grupo da lista.")
                elif encontrado.get("pode_publicar") is not True:
                    form.add_error("identificador_externo", "O número conectado precisa de permissão para publicar nesse grupo.")
            if grupo.tipo == TipoCanal.TELEGRAM:
                try:
                    destino = verificar_destino_telegram(grupo.identificador_externo, token=obter_token_telegram())
                    grupo.identificador_externo = destino["id"]
                    if grupo.aceita_mercado_livre and not destino["publico"]:
                        form.add_error("aceita_mercado_livre", "O destino do Telegram precisa ser público para o Mercado Livre.")
                except ErroTelegram:
                    form.add_error("identificador_externo", "Confirme o grupo no Telegram e verifique a permissão do bot.")
            grupo.pausado = True
            grupo.envio_automatico_whatsapp = grupo.tipo == TipoCanal.WHATSAPP
        if not form.errors:
            with transaction.atomic():
                if grupo.pk:
                    atual = get_object_or_404(visiveis.select_for_update(), pk=grupo.pk)
                    grupo.ativo = atual.ativo
                    grupo.vinculo_whatsapp = atual.vinculo_whatsapp
                    if not destino_alterado:
                        grupo.pausado = atual.pausado
                grupo.save()
            messages.success(request, "Grupo salvo.")
            return redirect("hub_canais")

    agora = timezone.now()
    canais = visiveis.order_by("-ativo", "tipo", "nome")
    canais_detalhe = []
    consumos = {(uso.canal_id, uso.dia): uso for uso in ConsumoIA.objects.filter(
        dia__range=(agora.date() - timedelta(days=1), agora.date() + timedelta(days=1)),
    )}
    for c in canais:
        tz = obter_fuso_canal(c)
        enviadas_hoje = contar_envios_dia_canal(c, agora.astimezone(tz).date())
        canais_detalhe.append(
            {
                "obj": c,
                "enviadas_hoje": enviadas_hoje,
                "uso": consumos.get((c.pk, agora.astimezone(tz).date())),
                "modelo_ia": modelo_do_grupo(c),
                "intervalo_min": max(1, round(c.intervalo_minimo_segundos / 60, 1)),
            }
        )

    ctx.update(
        {
            "status_wa": status_wa,
            "grupos_wa": grupos_wa,
            "canais_detalhe": canais_detalhe,
            "grupos_excluidos": grupos.filter(excluido_em__isnull=False).order_by("-excluido_em", "nome"),
            "form_grupo": form,
            "canal_editando": canal,
        }
    )
    return render(request, "catalogo/hub/canais.html", ctx)


@operador_hub_required
@require_http_methods(["GET", "POST"])
def hub_automacao(request: HttpRequest, busca_id: int | None = None) -> HttpResponse:
    ativas = BuscaSalva.objects.filter(excluida_em__isnull=True)
    busca = get_object_or_404(ativas, pk=busca_id) if busca_id else None
    inicial = {}
    if not busca and request.method == "GET" and (request.GET.get("termo") or request.GET.get("categoria_shopee_id")):
        termo = request.GET.get("termo", "").strip()[:130]
        rotulo = termo or f"Categoria {request.GET.get('categoria_shopee_id', '')}"
        inicial = {"nome": f"Shopee · {rotulo}", "termo": termo}
        for campo in ("categoria_shopee_id", "vendas_minimas", "desconto_minimo_percentual"):
            inicial[campo] = request.GET.get(campo, "")
        for campo in ("preco_maximo", "comissao_minima_percentual", "avaliacao_minima"):
            if request.GET.get(campo):
                try:
                    inicial[campo] = interpretar_decimal_br(request.GET[campo], campo)
                except ValidationError:
                    continue
        ordenacao = request.GET.get("ordenacao_shopee")
        if ordenacao in {str(valor) for valor in OrdenacaoColetaShopee.values}:
            inicial["ordenacao_shopee"] = int(ordenacao)
        grupo = request.GET.get("grupo")
        if grupo and grupo.isdigit():
            inicial["destinos"] = [int(grupo)]
    form = BuscaHubForm(request.POST if request.method == "POST" else None, instance=busca, initial=inicial)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            if busca_id:
                get_object_or_404(ativas.select_for_update(), pk=busca_id)
            regra = form.save()
            regra.canais_extras.set(c for c in form.cleaned_data["destinos"] if c.pk != regra.canal_destino_id)
        messages.success(request, "Busca salva.")
        return redirect("hub_automacao")
    ctx = _contexto_base_hub("automacao")
    buscas = list(
        ativas.select_related("canal_destino")
        .prefetch_related("canais_extras")
        .order_by("-abastecer_fila", "nome")
    )

    ids = {b.pk: b.identificador_coleta_automatica(b.ultima_coleta_remota_em)
           for b in buscas if b.ultima_coleta_remota_em and b.coletar_shopee_automaticamente}
    coletas = ExecucaoColeta.objects.only("ignorados", "recusas_fila").in_bulk(ids.values())
    agora = timezone.now()
    for b in buscas:
        if b.tem_coleta_remota:
            proxima = proxima_coleta(b)
            if b.coleta_solicitada_em:
                b.proximo_passo = "Solicitação na fila do motor."
            elif not b.abastecer_fila or ctx["cfg_motor"].pausa_global:
                b.proximo_passo = "Retome a automação ou solicite uma busca agora."
            elif not any(not c.pausado and not c.requer_confirmacao_whatsapp
                         and c.aceita_plataforma(b.plataforma or Plataforma.SHOPEE) for c in b.canais_alvo_ativos()):
                b.proximo_passo = "Ative um grupo compatível com esta loja."
            elif b.coletar_shopee_automaticamente and not ctx["integracoes"]["shopee"]:
                b.proximo_passo = "Configure a conexão com a Shopee."
            elif proxima and proxima > agora:
                b.proximo_passo = f"Próxima tentativa a partir de {timezone.localtime(proxima):%d/%m, %H:%M}."
            else:
                b.proximo_passo = "Próxima tentativa no próximo ciclo do motor."
        coleta = coletas.get(ids.get(b.pk))
        b.ignorados = list(coleta.ignorados) if coleta else []
        if coleta:
            for motivos in coleta.recusas_fila.values():
                b.ignorados.extend(motivos)
    ctx.update(
        {
            "buscas": buscas,
            "buscas_excluidas": BuscaSalva.objects.filter(excluida_em__isnull=False).order_by("-excluida_em", "nome"),
            "form_busca": form,
            "busca_editando": busca,
        }
    )
    return render(request, "catalogo/hub/automacao.html", ctx)


@operador_hub_required
@require_GET
def hub_cupons(request: HttpRequest) -> HttpResponse:
    ctx = _contexto_base_hub("garimpo")
    ctx["agora"] = timezone.now()
    ctx["cupons"] = Cupom.objects.order_by("-ativo", "-criado_em")[:40]
    return render(request, "catalogo/hub/cupons.html", ctx)


@operador_hub_required
@require_POST
def hub_api_telegram(request: HttpRequest) -> JsonResponse:
    dados = _ler_json_hub(request)
    acao = dados.get("acao")
    token = obter_token_telegram()
    try:
        if acao == "gerar_codigo":
            bot = identificar_bot_telegram(token=token)
            comando = f"/conectar@{bot} {token_hex(6)}"
            request.session["telegram_confirmacao"] = [comando, timezone.now().timestamp() + 600]
            return JsonResponse({"ok": True, "bot": bot, "comando": comando})
        if acao == "conferir_codigo":
            confirmacao = request.session.get("telegram_confirmacao")
            if not confirmacao or confirmacao[1] < timezone.now().timestamp():
                return JsonResponse({"ok": False, "erro": "Gere um novo código para conectar o grupo."}, status=400)
            destino = localizar_grupo_telegram(confirmacao[0], token=token)
            if destino is None:
                return JsonResponse({"ok": False, "erro": "Código ainda não encontrado. Envie o comando no grupo e tente novamente."}, status=400)
            request.session.pop("telegram_confirmacao", None)
            return JsonResponse({"ok": True, "destino": destino})
        if acao == "verificar_endereco":
            destino = verificar_destino_telegram(str(dados.get("endereco") or "").strip(), token=token)
            return JsonResponse({"ok": True, "destino": destino})
    except ErroTelegram:
        return JsonResponse({"ok": False, "erro": "Não foi possível confirmar o Telegram. Confira se o bot está no grupo e pode publicar."}, status=400)
    return JsonResponse({"ok": False, "erro": "Ação desconhecida."}, status=400)


@operador_hub_required
@require_GET
def hub_metricas(request: HttpRequest) -> HttpResponse:
    agora = timezone.now()
    ctx = _contexto_base_hub("metricas")
    try:
        periodo_dias = int(request.GET.get("periodo") or 30)
    except (TypeError, ValueError):
        periodo_dias = 30
    if periodo_dias not in {7, 30, 90}:
        periodo_dias = 30
    sete_dias = agora - timedelta(days=7)
    trinta_dias = agora - timedelta(days=30)
    inicio_periodo = agora - timedelta(days=periodo_dias)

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

    # Telemetria de modos efetivos de entrega no WhatsApp nos últimos 30 dias.
    modos_wa_qs = (
        pubs_enviadas.filter(canal__tipo=TipoCanal.WHATSAPP, publicada_em__gte=trinta_dias)
        .values("modo_entrega")
        .annotate(total=Count("pk"))
    )
    contagem_modos_wa = {r["modo_entrega"]: r["total"] for r in modos_wa_qs}
    modos_entrega_wa = {
        "cartao": contagem_modos_wa.get(ModoEntregaPublicacao.CARTAO, 0),
        "foto": contagem_modos_wa.get(ModoEntregaPublicacao.FOTO, 0),
        "texto": contagem_modos_wa.get(ModoEntregaPublicacao.TEXTO, 0),
        "manual": contagem_modos_wa.get(ModoEntregaPublicacao.MANUAL, 0),
        "legado": contagem_modos_wa.get("", 0),
    }

    # Conciliação Shopee (conversionReport por Sub_id / grupo) no período selecionado.
    conversoes_qs = ConversaoShopee.objects.filter(
        Q(comprado_em__gte=inicio_periodo) | Q(comprado_em__isnull=True, sincronizado_em__gte=inicio_periodo)
    )
    zero = Decimal("0.00")
    resumo_conv_raw = conversoes_qs.aggregate(
        total=Count("pk"),
        pendentes_qtd=Count("pk", filter=Q(status=StatusConversaoShopee.PENDENTE)),
        pendentes_valor=Sum("comissao_total", filter=Q(status=StatusConversaoShopee.PENDENTE)),
        aprovadas_qtd=Count("pk", filter=Q(status=StatusConversaoShopee.APROVADA)),
        aprovadas_valor=Sum("comissao_total", filter=Q(status=StatusConversaoShopee.APROVADA)),
        canceladas_qtd=Count("pk", filter=Q(status=StatusConversaoShopee.CANCELADA)),
        canceladas_valor=Sum("comissao_total", filter=Q(status=StatusConversaoShopee.CANCELADA)),
        ultima_sync=Max("sincronizado_em"),
    )
    ultima_sync_global = ConversaoShopee.objects.aggregate(u=Max("sincronizado_em")).get("u")
    resumo_conversoes = {
        "total": resumo_conv_raw["total"] or 0,
        "pendentes_qtd": resumo_conv_raw["pendentes_qtd"] or 0,
        "pendentes_valor": resumo_conv_raw["pendentes_valor"] or zero,
        "aprovadas_qtd": resumo_conv_raw["aprovadas_qtd"] or 0,
        "aprovadas_valor": resumo_conv_raw["aprovadas_valor"] or zero,
        "canceladas_qtd": resumo_conv_raw["canceladas_qtd"] or 0,
        "canceladas_valor": resumo_conv_raw["canceladas_valor"] or zero,
        "ultima_sync": resumo_conv_raw["ultima_sync"] or ultima_sync_global,
    }
    conversoes_por_grupo = []
    for linha in (
        conversoes_qs.values("canal_id", "canal__nome")
        .annotate(
            pedidos=Count("pk"),
            pendente=Sum("comissao_total", filter=Q(status=StatusConversaoShopee.PENDENTE)),
            aprovada=Sum("comissao_total", filter=Q(status=StatusConversaoShopee.APROVADA)),
            cancelada=Sum("comissao_total", filter=Q(status=StatusConversaoShopee.CANCELADA)),
        )
        .order_by("-pedidos", "canal__nome")
    ):
        conversoes_por_grupo.append(
            {
                "grupo": linha["canal__nome"] or "Sem atribuição",
                "sem_atribuicao": linha["canal_id"] is None,
                "pedidos": linha["pedidos"],
                "pendente": linha["pendente"] or zero,
                "aprovada": linha["aprovada"] or zero,
                "cancelada": linha["cancelada"] or zero,
            }
        )

    ctx.update(
        {
            "periodo_dias": periodo_dias,
            "shopee_ok": shopee_api_configurada(),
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
            "modos_entrega_wa": modos_entrega_wa,
            "resumo_conversoes": resumo_conversoes,
            "conversoes_por_grupo": conversoes_por_grupo,
            "por_plataforma": por_plataforma,
            "por_canal": por_canal,
            "top_categorias": top_categorias,
            "etiquetas_ativas": etiquetas_ativas,
        }
    )
    return render(request, "catalogo/hub/metricas.html", ctx)


@operador_hub_required
@require_POST
def hub_api_sincronizar_conversoes_shopee(request: HttpRequest) -> HttpResponse:
    """Sincroniza conversões da Shopee (conversionReport) por Sub_id sob demanda."""
    quer_json = (
        request.content_type == "application/json"
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.headers.get("Accept") or "")
    )
    dados = _ler_json_hub(request) if request.content_type == "application/json" else request.POST
    try:
        periodo = int(dados.get("periodo") or 30)
    except (TypeError, ValueError):
        periodo = 30
    if periodo not in {7, 30, 90}:
        periodo = 30

    if not shopee_api_configurada():
        erro = "Configure ACHADINHOS_SHOPEE_APP_ID e ACHADINHOS_SHOPEE_SECRET para sincronizar conversões."
        if quer_json:
            return JsonResponse({"ok": False, "erro": erro}, status=400)
        messages.error(request, erro)
        return redirect(f"{reverse('hub_metricas')}?periodo={periodo}")

    try:
        resumo = sincronizar_conversoes_shopee(dias=periodo)
    except ErroShopee as exc:
        if quer_json:
            return JsonResponse({"ok": False, "erro": str(exc)}, status=502)
        messages.error(request, str(exc))
        return redirect(f"{reverse('hub_metricas')}?periodo={periodo}")

    mensagem = (
        f"Shopee ({periodo}d): {resumo.total_processadas} conversões sincronizadas "
        f"({resumo.criadas} novas, {resumo.atualizadas} atualizadas · "
        f"{resumo.atribuidas} atribuídas a grupos, {resumo.sem_atribuicao} sem atribuição)."
    )
    if quer_json:
        return JsonResponse(
            {
                "ok": True,
                "mensagem": mensagem,
                "criadas": resumo.criadas,
                "atualizadas": resumo.atualizadas,
                "atribuidas": resumo.atribuidas,
                "sem_atribuicao": resumo.sem_atribuicao,
                "paginas": resumo.paginas_consultadas,
                "truncado": resumo.truncado,
            }
        )
    messages.success(request, mensagem)
    return redirect(f"{reverse('hub_metricas')}?periodo={periodo}")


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


def _ordenacao_garimpo(dados):
    try:
        return OrdenacaoColetaShopee(int(dados.get("sort_type", OrdenacaoColetaShopee.PONTUACAO)))
    except (ValueError, TypeError):
        return OrdenacaoColetaShopee.PONTUACAO


def _filtros_garimpo(dados):
    campos = {**dados, "comissao_minima_percentual": dados.get("comissao_minima")}
    for nome in FiltrosShopeeForm.Meta.localized_fields:
        if campos.get(nome) not in ("", None):
            campos[nome] = interpretar_decimal_br(campos[nome], nome)
    form = FiltrosShopeeForm(campos)
    if not form.is_valid():
        raise ValidationError([f"{form.fields[k].label} — {v[0]}" for k, v in form.errors.items()])
    return form.instance


@operador_hub_required
@require_POST
def hub_api_garimpar_shopee(request: HttpRequest) -> JsonResponse:
    """Consulta interativa na Shopee Open API com filtros escolhidos pelo usuário no navegador."""
    if not shopee_api_configurada():
        return JsonResponse(
            {
                "ok": False,
                "erro": "A Shopee ainda não está conectada ao Hub. Você pode adicionar uma oferta pelo link.",
            },
            status=400,
        )

    dados = _ler_json_hub(request)
    keyword = str(dados.get("keyword") or "").strip()[:120]
    categoria = str(dados.get("categoria") or keyword or "Geral Shopee").strip()[:160]
    sort_type = _ordenacao_garimpo(dados)
    destino = dados.get("canal_id")
    ids = [destino] if destino else dados.get("destinos", [])
    if not isinstance(ids, list) or any(not str(pk).isascii() or not str(pk).isdigit() or len(str(pk)) > 18 for pk in ids):
        return JsonResponse({"ok": False, "erro": "Seleção de grupos inválida."}, status=400)
    ids = {int(pk) for pk in ids}
    canais = list(CanalDestino.objects.filter(pk__in=ids, ativo=True, aceita_shopee=True).order_by("nome", "pk"))
    if len(canais) != len(ids):
        return JsonResponse({"ok": False, "erro": "Selecione grupos ativos que aceitam a Shopee."}, status=400)

    try:
        limite = max(1, min(50, int(dados.get("limite") or 18)))
    except (TypeError, ValueError):
        limite = 18

    agora = timezone.now()
    try:
        filtros = _filtros_garimpo(dados)
        res = buscar_ofertas_shopee(
            observado_em=agora, keyword=keyword, categoria_destino=categoria,
            sort_type=OrdenacaoColetaShopee.para_api(sort_type), limite=limite, **filtros.filtros_shopee(),
        )
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": " ".join(exc.messages)}, status=400)
    except ErroShopee as exc:
        return JsonResponse({"ok": False, "erro": str(exc)}, status=502)

    itens_json = []
    aprovados = filtrar_precos_shopee(res, filtros.preco_maximo, agora)
    for item, calculo, nota in classificar_shopee(aprovados, agora, sort_type):
        preco = item["preco"]
        taxa = item.get("taxa_comissao") or Decimal("0.00")
        preco_orig = item.get("preco_original")
        titulo_limpo = limpar_titulo_seo_deterministico(item["titulo"])
        itens_json.append(
            {
                "anuncio_id": item["anuncio_id"],
                "vendedor_id": item["vendedor_id"],
                "titulo": item["titulo"],
                "titulo_limpo": titulo_limpo,
                "categoria": item["categoria"],
                "card": signing.dumps({k: str(v) if isinstance(v, (datetime, Decimal)) else v
                                       for k, v in item.items()}, salt="garimpo.shopee", compress=True),
                "preco_final_fmt": formatar_reais(calculo.preco_final),
                "preco_final": str(calculo.preco_final),
                "variante": item["variante"],
                "cupom": calculo.instrucao_mensagem if calculo.aplicavel else "",
                "avaliacao": str(item["avaliacao"]) if item.get("avaliacao") is not None else "",
                "estoque_confirmado": item.get("estoque_confirmado") is True,
                "categorias": res.categorias.get((item["vendedor_id"], item["anuncio_id"]), []),
                "maximo_fmt": formatar_reais(item["preco_maximo_shopee"]) if item.get("preco_maximo_shopee") else "",
                "url": item["url"],
                "imagem_url": item["imagem_url"],
                "preco": str(preco),
                "preco_fmt": formatar_reais(preco),
                "preco_original": str(preco_orig) if preco_orig else "",
                "preco_original_fmt": formatar_reais(preco_orig) if preco_orig else "",
                "desconto_pct": item.get("desconto_loja_percentual") or 0,
                "taxa_comissao": str(taxa),
                "ganho_estimado_fmt": formatar_reais(nota.ganho_estimado),
                "pontuacao": nota.total,
                "motivos_pontuacao": nota.motivos,
                "vendas": item.get("vendas") or 0,
            }
        )

    previas = prever_grupos_shopee(canais, itens_json, agora)
    if destino:
        previa = previas[0]
        res.ignorados.extend(previa["ignorados"])
        itens_json = [dict(itens_json[p["indice"]], motivo_grupo=p["motivo"]) for p in previa["ordem"]]
    return JsonResponse(
        {
            "ok": True,
            "previas_grupos": [] if destino else previas,
            "total": len(itens_json),
            "ignorados_total": len(res.ignorados),
            "ignorados": res.ignorados,
            "ofertas": itens_json,
        }
    )


@operador_hub_required
@require_POST
def hub_api_enviar_card_fila(request: HttpRequest) -> JsonResponse:
    """Envia um card do Garimpo Shopee ou Radar ML direto para a fila (gerando link + copy IA)."""
    dados = _ler_json_hub(request)
    canal_id = dados.get("canal_id")
    if not str(canal_id or "").isdigit():
        return JsonResponse({"ok": False, "erro": "Escolha o grupo que vai receber a oferta."}, status=400)
    canais_ids = [int(canal_id)]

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
        "aprovar_direto": dados.get("aprovar_direto", False),
    }
    observacao = None
    if dados.get("card"):
        try:
            observacao = signing.loads(str(dados["card"]), salt="garimpo.shopee", max_age=300)
        except signing.BadSignature:
            return JsonResponse({"ok": False, "erro": "Prévia inválida ou vencida. Busque novamente."}, status=400)
        for campo in ("observado_em", "oferta_ate"):
            if observacao[campo]:
                observacao[campo] = datetime.fromisoformat(observacao[campo])
        for campo in ("preco", "taxa_comissao", "preco_maximo_shopee", "avaliacao"):
            if observacao[campo] is not None:
                observacao[campo] = Decimal(observacao[campo])
        if observacao["oferta_ate"] and observacao["oferta_ate"] <= timezone.now():
            return JsonResponse({"ok": False, "erro": "A promoção expirou. Busque novamente."}, status=400)
        carga.update(observacao, url_afiliado="")
    try:
        resultado = capturar_oferta_1clique(
            carga, observacao_shopee=observacao,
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


@operador_hub_required
@require_POST
def hub_api_salvar_regra_shopee(request: HttpRequest) -> JsonResponse:
    """Transforma o filtro atual do Garimpo Shopee em uma BuscaSalva automática 24h."""
    dados = _ler_json_hub(request)
    keyword = str(dados.get("keyword") or "").strip()[:120]
    try:
        filtros = _filtros_garimpo(dados)
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": " ".join(exc.messages)}, status=400)
    if not keyword and not filtros.categoria_shopee_id:
        return JsonResponse(
            {"ok": False, "erro": "Informe a palavra-chave ou o ID de categoria da Shopee."},
            status=400,
        )

    canal_id = dados.get("canal_id")
    canal = CanalDestino.objects.filter(pk=int(canal_id), ativo=True, aceita_shopee=True).first() if str(canal_id or "").isdigit() else None

    if canal is None:
        return JsonResponse(
            {"ok": False, "erro": "Escolha um grupo habilitado para Shopee antes de salvar a busca."},
            status=400,
        )

    if not isinstance(dados.get("auto_aprovar", False), bool):
        return JsonResponse({"ok": False, "erro": "Opção de aprovação inválida."}, status=400)
    rotulo = keyword.title() or f"Categoria {filtros.categoria_shopee_id}"
    nome_base = f"Shopee 24h · {rotulo}"[:140]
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
        **{k: getattr(filtros, k) for k in FiltrosShopeeForm.Meta.fields},
        ordenacao_shopee=_ordenacao_garimpo(dados),
        apenas_disponiveis=True,
        apenas_elegiveis=True,
        canal_destino=canal,
        abastecer_fila=True,
        auto_aprovar=bool(dados.get("auto_aprovar", False)),
        modo_revisao=not bool(dados.get("auto_aprovar", False)),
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


_SALT_PREVIA = "catalogo.estudio.v1"


def _versao_estudio(pub):
    return [pub.pk, pub.estado, pub.destino_atual, pub.texto_mensagem, pub.modo_cupom,
            pub.cupom_id, pub.estilo_publicacao, pub.canal.estilo_mensagem, pub.link_afiliado_id,
            list(perfil(pub.canal)), pub.editorial]


def _selecionar_cupom(pub, escolha):
    if escolha in (None, "", "nenhum"):
        pub.modo_cupom = "nenhum" if escolha == "nenhum" else "automatico"
        pub.cupom = None
    else:
        if not str(escolha).isascii() or not str(escolha).isdigit() or len(str(escolha)) > 18:
            raise ValidationError("Cupom inválido.")
        pub.cupom = Cupom.objects.filter(pk=int(escolha), plataforma=pub.oferta.plataforma).first()
        if not pub.cupom:
            raise ValidationError("Cupom não encontrado para esta loja.")
        pub.modo_cupom = "especifico"


@operador_hub_required
@require_POST
def hub_api_regerar_copy_ia(request: HttpRequest, pub_id: int) -> JsonResponse:
    """Gera uma prévia assinada. Apenas o consumo de IA pode ser atualizado."""
    pub = get_object_or_404(Publicacao.objects.select_related("oferta", "canal", "cupom"), pk=pub_id)
    dados = _ler_json_hub(request)
    versao = _versao_estudio(pub)
    try:
        if dados.get("preco_original") not in (None, ""):
            raise ValidationError("O preço anterior vem da observação. Atualize a oferta para corrigi-lo.")
        if "cupom_id" in dados:
            _selecionar_cupom(pub, dados["cupom_id"])
        obs = preparar_rascunho(pub, timezone.now(), estilo_override=dados.get("estilo"), forcar_ia=True)
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": " ".join(exc.messages)}, status=400)

    previa = signing.dumps({
        "versao": versao, "observacao": obs.pk, "produto": pub.produto_revisado, "estilo": pub.estilo_publicacao,
        "salvar_estilo": dados.get("salvar_estilo_canal") is True,
        "cupom": pub.cupom_id if pub.modo_cupom == "especifico" else ("nenhum" if pub.modo_cupom == "nenhum" else ""),
        "copy": [pub.gancho_criativo, pub.titulo_exibicao], "editorial": pub.editorial,
    }, salt=_SALT_PREVIA, compress=True)
    return JsonResponse({
        "ok": True, "previa": previa, "gancho": pub.gancho_criativo,
        "editorial": pub.editorial, "resumo_editorial": pub.resumo_editorial,
        "titulo_exibicao": pub.titulo_exibicao, "texto_mensagem": pub.texto_mensagem,
        "preco_final": str(pub.preco_efetivo), "codigo_cupom": pub.codigo_cupom_aplicado,
        "preco_original": str(obs.preco_original or ""),
    })


class ConflitoEstudio(ValidationError):
    pass


def _aplicar_edicao(pub, dados, texto):
    if pub.estado not in {EstadoPublicacao.EM_REVISAO, EstadoPublicacao.APROVADA} or pub.envio_reservado_em:
        raise ConflitoEstudio("A publicação saiu da fila. Atualize a página.")
    if pub.destino_aprovado and pub.destino_aprovado != pub.destino_atual and not dados.get("previa"):
        raise ConflitoEstudio("O destino mudou. Confira o grupo e gere outra prévia.")
    if dados.get("versao_base"):
        try:
            versao = signing.loads(dados["versao_base"], salt=_SALT_PREVIA + ".base")
        except (signing.BadSignature, TypeError, AttributeError):
            raise ConflitoEstudio("Atualize a fila antes de editar.") from None
        if versao != _versao_estudio(pub):
            raise ConflitoEstudio("A publicação ou o destino mudou. Atualize a fila antes de editar.")
    base = dados.get("texto_base")
    if base is not None and (not isinstance(base, str) or base.replace("\r\n", "\n") != pub.texto_mensagem.replace("\r\n", "\n")):
        raise ConflitoEstudio("A mensagem mudou em outro dispositivo. Atualize a página antes de editar.")
    if dados.get("previa"):
        try:
            opcoes = signing.loads(dados["previa"], salt=_SALT_PREVIA, max_age=1800)
        except (signing.BadSignature, TypeError, AttributeError):
            raise ConflitoEstudio("Prévia inválida ou vencida. Gere outra mensagem.") from None
        if opcoes["versao"] != _versao_estudio(pub):
            raise ConflitoEstudio("A publicação ou o destino mudou. Atualize a página.")
        _selecionar_cupom(pub, opcoes["cupom"])
        obs = preparar_rascunho(
            pub, timezone.now(), estilo_override=opcoes["estilo"],
            copy_previa=TextoEditorial(*opcoes["copy"], opcoes["editorial"]),
        )
        if obs.pk != opcoes["observacao"] or opcoes.get("produto") != pub.produto_revisado:
            raise ConflitoEstudio("A oferta mudou. Gere outra prévia.")
        if opcoes["salvar_estilo"]:
            pub.canal.save(update_fields=["estilo_mensagem"])
    pub.texto_mensagem = texto
    if not pub.texto_protegido():
        raise ValidationError("Preserve o corpo da oferta. Edite somente a abertura ou gere uma nova prévia.")
    pub.estado = EstadoPublicacao.EM_REVISAO
    pub.destino_aprovado = ""
    pub.full_clean()
    pub.save()


@operador_hub_required
@require_POST
def hub_api_salvar_texto_pub(request: HttpRequest, pub_id: int) -> JsonResponse:
    pub = get_object_or_404(Publicacao, pk=pub_id)
    dados = _ler_json_hub(request)
    texto = str(dados.get("texto_mensagem") or "").strip().replace("\r\n", "\n")
    acao = dados.get("acao", "salvar")
    if not texto or acao not in ("salvar", "aprovar", "disparar", "copiar"):
        return JsonResponse({"ok": False, "erro": "Informe a mensagem e uma ação válida."}, status=400)

    try:
        if acao == "disparar":
            enviar_publicacao_planejada(pub, preparar=lambda atual: _aplicar_edicao(atual, dados, texto))
            return JsonResponse({"ok": True, "mensagem": f"Oferta enviada para {pub.canal.nome}."})
        with transaction.atomic():
            pub = Publicacao.objects.select_for_update().get(pk=pub.pk)
            if acao == "copiar":
                diag = diagnosticar_publicacao(pub)
                if (pub.canal.tipo == TipoCanal.TELEGRAM or pub.canal.envio_automatico_whatsapp
                        or pub.envio_reservado_em or pub.canal.excluido_em or pub.canal.pausado
                        or pub.estado != EstadoPublicacao.APROVADA or not diag.pronta or diag.cupom_alterado
                        or not diag.link_ativo or pub.link_afiliado_id != diag.link_ativo.pk or texto != pub.texto_mensagem):
                    raise ConflitoEstudio("A oferta precisa ser revisada antes da cópia. Atualize a fila.")
                return JsonResponse({"ok": True, "texto_mensagem": pub.texto_mensagem})
            _aplicar_edicao(pub, dados, texto)
            if acao == "aprovar":
                aprovar_publicacao(pub, texto_mensagem=texto)
        return JsonResponse({"ok": True, "mensagem": "Oferta aprovada para envio." if acao == "aprovar" else "Rascunho salvo para revisão."})
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": " ".join(exc.messages)}, status=409 if isinstance(exc, ConflitoEstudio) else 400)


@operador_hub_required
@require_GET
@never_cache
def hub_api_whatsapp_status(request: HttpRequest) -> JsonResponse:
    status = obter_status_whatsapp()
    grupos = []
    if status.get("connected") and request.GET.get("incluir_grupos") == "1":
        try:
            grupos = listar_grupos_whatsapp()
        except ErroWhatsApp as exc:
            status["last_error"] = str(exc)
    return JsonResponse({"ok": True, "whatsapp": status, "grupos": grupos})


@operador_hub_required
@require_POST
@never_cache
def hub_api_whatsapp_acao(request: HttpRequest) -> JsonResponse:
    dados = _ler_json_hub(request)
    acao = str(dados.get("acao") or "").strip()
    try:
        if acao == "conectar":
            res = iniciar_conexao_whatsapp()
            status = obter_status_whatsapp()
            if res.get("qr_data_url") and not status["connected"]:
                status.update(qr_data_url=res["qr_data_url"], state="qr_ready")
            return JsonResponse({"ok": True, "whatsapp": status})
        if acao == "desconectar":
            desconectar_whatsapp()
            return JsonResponse({"ok": True, "whatsapp": obter_status_whatsapp()})
        if acao == "testar_envio":
            jid = str(dados.get("jid") or "").strip()
            msg_id = enviar_teste(
                TipoCanal.WHATSAPP, jid,
                texto="✅ *Achadinhos Hub conectado!* Teste de disparo automático concluído com sucesso.",
            )
            return JsonResponse({"ok": True, "mensagem": f"Mensagem de teste aceita (ID {msg_id})!"})
    except ErroWhatsApp as exc:
        return JsonResponse({"ok": False, "erro": str(exc)}, status=400)
    return JsonResponse({"ok": False, "erro": "Ação desconhecida."}, status=400)


# ---------------------------------------------------------------------------
# Ações POST Rápidas com Redirect + Toast (Formulários do Hub)
# ---------------------------------------------------------------------------


@operador_hub_required
@require_POST
def hub_acao_post(request: HttpRequest) -> HttpResponse:
    acao = (request.POST.get("acao") or "").strip()
    proximo = (request.POST.get("next") or reverse("hub_dashboard")).strip()
    if not proximo.startswith("/") or not url_has_allowed_host_and_scheme(
        proximo, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        proximo = reverse("hub_dashboard")
    agora = timezone.now()

    try:
        if acao == "ativar_automacao":
            if not CanalDestino.objects.filter(ativo=True, pausado=False).exclude(identificador_externo="").exists():
                raise ValidationError("Ative os envios de pelo menos um grupo antes de ligar a automação.")
            ativar_automacao_hub()
            messages.info(request, "Acompanhe o estado da automação nesta tela.")

        elif acao == "pausar_automacao":
            pausar_automacao_hub()
            messages.success(request, "Automação pausada.")

        elif acao == "testar_grupo":
            canal = get_object_or_404(CanalDestino, pk=int(request.POST.get("canal_id") or 0), ativo=True)
            texto = f"Mensagem de teste do Achadinhos para {canal.nome}."
            enviar_teste(canal.tipo, canal.identificador_externo, texto)
            messages.success(request, f"Mensagem de teste enviada para {canal.nome}.")

        elif acao == "alternar_pausa_global":
            cfg = ConfiguracaoMotor.obter()
            cfg.pausa_global = not cfg.pausa_global
            cfg.motivo_pausa = "Pausado pelo operador no Hub" if cfg.pausa_global else ""
            cfg.save(update_fields=["pausa_global", "motivo_pausa", "atualizado_em"])
            messages.success(
                request,
                "Motor 24h pausado." if cfg.pausa_global else "Motor 24h ativado e pronto para disparos!",
            )

        elif acao == "rodar_ciclo_agora":
            simular = request.POST.get("modo") == "simular"
            exec_res = executar_ciclo_painel(request.POST.get("modo"))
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

        elif acao in {"excluir_grupo", "restaurar_grupo"}:
            with transaction.atomic():
                canal = get_object_or_404(
                    CanalDestino.objects.select_for_update(), pk=int(request.POST.get("canal_id") or 0),
                    tipo__in=[TipoCanal.WHATSAPP, TipoCanal.TELEGRAM],
                )
                if acao == "excluir_grupo" and canal.excluido_em is None:
                    parametro = "revisar_exclusao" if request.POST.get("em_dialogo") == "1" else "excluir"
                    caminho_confirmacao = f"{reverse('hub_canais')}?{parametro}={canal.pk}"
                    try:
                        confirmado = assinador_exclusao_grupo.unsign_object(request.POST.get("confirmacao", ""))
                    except signing.BadSignature:
                        confirmado = None
                    afetadas = _buscas_afetadas_pela_exclusao(canal)
                    if confirmado != [canal.pk, canal.nome, afetadas]:
                        messages.warning(request, "Confira quais buscas usam o grupo antes de confirmar a exclusão.")
                        return redirect(caminho_confirmacao)
                    substituto_id = request.POST.get("grupo_substituto", "").strip()
                    if substituto_id:
                        substituto = next((
                            grupo for grupo in _substitutos_para_exclusao(canal, afetadas)
                            if str(grupo.pk) == substituto_id
                        ), None)
                        if not afetadas or substituto is None:
                            messages.warning(request, "Escolha um substituto disponível e compatível com todas as buscas vinculadas.")
                            return redirect(caminho_confirmacao)
                        _substituir_destino_das_buscas(canal, substituto, afetadas)
                        messages.success(request, f"As buscas vinculadas agora usam o grupo '{substituto.nome}'.")
                    excluir_grupo(canal, agora=agora)
                    messages.success(request, f"Grupo '{canal.nome}' excluído do Hub. Você pode restaurá-lo em Grupos excluídos.")
                elif acao == "restaurar_grupo" and canal.excluido_em is not None:
                    CanalDestino.objects.filter(pk=canal.pk).update(excluido_em=None, ativo=True, pausado=True)
                    messages.success(request, f"Grupo '{canal.nome}' restaurado com os envios pausados.")

        elif acao in {"alternar_pausa_canal", "confirmar_conexao_grupo"}:
            visiveis = CanalDestino.objects.filter(excluido_em__isnull=True)
            canal = get_object_or_404(visiveis, pk=int(request.POST.get("canal_id") or 0))
            confirmar = acao == "confirmar_conexao_grupo"
            if confirmar != canal.requer_confirmacao_whatsapp:
                raise ValidationError("A conexão mudou. Atualize a lista de grupos antes de continuar.")
            if canal.pausado and canal.tipo == TipoCanal.TELEGRAM:
                try:
                    verificar_destino_telegram(canal.identificador_externo, token=obter_token_telegram())
                except ErroTelegram:
                    raise ValidationError("Confirme se o bot do Telegram está no grupo e pode publicar.") from None
            elif (canal.pausado or confirmar) and canal.tipo == TipoCanal.WHATSAPP and canal.envio_automatico_whatsapp:
                if not any(g["jid"] == canal.identificador_externo and g.get("pode_publicar") is True for g in listar_grupos_whatsapp()):
                    raise ValidationError("Conecte um número de WhatsApp com permissão para publicar nesse grupo.")
            atual = visiveis.filter(
                pk=canal.pk, identificador_externo=canal.identificador_externo,
                pausado=canal.pausado, vinculo_whatsapp=canal.vinculo_whatsapp,
            )
            if confirmar:
                if not atual.update(vinculo_whatsapp=identidade_provedor(), pausado=True):
                    raise ValidationError("O grupo mudou. Atualize a página.")
                messages.success(request, "Conexão confirmada. Confira a fila antes de ativar os envios.")
                return redirect(proximo)
            canal.pausado = not canal.pausado
            if not atual.update(pausado=canal.pausado):
                raise ValidationError("O grupo mudou. Atualize a página.")
            messages.success(
                request,
                f"Canal '{canal.nome}' {'pausado' if canal.pausado else 'retomado'}.",
            )

        elif acao in {"aprovar_pub", "disparar_agora", "descartar_pub", "encerrar_pub", "voltar_revisao", "confirmar_manual", "duvida_manual", "confirmar_incerto", "liberar_incerto"}:
            pub = get_object_or_404(
                Publicacao.objects.select_related("oferta", "canal"),
                pk=int(request.POST.get("pub_id") or 0),
            )
            if pub.canal.excluido_em is not None and acao in {"aprovar_pub", "disparar_agora", "confirmar_manual"}:
                raise ValidationError("Restaure o grupo antes de preparar um novo envio.")
            if acao == "aprovar_pub":
                aprovar_publicacao(pub, agora=agora)
                messages.success(request, f"Oferta aprovada na fila de {pub.canal.nome}.")
            elif acao == "disparar_agora":
                enviar_publicacao_planejada(pub)
                messages.success(request, f"Disparo enviado para {pub.canal.nome}!")
            elif acao == "duvida_manual":
                indicar_duvida_manual(pub, agora=agora)
                messages.info(request, "Envio em dúvida. Aguarde dois minutos e confira o grupo antes de liberar.")
                return redirect(reverse("hub_fila") + "?aba=envio_incerto")
            elif acao == "confirmar_manual":
                publicar_manualmente(pub, agora=agora, exigir_assistida=True)
                messages.success(request, f"Publicação manual registrada para {pub.canal.nome}.")
            elif acao == "descartar_pub":
                descartar_publicacao(pub, motivo="Descartado no Hub", agora=agora)
                messages.info(request, "Oferta descartada.")
            elif acao == "encerrar_pub":
                atualizar_remoto = pub.canal.tipo == TipoCanal.TELEGRAM or pub.canal.envio_automatico_whatsapp
                encerrar_publicacao(pub, motivo="Encerrada no Hub", atualizar_telegram=atualizar_remoto, agora=agora)
                messages.info(request, "Oferta marcada como encerrada.")
            elif acao == "voltar_revisao":
                if Publicacao.objects.filter(
                    pk=pub.pk, estado=EstadoPublicacao.APROVADA, envio_reservado_em__isnull=True,
                    canal__excluido_em__isnull=True,
                ).update(estado=EstadoPublicacao.EM_REVISAO):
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
                "aprovar_direto": request.POST.get("modo_fila") == "aprovar",
            }
            canal_especifico = (request.POST.get("canal_id") or "").strip()
            if not canal_especifico.isdigit():
                raise ValidationError("Escolha um grupo para a oferta.")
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

        elif acao in {"alternar_busca", "pausar_busca", "retomar_busca", "buscar_agora"}:
            consultar_agora = acao == "buscar_agora"
            with transaction.atomic():
                busca = get_object_or_404(
                    BuscaSalva.objects.select_for_update(), pk=int(request.POST.get("busca_id") or 0), excluida_em__isnull=True,
                )
                if not consultar_agora:
                    ativa_antes = busca.abastecer_fila
                    busca.abastecer_fila = acao == "retomar_busca" or (acao == "alternar_busca" and not ativa_antes)
                    busca.auto_aprovar = busca.abastecer_fila and not busca.modo_revisao
                    if not busca.abastecer_fila:
                        busca.coleta_solicitada_em = None
                    consultar_agora = busca.abastecer_fila and not ativa_antes
                if consultar_agora and busca.tem_coleta_remota:
                    busca.coleta_solicitada_em = agora
                busca.save(update_fields=["abastecer_fila", "auto_aprovar", "coleta_solicitada_em"])
            if acao != "buscar_agora":
                messages.success(request, f"Busca '{busca.nome}' {'retomada' if busca.abastecer_fila else 'pausada'}.")
            if consultar_agora and not busca.tem_coleta_remota:
                total = busca.resultados(agora=agora).count()
                resultado = "1 oferta corresponde" if total == 1 else f"{total} ofertas correspondem"
                messages.success(request, f"Busca '{busca.nome}' concluída. {resultado} aos filtros no catálogo do Hub.")
            elif consultar_agora:
                messages.info(request, processar_solicitacao_busca(busca, agora))

        elif acao == "excluir_busca":
            busca = get_object_or_404(BuscaSalva, pk=int(request.POST.get("busca_id") or 0))
            excluir_busca_automatica(busca, agora=agora)
            messages.success(request, f"Busca '{busca.nome}' excluída. Você pode restaurá-la em Buscas excluídas.")

        elif acao == "restaurar_busca":
            busca = get_object_or_404(BuscaSalva, pk=int(request.POST.get("busca_id") or 0))
            restaurada = BuscaSalva.objects.filter(pk=busca.pk, excluida_em__isnull=False).update(
                excluida_em=None, abastecer_fila=False, auto_aprovar=False,
            )
            if restaurada:
                messages.success(request, f"Busca '{busca.nome}' restaurada e pausada.")

        elif acao == "importar_links_ml":
            canal = get_object_or_404(CanalDestino, pk=int(request.POST.get("canal_id") or 0), ativo=True, aceita_mercado_livre=True)
            linhas = [linha.split() for linha in (request.POST.get("links") or "").splitlines() if linha.strip()]
            if not 1 <= len(linhas) <= 30:
                raise ValidationError("Informe de 1 a 30 linhas, com o endereço do produto e o link de afiliado.")
            com_oferta = []
            for numero, par in enumerate(linhas, start=1):
                if len(par) != 2:
                    raise ValidationError(f"Linha {numero}: informe o endereço do produto seguido do link de afiliado.")
                ident = extrair_identidade_url_oferta(par[0], plataforma_informada=Plataforma.MERCADO_LIVRE)
                ofertas = Oferta.objects.filter(plataforma=Plataforma.MERCADO_LIVRE, anuncio_id=ident["anuncio_id"])
                if ofertas.count() != 1:
                    raise ValidationError(f"Linha {numero}: abra o produto no Hub para selecionar o anúncio e a variante.")
                com_oferta.append((ofertas.get(), par[1]))
            with transaction.atomic():
                conta = garantir_conta_afiliado_padrao(Plataforma.MERCADO_LIVRE)
                for oferta, link in com_oferta:
                    registrar_link_afiliado(
                        oferta=oferta, conta=conta, canal=canal, url_afiliado=link,
                        gerado_em=agora, substituir_ativo=True, confirmar_elegibilidade=True,
                    )
                    enfileirar_para_curadoria(oferta=oferta, canal=canal, criada_em=agora)
            messages.success(request, f"{len(com_oferta)} ofertas adicionadas para revisar em {canal.nome}.")

    except OSError:
        messages.error(request, "Não foi possível iniciar a automação no computador do Hub.")
    except (ValidationError, ErroColeta, ErroShopee, ErroWhatsApp, ErroTelegram, ValueError) as exc:
        detalhe = "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        messages.error(request, detalhe)

    return redirect(proximo)
