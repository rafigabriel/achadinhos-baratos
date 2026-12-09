from getpass import GetPassWarning, getpass
import os
import sys
import warnings

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from catalogo.conectores.shopee import VARIAVEL_SHOPEE_APP_ID, VARIAVEL_SHOPEE_SECRET
from catalogo.models import BuscaSalva, Plataforma, TipoCanal
from catalogo.telegram import ErroTelegram, VARIAVEL_TOKEN_TELEGRAM, identificar_bot_telegram, obter_token_telegram


class Command(BaseCommand):
    help = "Executa um ciclo real de uma busca piloto da Shopee, com até um envio no Telegram."

    def add_arguments(self, parser):
        parser.add_argument("--busca", type=int, required=True, help="ID da busca piloto.")
        parser.add_argument("--canal", type=int, required=True, help="ID do canal de destino.")
        parser.add_argument("--executar", action="store_true", required=True, help="Autoriza o envio real.")
        parser.add_argument(
            "--pedir-token-telegram",
            action="store_true",
            help="Solicita o token do bot mesmo quando a variável de ambiente está preenchida.",
        )

    def _solicitar_credenciais(self, *, pedir_token_telegram):
        credenciais = {}
        campos = (
            (VARIAVEL_SHOPEE_APP_ID, "App ID da Shopee"),
            (VARIAVEL_SHOPEE_SECRET, "Secret da Shopee"),
            (VARIAVEL_TOKEN_TELEGRAM, "Token do bot do Telegram"),
        )
        for variavel, rotulo in campos:
            solicitar = variavel == VARIAVEL_TOKEN_TELEGRAM and pedir_token_telegram
            if os.environ.get(variavel, "").strip() and not solicitar:
                continue
            if not sys.stdin.isatty():
                raise CommandError(f"Falta {rotulo}. Execute em um terminal interativo para informar o valor.")
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", GetPassWarning)
                    valor = getpass(f"{rotulo} (entrada oculta): ").strip()
            except (EOFError, GetPassWarning, KeyboardInterrupt):
                raise CommandError("Entrada de credenciais cancelada.") from None
            if not valor:
                raise CommandError(f"Falta {rotulo}.")
            credenciais[variavel] = valor
        return credenciais

    def handle(self, *args, **opcoes):
        busca_id, canal_id = opcoes["busca"], opcoes["canal"]
        piloto = BuscaSalva.objects.filter(
            pk=busca_id,
            plataforma=Plataforma.SHOPEE,
            coletar_shopee_automaticamente=True,
            abastecer_fila=False,
            auto_aprovar=False,
            canal_destino_id=canal_id,
            canal_destino__tipo=TipoCanal.TELEGRAM,
            canal_destino__ativo=True,
            canal_destino__pausado=False,
            canal_destino__aceita_shopee=True,
        )
        busca = piloto.select_related("canal_destino").first()
        if busca is None:
            raise CommandError("Selecione uma busca piloto desativada com garimpo Shopee e um canal Telegram ativo.")
        canal = busca.canal_destino
        self.stdout.write(f"Busca #{busca_id}, destino {canal.identificador_externo}, até um envio real.")

        credenciais = self._solicitar_credenciais(pedir_token_telegram=opcoes["pedir_token_telegram"])
        token = credenciais.get(VARIAVEL_TOKEN_TELEGRAM, obter_token_telegram())
        try:
            bot = identificar_bot_telegram(token=token)
        except ErroTelegram as erro:
            raise CommandError(f"Falha ao validar o token do bot: {erro}") from None
        self.stdout.write(f"Autenticação confirmada para @{bot}.")

        anteriores = {variavel: os.environ.get(variavel) for variavel in credenciais}
        if not piloto.update(abastecer_fila=True, auto_aprovar=True):
            raise CommandError("A configuração da busca piloto mudou. Confira no painel antes de repetir.")
        try:
            os.environ.update(credenciais)
            call_command(
                "rodar_motor",
                executar=True,
                uma_vez=True,
                canal=canal_id,
                busca=busca_id,
                max_por_ciclo=1,
                stdout=self.stdout,
                stderr=self.stderr,
            )
        finally:
            for variavel, valor in anteriores.items():
                if valor is None:
                    os.environ.pop(variavel, None)
                else:
                    os.environ[variavel] = valor
            BuscaSalva.objects.filter(pk=busca_id).update(abastecer_fila=False, auto_aprovar=False)
