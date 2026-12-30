from decimal import Decimal
from urllib.parse import urlencode
from uuid import uuid4

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.utils import quote
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseNotAllowed, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse

from .coleta import executar_coleta, executar_coleta_shopee
from .conectores.mercado_livre import ErroColeta
from .models import BuscaSalva, CanalDestino, OrdenacaoColetaShopee, Plataforma


class ColetaForm(forms.Form):
    categoria = forms.RegexField(
        regex=r"^MLB[0-9]+\Z",
        label="ID da categoria",
        max_length=24,
        help_text="Use o ID brasileiro da categoria cujo ranking deseja consultar (MLB seguido de números).",
    )
    limite = forms.IntegerField(
        label="Quantos candidatos verificar", min_value=1, max_value=20, initial=5
    )
    simular = forms.BooleanField(label="Simular sem gravar", required=False, initial=True)
    coleta_id = forms.UUIDField(widget=forms.HiddenInput)


class ColetaShopeeForm(forms.Form):
    categoria_shopee_id = BuscaSalva._meta.get_field("categoria_shopee_id").formfield()
    desconto_minimo_percentual = BuscaSalva._meta.get_field("desconto_minimo_percentual").formfield()
    vendas_minimas = BuscaSalva._meta.get_field("vendas_minimas").formfield()
    avaliacao_minima = BuscaSalva._meta.get_field("avaliacao_minima").formfield(localize=True)
    termo = forms.CharField(
        label="Palavra-chave (opcional)",
        max_length=160,
        required=False,
        help_text="Ex.: copo térmico, fone bluetooth, cozinha. Em branco busca o geral da Shopee.",
    )
    categoria = forms.CharField(
        label="Categoria no catálogo",
        max_length=160,
        initial="Geral Shopee",
        help_text="Use o mesmo nome adotado nas suas buscas salvas (ex.: Casa e cozinha).",
    )
    ordenacao = forms.TypedChoiceField(
        label="Ordenação na Shopee",
        choices=OrdenacaoColetaShopee.choices,
        coerce=int,
        initial=OrdenacaoColetaShopee.MAIS_VENDIDOS,
    )
    limite = forms.IntegerField(
        label="Quantidade de ofertas",
        min_value=1,
        max_value=50,
        initial=10,
    )
    preco_maximo = forms.DecimalField(
        label="Preço máximo (R$)",
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.01"),
        required=False,
    )
    comissao_minima = forms.DecimalField(
        label="Comissão mínima (%)",
        max_digits=5,
        decimal_places=2,
        min_value=Decimal("0.01"),
        required=False,
    )
    canais = forms.ModelMultipleChoiceField(
        label="Gerar links curtos s.shopee.com.br para os canais",
        queryset=CanalDestino.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Ao gravar (sem simulação), emite o shortLink com Sub_id de cada canal marcado.",
    )
    simular = forms.BooleanField(label="Simular sem gravar", required=False, initial=True)
    coleta_id = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["canais"].queryset = CanalDestino.objects.filter(
            ativo=True, aceita_shopee=True
        ).order_by("nome")


