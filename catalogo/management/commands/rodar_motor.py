from datetime import datetime, timedelta
import time

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError, close_old_connections, connection
from django.utils import timezone
from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware

from catalogo.instalacao import exigir_instalacao
from catalogo.travas import verificar_trava_motor
from catalogo.operacao import espera_falhas, limpar_detalhes
from catalogo.motor import executar_ciclo_motor
from catalogo.models import ConfiguracaoMotor
from catalogo.servico_motor import atender_buscas_manuais, motor_externo, registrar_servico, sinalizar_servico
from catalogo.whatsapp import ErroWhatsApp, garantir_bridge_whatsapp_local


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
        parser.add_argument("--servico-hub", help="Identificador do serviço contínuo iniciado pelo Hub.")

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
        if settings.PRODUCAO:
            return
        for item in execucao.decisoes:
            previsto = f" | previsto={item['horario_previsto']}" if item.get("horario_previsto") else ""
            alerta = f" | {item['alerta_validade']}" if item.get("alerta_validade") else ""
            nota = f" | pontuação={item['pontuacao']}/100" if "pontuacao" in item else ""
            self.stdout.write(
                f"  - [Pub #{item['publicacao_id']} · {item['canal_nome']}] "
                f"{item['acao']} ({item['codigo_motivo']}): {item['detalhe']}{previsto}{alerta}{nota}"
            )

    def handle(self, *args, **options):
        simular = bool(options["simular"])
        uma_vez = bool(options["uma_vez"])
        intervalo = options["intervalo_ciclo"]
        ciclos_max = options["ciclos"]

        if not 1 <= options["max_por_ciclo"] <= 100:
            raise CommandError("O limite por ciclo deve ser um inteiro entre 1 e 100.")
        if intervalo < 5:
            raise CommandError("--intervalo-ciclo deve ser de pelo menos 5 segundos.")
        if ciclos_max is not None and ciclos_max < 1:
            raise CommandError("--ciclos deve ser um inteiro positivo.")

        instante_fixo = self._interpretar_agora(options["agora"], simular=simular)
        if instante_fixo is not None and not uma_vez:
            raise CommandError("Ao informar --agora, utilize também --uma-vez.")

        realizados = 0
        servico = options["servico_hub"]
        if servico and (simular or uma_vez):
            raise CommandError("O serviço do Hub requer execução contínua.")
        continuo = not uma_vez and options["canal"] is None and options["busca"] is None
        try:
            exigir_instalacao()
            with registrar_servico(servico_hub=servico, continuo=continuo, simular=simular) as dono:
                externo = not simular and motor_externo()
                if not simular and not externo:
                    try:
                        garantir_bridge_whatsapp_local()
                    except ErroWhatsApp as exc:
                        self.stderr.write(self.style.WARNING(f"WhatsApp: {exc}"))
                proxima_limpeza = 0
                falhas = 0
                if dono:
                    cfg = ConfiguracaoMotor.obter()
                    falhas = cfg.falhas_motor
                    if cfg.retomar_motor_em:
                        restante = (cfg.retomar_motor_em - timezone.now()).total_seconds()
                        if restante > 0 and not self._aguardar(restante, dono, servico):
                            return
                while True:
                    espera = intervalo
                    try:
                        verificar_trava_motor()
                        if settings.PRODUCAO:
                            close_old_connections()
                            exigir_instalacao()
                        if dono and not sinalizar_servico(dono, iniciado_pelo_hub=bool(servico)):
                            break
                        if dono and time.monotonic() >= proxima_limpeza:
                            self._manutencao()
                            proxima_limpeza = time.monotonic() + 86400
                        if externo and continuo:
                            atender_buscas_manuais()
                        if not (dono and ConfiguracaoMotor.obter().pausa_global):
                            execucao = executar_ciclo_motor(
                                simular=simular, agora=instante_fixo, canal_id=options["canal"],
                                busca_id=options["busca"], max_por_ciclo=options["max_por_ciclo"],
                                continuo=bool(dono),
                            )
                            self._imprimir_execucao(execucao)
                            if falhas:
                                ConfiguracaoMotor.objects.filter(pk=1, servico_id=dono).update(
                                    falhas_motor=0, retomar_motor_em=None,
                                )
                                falhas = 0
                    except ValidationError:
                        raise
                    except Exception as erro:
                        if not dono:
                            raise
                        falhas += 1
                        atraso = espera_falhas(falhas)
                        espera = max(intervalo, int(atraso.total_seconds()))
                        self.stderr.write(f"Falha no motor ({type(erro).__name__}). Nova tentativa em {espera}s.")
                        if isinstance(erro, DatabaseError):
                            connection.close()
                        try:
                            ConfiguracaoMotor.objects.filter(pk=1, servico_id=dono).update(
                                falhas_motor=falhas, retomar_motor_em=timezone.now() + timedelta(seconds=espera),
                            )
                        except DatabaseError:
                            connection.close()
                    realizados += 1
                    if uma_vez or (ciclos_max is not None and realizados >= ciclos_max):
                        if falhas and dono:
                            raise CommandError("Motor encerrou em recuperação.")
                        break
                    if not self._aguardar(espera, dono, servico):
                        break
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from None
        except KeyboardInterrupt:
            self.stdout.write("Motor encerrado pelo operador.")

    @staticmethod
    def _aguardar(segundos, dono, servico):
        # O filho do Hub deve liberar a trava logo após uma pausa, mesmo durante a recuperação.
        while servico and segundos > 5:
            time.sleep(5)
            segundos -= 5
            try:
                if not sinalizar_servico(dono, iniciado_pelo_hub=True):
                    return False
            except DatabaseError:
                connection.close()
        time.sleep(segundos)
        return True

    @staticmethod
    def _manutencao():
        agora = timezone.now()
        limpar_detalhes(agora)
        if settings.PRODUCAO:
            from django.contrib.sessions.models import Session
            from catalogo.models import JanelaLogin

            JanelaLogin.objects.filter(expira_em__lte=agora).delete()
            Session.objects.filter(expire_date__lte=agora).delete()
