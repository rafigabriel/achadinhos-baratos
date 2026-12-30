from getpass import getpass

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalogo.instalacao import exigir_instalacao


class Command(BaseCommand):
    help = "Cria acesso ao Hub sem acesso administrativo. A senha é solicitada no terminal."

    def add_arguments(self, parser):
        parser.add_argument("usuario")

    def handle(self, *args, **options):
        usuario = get_user_model()(username=options["usuario"], is_staff=False, is_superuser=False)
        try:
            exigir_instalacao()
            senha = getpass("Senha do operador: ")
            if senha != getpass("Confirme a senha: "):
                raise CommandError("As senhas não correspondem.")
            validate_password(senha, usuario)
            usuario.set_password(senha)
            usuario.full_clean()
            with transaction.atomic():
                usuario.save()
                usuario.user_permissions.add(
                    Permission.objects.get(content_type__app_label="catalogo", codename="operar_hub")
                )
        except ValidationError as erro:
            raise CommandError(" ".join(erro.messages)) from None
        self.stdout.write("Operador criado com acesso ao Hub.")
