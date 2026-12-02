from django.contrib import admin, messages
from django.contrib.admin.utils import quote
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseNotAllowed, HttpResponseRedirect
from django.urls import path, reverse

from .models import ConfiguracaoMotor
from .motor import executar_ciclo_motor


class ConfiguracaoMotorAdmin(admin.ModelAdmin):
    list_display = ("__str__", "pausa_global", "motivo_pausa", "atualizado_em")
    readonly_fields = ("atualizado_em",)

    def has_add_permission(self, request):
        if ConfiguracaoMotor.objects.filter(pk=1).exists():
            return False
        return super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False


class ExecucaoMotorAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "modo",
        "estado",
        "instante_referencia",
        "abastecidas",
        "avaliadas",
        "prontas_agora",
        "enviadas",
        "retidas",
        "devolvidas_revisao",
        "erros",
    )
    list_filter = ("modo", "estado")
    ordering = ("-iniciada_em", "-pk")
    change_list_template = "admin/catalogo/execucaomotor/lista.html"
    change_form_template = "admin/catalogo/execucaomotor/detalhe.html"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        return [
            path(
                "simular/",
                self.admin_site.admin_view(self.simular_agora),
                name="catalogo_execucaomotor_simular",
            ),
        ] + super().get_urls()

    def simular_agora(self, request):
        if not self.has_view_permission(request) or not request.user.has_perm("catalogo.add_execucaomotor"):
            raise PermissionDenied
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])

        try:
            execucao = executar_ciclo_motor(simular=True)
        except ValidationError as exc:
            for msg in exc.messages:
                self.message_user(request, msg, level=messages.ERROR)
            return HttpResponseRedirect(reverse("admin:catalogo_execucaomotor_changelist"))

        self.message_user(
            request,
            (
                f"Simulação concluída: {execucao.avaliadas} aprovada(s) avaliada(s), "
                f"{execucao.prontas_agora} sairia(m) agora e {execucao.retidas} retida(s)."
            ),
            level=messages.SUCCESS,
        )
        return HttpResponseRedirect(
            reverse("admin:catalogo_execucaomotor_change", args=[quote(execucao.pk)])
        )
