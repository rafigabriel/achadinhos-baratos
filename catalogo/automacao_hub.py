"""Controle do processo contínuo acionado pelo Hub local."""

from datetime import timedelta
import os
import subprocess
import sys
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .conectores.mercado_livre import ErroColeta
from .conectores.shopee import ErroShopee
from .models import BuscaSalva, ConfiguracaoMotor
from .motor import coletar_fontes_automaticas_do_motor, executar_ciclo_motor
from .servico_motor import exclusividade_motor, motor_externo, servico_recente


def executar_ciclo_painel(modo):
    if modo == "simular":
        return executar_ciclo_motor(simular=True)
    if modo != "executar":
        raise ValidationError("Escolha entre simular e executar o ciclo.")
    if motor_externo():
        raise ValidationError("O serviço externo controla os ciclos. Acompanhe a próxima rodada no painel.")
    with exclusividade_motor():
        return executar_ciclo_motor(simular=False)


def processar_solicitacao_busca(busca, instante):
    cfg = ConfiguracaoMotor.obter()
    if motor_externo() or (busca.abastecer_fila and not cfg.pausa_global and servico_recente(cfg, instante)):
        return "Busca solicitada. O serviço de publicação vai processá-la na próxima rodada."
    try:
        coletar_fontes_automaticas_do_motor(busca_id=busca.pk, solicitacao=instante)
    except (ErroColeta, ErroShopee, ValidationError):
        BuscaSalva.objects.filter(pk=busca.pk, abastecer_fila=False, coleta_solicitada_em=instante).update(
            coleta_solicitada_em=None,
        )
        raise
    if BuscaSalva.objects.filter(pk=busca.pk, ultima_coleta_remota_em__gte=instante).exists():
        return "Busca concluída. Veja a data da última busca abaixo."
    return "A solicitação foi alterada durante a busca."


def ativar_automacao_hub():
    agora = timezone.now()
    ConfiguracaoMotor.obter()
    if motor_externo():
        ConfiguracaoMotor.objects.filter(pk=1).update(pausa_global=False, motivo_pausa="")
        return
    with transaction.atomic():
        config = ConfiguracaoMotor.objects.select_for_update().get(pk=1)
        ultimo_sinal = config.servico_visto_em or config.atualizado_em
        iniciado_recentemente = (
            config.servico_id and not config.servico_visto_em and ultimo_sinal > agora - timedelta(minutes=5)
        )
        precisa_iniciar = not servico_recente(config, agora) and not iniciado_recentemente
        if not precisa_iniciar and not config.pausa_global:
            return
        config.pausa_global = False
        config.motivo_pausa = ""
        if precisa_iniciar:
            # Um ciclo demorado pode não ter atualizado o sinal de vida. Não substitua o dono ativo.
            with exclusividade_motor():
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
