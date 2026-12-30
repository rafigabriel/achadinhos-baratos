from django.conf import settings
from django.core.management.base import CommandError
from django.contrib.staticfiles.management.commands.runserver import Command as StaticFilesRunserver

from catalogo.servico_motor import motor_externo
from catalogo.whatsapp import ErroWhatsApp, garantir_bridge_whatsapp_local


class Command(StaticFilesRunserver):
    def handle(self, *args, **options):
        if settings.PRODUCAO:
            raise CommandError("Use o servidor WSGI de produção.")
        return super().handle(*args, **options)

    def on_bind(self, server_port):
        try:
            if not motor_externo() and garantir_bridge_whatsapp_local():
                self.stdout.write("Ponte local do WhatsApp pronta.")
        except ErroWhatsApp as exc:
            self.stderr.write(self.style.WARNING(f"WhatsApp: {exc}"))
        super().on_bind(server_port)
