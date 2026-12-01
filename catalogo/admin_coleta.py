from urllib.parse import urlencode
from uuid import uuid4

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.utils import quote
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseNotAllowed, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse

from .coleta import executar_coleta
from .conectores.mercado_livre import ErroColeta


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


class ExecucaoColetaAdmin(admin.ModelAdmin):
    list_display = ("identificador", "categoria_id", "estado", "iniciada_em", "novas", "existentes")
    list_filter = ("estado",)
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
                "opts": self.model._meta,
                "form": form,
                "resultado": resultado,
            },
        )

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        if obj is not None and obj.estado == "concluida" and request.user.has_perm("catalogo.add_buscasalva"):
            filtros = urlencode(
                {
                    "nome": f"Mercado Livre · {obj.categoria_id} até R$ 100",
                    "categoria": obj.categoria_id,
                    "plataforma": "mercado_livre",
                    "preco_maximo": "100",
                    "apenas_disponiveis": "on",
                }
            )
            context["url_criar_busca"] = f"{reverse('admin:catalogo_buscasalva_add')}?{filtros}"
        return super().render_change_form(request, context, add, change, form_url, obj)
