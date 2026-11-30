from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalogo.conectores.manual import ler_lote, normalizar_registro
from catalogo.servicos import registrar_observacao


class Command(BaseCommand):
    help = "Importa um lote JSON de observações manuais do Mercado Livre e da Shopee."

    def add_arguments(self, parser):
        parser.add_argument("arquivo", type=Path, help="Caminho do arquivo JSON em UTF-8.")
        parser.add_argument("--simular", action="store_true", help="Valida o lote sem gravar.")

    def handle(self, *args, **opcoes):
        try:
            lote = ler_lote(Path(opcoes["arquivo"]))
        except (OSError, ValueError) as erro:
            raise CommandError(f"Falha ao ler o lote: {erro}") from erro

        criadas = 0
        with transaction.atomic():
            for indice, registro in enumerate(lote, start=1):
                try:
                    dados = normalizar_registro(registro)
                    _, criada = registrar_observacao(**dados)
                except (ValueError, ValidationError) as erro:
                    motivo = " ".join(erro.messages) if isinstance(erro, ValidationError) else str(erro)
                    raise CommandError(f"Registro {indice}: {motivo} Lote revertido.") from erro
                criadas += int(criada)
            if opcoes["simular"]:
                transaction.set_rollback(True)

        modo = "Simulação (sem gravação)" if opcoes["simular"] else "Importação concluída"
        self.stdout.write(f"{modo}. Novas observações: {criadas}. Já existentes: {len(lote) - criadas}.")
