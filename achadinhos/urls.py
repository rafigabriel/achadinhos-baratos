from django.contrib import admin
from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path
from django.urls import reverse_lazy
from django.views.generic import RedirectView

from .saude import saude
from catalogo import views_hub, views_operacao


admin.site.site_header = "Achadinhos · Curadoria"
admin.site.site_title = "Achadinhos"
admin.site.index_title = "Painel de curadoria"

urlpatterns = [
    path("saude/", saude, name="saude"),
    path("", RedirectView.as_view(pattern_name="hub_dashboard", permanent=False)),
    # Achadinhos Hub — Central Principal do Afiliado
    path("hub/", views_hub.hub_dashboard, name="hub_dashboard"),
    path("hub/entrar/", LoginView.as_view(template_name="catalogo/hub/login.html", next_page=reverse_lazy("hub_dashboard")), name="hub_login"),
    path("hub/sair/", LogoutView.as_view(next_page=reverse_lazy("hub_login")), name="hub_logout"),
    path("hub/garimpo/", views_hub.hub_garimpo, name="hub_garimpo"),
    path("hub/historico/", views_hub.hub_historico, name="hub_historico"),
    path("hub/fila/", views_hub.hub_fila, name="hub_fila"),
    path("hub/canais/", views_hub.hub_canais, name="hub_canais"),
    path("hub/canais/<int:canal_id>/", views_hub.hub_canais, name="hub_editar_canal"),
    path("hub/automacao/", views_hub.hub_automacao, name="hub_automacao"),
    path("hub/automacao/<int:busca_id>/", views_hub.hub_automacao, name="hub_editar_busca"),
    path("hub/cupons/", views_hub.hub_cupons, name="hub_cupons"),
    path("hub/metricas/", views_hub.hub_metricas, name="hub_metricas"),
    path("hub/acao/", views_hub.hub_acao_post, name="hub_acao_post"),
    # Endpoints AJAX do Hub
    path("hub/api/garimpar-shopee/", views_hub.hub_api_garimpar_shopee, name="hub_api_garimpar_shopee"),
    path("hub/api/enviar-card-fila/", views_hub.hub_api_enviar_card_fila, name="hub_api_enviar_card_fila"),
    path("hub/api/salvar-regra-shopee/", views_hub.hub_api_salvar_regra_shopee, name="hub_api_salvar_regra_shopee"),
    path("hub/api/publicacao/<int:pub_id>/regerar-ia/", views_hub.hub_api_regerar_copy_ia, name="hub_api_regerar_copy_ia"),
    path("hub/api/publicacao/<int:pub_id>/salvar-texto/", views_hub.hub_api_salvar_texto_pub, name="hub_api_salvar_texto_pub"),
    path("hub/api/whatsapp/status/", views_hub.hub_api_whatsapp_status, name="hub_api_whatsapp_status"),
    path("hub/api/whatsapp/acao/", views_hub.hub_api_whatsapp_acao, name="hub_api_whatsapp_acao"),
    path("hub/api/telegram/", views_hub.hub_api_telegram, name="hub_api_telegram"),
    path("hub/api/automacao/", views_hub.hub_api_automacao, name="hub_api_automacao"),
    path("hub/api/sincronizar-conversoes-shopee/", views_hub.hub_api_sincronizar_conversoes_shopee, name="hub_api_sincronizar_conversoes_shopee"),
    # Painel Mobile Legado + Radar ML + API da Extensão Chrome
    path("controle/", views_operacao.painel_controle_mobile, name="painel_controle_mobile"),
    path("controle/acao/", views_operacao.acao_controle_mobile, name="acao_controle_mobile"),
    path("controle/capturar/", views_operacao.capturar_controle_mobile, name="capturar_controle_mobile"),
    path("controle/radar-ml/", views_operacao.radar_mercado_livre_view, name="radar_mercado_livre"),
    path("api/extensao/contexto/", views_operacao.api_extensao_contexto, name="api_extensao_contexto"),
    path("api/extensao/capturar/", views_operacao.api_extensao_capturar, name="api_extensao_capturar"),
    path("api/extensao/cupons/", views_operacao.api_extensao_cupons, name="api_extensao_cupons"),
    path("admin/", admin.site.urls),
]
