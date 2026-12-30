from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from catalogo.instalacao import exigir_instalacao
from catalogo.models import ConfiguracaoMotor
from catalogo.servico_motor import servico_recente


class Command(BaseCommand):
    help = "Verifica o sinal do processo de publicação mesmo com envios pausados."

    def handle(self, *args, **options):
        try:
            exigir_instalacao()
            config = ConfiguracaoMotor.objects.filter(pk=1).first()
            if config is None or not servico_recente(config, timezone.now()):
                raise CommandError("Motor sem sinal recente.")
            if config.falhas_motor and not config.pausa_global:
                raise CommandError(f"Motor em recuperação após {config.falhas_motor} falha(s).")
        except ValidationError as erro:
            raise CommandError(" ".join(erro.messages)) from None
        self.stdout.write("Motor disponível.")
