"""Prazos persistentes de recuperação e manutenção do histórico do motor."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .models import ExecucaoMotor


def espera_falhas(falhas):
    """Um, dois, quatro, oito, dezesseis e no máximo trinta minutos."""
    return timedelta(minutes=min(30, 2 ** min(5, max(0, falhas - 1))))


def proxima_coleta(busca):
    if busca.coleta_solicitada_em:
        return busca.coleta_solicitada_em
    if busca.retomar_coleta_em:
        return busca.retomar_coleta_em
    if busca.ultima_coleta_remota_em:
        return busca.ultima_coleta_remota_em + timedelta(minutes=max(5, busca.intervalo_coleta_minutos or 60))
    return None


def limpar_detalhes(agora):
    return ExecucaoMotor.objects.filter(
        concluida_em__lt=agora - timedelta(days=30)
    ).exclude(decisoes=[]).update(decisoes=[])


def encerrar_interrompidos():
    # Somente sob a trava exclusiva de execução. Nunca alterar reservas de envio.
    ExecucaoMotor.objects.filter(
        modo=ExecucaoMotor.Modo.EXECUCAO, estado=ExecucaoMotor.Estado.EM_ANDAMENTO,
    ).update(estado=ExecucaoMotor.Estado.FALHA, concluida_em=timezone.now(), resumo_erro="Interrupção do motor")


@transaction.atomic
def compactar_ocioso(execucao):
    """Agrupa ciclos vazios consecutivos do serviço na mesma hora, preservando início e fim."""
    if not execucao.continuo or execucao.avaliadas or execucao.abastecidas or execucao.coletas or execucao.erros:
        return execucao
    anterior = ExecucaoMotor.objects.defer("decisoes", "resumo_erro").filter(pk__lt=execucao.pk).order_by("-pk").first()
    if (not anterior or not anterior.continuo or anterior.estado != ExecucaoMotor.Estado.CONCLUIDA
            or anterior.avaliadas or anterior.abastecidas or anterior.coletas or anterior.erros
            or anterior.iniciada_em.replace(minute=0, second=0, microsecond=0)
            != execucao.iniciada_em.replace(minute=0, second=0, microsecond=0)):
        return execucao
    anterior.ciclos += 1
    anterior.concluida_em = execucao.concluida_em
    anterior.instante_referencia = execucao.instante_referencia
    anterior.save(update_fields=["ciclos", "concluida_em", "instante_referencia"])
    execucao.delete()
    return anterior
