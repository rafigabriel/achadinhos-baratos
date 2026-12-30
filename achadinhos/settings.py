"""Configuração local por padrão e perfil de produção com dados isolados."""

import ipaddress
import os
import secrets
import socket
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from achadinhos.env import carregar_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
if os.environ.get("ACHADINHOS_AMBIENTE", "local") == "local" and os.environ.get("ACHADINHOS_IGNORAR_ENV") != "1":
    carregar_dotenv(BASE_DIR / ".env")
AMBIENTE = os.environ.get("ACHADINHOS_AMBIENTE", "local")
if AMBIENTE not in ("local", "producao"):
    raise ImproperlyConfigured("ACHADINHOS_AMBIENTE inválido.")
PRODUCAO = AMBIENTE == "producao"
DEBUG = not PRODUCAO
SECRET_KEY = os.environ.get("ACHADINHOS_SECRET_KEY") or ("" if PRODUCAO else secrets.token_urlsafe(64))
CLIENTE = os.environ.get("ACHADINHOS_CLIENTE", "")
DOMINIO = os.environ.get("ACHADINHOS_DOMINIO", "")
EXTENSAO_ID = os.environ.get("ACHADINHOS_EXTENSAO_ID", "")


def _montar_allowed_hosts() -> list[str]:
    hosts = ["localhost", "127.0.0.1", "[::1]"]
    extras_env = os.environ.get("ACHADINHOS_ALLOWED_HOSTS", "")
    for item in extras_env.split(","):
        limpo = item.strip()
        if limpo and limpo not in hosts:
            hosts.append(limpo)
    # Permite acesso ao painel /controle/ pelo celular no Wi-Fi local (IPs privados da placa de rede)
    try:
        _, _, ips_locais = socket.gethostbyname_ex(socket.gethostname())
        for ip_str in ips_locais:
            ip_obj = ipaddress.ip_address(ip_str)
            if (ip_obj.is_private or ip_obj.is_loopback) and ip_str not in hosts:
                hosts.append(ip_str)
    except OSError:
        pass
    return hosts


ALLOWED_HOSTS = [DOMINIO] if PRODUCAO else _montar_allowed_hosts()

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "catalogo",
    "django.contrib.staticfiles",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "achadinhos.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

BANCO = os.environ.get("ACHADINHOS_BANCO", "postgresql" if PRODUCAO else "sqlite")
if BANCO == "postgresql":
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("PGDATABASE", ""),
        "USER": os.environ.get("PGUSER", ""),
        "PASSWORD": os.environ.get("PGPASSWORD", ""),
        "HOST": os.environ.get("PGHOST", ""),
        "PORT": os.environ.get("PGPORT", "5432"),
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {"connect_timeout": 5, "application_name": "achadinhos"},
    }}
    if not all(DATABASES["default"][k] for k in ("NAME", "USER", "PASSWORD", "HOST")):
        raise ImproperlyConfigured("Configure PGDATABASE, PGUSER, PGPASSWORD e PGHOST.")
elif BANCO == "sqlite" and not PRODUCAO:
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("ACHADINHOS_DB") or BASE_DIR / "achadinhos.sqlite3",
        "OPTIONS": {"timeout": 15, "transaction_mode": "IMMEDIATE"},
    }}
else:
    raise ImproperlyConfigured("Confira ACHADINHOS_BANCO. Produção exige postgresql.")

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "pt-br"
TIME_ZONE = "America/Sao_Paulo"
USE_I18N = True
USE_TZ = True
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
WSGI_APPLICATION = "achadinhos.wsgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
try:
    ACHADINHOS_VALIDADE_OBSERVACAO_HORAS = int(
        os.environ.get("ACHADINHOS_VALIDADE_OBSERVACAO_HORAS", "6")
    )
    if ACHADINHOS_VALIDADE_OBSERVACAO_HORAS < 1:
        raise ValueError
    _validade_minutos_env = os.environ.get("ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS")
    ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS = (
        int(_validade_minutos_env) if _validade_minutos_env is not None else None
    )
    if ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS is not None and ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS < 1:
        raise ValueError
except ValueError:
    raise ImproperlyConfigured(
        "ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS / HORAS deve ser um inteiro positivo."
    ) from None


if PRODUCAO:
    from .producao import configurar

    configurar(globals())
