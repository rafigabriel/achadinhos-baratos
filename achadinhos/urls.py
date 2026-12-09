from django.contrib import admin
from django.urls import path
from django.views.generic import RedirectView

from catalogo import views_operacao


admin.site.site_header = "Achadinhos · Curadoria"
admin.site.site_title = "Achadinhos"
admin.site.index_title = "Painel de curadoria"

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="admin:index", permanent=False)),
    path("controle/", views_operacao.painel_controle_mobile, name="painel_controle_mobile"),
    path("controle/acao/", views_operacao.acao_controle_mobile, name="acao_controle_mobile"),
    path("controle/capturar/", views_operacao.capturar_controle_mobile, name="capturar_controle_mobile"),
    path("controle/radar-ml/", views_operacao.radar_mercado_livre_view, name="radar_mercado_livre"),
    path("api/extensao/contexto/", views_operacao.api_extensao_contexto, name="api_extensao_contexto"),
    path("api/extensao/capturar/", views_operacao.api_extensao_capturar, name="api_extensao_capturar"),
    path("api/extensao/cupons/", views_operacao.api_extensao_cupons, name="api_extensao_cupons"),
    path("admin/", admin.site.urls),
]
