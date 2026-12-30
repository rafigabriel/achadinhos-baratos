from django.contrib import admin, messages
from django.contrib.admin.utils import quote, unquote
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.formats import number_format
from django.utils.html import format_html

from .admin_coleta import ExecucaoColetaAdmin
from .admin_motor import ConfiguracaoMotorAdmin, ExecucaoMotorAdmin
from .apresentacao import ErroMidiaOferta, baixar_e_preparar_foto_oferta, validar_url_imagem_segura
from .cupons import selecionar_melhor_cupom
from .curadoria import analisar_sinais_oferta, diagnosticar_publicacao
from .forms import (
    BuscaSalvaForm,
    CanalDestinoForm,
    CupomForm,
    LinkAfiliadoForm,
    ObservacaoAssistidaForm,
    PublicacaoCriacaoForm,
    PublicacaoEdicaoForm,
)
from .models import (
    BuscaSalva,
    CanalDestino,
    ConfiguracaoMotor,
    ContaAfiliado,
    ConversaoShopee,
    Cupom,
    EstadoPublicacao,
    ExecucaoColeta,
    ExecucaoMotor,
    LinkAfiliado,
    Observacao,
    Oferta,
    OrigemLink,
    Publicacao,
    TipoCanal,
    TipoDescontoCupom,
)
from .motor import enviar_publicacao_planejada, prever_publicacao_no_motor
from .servicos import (
    aprovar_publicacao,
    atualizar_rascunho_publicacao,
    confirmar_envio_incerto,
    descartar_publicacao,
    encerrar_publicacao,
    enfileirar_para_curadoria,
    liberar_reenvio_apos_incerteza,
    publicar_manualmente,
)
from .telegram import obter_token_telegram


admin.site.site_header = "Achadinhos · Curadoria"
admin.site.site_title = "Painel de achadinhos"
admin.site.index_title = "Painel de curadoria"
admin.site.register(ExecucaoColeta, ExecucaoColetaAdmin)
admin.site.register(ConfiguracaoMotor, ConfiguracaoMotorAdmin)
admin.site.register(ExecucaoMotor, ExecucaoMotorAdmin)


