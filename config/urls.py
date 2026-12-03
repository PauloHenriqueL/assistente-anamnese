from django.contrib import admin
from django.contrib.auth.decorators import login_not_required
from django.templatetags.static import static
from django.urls import include, path
from django.views.generic import RedirectView

admin.site.site_header = "Anamnese 4.2 · Administração"
admin.site.site_title = "Anamnese 4.2"
admin.site.index_title = "Usuários e dados do sistema"

urlpatterns = [
    path("admin/", admin.site.urls),
    # O navegador pede /favicon.ico em toda página, mesmo com o ícone declarado no HTML.
    path("favicon.ico", login_not_required(RedirectView.as_view(url=static("laudos/icone.svg"), permanent=True))),
    path("", include("laudos.urls")),
]
