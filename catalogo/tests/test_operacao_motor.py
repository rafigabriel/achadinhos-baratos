from datetime import timedelta
from io import StringIO
import os
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from catalogo.captura import capturar_oferta_1clique
from catalogo.conectores.shopee import ErroShopee
from catalogo.models import BuscaSalva, CanalDestino, ConfiguracaoMotor, ExecucaoMotor, Publicacao
from catalogo.motor import coletar_fontes_automaticas_do_motor, executar_ciclo_motor
from catalogo.operacao import espera_falhas, limpar_detalhes
from catalogo.servico_motor import _manter_sinal, registrar_servico
from catalogo.whatsapp import ErroWhatsApp, ErroWhatsAppIncerto


@override_settings(ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS=60)
class OperacaoMotorTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create(username="operadora", is_staff=True))
        self.enterContext(patch("catalogo.views_hub._status_rapido_whatsapp", return_value={"connected": True}))
        self.enterContext(patch.dict(os.environ, {"ACHADINHOS_MOTOR_MODO": "externo"}))
        self.agora = timezone.now().replace(minute=0, second=0, microsecond=0)
        self.grupo = CanalDestino.objects.create(
            nome="Grupo teste", tipo="whatsapp", aceita_shopee=True, operar_24h=True,
            identificador_externo="12345@g.us", envio_automatico_whatsapp=True, enviar_foto=False,
        )

    def oferta(self, numero):
        resultado = capturar_oferta_1clique({
            "url": f"https://shopee.com.br/product/99/{numero}", "titulo": f"Chaleira {numero}",
            "preco": "100,00", "url_afiliado": f"https://s.shopee.com.br/test{numero}",
            "canais_ids": [self.grupo.pk], "aprovar_direto": True,
        }, agora=self.agora)
        return Publicacao.objects.get(pk=resultado.publicacoes[0].publicacao_id)

    def ciclo(self):
        return executar_ciclo_motor(simular=False, agora=self.agora, continuo=True)

    def comando(self, ciclos):
        call_command("rodar_motor", "--executar", "--ciclos", str(ciclos), stdout=StringIO(), stderr=StringIO())

    @patch("catalogo.motor.despachar_oferta")
    def test_piloto_48h_sem_repetir_incerto_ou_enviar_vencida(self, enviar):
        inicio = self.agora
        enviar.side_effect = [ErroWhatsApp("recusada"), ("ok1", False), ErroWhatsAppIncerto("timeout"), ("ok2", False)]
        primeira = self.oferta(101)
        with registrar_servico(servico_hub=None, continuo=True, simular=False):
            self.assertEqual(self.ciclo().erros, 1)
            self.agora += timedelta(seconds=30)
            self.assertEqual(self.ciclo().decisoes[0]["codigo_motivo"], "aguardando_transporte")
            self.assertEqual(enviar.call_count, 1)
        with registrar_servico(servico_hub=None, continuo=True, simular=False):
            self.agora += timedelta(seconds=30)
            self.assertEqual(self.ciclo().enviadas, 1)
            self.grupo.refresh_from_db()
            self.assertEqual(self.grupo.recusas_envio, 0)
            for hora in range(1, 49):
                self.agora = inicio + timedelta(hours=hora)
                if hora == 1:
                    incerta = self.oferta(102)
                if hora == 2:
                    vencida = self.oferta(103)
                    Publicacao.objects.filter(pk=vencida.pk).update(agendada_para=inicio + timedelta(hours=6))
                if hora == 47:
                    ultima = self.oferta(104)
                self.ciclo()
        for pub, estado in [(primeira, "publicada"), (incerta, "envio_incerto"),
                            (vencida, "em_revisao"), (ultima, "publicada")]:
            pub.refresh_from_db()
            self.assertEqual(pub.estado, estado)
        self.assertEqual(enviar.call_count, 4)
        self.assertEqual([c.kwargs["texto"] for c in enviar.call_args_list],
                         [p.texto_mensagem for p in (primeira, primeira, incerta, ultima)])

    @patch("catalogo.motor.executar_coleta_shopee")
    def test_falha_isolada_respeita_prazo_e_solicitacao_explicita(self, coleta):
        busca = BuscaSalva.objects.create(
            nome="Cozinha", termo="Chaleira", plataforma="shopee", canal_destino=self.grupo,
            coletar_shopee_automaticamente=True, abastecer_fila=True,
            ultima_coleta_remota_em=self.agora - timedelta(days=1),
        )
        anterior = busca.ultima_coleta_remota_em
        coleta.side_effect = [ErroShopee("segredo"), ErroShopee("segredo"), Mock(novas=2)]
        for segundos in (0, 30, 60):
            coletar_fontes_automaticas_do_motor(agora=self.agora + timedelta(seconds=segundos), transporte_shopee=Mock())
        busca.refresh_from_db()
        self.assertEqual(coleta.call_count, 2)
        self.assertEqual(busca.ultima_coleta_remota_em, anterior)
        self.assertEqual(busca.retomar_coleta_em, self.agora + timedelta(minutes=3))
        self.assertContains(self.client.get(reverse("hub_automacao")), "2 falha(s) de coleta")
        pedido = self.agora + timedelta(seconds=80)
        BuscaSalva.objects.filter(pk=busca.pk).update(coleta_solicitada_em=pedido)
        coletar_fontes_automaticas_do_motor(agora=pedido, busca_id=busca.pk, solicitacao=pedido, transporte_shopee=Mock())
        busca.refresh_from_db()
        self.assertEqual(busca.ultima_coleta_remota_em, pedido)
        self.assertIsNone(busca.retomar_coleta_em)
        self.assertEqual(busca.falhas_coleta, 0)
        self.assertEqual(espera_falhas(1000), timedelta(minutes=30))

    def test_coleta_falha_nao_se_perde_em_ciclo_ocioso(self):
        BuscaSalva.objects.create(
            nome="Cozinha", termo="Chaleira", plataforma="shopee", canal_destino=self.grupo,
            coletar_shopee_automaticamente=True, abastecer_fila=True,
        )
        with patch("catalogo.motor.obter_credenciais_shopee", return_value=("", "")):
            ciclo = self.ciclo()
            self.ciclo()
        ciclo.refresh_from_db()
        self.assertEqual((ciclo.coletas, ciclo.falhas_coleta, ciclo.ciclos), (1, 1, 1))
        self.assertEqual(ExecucaoMotor.objects.count(), 2)

    def test_reinicio_respeita_espera_e_sinaliza_recuperacao(self):
        cfg = ConfiguracaoMotor.obter()
        cfg.falhas_motor = 1
        cfg.retomar_motor_em = self.agora + timedelta(seconds=50)
        cfg.save()

        def esperar(segundos):
            self.assertEqual(segundos, 50)
            self.assertContains(self.client.get(reverse("hub_dashboard")), "Motor em recuperação")
            with self.assertRaises(CommandError):
                call_command("saude_motor", stdout=StringIO())
            self.agora += timedelta(seconds=segundos)

        with patch("django.utils.timezone.now", side_effect=lambda: self.agora), patch(
            "catalogo.management.commands.rodar_motor.time.sleep", side_effect=esperar
        ) as pausa:
            self.comando(1)
        pausa.assert_called_once()
        self.assertIsNone(ConfiguracaoMotor.obter().retomar_motor_em)

    @override_settings(ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS=120)
    @patch("catalogo.motor.despachar_oferta", side_effect=ErroWhatsApp("recusa"))
    def test_recusas_persistentes_por_grupo(self, enviar):
        self.oferta(156)
        for minutos in (1, 2, 4, 8, 16, 30, 30):
            self.assertEqual(self.ciclo().erros, 1)
            self.grupo.refresh_from_db()
            self.assertEqual(self.grupo.retomar_envio_em, self.agora + timedelta(minutes=minutos))
            self.assertEqual(self.ciclo().retidas, 1)
            self.agora += timedelta(minutes=minutos)
        self.assertEqual(enviar.call_count, 7)

    def test_comando_retorna_apos_falhas_e_identifica_interrupcao(self):
        interrupcao = ExecucaoMotor.objects.create(modo="execucao", estado="em_andamento")
        atrasos = []

        def avancar(segundos):
            self.assertEqual(ConfiguracaoMotor.obter().retomar_motor_em, self.agora + timedelta(seconds=segundos))
            self.agora += timedelta(seconds=segundos)
            atrasos.append(segundos)

        with patch("django.utils.timezone.now", side_effect=lambda: self.agora), patch(
            "catalogo.management.commands.rodar_motor.time.sleep", side_effect=avancar
        ), patch("catalogo.motor.abastecer_fila_pelas_buscas", side_effect=[RuntimeError("segredo"), OSError(), 0]):
            self.comando(3)
        self.assertEqual(atrasos, [60, 120])
        self.assertEqual(ConfiguracaoMotor.obter().falhas_motor, 0)
        interrupcao.refresh_from_db()
        self.assertEqual(interrupcao.estado, "falha")
        self.assertEqual(ExecucaoMotor.objects.filter(estado="falha").count(), 3)
        self.assertFalse(ExecucaoMotor.objects.filter(resumo_erro__contains="segredo").exists())

    def test_sinal_durante_ciclo_longo_para_ao_perder_dono(self):
        parar = Mock()
        parar.wait.side_effect = [False, False, True]
        with patch("catalogo.servico_motor.connection") as banco, patch(
            "catalogo.servico_motor.sinalizar_servico", side_effect=[True, False]
        ) as sinal:
            _manter_sinal("origem", parar)
        self.assertEqual(sinal.call_count, 2)
        sinal.assert_called_with("origem", iniciado_pelo_hub=False)
        banco.close.assert_called_once()

    def test_compactacao_retencao_e_historico(self):
        with patch("django.utils.timezone.now", side_effect=lambda: self.agora):
            self.ciclo()
            self.agora += timedelta(seconds=20)
            self.assertEqual(self.ciclo().ciclos, 2)
            self.agora += timedelta(hours=1)
            self.assertEqual(self.ciclo().ciclos, 1)
        self.assertEqual(ExecucaoMotor.objects.count(), 2)
        ciclo = ExecucaoMotor.objects.create(
            modo="execucao", estado="concluida", avaliadas=1, retidas=1, concluida_em=self.agora,
            decisoes=[dict(publicacao_id=15, acao="retida", codigo_motivo="janela_fechada",
                           canal_nome="Teste", detalhe="segredo")],
        )
        pagina = self.client.get(reverse("hub_historico"), {"ciclo": ciclo.pk})
        self.assertContains(pagina, "janela fechada")
        self.assertNotContains(pagina, "segredo")
        self.assertEqual(limpar_detalhes(self.agora + timedelta(days=30)), 0)
        self.assertEqual(limpar_detalhes(self.agora + timedelta(days=31)), 1)
        ciclo.refresh_from_db()
        self.assertEqual((ciclo.retidas, ciclo.decisoes), (1, []))
        self.client.logout()
        self.assertEqual(self.client.get(reverse("hub_historico")).status_code, 302)

    def test_fila_grande_paginada_com_filtros_e_leitura_em_lote(self):
        pub = self.oferta(140)
        Publicacao.objects.bulk_create([
            Publicacao(canal=self.grupo, oferta=pub.oferta, estado="publicada", preco_referencia=100,
                       publicada_em=self.agora) for _ in range(1001)
        ])
        parametros = {"aba": "publicada", "canal": self.grupo.pk, "plataforma": "shopee", "pagina": 2}
        with CaptureQueriesContext(connection) as consultas:
            pagina = self.client.get(reverse("hub_fila"), parametros)
        self.assertContains(pagina, "41–80 de 1001")
        self.assertContains(pagina, "plataforma=shopee&amp;pagina=3")
        self.assertLess(len(consultas), 30)
        qs = Publicacao.objects.filter(estado="publicada", canal=self.grupo).order_by("-publicada_em", "-pk")
        self.assertEqual(pagina.context["itens_fila"][0]["pub"], qs[40])
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("ANALYZE catalogo_publicacao")
                cursor.execute("ANALYZE catalogo_oferta")
        plano = qs.filter(oferta__plataforma="shopee").select_related(
            "oferta", "canal", "busca_origem", "link_afiliado", "cupom",
        )[40:80].explain()
        self.assertTrue(plano)
        parametros["pagina"] = 999
        self.assertContains(self.client.get(reverse("hub_fila"), parametros), "1001–1001 de 1001")

    @patch("catalogo.motor.despachar_oferta")
    def test_compartilhar_nao_confirma_e_duvida_exige_conciliacao(self, enviar):
        self.agora = timezone.now()
        self.grupo.envio_automatico_whatsapp = False
        self.grupo.save()
        pub = self.oferta(155)
        self.assertContains(self.client.get(reverse("hub_fila")), "Não sei se chegou")
        resposta = self.client.post(reverse("hub_api_salvar_texto_pub", args=[pub.pk]),
                                    {"acao": "copiar", "texto_mensagem": pub.texto_mensagem},
                                    content_type="application/json")
        self.assertEqual(resposta.json()["texto_mensagem"], pub.texto_mensagem)
        pub.refresh_from_db()
        self.assertEqual(pub.estado, "aprovada")
        for acao in ("duvida_manual", "confirmar_manual"):
            self.client.post(reverse("hub_acao_post"), {"acao": acao, "pub_id": pub.pk})
        self.ciclo()
        pub.refresh_from_db()
        self.assertEqual(pub.estado, "envio_incerto")
        with patch("django.utils.timezone.now", return_value=self.agora + timedelta(minutes=3)):
            self.client.post(reverse("hub_acao_post"), {"acao": "confirmar_incerto", "pub_id": pub.pk})
        pub.refresh_from_db()
        self.assertEqual(pub.estado, "publicada")
        enviar.assert_not_called()
