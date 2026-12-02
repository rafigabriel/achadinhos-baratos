from datetime import datetime, time, timedelta
from decimal import Decimal
import io
import json
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from catalogo.models import (
    BuscaSalva,
    CanalDestino,
    ConfiguracaoMotor,
    ContaAfiliado,
    EscopoQuarentena,
    EstadoPublicacao,
    ExecucaoMotor,
    LinkAfiliado,
    Plataforma,
    Publicacao,
    TipoCanal,
)
from catalogo.motor import (
    avaliar_janela_canal,
    executar_ciclo_motor,
    planejar_fila_motor,
)
from catalogo.servicos import (
    aprovar_publicacao,
    enfileirar_para_curadoria,
    publicar_manualmente,
    registrar_link_afiliado,
    registrar_observacao,
)


SP = ZoneInfo("America/Sao_Paulo")


class _RespostaTelegramOk:
    def __init__(self, msg_id: int):
        self._corpo = json.dumps({"ok": True, "result": {"message_id": msg_id}}).encode("utf-8")

    def read(self):
        return self._corpo

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class MotorHorariosFilaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.conta_ml = ContaAfiliado.objects.create(
            nome="ML Motor", plataforma=Plataforma.MERCADO_LIVRE
        )
        cls.canal_tg_a = CanalDestino.objects.create(
            nome="Telegram Principal",
            tipo=TipoCanal.TELEGRAM,
            identificador_externo="@canal_a",
            identidade_remetente="@bot_compartilhado",
            publico=True,
            aceita_mercado_livre=True,
            fuso_horario="America/Sao_Paulo",
            dias_ativos="0,1,2,3,4,5,6",
            janela_inicio=time(8, 0),
            janela_fim=time(22, 0),
            limite_diario=2,
            intervalo_minimo_segundos=60,
            variacao_maxima_segundos=20,
            quarentena_horas=72,
        )
        cls.canal_tg_b = CanalDestino.objects.create(
            nome="Telegram Secundário",
            tipo=TipoCanal.TELEGRAM,
            identificador_externo="@canal_b",
            identidade_remetente="@bot_compartilhado",
            publico=True,
            aceita_mercado_livre=True,
            fuso_horario="America/Sao_Paulo",
            dias_ativos="0,1,2,3,4,5,6",
            janela_inicio=time(8, 0),
            janela_fim=time(22, 0),
            limite_diario=5,
            intervalo_minimo_segundos=60,
            variacao_maxima_segundos=20,
            quarentena_horas=72,
        )
        cls.canal_wa = CanalDestino.objects.create(
            nome="WhatsApp Assistido",
            tipo=TipoCanal.WHATSAPP,
            publico=True,
            aceita_mercado_livre=True,
            janela_inicio=time(8, 0),
            janela_fim=time(22, 0),
        )

    def _preparar_aprovada(
        self,
        *,
        codigo: str,
        canal: CanalDestino,
        instante: datetime,
        preco: str = "49.90",
        anuncio_id: str | None = None,
        variante: str = "padrao",
        agendada_para: datetime | None = None,
    ) -> Publicacao:
        anuncio_efetivo = anuncio_id or f"MLB{codigo}"
        obs, _ = registrar_observacao(
            plataforma=Plataforma.MERCADO_LIVRE,
            anuncio_id=anuncio_efetivo,
            vendedor_id=f"loja-{codigo}",
            variante=variante,
            titulo=f"Produto {codigo}",
            categoria="Casa e cozinha",
            url=f"https://produto.mercadolivre.com.br/{anuncio_efetivo}",
            observado_em=instante,
            preco=Decimal(preco),
            disponivel=True,
            elegivel=True,
        )
        registrar_link_afiliado(
            oferta=obs.oferta,
            conta=self.conta_ml,
            canal=canal,
            url_afiliado=f"https://meli.la/lk{codigo}",
            gerado_em=instante,
        )
        pub, _ = enfileirar_para_curadoria(
            oferta=obs.oferta,
            canal=canal,
            criada_em=instante,
        )
        if agendada_para is not None:
            pub.agendada_para = agendada_para
            pub.save(update_fields=["agendada_para"])
        return aprovar_publicacao(pub, agora=instante)

    def test_janela_fechada_virada_de_dia_alerta_validade_e_agendamento_futuro(self):
        noite = datetime(2026, 12, 1, 23, 0, tzinfo=SP)  # Terça 23:00 (fora de 08:00-22:00)
        pub = self._preparar_aprovada(codigo="101", canal=self.canal_tg_a, instante=noite)

        decisoes = planejar_fila_motor(agora=noite, token_telegram="123:TOK")
        self.assertEqual(len(decisoes), 1)
        dec = decisoes[0]
        self.assertEqual(dec.acao, "retida")
        self.assertEqual(dec.codigo_motivo, "janela_fechada")
        self.assertEqual(dec.horario_previsto, datetime(2026, 12, 2, 8, 0, tzinfo=SP))
        # Coletada às 23h (validade 6h -> vence às 05h, antes das 08h previstas).
        self.assertIn("vencerá", dec.alerta_validade)

        # Dentro da janela, mas agendada para 30 minutos no futuro -> aguarda horário agendado.
        manha = datetime(2026, 12, 2, 9, 0, tzinfo=SP)
        registrar_observacao(
            plataforma=Plataforma.MERCADO_LIVRE,
            anuncio_id=pub.oferta.anuncio_id,
            vendedor_id=pub.oferta.vendedor_id,
            variante=pub.oferta.variante,
            titulo=pub.oferta.titulo,
            categoria=pub.oferta.categoria,
            url=pub.oferta.url,
            observado_em=manha,
            preco=Decimal("49.90"),
            disponivel=True,
            elegivel=True,
        )
        pub.agendada_para = manha + timedelta(minutes=30)
        pub.save(update_fields=["agendada_para"])
        aprovar_publicacao(pub, agora=manha)

        dec_agendada = planejar_fila_motor(agora=manha, token_telegram="123:TOK")[0]
        self.assertEqual(dec_agendada.acao, "retida")
        self.assertEqual(dec_agendada.codigo_motivo, "agendada_futuro")
        self.assertEqual(dec_agendada.horario_previsto, manha + timedelta(minutes=30))

    def test_janela_noturna_cruzando_meia_noite_respeita_turno_do_dia_anterior(self):
        noturno = CanalDestino.objects.create(
            nome="Telegram Madrugada",
            tipo=TipoCanal.TELEGRAM,
            identificador_externo="@madrugada",
            publico=True,
            aceita_mercado_livre=True,
            fuso_horario="America/Sao_Paulo",
            dias_ativos="0,1,2,3,4",  # Segunda a Sexta
            janela_inicio=time(20, 0),
            janela_fim=time(2, 0),
        )
        # Sábado (05/12/2026) às 01:30 pertence ao turno iniciado na Sexta às 20:00 -> ABERTA!
        sabado_0130 = datetime(2026, 12, 5, 1, 30, tzinfo=SP)
        self.assertTrue(avaliar_janela_canal(noturno, sabado_0130).aberta)

        # Sábado às 02:01 -> FECHADA; próxima abertura somente Segunda (07/12) às 20:00!
        sabado_0201 = datetime(2026, 12, 5, 2, 1, tzinfo=SP)
        est_sab = avaliar_janela_canal(noturno, sabado_0201)
        self.assertFalse(est_sab.aberta)
        self.assertEqual(est_sab.proxima_abertura, datetime(2026, 12, 7, 20, 0, tzinfo=SP))

        # Segunda (07/12) às 01:30 pertence ao turno de Domingo (inativo) -> FECHADA até Segunda 20:00!
        segunda_0130 = datetime(2026, 12, 7, 1, 30, tzinfo=SP)
        est_seg_madrugada = avaliar_janela_canal(noturno, segunda_0130)
        self.assertFalse(est_seg_madrugada.aberta)
        self.assertEqual(
            est_seg_madrugada.proxima_abertura, datetime(2026, 12, 7, 20, 0, tzinfo=SP)
        )

        # Segunda às 20:00 -> ABERTA!
        segunda_2000 = datetime(2026, 12, 7, 20, 0, tzinfo=SP)
        self.assertTrue(avaliar_janela_canal(noturno, segunda_2000).aberta)

    def test_limite_diario_bloqueia_excedente_e_renova_no_dia_seguinte(self):
        t0 = datetime(2026, 12, 1, 10, 0, tzinfo=SP)
        p1 = self._preparar_aprovada(codigo="201", canal=self.canal_tg_a, instante=t0 - timedelta(seconds=3))
        p2 = self._preparar_aprovada(codigo="202", canal=self.canal_tg_a, instante=t0 - timedelta(seconds=2))
        p3 = self._preparar_aprovada(codigo="203", canal=self.canal_tg_a, instante=t0 - timedelta(seconds=1))

        seq = iter([1001, 1002, 1003])
        cliente = lambda req, timeout=10: _RespostaTelegramOk(next(seq))

        # Ciclo 1 às 10:00 envia p1; p2 aguarda cadência.
        exec1 = executar_ciclo_motor(
            simular=False, agora=t0, canal_id=self.canal_tg_a.pk, token_telegram="123:TOK", cliente_http=cliente
        )
        self.assertEqual(exec1.enviadas, 1)

        # Ciclo 2 às 10:02 envia p2 (atingindo limite_diario=2); p3 fica retida por limite_diario!
        t1 = t0 + timedelta(minutes=2)
        exec2 = executar_ciclo_motor(
            simular=False, agora=t1, canal_id=self.canal_tg_a.pk, token_telegram="123:TOK", cliente_http=cliente
        )
        self.assertEqual(exec2.enviadas, 1)
        p1.refresh_from_db()
        p2.refresh_from_db()
        p3.refresh_from_db()
        self.assertEqual(p1.estado, EstadoPublicacao.PUBLICADA)
        self.assertEqual(p2.estado, EstadoPublicacao.PUBLICADA)
        self.assertEqual(p3.estado, EstadoPublicacao.APROVADA)

        plano_esgotado = planejar_fila_motor(
            agora=t1 + timedelta(minutes=5), canal_id=self.canal_tg_a.pk, token_telegram="123:TOK"
        )
        self.assertEqual(plano_esgotado[0].codigo_motivo, "limite_diario")
        self.assertEqual(
            plano_esgotado[0].horario_previsto, datetime(2026, 12, 2, 8, 0, tzinfo=SP)
        )

        # Na manhã seguinte (08:05), com conferência renovada, a cota diária zerou e p3 é enviada!
        manha_seguinte = datetime(2026, 12, 2, 8, 5, tzinfo=SP)
        registrar_observacao(
            plataforma=Plataforma.MERCADO_LIVRE,
            anuncio_id=p3.oferta.anuncio_id,
            vendedor_id=p3.oferta.vendedor_id,
            variante=p3.oferta.variante,
            titulo=p3.oferta.titulo,
            categoria=p3.oferta.categoria,
            url=p3.oferta.url,
            observado_em=manha_seguinte,
            preco=Decimal("49.90"),
            disponivel=True,
            elegivel=True,
        )
        exec3 = executar_ciclo_motor(
            simular=False,
            agora=manha_seguinte,
            canal_id=self.canal_tg_a.pk,
            token_telegram="123:TOK",
            cliente_http=cliente,
        )
        self.assertEqual(exec3.enviadas, 1)
        p3.refresh_from_db()
        self.assertEqual(p3.estado, EstadoPublicacao.PUBLICADA)

    def test_cadencia_remetente_compartilhado_e_jitter_deterministico(self):
        t0 = datetime(2026, 12, 1, 14, 0, tzinfo=SP)
        pub_a = self._preparar_aprovada(codigo="301", canal=self.canal_tg_a, instante=t0 - timedelta(seconds=2))
        pub_b = self._preparar_aprovada(codigo="302", canal=self.canal_tg_b, instante=t0 - timedelta(seconds=1))

        chamadas = []

        def cliente(req, timeout=10):
            chamadas.append(json.loads(req.data.decode("utf-8"))["chat_id"])
            return _RespostaTelegramOk(2000 + len(chamadas))

        # No mesmo segundo (14:00:00), apenas o primeiro canal dispara; o segundo aguarda o mesmo bot!
        exec1 = executar_ciclo_motor(
            simular=False, agora=t0, token_telegram="123:TOK", cliente_http=cliente
        )
        self.assertEqual(exec1.enviadas, 1)
        self.assertEqual(chamadas, ["@canal_a"])
        pub_a.refresh_from_db()
        pub_b.refresh_from_db()
        self.assertEqual(pub_a.estado, EstadoPublicacao.PUBLICADA)
        self.assertEqual(pub_b.estado, EstadoPublicacao.APROVADA)

        # Duas consultas de simulação seguidas produzem exatamente o mesmo horário previsto (sem oscilar).
        prev1 = planejar_fila_motor(agora=t0 + timedelta(seconds=10), token_telegram="123:TOK")[0]
        prev2 = planejar_fila_motor(agora=t0 + timedelta(seconds=10), token_telegram="123:TOK")[0]
        self.assertEqual(prev1.codigo_motivo, "cadencia_remetente")
        self.assertEqual(prev1.horario_previsto, prev2.horario_previsto)
        self.assertGreaterEqual(prev1.horario_previsto, t0 + timedelta(seconds=60))
        self.assertLessEqual(prev1.horario_previsto, t0 + timedelta(seconds=80))

        # No exato instante previsto, o segundo canal é liberado e dispara!
        exec2 = executar_ciclo_motor(
            simular=False,
            agora=prev1.horario_previsto,
            token_telegram="123:TOK",
            cliente_http=cliente,
        )
        self.assertEqual(exec2.enviadas, 1)
        self.assertEqual(chamadas, ["@canal_a", "@canal_b"])

    def test_oferta_vencida_ou_link_inativo_volta_revisao_sem_bloquear_proxima_valida(self):
        t_antigo = datetime(2026, 12, 1, 8, 0, tzinfo=SP)
        pub_vencida = self._preparar_aprovada(codigo="401", canal=self.canal_tg_b, instante=t_antigo)

        t_atual = datetime(2026, 12, 1, 15, 0, tzinfo=SP)  # 7h depois -> pub_vencida venceu (>6h)
        pub_inativa = self._preparar_aprovada(codigo="402", canal=self.canal_tg_b, instante=t_atual)
        LinkAfiliado.objects.filter(oferta=pub_inativa.oferta).update(ativo=False)

        pub_valida = self._preparar_aprovada(
            codigo="403", canal=self.canal_tg_b, instante=t_atual + timedelta(seconds=1)
        )

        # Em simulação: as duas primeiras aparecem bloqueadas e a terceira já aparece pronta_agora!
        sim = executar_ciclo_motor(
            simular=True, agora=t_atual + timedelta(minutes=1), canal_id=self.canal_tg_b.pk, token_telegram="123:TOK"
        )
        self.assertEqual(sim.devolvidas_revisao, 2)
        self.assertEqual(sim.prontas_agora, 1)
        pub_vencida.refresh_from_db()
        self.assertEqual(pub_vencida.estado, EstadoPublicacao.APROVADA)  # Simulação não muta publicação!

        # Em execução: devolve as duas inválidas para EM_REVISAO e envia a terceira imediatamente!
        real = executar_ciclo_motor(
            simular=False,
            agora=t_atual + timedelta(minutes=1),
            canal_id=self.canal_tg_b.pk,
            token_telegram="123:TOK",
            cliente_http=lambda req, timeout=10: _RespostaTelegramOk(3301),
        )
        self.assertEqual(real.devolvidas_revisao, 2)
        self.assertEqual(real.enviadas, 1)
        pub_vencida.refresh_from_db()
        pub_inativa.refresh_from_db()
        pub_valida.refresh_from_db()
        self.assertEqual(pub_vencida.estado, EstadoPublicacao.EM_REVISAO)
        self.assertEqual(pub_inativa.estado, EstadoPublicacao.EM_REVISAO)
        self.assertEqual(pub_valida.estado, EstadoPublicacao.PUBLICADA)

    def test_quarentena_configuravel_por_canal_e_escopo_anuncio(self):
        canal_anuncio = CanalDestino.objects.create(
            nome="Grupo Anúncio Único",
            tipo=TipoCanal.WHATSAPP,
            publico=True,
            aceita_mercado_livre=True,
            quarentena_horas=24,
            escopo_quarentena=EscopoQuarentena.ANUNCIO,
        )
        t0 = datetime(2026, 12, 1, 10, 0, tzinfo=SP)
        pub_110v = self._preparar_aprovada(
            codigo="501",
            anuncio_id="MLB999888",
            variante="110V",
            canal=canal_anuncio,
            instante=t0,
            preco="100.00",
        )
        publicar_manualmente(pub_110v, agora=t0 + timedelta(minutes=5))

        # 12h depois (< 24h), outra variante (220V) do MESMO anúncio sem queda de 10% é bloqueada!
        t_12h = t0 + timedelta(hours=12)
        obs_220v, _ = registrar_observacao(
            plataforma=Plataforma.MERCADO_LIVRE,
            anuncio_id="MLB999888",
            vendedor_id="loja-501",
            variante="220V",
            titulo="Chaleira Elétrica",
            categoria="Casa e cozinha",
            url="https://produto.mercadolivre.com.br/MLB999888",
            observado_em=t_12h,
            preco=Decimal("95.00"),
            disponivel=True,
            elegivel=True,
        )
        registrar_link_afiliado(
            oferta=obs_220v.oferta,
            conta=self.conta_ml,
            canal=canal_anuncio,
            url_afiliado="https://meli.la/lk502",
            gerado_em=t_12h,
        )
        pub_220v, _ = enfileirar_para_curadoria(
            oferta=obs_220v.oferta, canal=canal_anuncio, criada_em=t_12h
        )
        with self.assertRaisesRegex(ValidationError, "24h"):
            aprovar_publicacao(pub_220v, agora=t_12h + timedelta(minutes=5))

        # Após 25h (> 24h configuradas no canal, menor que as 72h antigas), libera normalmente!
        t_25h = t0 + timedelta(hours=25)
        registrar_observacao(
            plataforma=Plataforma.MERCADO_LIVRE,
            anuncio_id="MLB999888",
            vendedor_id="loja-501",
            variante="220V",
            titulo="Chaleira Elétrica",
            categoria="Casa e cozinha",
            url="https://produto.mercadolivre.com.br/MLB999888",
            observado_em=t_25h,
            preco=Decimal("95.00"),
            disponivel=True,
            elegivel=True,
        )
        aprovada_25h = aprovar_publicacao(pub_220v, agora=t_25h + timedelta(minutes=5))
        self.assertEqual(aprovada_25h.estado, EstadoPublicacao.APROVADA)

    def test_pausa_global_pausa_canal_whatsapp_manual_cli_e_painel(self):
        t0 = datetime(2026, 12, 1, 11, 0, tzinfo=SP)
        self._preparar_aprovada(codigo="601", canal=self.canal_tg_a, instante=t0)
        self._preparar_aprovada(codigo="602", canal=self.canal_wa, instante=t0)

        # Pausa global retém todos os canais.
        cfg = ConfiguracaoMotor.obter()
        cfg.pausa_global = True
        cfg.motivo_pausa = "Manutenção de teste"
        cfg.save()
        plano_pausado = planejar_fila_motor(agora=t0, token_telegram="123:TOK")
        self.assertTrue(all(d.codigo_motivo == "pausa_global" for d in plano_pausado))

        cfg.pausa_global = False
        cfg.save()
        self.canal_tg_a.pausado = True
        self.canal_tg_a.save(update_fields=["pausado"])
        mapa = {d.canal_id: d for d in planejar_fila_motor(agora=t0, token_telegram="123:TOK")}
        self.assertEqual(mapa[self.canal_tg_a.pk].codigo_motivo, "canal_pausado")
        self.assertEqual(mapa[self.canal_wa.pk].codigo_motivo, "canal_manual")

        # Comando CLI exige flag explícita e aceita --simular --uma-vez --agora.
        with self.assertRaises(CommandError):
            call_command("rodar_motor", "--uma-vez")

        saida = io.StringIO()
        call_command(
            "rodar_motor",
            "--simular",
            "--uma-vez",
            "--agora",
            "2026-12-01T11:05:00-03:00",
            stdout=saida,
        )
        self.assertIn("Simulação do motor", saida.getvalue())

        # Botão do painel exige permissão add_execucaomotor e gera registro auditável.
        sem_perm = get_user_model().objects.create_user(username="leitor_motor", password="x", is_staff=True)
        self.client.force_login(sem_perm)
        url_simular = reverse("admin:catalogo_execucaomotor_simular")
        self.assertEqual(self.client.post(url_simular).status_code, 403)

        sem_perm.user_permissions.add(
            Permission.objects.get(codename="view_execucaomotor"),
            Permission.objects.get(codename="add_execucaomotor"),
        )
        sem_perm = get_user_model().objects.get(pk=sem_perm.pk)
        self.client.force_login(sem_perm)
        resp = self.client.post(url_simular, follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Decisões por publicação neste ciclo")

    def test_concorrencia_entre_dois_ciclos_e_reinicio_apos_queda_nao_duplicam(self):
        t0 = datetime(2026, 12, 1, 16, 0, tzinfo=SP)
        pub = self._preparar_aprovada(codigo="701", canal=self.canal_tg_b, instante=t0)

        disparos_rede = 0

        def cliente_com_ciclo_concorrente(req, timeout=10):
            nonlocal disparos_rede
            disparos_rede += 1
            # Enquanto o primeiro ciclo está na rede (após gravar reserva durável), um segundo ciclo roda!
            paralelo = executar_ciclo_motor(
                simular=False,
                agora=t0,
                canal_id=self.canal_tg_b.pk,
                token_telegram="123:TOK",
                cliente_http=lambda r, timeout=10: _RespostaTelegramOk(9999),
            )
            self.assertEqual(paralelo.enviadas, 0)
            return _RespostaTelegramOk(7701)

        principal = executar_ciclo_motor(
            simular=False,
            agora=t0,
            canal_id=self.canal_tg_b.pk,
            token_telegram="123:TOK",
            cliente_http=cliente_com_ciclo_concorrente,
        )
        self.assertEqual(principal.enviadas, 1)
        self.assertEqual(disparos_rede, 1)
        pub.refresh_from_db()
        self.assertEqual(pub.id_mensagem_externa, "7701")

        # Se uma segunda oferta sofrer timeout (ENVIO_INCERTO), após reiniciar o motor não a reenvia nem fura cadência!
        t1 = t0 + timedelta(minutes=5)
        pub_incerta = self._preparar_aprovada(codigo="702", canal=self.canal_tg_b, instante=t1 - timedelta(seconds=2))
        pub_seguinte = self._preparar_aprovada(
            codigo="703", canal=self.canal_tg_b, instante=t1 - timedelta(seconds=1)
        )

        def cliente_timeout(req, timeout=10):
            raise TimeoutError("Sem resposta do Telegram")

        ciclo_falha = executar_ciclo_motor(
            simular=False,
            agora=t1,
            canal_id=self.canal_tg_b.pk,
            token_telegram="123:TOK",
            cliente_http=cliente_timeout,
        )
        self.assertEqual(ciclo_falha.erros, 1)
        pub_incerta.refresh_from_db()
        self.assertEqual(pub_incerta.estado, EstadoPublicacao.ENVIO_INCERTO)

        # 10s após o timeout, o motor reinicia: pub_incerta não entra na fila e pub_seguinte respeita cadência!
        apos_reinicio = executar_ciclo_motor(
            simular=False,
            agora=t1 + timedelta(seconds=10),
            canal_id=self.canal_tg_b.pk,
            token_telegram="123:TOK",
            cliente_http=lambda r, timeout=10: _RespostaTelegramOk(7703),
        )
        self.assertEqual(apos_reinicio.enviadas, 0)
        self.assertEqual(apos_reinicio.retidas, 1)
        pub_seguinte.refresh_from_db()
        self.assertEqual(pub_seguinte.estado, EstadoPublicacao.APROVADA)

    def test_piso_minimo_60_segundos_e_bloqueio_estrito_de_repeticao_sem_queda(self):
        # 1. Intervalo abaixo de 60 segundos é recusado para proteger 1 msg/min por número.
        canal_invalido = CanalDestino(
            nome="Canal Rápido Demais",
            tipo=TipoCanal.TELEGRAM,
            publico=True,
            aceita_mercado_livre=True,
            intervalo_minimo_segundos=10,
        )
        with self.assertRaises(ValidationError):
            canal_invalido.full_clean()

        # 2. Com permitir_republicacao_queda=False e escopo_quarentena=ANUNCIO, nem queda >= 10% fura as 24h!
        canal_estrito = CanalDestino.objects.create(
            nome="Grupo Estrito 24h",
            tipo=TipoCanal.WHATSAPP,
            publico=True,
            aceita_mercado_livre=True,
            quarentena_horas=24,
            escopo_quarentena=EscopoQuarentena.ANUNCIO,
            permitir_republicacao_queda=False,
        )
        t0 = datetime(2026, 12, 1, 10, 0, tzinfo=SP)
        pub_inicial = self._preparar_aprovada(
            codigo="801",
            anuncio_id="MLB888000",
            variante="Preto",
            canal=canal_estrito,
            instante=t0,
            preco="100.00",
        )
        publicar_manualmente(pub_inicial, agora=t0 + timedelta(minutes=5))

        # 6h depois, o mesmo anúncio cai 30% (para R$ 69,90) em outra cor -> permanece bloqueado nas 24h!
        t_6h = t0 + timedelta(hours=6)
        obs_queda, _ = registrar_observacao(
            plataforma=Plataforma.MERCADO_LIVRE,
            anuncio_id="MLB888000",
            vendedor_id="loja-801",
            variante="Branco",
            titulo="Fone Bluetooth",
            categoria="Casa e cozinha",
            url="https://produto.mercadolivre.com.br/MLB888000",
            observado_em=t_6h,
            preco=Decimal("69.90"),
            disponivel=True,
            elegivel=True,
        )
        registrar_link_afiliado(
            oferta=obs_queda.oferta,
            conta=self.conta_ml,
            canal=canal_estrito,
            url_afiliado="https://meli.la/lk802",
            gerado_em=t_6h,
        )
        pub_queda, _ = enfileirar_para_curadoria(
            oferta=obs_queda.oferta, canal=canal_estrito, criada_em=t_6h
        )
        with self.assertRaisesRegex(ValidationError, "desativada no canal"):
            aprovar_publicacao(pub_queda, agora=t_6h + timedelta(minutes=2))

    def test_fila_vazia_abastecida_sozinha_por_busca_multi_grupo_em_dois_dias(self):
        # Começa com fila de Publicacao 100% vazia, mas 1 busca salva ligada aos 2 grupos do mesmo bot.
        self.assertEqual(Publicacao.objects.count(), 0)
        busca = BuscaSalva.objects.create(
            nome="Cozinha Automática Multi-Grupo",
            plataforma=Plataforma.MERCADO_LIVRE,
            categoria="Casa e cozinha",
            preco_maximo=Decimal("100.00"),
            apenas_disponiveis=True,
            apenas_elegiveis=True,
            canal_destino=self.canal_tg_a,
            abastecer_fila=True,
            auto_aprovar=True,
        )
        busca.canais_extras.add(self.canal_tg_b)

        dia1 = datetime(2026, 12, 1, 9, 0, tzinfo=SP)
        obs_d1, _ = registrar_observacao(
            plataforma=Plataforma.MERCADO_LIVRE,
            anuncio_id="MLB910001",
            vendedor_id="loja-auto",
            variante="padrao",
            titulo="Balança Digital",
            categoria="Casa e cozinha",
            url="https://produto.mercadolivre.com.br/MLB910001",
            observado_em=dia1 - timedelta(minutes=5),
            preco=Decimal("39.90"),
            disponivel=True,
            elegivel=True,
        )
        registrar_link_afiliado(
            oferta=obs_d1.oferta,
            conta=self.conta_ml,
            canal=self.canal_tg_a,
            url_afiliado="https://meli.la/autoD1A",
            gerado_em=dia1 - timedelta(minutes=5),
        )
        registrar_link_afiliado(
            oferta=obs_d1.oferta,
            conta=self.conta_ml,
            canal=self.canal_tg_b,
            url_afiliado="https://meli.la/autoD1B",
            gerado_em=dia1 - timedelta(minutes=5),
        )

        # 1. Simulação sobre fila vazia: projeta 2 abastecimentos (1 pronta agora + 1 aguardando >=60s do remetente) sem gravar!
        sim = executar_ciclo_motor(simular=True, agora=dia1, token_telegram="123:TOK")
        self.assertEqual(sim.abastecidas, 2)
        self.assertEqual(sim.avaliadas, 2)
        self.assertEqual(sim.prontas_agora, 1)
        self.assertEqual(sim.retidas, 1)
        self.assertEqual(Publicacao.objects.count(), 0)

        # 2. Dia 1 real: 1º ciclo abastece os 2 grupos e envia no Grupo A; 2º ciclo (90s depois) envia no Grupo B!
        entregas = []
        cliente = lambda req, timeout=10: (
            entregas.append(json.loads(req.data.decode("utf-8"))["chat_id"])
            or _RespostaTelegramOk(9000 + len(entregas))
        )
        c1 = executar_ciclo_motor(
            simular=False, agora=dia1, token_telegram="123:TOK", cliente_http=cliente
        )
        self.assertEqual(c1.abastecidas, 2)
        self.assertEqual(c1.enviadas, 1)
        self.assertEqual(c1.retidas, 1)

        c2 = executar_ciclo_motor(
            simular=False,
            agora=dia1 + timedelta(seconds=90),
            token_telegram="123:TOK",
            cliente_http=cliente,
        )
        self.assertEqual(c2.abastecidas, 0)  # Não duplica a oferta já publicada hoje!
        self.assertEqual(c2.enviadas, 1)
        self.assertEqual(entregas, ["@canal_a", "@canal_b"])

        # 3. Dia 2 real: nova oferta coletada entra e sai sozinha nos dois grupos sem aprovação manual!
        dia2 = datetime(2026, 12, 2, 9, 0, tzinfo=SP)
        obs_d2, _ = registrar_observacao(
            plataforma=Plataforma.MERCADO_LIVRE,
            anuncio_id="MLB910002",
            vendedor_id="loja-auto",
            variante="padrao",
            titulo="Jarra Térmica",
            categoria="Casa e cozinha",
            url="https://produto.mercadolivre.com.br/MLB910002",
            observado_em=dia2 - timedelta(minutes=5),
            preco=Decimal("59.90"),
            disponivel=True,
            elegivel=True,
        )
        registrar_link_afiliado(
            oferta=obs_d2.oferta,
            conta=self.conta_ml,
            canal=self.canal_tg_a,
            url_afiliado="https://meli.la/autoD2A",
            gerado_em=dia2 - timedelta(minutes=5),
        )
        registrar_link_afiliado(
            oferta=obs_d2.oferta,
            conta=self.conta_ml,
            canal=self.canal_tg_b,
            url_afiliado="https://meli.la/autoD2B",
            gerado_em=dia2 - timedelta(minutes=5),
        )
        d2_c1 = executar_ciclo_motor(
            simular=False, agora=dia2, token_telegram="123:TOK", cliente_http=cliente
        )
        d2_c2 = executar_ciclo_motor(
            simular=False,
            agora=dia2 + timedelta(seconds=90),
            token_telegram="123:TOK",
            cliente_http=cliente,
        )
        self.assertEqual(d2_c1.abastecidas, 2)
        self.assertEqual(d2_c1.enviadas + d2_c2.enviadas, 2)
        self.assertEqual(len(entregas), 4)