class ExecucaoColetaAdmin(admin.ModelAdmin):
    list_display = ("identificador", "plataforma", "categoria_id", "estado", "iniciada_em", "novas", "existentes")
    list_filter = ("plataforma", "estado")
    ordering = ("-iniciada_em",)
    change_list_template = "admin/catalogo/execucaocoleta/lista.html"
    change_form_template = "admin/catalogo/execucaocoleta/detalhe.html"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        return [
            path("coletar/", self.admin_site.admin_view(self.coletar), name="catalogo_coletar_categoria"),
            path("coletar-shopee/", self.admin_site.admin_view(self.coletar_shopee), name="catalogo_coletar_shopee"),
        ] + super().get_urls()

    def coletar(self, request):
        if not self.has_view_permission(request) or not request.user.has_perm("catalogo.add_execucaocoleta"):
            raise PermissionDenied
        if request.method not in ("GET", "POST"):
            return HttpResponseNotAllowed(["GET", "POST"])

        form = ColetaForm(
            request.POST if request.method == "POST" else None,
            initial={"coleta_id": uuid4()},
        )
        resultado = None
        if request.method == "POST" and form.is_valid():
            dados = form.cleaned_data
            identificador = str(dados["coleta_id"])
            try:
                resultado = executar_coleta(
                    categoria_id=dados["categoria"],
                    coleta_id=identificador,
                    limite=dados["limite"],
                    simular=dados["simular"],
                )
            except (ValidationError, ErroColeta) as exc:
                motivo = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
                form.add_error(None, motivo)
            else:
                if not dados["simular"]:
                    self.message_user(request, "Coleta concluída.", level=messages.SUCCESS)
                    url = reverse("admin:catalogo_execucaocoleta_change", args=[quote(identificador)])
                    return HttpResponseRedirect(url)
        return TemplateResponse(
            request,
            "admin/catalogo/execucaocoleta/coletar.html",
            {
                **self.admin_site.each_context(request),
                "title": "Coletar categoria no Mercado Livre",
                "rotulo_botao": "Consultar Mercado Livre",
                "opts": self.model._meta,
                "form": form,
                "resultado": resultado,
            },
        )

    def coletar_shopee(self, request):
        if not self.has_view_permission(request) or not request.user.has_perm("catalogo.add_execucaocoleta"):
            raise PermissionDenied
        if request.method not in ("GET", "POST"):
            return HttpResponseNotAllowed(["GET", "POST"])

        form = ColetaShopeeForm(
            request.POST if request.method == "POST" else None,
            initial={"coleta_id": uuid4()},
        )
        resultado = None
        if request.method == "POST" and form.is_valid():
            dados = form.cleaned_data
            identificador = str(dados["coleta_id"])
            try:
                resultado = executar_coleta_shopee(
                    coleta_id=identificador,
                    keyword=dados["termo"],
                    categoria_destino=dados["categoria"],
                    categoria_shopee_id=dados["categoria_shopee_id"],
                    vendas_minimas=dados["vendas_minimas"],
                    avaliacao_minima=dados["avaliacao_minima"],
                    desconto_minimo_percentual=dados["desconto_minimo_percentual"],
                    considerar_cupom_no_preco_maximo=True,
                    sort_type=dados["ordenacao"],
                    limite=dados["limite"],
                    preco_maximo=dados["preco_maximo"],
                    comissao_minima_pct=dados["comissao_minima"],
                    canais_para_link=list(dados["canais"] or []),
                    simular=dados["simular"],
                )
            except (ValidationError, ErroColeta) as exc:
                motivo = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
                form.add_error(None, motivo)
            else:
                if not dados["simular"]:
                    self.message_user(
                        request,
                        f"Coleta Shopee concluída ({resultado.novas} novas, {resultado.links_gerados} links gerados).",
                        level=messages.SUCCESS,
                    )
                    url = reverse("admin:catalogo_execucaocoleta_change", args=[quote(identificador)])
                    return HttpResponseRedirect(url)
        return TemplateResponse(
            request,
            "admin/catalogo/execucaocoleta/coletar.html",
            {
                **self.admin_site.each_context(request),
                "title": "Garimpar ofertas na Shopee Open API",
                "rotulo_botao": "Consultar Shopee Open API",
                "opts": self.model._meta,
                "form": form,
                "resultado": resultado,
            },
        )

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        if obj is not None and obj.estado == "concluida" and request.user.has_perm("catalogo.add_buscasalva"):
            rotulo_loja = "Shopee" if obj.plataforma == Plataforma.SHOPEE else "Mercado Livre"
            filtros = urlencode(
                {
                    "nome": f"{rotulo_loja} · {obj.categoria_id} até R$ 100",
                    "categoria": obj.categoria_id,
                    "plataforma": obj.plataforma,
                    "preco_maximo": "100",
                    "apenas_disponiveis": "on",
                }
            )
            context["url_criar_busca"] = f"{reverse('admin:catalogo_buscasalva_add')}?{filtros}"
        return super().render_change_form(request, context, add, change, form_url, obj)
