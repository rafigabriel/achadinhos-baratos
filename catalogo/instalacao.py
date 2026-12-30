"""Vínculo entre a instância do aplicativo, o domínio e o banco dedicado."""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction

from .models import ConfiguracaoMotor, Instalacao


def exigir_instalacao():
    if settings.PRODUCAO and not Instalacao.objects.filter(
        pk=1, cliente=settings.CLIENTE, dominio=settings.DOMINIO
    ).exists():
        raise ValidationError("O banco não corresponde ao cliente e domínio configurados.")


@transaction.atomic
def vincular_instalacao():
    if not settings.PRODUCAO:
        raise ValidationError("Use o perfil de produção para vincular o cliente.")
    _, criada = Instalacao.objects.get_or_create(
        pk=1, defaults={"cliente": settings.CLIENTE, "dominio": settings.DOMINIO},
    )
    exigir_instalacao()
    if criada:
        ConfiguracaoMotor.objects.update_or_create(
            pk=1, defaults={"pausa_global": True, "motivo_pausa": "Instalação aguardando revisão",
                            "servico_id": "", "servico_visto_em": None},
        )
    return criada
