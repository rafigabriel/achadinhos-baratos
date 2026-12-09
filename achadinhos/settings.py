"""Configuração de desenvolvimento para operação local em um único computador."""

import ipaddress
import os
import secrets
import socket
from pathlib import Path

from achadinhos.env import carregar_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
carregar_dotenv(BASE_DIR / ".env")
SECRET_KEY = os.environ.get("ACHADINHOS_SECRET_KEY") or secrets.token_urlsafe(64)
DEBUG = True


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


ALLOWED_HOSTS = _montar_allowed_hosts()

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "catalogo",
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

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("ACHADINHOS_DB") or BASE_DIR / "achadinhos.sqlite3",
        "OPTIONS": {"timeout": 15, "transaction_mode": "IMMEDIATE"},
    }
}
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
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
from django.core.exceptions import ImproperlyConfigured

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

