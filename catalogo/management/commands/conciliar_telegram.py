from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from catalogo.models import Publicacao
from catalogo.servicos import conciliar_envio_telegram


class Command(BaseCommand):
    help = "Concilia envio reservado/incerto depois de verificar pessoalmente o canal do Telegram."

    def add_arguments(self, parser):
        parser.add_argument("publicacao_id", type=int)
        escolha = parser.add_mutually_exclusive_group(required=True)
        escolha.add_argument("--mensagem-id", type=int, help="ID da mensagem localizada no canal.")
        escolha.add_argument(
            "--confirmar-ausencia",
            action="store_true",
            help="Confirma que o envio terminou e a mensagem está ausente no canal.",
        )

    def handle(self, *args, **options):
        try:
            pub = conciliar_envio_telegram(
                options["publicacao_id"],
                mensagem_id=options["mensagem_id"],
                confirmar_ausencia=options["confirmar_ausencia"],
            )
        except Publicacao.DoesNotExist:
            raise CommandError("Publicação inexistente.") from None
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from None
        self.stdout.write(f"Publicação {pub.pk}: {pub.get_estado_display()}.")
