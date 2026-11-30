from django.contrib import admin
from django.urls import path
from django.views.generic import RedirectView


admin.site.site_header = "Achadinhos · Curadoria"
admin.site.site_title = "Achadinhos"
admin.site.index_title = "Painel de curadoria"

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="admin:index", permanent=False)),
    path("admin/", admin.site.urls),
]
