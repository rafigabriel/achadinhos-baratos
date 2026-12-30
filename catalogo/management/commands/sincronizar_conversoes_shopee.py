from django.core.management.base import BaseCommand, CommandError

from catalogo.conciliacao import sincronizar_conversoes_shopee
from catalogo.conectores.shopee import ErroShopee


class Command(BaseCommand):
    help = "Sincroniza conversões e comissões da Shopee Open API (conversionReport) por Sub_id."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dias",
            type=int,
            default=30,
            help="Janela em dias até agora (1 a 90; padrão: 30).",
        )
        parser.add_argument(
            "--max-paginas",
            type=int,
            default=20,
            help="Máximo de páginas paginadas por scrollId (1 a 100; padrão: 20).",
        )

    def handle(self, *args, **options):
        dias = options["dias"]
        max_paginas = options["max_paginas"]
        if not 1 <= dias <= 90:
            raise CommandError("Informe --dias entre 1 e 90.")
        if not 1 <= max_paginas <= 100:
            raise CommandError("Informe --max-paginas entre 1 e 100.")
        try:
            resumo = sincronizar_conversoes_shopee(dias=dias, max_paginas=max_paginas)
        except ErroShopee as exc:
            raise CommandError(str(exc)) from None

        aviso_trunc = " (truncado pelo limite de páginas)" if resumo.truncado else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"Sincronização Shopee ({dias}d): {resumo.total_processadas} conversões "
                f"({resumo.criadas} novas, {resumo.atualizadas} atualizadas · "
                f"{resumo.atribuidas} atribuídas a grupos, {resumo.sem_atribuicao} sem atribuição · "
                f"{resumo.paginas_consultadas} página(s)){aviso_trunc}."
            )
        )