class CatalogoImportadoAdmin(admin.ModelAdmin):
    """As alterações do catálogo passam pelo serviço que preserva o histórico."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Oferta)
class OfertaAdmin(CatalogoImportadoAdmin):
    change_list_template = "admin/catalogo/oferta/change_list.html"
    list_display = ("titulo", "plataforma", "categoria", "variante", "preco", "disponivel", "historico")
    list_filter = ("plataforma", "categoria")
    search_fields = ("titulo", "anuncio_id", "vendedor_id", "variante")
    readonly_fields = ("historico",)

    def pode_registrar_observacao(self, request):
        return (
            request.user.has_perm("catalogo.registrar_observacao_manual")
            and self.has_view_permission(request)
            and self.admin_site.get_model_admin(Observacao).has_view_permission(request)
        )

    def get_urls(self):
        personalizadas = [
            path(
                "registrar/",
                self.admin_site.admin_view(self.registrar_assistida),
                name="catalogo_oferta_registrar",
            ),
            path(
                "<path:object_id>/registrar/",
                self.admin_site.admin_view(self.registrar_assistida),
                name="catalogo_oferta_registrar_variante",
            ),
        ]
        return personalizadas + super().get_urls()

    def changelist_view(self, request, extra_context=None):
        contexto = {**(extra_context or {}), "pode_registrar_observacao": self.pode_registrar_observacao(request)}
        return super().changelist_view(request, extra_context=contexto)

    def get_list_display(self, request):
        if not self.admin_site.get_model_admin(Observacao).has_view_permission(request):
            return ("titulo", "plataforma", "categoria", "variante")
        colunas = list(super().get_list_display(request))
        if self.pode_registrar_observacao(request):
            colunas.append("nova_coleta")
        if self.admin_site.get_model_admin(LinkAfiliado).has_view_permission(request):
            colunas.append("links_ativos")
        if self.admin_site.get_model_admin(LinkAfiliado).has_add_permission(request):
            colunas.append("vincular_link")
        if self.admin_site.get_model_admin(Publicacao).has_add_permission(request):
            colunas.append("enviar_curadoria")
        return tuple(colunas)

    def get_readonly_fields(self, request, obj=None):
        campos = list(super().get_readonly_fields(request, obj))
        if obj is not None:
            if self.pode_registrar_observacao(request):
                campos.append("nova_coleta")
            if self.admin_site.get_model_admin(LinkAfiliado).has_view_permission(request):
                campos.append("links_ativos")
            if self.admin_site.get_model_admin(LinkAfiliado).has_add_permission(request):
                campos.append("vincular_link")
            if self.admin_site.get_model_admin(Publicacao).has_add_permission(request):
                campos.append("enviar_curadoria")
        return tuple(campos)

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .com_ultima_observacao()
            .annotate(total_links_ativos=Count("links_afiliado", filter=Q(links_afiliado__ativo=True)))
        )

    @admin.display(description="Preço atual (R$)", ordering="preco_atual")
    def preco(self, obj):
        return number_format(obj.preco_atual, decimal_pos=2) if obj.preco_atual is not None else None

    @admin.display(description="Disponível", boolean=True)
    def disponivel(self, obj):
        return obj.disponivel_atual

    @admin.display(description="Histórico")
    def historico(self, obj):
        lista = reverse("admin:catalogo_observacao_changelist")
        return format_html('<a href="{}?oferta__id__exact={}">Ver observações</a>', lista, obj.pk)

    @admin.display(description="Coleta assistida")
    def nova_coleta(self, obj):
        url = reverse("admin:catalogo_oferta_registrar_variante", args=[quote(obj.pk)])
        return format_html('<a href="{}">Nova observação</a>', url)

    @admin.display(description="Links ativos", ordering="total_links_ativos")
    def links_ativos(self, obj):
        lista = reverse("admin:catalogo_linkafiliado_changelist")
        total = getattr(obj, "total_links_ativos", None)
        if total is None:
            total = obj.links_afiliado.filter(ativo=True).count()
        return format_html('<a href="{}?oferta__id__exact={}">Ver ({})</a>', lista, obj.pk, total)

    @admin.display(description="Afiliado")
    def vincular_link(self, obj):
        url = reverse("admin:catalogo_linkafiliado_add")
        return format_html('<a href="{}?oferta={}">Vincular link</a>', url, obj.pk)

    @admin.display(description="Curadoria")
    def enviar_curadoria(self, obj):
        url = reverse("admin:catalogo_publicacao_add")
        return format_html('<a href="{}?oferta={}">Revisar / publicar</a>', url, obj.pk)

    def registrar_assistida(self, request, object_id=None):
        if not self.pode_registrar_observacao(request):
            raise PermissionDenied

        oferta_base = None
        if object_id is not None:
            oferta_base = self.get_object(request, unquote(object_id))
            if oferta_base is None:
                raise Http404("Oferta não encontrada.")

        pode_adicionar_link = self.admin_site.get_model_admin(LinkAfiliado).has_add_permission(request)
        if request.method == "POST":
            form = ObservacaoAssistidaForm(request.POST)
            if form.is_valid():
                resultado = form.registrar()
                if resultado is not None:
                    amostra, criada = resultado
                    if criada:
                        self.message_user(
                            request,
                            f"Observação registrada para {amostra.oferta}.",
                            level=messages.SUCCESS,
                        )
                    else:
                        self.message_user(
                            request,
                            f"A observação de {amostra.oferta} neste instante já estava registrada.",
                            level=messages.INFO,
                        )
                    if "_vincular_link" in request.POST and pode_adicionar_link:
                        destino = f"{reverse('admin:catalogo_linkafiliado_add')}?oferta={amostra.oferta_id}"
                        return HttpResponseRedirect(destino)
                    return HttpResponseRedirect(reverse("admin:catalogo_oferta_changelist"))
        else:
            inicial = ObservacaoAssistidaForm.inicial_para_oferta(oferta_base) if oferta_base else None
            form = ObservacaoAssistidaForm(initial=inicial)

        titulo = f"Nova observação · {oferta_base.titulo}" if oferta_base else "Registrar observação assistida"
        return TemplateResponse(
            request,
            "admin/catalogo/oferta/registrar_observacao.html",
            {
                **self.admin_site.each_context(request),
                "opts": self.model._meta,
                "title": titulo,
                "oferta_base": oferta_base,
                "form": form,
                "pode_adicionar_link": pode_adicionar_link,
            },
        )


@admin.register(Observacao)
class ObservacaoAdmin(CatalogoImportadoAdmin):
    list_display = ("oferta", "observado_em", "preco", "disponivel", "posicao", "elegivel")
    list_filter = ("oferta__plataforma", "disponivel", "elegivel")
    list_select_related = ("oferta",)
    ordering = ("-observado_em", "-pk")
    search_fields = ("oferta__titulo", "oferta__anuncio_id", "oferta__variante")
    date_hierarchy = "observado_em"

    def lookup_allowed(self, lookup, value, request=None):
        if lookup == "oferta__id__exact":
            return True
        return super().lookup_allowed(lookup, value, request)


@admin.register(ContaAfiliado)
class ContaAfiliadoAdmin(admin.ModelAdmin):
    list_display = ("nome", "plataforma", "identificador_externo", "ativa")
    list_filter = ("plataforma", "ativa")
    search_fields = ("nome", "identificador_externo")


@admin.register(CanalDestino)
class CanalDestinoAdmin(admin.ModelAdmin):
    form = CanalDestinoForm
    list_display = (
        "nome",
        "tipo",
        "janela_resumo",
        "limite_diario",
        "quarentena_horas",
        "pausado",
        "publico",
        "aceita_mercado_livre",
        "aceita_shopee",
        "ativo",
    )
    list_filter = ("tipo", "pausado", "publico", "aceita_mercado_livre", "aceita_shopee", "ativo")
    search_fields = ("nome", "identificador_externo", "identidade_remetente")
    actions = ("pausar_envio_automatico", "retomar_envio_automatico")
    fieldsets = (
        (
            "Identificação e conformidade",
            {
                "fields": (
                    "nome",
                    "tipo",
                    "identificador_externo",
                    "publico",
                    "aceita_mercado_livre",
                    "aceita_shopee",
                    "sub_id_padrao",
                    "ativo",
                )
            },
        ),
        (
            "Preferências de ofertas",
            {"fields": ("termos_preferidos", "termos_excluidos", "preco_minimo_grupo",
                        "preco_maximo_grupo", "ganho_minimo_shopee", "diversidade_posts")},
        ),
        (
            "Motor de horários, cadência e repetição",
            {
                "fields": (
                    "pausado",
                    "identidade_remetente",
                    "fuso_horario",
                    "dias_ativos_opcoes",
                    "operar_24h",
                    "janela_inicio",
                    "janela_fim",
                    "limite_diario",
                    "intervalo_minimo_segundos",
                    "variacao_maxima_segundos",
                    "quarentena_horas",
                    "escopo_quarentena",
                    "permitir_republicacao_queda",
                )
            },
        ),
        (
            "Layout da mensagem, foto e IA",
            {
                "fields": (
                    "estilo_mensagem",
                    "ordem_blocos",
                    "enviar_foto",
                    "usar_gancho_ia", "limpar_titulo_ia", "nicho_editorial", "tom_editorial",
                    "tamanho_abertura", "emojis_editoriais", "evitar_na_abertura", "limite_ia_diario", "modelo_ia",
                )
            },
        ),
    )

    @admin.display(description="Janela")
    def janela_resumo(self, obj):
        if obj.operar_24h:
            return f"24h ({obj.fuso_horario})"
        return f"{obj.janela_inicio:%H:%M}–{obj.janela_fim:%H:%M}"

    @admin.action(description="Pausar envio automático nos canais selecionados")
    def pausar_envio_automatico(self, request, queryset):
        atualizados = queryset.update(pausado=True)
        self.message_user(request, f"{atualizados} canal(is) pausado(s) no motor.", level=messages.INFO)

    @admin.action(description="Retomar envio automático nos canais selecionados")
    def retomar_envio_automatico(self, request, queryset):
        atualizados = queryset.filter(excluido_em__isnull=True).update(pausado=False)
        self.message_user(request, f"{atualizados} canal(is) liberado(s) no motor.", level=messages.SUCCESS)


@admin.register(LinkAfiliado)
class LinkAfiliadoAdmin(admin.ModelAdmin):
    form = LinkAfiliadoForm
    change_form_template = "admin/catalogo/linkafiliado/change_form.html"
    list_display = ("oferta", "plataforma_oferta", "canal", "conta", "etiqueta", "origem", "ativo", "gerado_em")
    list_filter = ("ativo", "origem", "canal", "conta__plataforma")
    list_select_related = ("oferta", "canal", "conta")
    search_fields = ("oferta__titulo", "oferta__anuncio_id", "etiqueta", "url_afiliado", "canal__nome", "conta__nome")
    date_hierarchy = "gerado_em"

    def lookup_allowed(self, lookup, value, request=None):
        if lookup == "oferta__id__exact":
            return True
        return super().lookup_allowed(lookup, value, request)

    @admin.display(description="Plataforma", ordering="oferta__plataforma")
    def plataforma_oferta(self, obj):
        return obj.oferta.get_plataforma_display()

    def _oferta_de_apoio(self, request, obj=None):
        if obj is not None and obj.oferta_id:
            return obj.oferta
        bruto = request.POST.get("oferta") or request.GET.get("oferta")
        if bruto and str(bruto).isdigit():
            return Oferta.objects.filter(pk=int(bruto)).first()
        return None

    def get_changeform_initial_data(self, request):
        inicial = super().get_changeform_initial_data(request)
        inicial.setdefault("origem", OrigemLink.PORTAL_MANUAL)
        oferta = self._oferta_de_apoio(request)
        if oferta is None:
            return inicial

        inicial["oferta"] = oferta.pk
        inicial.setdefault("url_original", oferta.url)

        contas_ativas = list(ContaAfiliado.objects.filter(plataforma=oferta.plataforma, ativa=True)[:2])
        if len(contas_ativas) == 1:
            inicial.setdefault("conta", contas_ativas[0].pk)

        canal_param = request.GET.get("canal")
        if canal_param and canal_param.isdigit():
            canal = CanalDestino.objects.filter(pk=int(canal_param), ativo=True).first()
            if canal and canal.aceita_plataforma(oferta.plataforma):
                inicial["canal"] = canal.pk
        if "canal" not in inicial:
            filtro_plataforma = (
                {"aceita_mercado_livre": True}
                if oferta.plataforma == "mercado_livre"
                else {"aceita_shopee": True}
            )
            canais_ativos = list(CanalDestino.objects.filter(ativo=True, **filtro_plataforma)[:2])
            if len(canais_ativos) == 1:
                inicial["canal"] = canais_ativos[0].pk
        return inicial

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        obj = self.get_object(request, unquote(object_id)) if object_id else None
        oferta_apoio = self._oferta_de_apoio(request, obj=obj)
        links_existentes = (
            list(oferta_apoio.links_afiliado.select_related("canal", "conta").filter(ativo=True))
            if oferta_apoio
            else []
        )
        contexto = {
            **(extra_context or {}),
            "oferta_apoio": oferta_apoio,
            "links_existentes": links_existentes,
        }
        return super().changeform_view(request, object_id, form_url, extra_context=contexto)

    def save_model(self, request, obj, form, change):
        with transaction.atomic():
            if obj.ativo and form.cleaned_data.get("substituir_ativo"):
                (
                    LinkAfiliado.objects.select_for_update()
                    .filter(oferta=obj.oferta, canal=obj.canal, ativo=True)
                    .exclude(pk=obj.pk)
                    .update(ativo=False)
                )
            super().save_model(request, obj, form, change)
            if obj.ativo and form.cleaned_data.get("confirmar_elegibilidade"):
                ultima = (
                    obj.oferta.observacoes.select_for_update()
                    .order_by("-observado_em")
                    .first()
                )
                if ultima is not None and ultima.elegivel is None:
                    ultima.elegivel = True
                    ultima.save(update_fields=["elegivel"])


@admin.register(Cupom)
class CupomAdmin(admin.ModelAdmin):
    form = CupomForm
    list_display = (
        "nome",
        "codigo",
        "plataforma",
        "resumo_beneficio",
        "pedido_minimo_formatado",
        "escopo",
        "valido_ate",
        "ativo",
    )
    list_filter = (
        "plataforma",
        "ativo",
        "tipo_desconto",
        "escopo",
        "somente_pix",
        "somente_primeira_compra",
    )
    search_fields = ("nome", "codigo", "categoria", "anuncios_ids", "observacao_condicao")
    actions = ("ativar_cupons", "desativar_cupons")
    fieldsets = (
        (
            "Identificação e benefício",
            {
                "fields": (
                    "nome",
                    "codigo",
                    "plataforma",
                    "tipo_desconto",
                    "valor_desconto",
                    "teto_desconto",
                    "pedido_minimo",
                    "ativo",
                )
            },
        ),
        (
            "Abrangência e condições",
            {
                "fields": (
                    "escopo",
                    "categoria",
                    "anuncios_ids",
                    "somente_pix",
                    "somente_primeira_compra",
                    "observacao_condicao",
                )
            },
        ),
        (
            "Vigência",
            {
                "fields": (
                    "valido_de",
                    "valido_ate",
                    "criado_em",
                )
            },
        ),
    )

    @admin.display(description="Benefício")
    def resumo_beneficio(self, obj):
        if obj.tipo_desconto == TipoDescontoCupom.PERCENTUAL:
            base = f"{number_format(obj.valor_desconto, decimal_pos=0)}%"
            if obj.teto_desconto is not None:
                return f"{base} (teto R$ {number_format(obj.teto_desconto, decimal_pos=2)})"
            return base
        return f"R$ {number_format(obj.valor_desconto, decimal_pos=2)}"

    @admin.display(description="Pedido mín. (R$)", ordering="pedido_minimo")
    def pedido_minimo_formatado(self, obj):
        return number_format(obj.pedido_minimo, decimal_pos=2)

    @admin.action(description="Ativar cupons selecionados")
    def ativar_cupons(self, request, queryset):
        total = queryset.update(ativo=True)
        self.message_user(request, f"{total} cupom(ns) ativado(s).", level=messages.SUCCESS)

    @admin.action(description="Desativar cupons selecionados")
    def desativar_cupons(self, request, queryset):
        total = queryset.update(ativo=False)
        self.message_user(request, f"{total} cupom(ns) desativado(s).", level=messages.INFO)


@admin.register(BuscaSalva)
class BuscaSalvaAdmin(admin.ModelAdmin):
    form = BuscaSalvaForm
    list_display = (
        "nome",
        "plataforma",
        "categoria",
        "preco_maximo",
        "canal_destino",
        "coletar_shopee_automaticamente",
        "abastecer_fila",
        "auto_aprovar",
        "ver_previa",
    )
    list_filter = (
        "plataforma",
        "coletar_shopee_automaticamente",
        "abastecer_fila",
        "auto_aprovar",
        "apenas_disponiveis",
        "apenas_elegiveis",
        "canal_destino",
    )
    list_select_related = ("canal_destino",)
    filter_horizontal = ("canais_extras",)
    search_fields = ("nome", "categoria", "termo")
    readonly_fields = ("ver_previa", "ultima_coleta_remota_em")

    def get_urls(self):
        personalizadas = [
            path(
                "<path:object_id>/previa/",
                self.admin_site.admin_view(self.previa),
                name="catalogo_buscasalva_previa",
            ),
            path(
                "<path:object_id>/enfileirar/<int:oferta_id>/",
                self.admin_site.admin_view(self.enfileirar),
                name="catalogo_buscasalva_enfileirar",
            ),
        ]
        return personalizadas + super().get_urls()

    @admin.display(description="Resultados")
    def ver_previa(self, obj):
        if not obj or not obj.pk:
            return "Salve a busca para consultar os resultados."
        url = reverse("admin:catalogo_buscasalva_previa", args=[quote(obj.pk)])
        return format_html('<a href="{}">Ver resultados</a>', url)

    def _carregar_busca_autorizada(self, request, object_id):
        busca = self.get_object(request, unquote(object_id))
        if not self.has_view_permission(request, busca):
            raise PermissionDenied
        if not self.admin_site.get_model_admin(Oferta).has_view_permission(request):
            raise PermissionDenied
        if not self.admin_site.get_model_admin(Observacao).has_view_permission(request):
            raise PermissionDenied
        if busca is None:
            raise Http404("Busca salva não encontrada.")
        return busca

    def previa(self, request, object_id):
        busca = self._carregar_busca_autorizada(request, object_id)
        link_admin = self.admin_site.get_model_admin(LinkAfiliado)
        pub_admin = self.admin_site.get_model_admin(Publicacao)
        resultados = busca.resultados()
        pagina = Paginator(resultados, 50).get_page(request.GET.get("pagina"))
        for oferta in pagina.object_list:
            if oferta.preco_atual is not None:
                oferta.calculo_cupom_previa = selecionar_melhor_cupom(
                    oferta,
                    preco_bruto=oferta.preco_atual,
                    categoria_atual=oferta.categoria,
                )
            else:
                oferta.calculo_cupom_previa = None
        return TemplateResponse(
            request,
            "admin/catalogo/buscasalva/previa.html",
            {
                **self.admin_site.each_context(request),
                "opts": self.model._meta,
                "title": f"Resultados de {busca.nome}",
                "busca": busca,
                "pagina": pagina,
                "pode_ver_links": link_admin.has_view_permission(request),
                "pode_vincular_link": link_admin.has_add_permission(request),
                "pode_adicionar_publicacao": pub_admin.has_add_permission(request),
                "pode_editar_publicacao": pub_admin.has_change_permission(request),
            },
        )

    def enfileirar(self, request, object_id, oferta_id):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        busca = self._carregar_busca_autorizada(request, object_id)
        pub_admin = self.admin_site.get_model_admin(Publicacao)
        if not pub_admin.has_add_permission(request):
            raise PermissionDenied

        oferta = Oferta.objects.filter(pk=oferta_id).first()
        if oferta is None:
            raise Http404("Oferta não encontrada.")

        if busca.canal_destino_id is None:
            destino_add = f"{reverse('admin:catalogo_publicacao_add')}?oferta={oferta.pk}&busca_origem={busca.pk}"
            return HttpResponseRedirect(destino_add)

        try:
            pub, criada = enfileirar_para_curadoria(
                oferta=oferta,
                canal=busca.canal_destino,
                busca_origem=busca,
            )
        except ValidationError as exc:
            for msg in exc.messages:
                self.message_user(request, msg, level=messages.ERROR)
            return HttpResponseRedirect(reverse("admin:catalogo_buscasalva_previa", args=[quote(busca.pk)]))

        if criada:
            self.message_user(request, f"Oferta enviada à fila de curadoria de {busca.canal_destino.nome}.", level=messages.SUCCESS)
        else:
            self.message_user(request, "Esta oferta já estava aberta na curadoria deste canal.", level=messages.INFO)

        if pub_admin.has_change_permission(request, pub):
            return HttpResponseRedirect(reverse("admin:catalogo_publicacao_change", args=[quote(pub.pk)]))
        return HttpResponseRedirect(reverse("admin:catalogo_buscasalva_previa", args=[quote(busca.pk)]))


@admin.register(Publicacao)
class PublicacaoAdmin(admin.ModelAdmin):
    change_form_template = "admin/catalogo/publicacao/change_form.html"
    list_display = (
        "oferta",
        "plataforma_oferta",
        "canal",
        "estado",
        "preco_formatado",
        "cupom_resumo",
        "tem_link",
        "publicada_em",
        "criada_em",
    )
    list_filter = ("estado", "canal", "oferta__plataforma", "busca_origem")
    list_select_related = ("oferta", "canal", "link_afiliado", "busca_origem", "cupom")
    search_fields = (
        "oferta__titulo",
        "oferta__anuncio_id",
        "codigo_cupom_aplicado",
        "motivo_selecao",
        "texto_mensagem",
        "id_mensagem_externa",
    )
    date_hierarchy = "criada_em"

    def get_urls(self):
        personalizadas = [
            path(
                "<path:object_id>/foto-canal.jpg",
                self.admin_site.admin_view(self.previa_foto_canal),
                name="catalogo_publicacao_foto_canal",
            ),
        ]
        return personalizadas + super().get_urls()

    def previa_foto_canal(self, request, object_id):
        pub = self.get_object(request, unquote(object_id))
        if pub is None:
            raise Http404("Publicação não encontrada.")
        if not self.has_view_permission(request, pub):
            raise PermissionDenied
        ultima = pub.oferta.observacoes.order_by("-observado_em").first()
        url_img = (ultima.imagem_url if ultima and ultima.imagem_url else "") or pub.oferta.imagem_url
        if not validar_url_imagem_segura(url_img):
            raise Http404("Oferta sem imagem HTTPS disponível.")
        try:
            jpeg_bytes = baixar_e_preparar_foto_oferta(
                url_img,
            )
        except ErroMidiaOferta as exc:
            raise Http404(str(exc)) from None
        resp = HttpResponse(jpeg_bytes, content_type="image/jpeg")
        if request.GET.get("baixar") == "1":
            resp["Content-Disposition"] = f'attachment; filename="oferta-{pub.pk}-{pub.canal.sub_id_shopee()}.jpg"'
        return resp

    def lookup_allowed(self, lookup, value, request=None):
        if lookup == "oferta__id__exact":
            return True
        return super().lookup_allowed(lookup, value, request)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and (
            obj.estado in {EstadoPublicacao.PUBLICADA, EstadoPublicacao.ENVIO_INCERTO}
            or obj.envio_reservado_em is not None
        ):
            return False
        return super().has_delete_permission(request, obj)

    @admin.display(description="Plataforma", ordering="oferta__plataforma")
    def plataforma_oferta(self, obj):
        return obj.oferta.get_plataforma_display()

    @admin.display(description="Preço (R$)", ordering="preco_referencia")
    def preco_formatado(self, obj):
        efetivo = obj.preco_efetivo
        if efetivo < obj.preco_referencia:
            return (
                f"{number_format(efetivo, decimal_pos=2)} "
                f"(de {number_format(obj.preco_referencia, decimal_pos=2)})"
            )
        return number_format(obj.preco_referencia, decimal_pos=2)

    @admin.display(description="Cupom")
    def cupom_resumo(self, obj):
        if obj.codigo_cupom_aplicado:
            return obj.codigo_cupom_aplicado
        if obj.cupom_id and obj.desconto_cupom > 0:
            return obj.cupom.nome
        return "—"

    @admin.display(description="Link oficial", boolean=True)
    def tem_link(self, obj):
        return bool(obj.link_afiliado_id)

    def get_form(self, request, obj=None, change=False, **kwargs):
        kwargs["form"] = PublicacaoCriacaoForm if obj is None else PublicacaoEdicaoForm
        return super().get_form(request, obj, change=change, **kwargs)

    def get_fields(self, request, obj=None):
        if obj is None:
            return ("oferta", "canal", "busca_origem")
        if obj.estado == EstadoPublicacao.ENVIO_INCERTO or obj.envio_reservado_em is not None:
            return (
                "oferta",
                "canal",
                "estado",
                "preco_referencia",
                "preco_final",
                "cupom",
                "codigo_cupom_aplicado",
                "link_afiliado",
                "envio_reservado_em",
                "tentativa_envio_em",
                "detalhe_incerteza",
                "texto_mensagem",
                "id_mensagem_externa",
                "motivo_decisao",
                "criada_em",
            )
        if obj.estado in {EstadoPublicacao.EM_REVISAO, EstadoPublicacao.APROVADA}:
            return (
                "oferta",
                "canal",
                "estado",
                "preco_referencia",
                "preco_final",
                "cupom",
                "codigo_cupom_aplicado",
                "link_afiliado",
                "gancho_criativo",
                "motivo_selecao",
                "motivo_republicacao",
                "busca_origem",
                "agendada_para",
                "texto_mensagem",
                "motivo_decisao",
                "criada_em",
            )
        return (
            "oferta",
            "canal",
            "estado",
            "preco_referencia",
            "preco_final",
            "cupom",
            "codigo_cupom_aplicado",
            "link_afiliado",
            "gancho_criativo",
            "enviada_com_foto",
            "modo_entrega",
            "motivo_selecao",
            "motivo_republicacao",
            "busca_origem",
            "agendada_para",
            "texto_mensagem",
            "id_mensagem_externa",
            "publicada_em",
            "encerrada_em",
            "motivo_decisao",
            "criada_em",
        )

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ()
        em_incerteza = (
            obj.estado == EstadoPublicacao.ENVIO_INCERTO or obj.envio_reservado_em is not None
        )
        somente_leitura = [
            "oferta",
            "canal",
            "estado",
            "preco_referencia",
            "preco_final",
            "cupom",
            "codigo_cupom_aplicado",
            "link_afiliado",
            "gancho_criativo",
            "enviada_com_foto",
            "modo_entrega",
            "motivo_selecao",
            "motivo_republicacao",
            "envio_reservado_em",
            "tentativa_envio_em",
            "detalhe_incerteza",
            "criada_em",
            "publicada_em",
            "encerrada_em",
        ]
        if not em_incerteza:
            somente_leitura.append("id_mensagem_externa")
        if em_incerteza or obj.estado not in {EstadoPublicacao.EM_REVISAO, EstadoPublicacao.APROVADA}:
            somente_leitura.extend(["busca_origem", "agendada_para", "texto_mensagem"])
        return tuple(somente_leitura)

    def save_model(self, request, obj, form, change):
        if change and (obj.estado == EstadoPublicacao.ENVIO_INCERTO or obj.envio_reservado_em):
            # Somente a conciliação pode gravar o ID informado pelo operador.
            return
        super().save_model(request, obj, form, change)

    def get_changeform_initial_data(self, request):
        inicial = super().get_changeform_initial_data(request)
        oferta_param = request.GET.get("oferta")
        oferta = None
        if oferta_param and oferta_param.isdigit():
            oferta = Oferta.objects.filter(pk=int(oferta_param)).first()
            if oferta:
                inicial["oferta"] = oferta.pk

        busca_param = request.GET.get("busca_origem")
        if busca_param and busca_param.isdigit():
            busca = BuscaSalva.objects.filter(pk=int(busca_param)).first()
            if busca:
                inicial["busca_origem"] = busca.pk
                if busca.canal_destino_id and "canal" not in inicial:
                    inicial["canal"] = busca.canal_destino_id

        canal_param = request.GET.get("canal")
        if canal_param and canal_param.isdigit():
            inicial["canal"] = int(canal_param)
        elif oferta and "canal" not in inicial:
            filtro_loja = (
                {"aceita_mercado_livre": True}
                if oferta.plataforma == "mercado_livre"
                else {"aceita_shopee": True}
            )
            canais = list(CanalDestino.objects.filter(ativo=True, **filtro_loja)[:2])
            if len(canais) == 1:
                inicial["canal"] = canais[0].pk
        return inicial

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        obj = self.get_object(request, unquote(object_id)) if object_id else None
        contexto = {**(extra_context or {})}
        if obj is not None:
            analise = analisar_sinais_oferta(obj.oferta)
            diagnostico = diagnosticar_publicacao(obj)
            eh_telegram = obj.canal.tipo == TipoCanal.TELEGRAM
            em_incerteza = (
                obj.estado == EstadoPublicacao.ENVIO_INCERTO
                or obj.envio_reservado_em is not None
            )
            url_foto = (
                (analise.ultima_observacao.imagem_url if analise.ultima_observacao else "")
                or obj.oferta.imagem_url
            )
            tem_foto_elegivel = bool(validar_url_imagem_segura(url_foto))
            contexto.update(
                {
                    "publicacao_obj": obj,
                    "analise_oferta": analise,
                    "diagnostico": diagnostico,
                    "previsao_motor": prever_publicacao_no_motor(obj),
                    "eh_telegram": eh_telegram,
                    "telegram_pronto": bool(
                        eh_telegram and obj.canal.identificador_externo and obter_token_telegram()
                    ),
                    "tem_foto_elegivel": tem_foto_elegivel,
                    "pode_vincular_link": self.admin_site.get_model_admin(LinkAfiliado).has_add_permission(request),
                    "aberta_para_curadoria": (
                        not em_incerteza
                        and obj.estado in {EstadoPublicacao.EM_REVISAO, EstadoPublicacao.APROVADA}
                    ),
                    "em_incerteza": em_incerteza,
                    "ja_publicada": obj.estado == EstadoPublicacao.PUBLICADA,
                }
            )
        return super().changeform_view(request, object_id, form_url, extra_context=contexto)

    def response_add(self, request, obj, post_url_continue=None):
        if "_addanother" not in request.POST and self.has_change_permission(request, obj):
            self.message_user(
                request,
                "Oferta adicionada à fila de curadoria. Revise o diagnóstico e a mensagem preparada abaixo.",
                level=messages.SUCCESS,
            )
            return HttpResponseRedirect(reverse("admin:catalogo_publicacao_change", args=[quote(obj.pk)]))
        return super().response_add(request, obj, post_url_continue=post_url_continue)

    def response_change(self, request, obj):
        url_edicao = reverse("admin:catalogo_publicacao_change", args=[quote(obj.pk)])
        acoes_customizadas = (
            "_regerar_texto",
            "_aprovar",
            "_publicar_manual",
            "_publicar_telegram",
            "_confirmar_incerto",
            "_liberar_incerto",
            "_descartar",
            "_encerrar",
            "_encerrar_telegram",
        )
        if not any(chave in request.POST for chave in acoes_customizadas):
            return super().response_change(request, obj)

        try:
            if "_regerar_texto" in request.POST:
                atualizar_rascunho_publicacao(obj)
                self.message_user(request, "Mensagem padrão recalculada a partir da última observação e do link ativo.", level=messages.SUCCESS)
                return HttpResponseRedirect(url_edicao)

            if "_aprovar" in request.POST:
                aprovar_publicacao(obj)
                self.message_user(request, "Publicação aprovada e liberada para envio.", level=messages.SUCCESS)
                return HttpResponseRedirect(url_edicao)

            if "_publicar_manual" in request.POST:
                _, enviada = publicar_manualmente(obj)
                msg = (
                    "Publicação manual registrada no histórico."
                    if enviada
                    else "Esta oferta já constava como publicada."
                )
                self.message_user(request, msg, level=messages.SUCCESS)
                return HttpResponseRedirect(url_edicao)

            if "_publicar_telegram" in request.POST:
                if obj.canal.tipo != TipoCanal.TELEGRAM:
                    raise ValidationError("Selecione um canal Telegram.")

                def enviar_apos_salvar():
                    try:
                        resultado = enviar_publicacao_planejada(obj)
                    except ValidationError as exc:
                        self.message_user(request, " ".join(exc.messages), level=messages.ERROR)
                    else:
                        self.message_user(request, resultado.detalhe, level=messages.SUCCESS)

                # O admin envolve a edição numa transação. A reserva precisa ser durável.
                transaction.on_commit(enviar_apos_salvar)
                return HttpResponseRedirect(url_edicao)

            if "_confirmar_incerto" in request.POST:
                confirmar_envio_incerto(obj, id_mensagem_externa=obj.id_mensagem_externa)
                self.message_user(
                    request,
                    "Envio confirmado como publicado sem novo disparo ao canal.",
                    level=messages.SUCCESS,
                )
                return HttpResponseRedirect(url_edicao)

            if "_liberar_incerto" in request.POST:
                liberada = liberar_reenvio_apos_incerteza(obj)
                msg = (
                    "Tentativa incerta encerrada; a oferta está aprovada para novo envio."
                    if liberada.estado == EstadoPublicacao.APROVADA
                    else "Tentativa incerta encerrada; confira as pendências na revisão antes de enviar."
                )
                self.message_user(request, msg, level=messages.INFO)
                return HttpResponseRedirect(url_edicao)

            if "_descartar" in request.POST:
                descartar_publicacao(obj, motivo=obj.motivo_decisao)
                self.message_user(request, "Oferta descartada da fila de curadoria.", level=messages.INFO)
                return HttpResponseRedirect(reverse("admin:catalogo_publicacao_changelist"))

            if "_encerrar_telegram" in request.POST:
                encerrar_publicacao(obj, motivo=obj.motivo_decisao, atualizar_telegram=True)
                self.message_user(request, "Oferta marcada como expirada e mensagem atualizada no Telegram.", level=messages.SUCCESS)
                return HttpResponseRedirect(url_edicao)

            if "_encerrar" in request.POST:
                encerrar_publicacao(obj, motivo=obj.motivo_decisao, atualizar_telegram=False)
                self.message_user(request, "Oferta marcada como expirada.", level=messages.INFO)
                return HttpResponseRedirect(url_edicao)
        except ValidationError as exc:
            for msg in exc.messages:
                nivel = messages.WARNING if "devolvida para revisão" in msg or "envio incerto" in msg else messages.ERROR
                self.message_user(request, msg, level=nivel)
            return HttpResponseRedirect(url_edicao)

        return super().response_change(request, obj)


@admin.register(ConversaoShopee)
class ConversaoShopeeAdmin(admin.ModelAdmin):
    list_display = (
        "conversion_id",
        "status",
        "canal",
        "sub_id_principal",
        "comissao_total",
        "valor_pedido",
        "comprado_em",
        "sincronizado_em",
    )
    list_filter = ("status", "canal")
    search_fields = ("conversion_id", "sub_id_principal", "utm_content", "resumo_item")
    readonly_fields = (
        "conversion_id",
        "status_bruto",
        "status",
        "canal",
        "sub_id_principal",
        "sub_ids",
        "utm_content",
        "comissao_total",
        "comissao_liquida",
        "valor_pedido",
        "quantidade_itens",
        "resumo_item",
        "clicado_em",
        "comprado_em",
        "sincronizado_em",
    )

    def has_add_permission(self, request):
        return False
