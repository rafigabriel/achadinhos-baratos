"""Configuração de uma instalação dedicada. Não derive o cliente de cabeçalhos."""
import os
import re

from django.core.exceptions import ImproperlyConfigured


def configurar(config):
    cliente = config["CLIENTE"]
    dominio = config["DOMINIO"]
    chave = config["SECRET_KEY"]
    banco = config["DATABASES"]["default"]
    if not re.fullmatch(r"[a-z][a-z0-9]{1,30}", cliente):
        raise ImproperlyConfigured("Identificador de cliente inválido.")
    if len(dominio) > 253 or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", dominio):
        raise ImproperlyConfigured("Configure um único domínio DNS em ACHADINHOS_DOMINIO.")
    if len(chave) < 50 or len(set(chave)) < 10 or chave.startswith("django-insecure-"):
        raise ImproperlyConfigured("Gere uma ACHADINHOS_SECRET_KEY exclusiva para o cliente.")
    if (banco["NAME"] != f"achadinhos_{cliente}" or banco["USER"] != f"app_{cliente}"
            or len(banco["PASSWORD"]) < 24 or banco["PASSWORD"] == chave):
        raise ImproperlyConfigured("Confira a identidade e a senha do banco dedicado do cliente.")
    if os.environ.get("ACHADINHOS_MOTOR_MODO") != "externo":
        raise ImproperlyConfigured("Em produção use ACHADINHOS_MOTOR_MODO=externo.")
    if os.environ.get("ACHADINHOS_WHATSAPP_PROVEDOR") not in ("evolution", "desativado"):
        raise ImproperlyConfigured("Em produção use evolution ou desativado para o WhatsApp.")
    extensao = config["EXTENSAO_ID"]
    token = os.environ.get("ACHADINHOS_EXTENSAO_TOKEN", "").strip()
    if (extensao or token) and (not re.fullmatch("[a-p]{32}", extensao) or len(token) < 32 or token in (chave, banco["PASSWORD"])):
        raise ImproperlyConfigured("Configure o ID e um token exclusivo da extensão ou deixe ambos vazios.")

    config.update(
        SECURE_SSL_REDIRECT=True,
        SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
        SECURE_HSTS_SECONDS=31536000,
        SECURE_CONTENT_TYPE_NOSNIFF=True,
        SECURE_REFERRER_POLICY="same-origin",
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_NAME=f"__Host-{cliente}-sessao",
        SESSION_COOKIE_AGE=43200,
        CSRF_COOKIE_SECURE=True,
        CSRF_COOKIE_NAME=f"__Host-{cliente}-csrf",
        CSRF_TRUSTED_ORIGINS=[f"https://{dominio}"],
        DATA_UPLOAD_MAX_MEMORY_SIZE=1_048_576,
        X_FRAME_OPTIONS="DENY",
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
            "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
        },
    )
    config["MIDDLEWARE"].insert(1, "whitenoise.middleware.WhiteNoiseMiddleware")
    config["MIDDLEWARE"].append("achadinhos.protecao.ProtecaoInstalacao")
    config["AUTH_PASSWORD_VALIDATORS"][1]["OPTIONS"] = {"min_length": 12}
