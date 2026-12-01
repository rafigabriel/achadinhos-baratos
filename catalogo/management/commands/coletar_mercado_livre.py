from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from catalogo.coleta import executar_coleta
from catalogo.conectores.mercado_livre import ErroColeta


class Command(BaseCommand):
    help = "Consulta o ranking oficial de uma categoria MLB e importa observações de ofertas."

    def add_arguments(self, parser):
        parser.add_argument("--categoria", required=True, help="ID da categoria, por exemplo MLB1055.")
        parser.add_argument("--coleta-id", required=True, help="Identificador único para repetir ou retomar a consulta.")
        parser.add_argument(
            "--limite",
            type=int,
            default=5,
            help="Quantidade de candidatos do ranking (1 a 20, padrão 5).",
        )
        parser.add_argument(
            "--simular",
            action="store_true",
            help="Consulta e valida sem persistir o lote ou a execução.",
        )

    def handle(self, *args, **opcoes):
        try:
            resultado = executar_coleta(
                categoria_id=opcoes["categoria"],
                coleta_id=opcoes["coleta_id"],
                limite=opcoes["limite"],
                simular=opcoes["simular"],
            )
        except (ErroColeta, ValidationError) as erro:
            motivo = " ".join(erro.messages) if isinstance(erro, ValidationError) else str(erro)
            raise CommandError(motivo) from None

        if resultado.reutilizada:
            rotulo = "Execução já concluída (sem nova consulta)"
        elif opcoes["simular"]:
            rotulo = "Simulação (sem gravação)"
        else:
            rotulo = "Coleta concluída"
        self.stdout.write(
            f"{rotulo}. Novas: {resultado.novas}. Existentes: {resultado.existentes}. "
            f"Descartes: {len(resultado.ignorados)}."
        )
        for motivo in resultado.ignorados:
            self.stdout.write(f"  - {motivo}")
