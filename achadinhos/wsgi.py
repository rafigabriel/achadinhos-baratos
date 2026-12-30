"""Entrada WSGI para o servidor de produção."""
import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "achadinhos.settings")
application = get_wsgi_application()
