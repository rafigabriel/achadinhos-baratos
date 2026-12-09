from datetime import datetime
import time

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware

from catalogo.motor import executar_ciclo_motor


class Command(BaseCommand):
    help = "Executa o motor de fila e horários (exige --simular ou --executar explicitamente)."

    def add_arguments(self, parser):
        modo = parser.add_mutually_exclusive_group(required=True)
        modo.add_argument(
            "--simular",
            action="store_true",
            help="Projeta o que sairia, quando e por que cada item ficou retido, sem disparar mensagens.",
        )
        modo.add_argument(
            "--executar",
            action="store_true",
            help="Despacha efetivamente ofertas aprovadas que cumprirem janela, cota e cadência.",
        )
        parser.add_argument(
            "--uma-vez",
            action="store_true",
            help="Executa apenas um ciclo e encerra.",
        )
        parser.add_argument(
            "--canal",
            type=int,
            default=None,
            help="Restringe a avaliação ao ID de um canal de destino específico.",
        )
        parser.add_argument(
            "--busca",
            type=int,
            default=None,
            help="Restringe a coleta, o abastecimento e o despacho ao ID de uma busca salva.",
        )
        parser.add_argument(
            "--max-por-ciclo",
            type=int,
            default=5,
            help="Quantidade máxima de disparos reais por ciclo (1 a 100, padrão 5).",
        )
        parser.add_argument(
            "--intervalo-ciclo",
            type=int,
            default=30,
            help="Segundos entre ciclos quando --uma-vez não for usado (mínimo 5, padrão 30).",
        )
        parser.add_argument(
            "--ciclos",
            type=int,
            default=None,
            help="Opcional. Número máximo de ciclos antes de encerrar no modo contínuo.",
        )
        parser.add_argument(
            "--agora",
            type=str,
            default=None,
            help="Horário ISO-8601 com fuso para ensaiar simulação (ex.: 2026-12-01T23:30:00-03:00).",
        )

    def _interpretar_agora(self, texto: str | None, simular: bool) -> datetime | None:
        if not texto:
            return None
        if not simular:
            raise CommandError("O parâmetro --agora só pode ser usado junto com --simular.")
        convertido = parse_datetime(texto.strip())
        if convertido is None or not is_aware(convertido):
            raise CommandError(
                "Horário inválido em --agora. Use formato ISO-8601 com fuso, ex.: 2026-12-01T23:30:00-03:00."
            )
        return convertido

    def _imprimir_execucao(self, execucao):
        rotulo = "Simulação do motor" if execucao.modo == "simulacao" else "Ciclo de execução"
        self.stdout.write(
            f"{rotulo} #{execucao.pk} ({execucao.get_estado_display()}): "
            f"abastecidas={execucao.abastecidas}, avaliadas={execucao.avaliadas}, "
            f"liberadas={execucao.prontas_agora}, enviadas={execucao.enviadas}, "
            f"retidas={execucao.retidas}, revisao={execucao.devolvidas_revisao}, erros={execucao.erros}."
        )
        for item in execucao.decisoes:
            previsto = f" | previsto={item['horario_previsto']}" if item.get("horario_previsto") else ""
            alerta = f" | {item['alerta_validade']}" if item.get("alerta_validade") else ""
            self.stdout.write(
                f"  - [Pub #{item['publicacao_id']} · {item['canal_nome']}] "
                f"{item['acao']} ({item['codigo_motivo']}): {item['detalhe']}{previsto}{alerta}"
            )

    def handle(self, *args, **options):
        simular = bool(options["simular"])
        uma_vez = bool(options["uma_vez"])
        intervalo = options["intervalo_ciclo"]
        ciclos_max = options["ciclos"]

        if intervalo < 5:
            raise CommandError("--intervalo-ciclo deve ser de pelo menos 5 segundos.")
        if ciclos_max is not None and ciclos_max < 1:
            raise CommandError("--ciclos deve ser um inteiro positivo.")

        instante_fixo = self._interpretar_agora(options["agora"], simular=simular)
        if instante_fixo is not None and not uma_vez:
            raise CommandError("Ao informar --agora, utilize também --uma-vez.")

        realizados = 0
        try:
            while True:
                execucao = executar_ciclo_motor(
                    simular=simular,
                    agora=instante_fixo,
                    canal_id=options["canal"],
                    busca_id=options["busca"],
                    max_por_ciclo=options["max_por_ciclo"],
                )
                self._imprimir_execucao(execucao)
                realizados += 1
                if uma_vez or (ciclos_max is not None and realizados >= ciclos_max):
                    break
                time.sleep(intervalo)
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from None
        except KeyboardInterrupt:
            self.stdout.write("Motor encerrado pelo operador.")
