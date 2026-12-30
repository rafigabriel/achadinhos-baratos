"""Verificação de isolamento e controle de autenticação compartilhado entre workers."""
from datetime import timedelta
from ipaddress import ip_address

from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from catalogo.instalacao import exigir_instalacao
from catalogo.models import JanelaLogin


def _reservar_login(request):
    agora = timezone.now()
    try:
        ip = str(ip_address(request.headers.get("X-Real-IP") or request.META.get("REMOTE_ADDR", "")))
    except ValueError:
        ip = "desconhecido"
    chave = salted_hmac("login", ip, algorithm="sha256").hexdigest()
    with transaction.atomic():
        janela, _ = JanelaLogin.objects.select_for_update().get_or_create(
            chave=chave, defaults={"expira_em": agora + timedelta(minutes=10)},
        )
        if janela.expira_em <= agora:
            janela.expira_em = agora + timedelta(minutes=10)
            janela.tentativas = 0
        if janela.tentativas >= 10:
            return False
        janela.tentativas += 1
        janela.save(update_fields=["tentativas", "expira_em"])
    return True


class ProtecaoInstalacao:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.get_host()
        try:
            exigir_instalacao()
        except (DatabaseError, ValidationError):
            return HttpResponse("Serviço indisponível.", status=503)
        response = self.get_response(request)
        response["Cache-Control"] = "private, no-store"
        response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        if (request.method == "POST" and request.resolver_match.view_name in {"hub_login", "admin:login"}
                and not _reservar_login(request)):
            return HttpResponse("Muitas tentativas. Aguarde dez minutos.", status=429, headers={"Retry-After": "600"})
        return None
