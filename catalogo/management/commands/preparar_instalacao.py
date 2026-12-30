from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from catalogo.instalacao import vincular_instalacao
from catalogo.whatsapp import ErroWhatsApp, nome_provedor, verificar_configuracao


class Command(BaseCommand):
    help = "Vincula um banco dedicado. O primeiro início mantém o motor pausado."

    def handle(self, *args, **options):
        try:
            if nome_provedor() != "desativado":
                verificar_configuracao()
            criada = vincular_instalacao()
        except ValidationError as erro:
            raise CommandError(" ".join(erro.messages)) from None
        except ErroWhatsApp as erro:
            raise CommandError(str(erro)) from None
        self.stdout.write("Instalação criada com envios pausados." if criada else "Vínculo da instalação confirmado.")
