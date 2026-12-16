"""Controle do processo contínuo acionado pelo Hub local."""

from datetime import timedelta
import os
import subprocess
import sys
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import ConfiguracaoMotor


def servico_recente(config, agora):
    return bool(config.servico_visto_em and config.servico_visto_em > agora - timedelta(minutes=2))


def ativar_automacao_hub():
    agora = timezone.now()
    ConfiguracaoMotor.obter()
    with transaction.atomic():
        config = ConfiguracaoMotor.objects.select_for_update().get(pk=1)
        ultimo_sinal = config.servico_visto_em or config.atualizado_em
        iniciado_recentemente = config.servico_id and ultimo_sinal > agora - timedelta(minutes=5)
        precisa_iniciar = not servico_recente(config, agora) and not iniciado_recentemente
        if not precisa_iniciar and not config.pausa_global:
            return
        config.pausa_global = False
        config.motivo_pausa = ""
        if precisa_iniciar:
            config.servico_id = uuid4().hex
            config.servico_visto_em = None
        config.save(update_fields=["pausa_global", "motivo_pausa", "servico_id", "servico_visto_em", "atualizado_em"])
    if not precisa_iniciar:
        return
    try:
        subprocess.Popen(
            [sys.executable, "manage.py", "rodar_motor", "--executar", "--intervalo-ciclo", "15", "--servico-hub", config.servico_id],
            cwd=settings.BASE_DIR, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
        )
    except OSError:
        ConfiguracaoMotor.objects.filter(pk=1, servico_id=config.servico_id).update(
            pausa_global=True, motivo_pausa="O serviço de publicação não pôde iniciar.", servico_id="",
        )
        raise


def pausar_automacao_hub():
    ConfiguracaoMotor.obter()
    ConfiguracaoMotor.objects.filter(pk=1).update(
        pausa_global=True, motivo_pausa="Pausado no Hub",
    )
