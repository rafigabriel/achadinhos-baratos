from django.contrib.staticfiles.management.commands.runserver import Command as StaticFilesRunserver

from catalogo.whatsapp import ErroWhatsApp, garantir_bridge_whatsapp_local


class Command(StaticFilesRunserver):
    def on_bind(self, server_port):
        try:
            if garantir_bridge_whatsapp_local():
                self.stdout.write("Ponte local do WhatsApp pronta.")
        except ErroWhatsApp as exc:
            self.stderr.write(self.style.WARNING(f"WhatsApp: {exc}"))
        super().on_bind(server_port)
