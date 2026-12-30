"""Contratos locais do processo independente e dos dois provedores, sem rede."""
from io import BytesIO, StringIO
import json
import os
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command, CommandError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from catalogo import whatsapp
from catalogo.automacao_hub import ativar_automacao_hub, pausar_automacao_hub
from catalogo.captura import capturar_oferta_1clique
from catalogo.models import BuscaSalva, CanalDestino, ConfiguracaoMotor, ExecucaoMotor, Publicacao
from catalogo.motor import executar_ciclo_motor, planejar_fila_motor
from catalogo.servico_motor import exclusividade_motor, registrar_servico


EVOLUTION = {
    "ACHADINHOS_WHATSAPP_PROVEDOR": "evolution",
    "ACHADINHOS_EVOLUTION_URL": "https://evolution.example/v2/",
    "ACHADINHOS_EVOLUTION_INSTANCIA": "loja-01",
    "ACHADINHOS_EVOLUTION_API_KEY": "credencial-ficticia",
    "ACHADINHOS_WHATSAPP_TOKEN": "outra-credencial",
    "ACHADINHOS_EVOLUTION_NUMERO": "",
}
JID = "120363000111222@g.us"
EXTERNO = {"ACHADINHOS_MOTOR_MODO": "externo"}


def resposta(obj):
    return BytesIO(json.dumps(obj).encode())


@patch.dict(os.environ, EVOLUTION)
class ProvedorTests(SimpleTestCase):
    def test_texto_e_foto_aceitos_com_credencial_exclusiva(self):
        for foto in (False, True):
            http = Mock(return_value=resposta({"key": {"id": "EVO-1", "fromMe": True, "remoteJid": JID}}))
            if foto:
                identificador = whatsapp.enviar_foto_whatsapp(jid=JID, foto_bytes=b"abc", legenda="Oferta", cliente_http=http)
            else:
                identificador = whatsapp.enviar_mensagem_whatsapp(jid=JID, texto="Oferta", cliente_http=http)
            self.assertEqual(identificador, "EVO-1")
            http.assert_called_once()
            req = http.call_args.args[0]
            rota = "sendMedia" if foto else "sendText"
            self.assertEqual(req.full_url, f"https://evolution.example/v2/message/{rota}/loja-01")
            self.assertEqual(req.get_method(), "POST")
            self.assertEqual(req.get_header("Apikey"), "credencial-ficticia")
            self.assertNotIn("outra-credencial", str(req.headers))
            carga = json.loads(req.data)
            self.assertEqual(carga["number"], JID)
            if foto:
                self.assertEqual((carga["mediatype"], carga["media"], carga["caption"]), ("image", "YWJj", "Oferta"))
            else:
                self.assertEqual(carga["text"], "Oferta")

    def test_edicao_e_logout_preservam_instancia(self):
        http = Mock(side_effect=[resposta({"status": "SUCCESS"}), resposta({"status": "SUCCESS"})])
        whatsapp.editar_mensagem_whatsapp(jid=JID, message_id="id1", texto="Encerrada", cliente_http=http)
        whatsapp.desconectar_whatsapp(cliente_http=http)
        editar, sair = [chamada.args[0] for chamada in http.call_args_list]
        self.assertTrue(editar.full_url.endswith("/chat/updateMessage/loja-01"))
        self.assertEqual(json.loads(editar.data)["key"], {"fromMe": True, "id": "id1", "remoteJid": JID})
        self.assertTrue(sair.full_url.endswith("/instance/logout/loja-01"))
        self.assertEqual(sair.get_method(), "DELETE")

    def test_grupos_filtrados_sem_participantes(self):
        http = Mock(return_value=resposta([
            {"id": JID, "subject": "Grupo A", "announce": False, "participants": [{"id": "privado"}]},
            {"id": "123-99@g.us", "subject": "Grupo B", "announce": True},
            {"id": "123@s.whatsapp.net"}, {"id": "222@g.us", "isCommunity": True},
        ]))
        grupos = whatsapp.listar_grupos_whatsapp(cliente_http=http)
        self.assertEqual(grupos, [
            {"jid": JID, "nome": "Grupo A", "pode_publicar": True},
            {"jid": "123-99@g.us", "nome": "Grupo B", "pode_publicar": False},
        ])
        self.assertTrue(http.call_args.args[0].full_url.endswith("/group/fetchAllGroups/loja-01?getParticipants=false"))

    @patch.dict(os.environ, {"ACHADINHOS_EVOLUTION_NUMERO": "5511999990000"})
    def test_grupo_restrito_exige_admin_e_descarta_participantes(self):
        http = Mock(return_value=resposta([
            {"id": JID, "announce": True, "participants": [
                {"id": "100@lid", "phoneNumber": "5511999990000@s.whatsapp.net", "admin": "admin"},
            ]},
            {"id": "222@g.us", "announce": True, "participants": [
                {"id": "5511999990000@lid", "admin": "admin"},
            ]},
        ]))
        grupos = whatsapp.listar_grupos_whatsapp(cliente_http=http)
        self.assertTrue(http.call_args.args[0].full_url.endswith("getParticipants=true"))
        self.assertEqual({g["jid"]: g["pode_publicar"] for g in grupos}, {JID: True, "222@g.us": False})
        self.assertNotIn("5511999990000", str(grupos))

    def test_erros_de_configuracao_nao_usam_ponte_nem_vazam_chave(self):
        for campo, valor in (
            ("ACHADINHOS_WHATSAPP_PROVEDOR", "errado"), ("ACHADINHOS_EVOLUTION_API_KEY", ""),
            ("ACHADINHOS_EVOLUTION_URL", "http://evolution.example"),
            ("ACHADINHOS_EVOLUTION_URL", "https://usuario:senha@evolution.example"),
            ("ACHADINHOS_EVOLUTION_INSTANCIA", "../outra"),
        ):
            with self.subTest(campo=campo), patch.dict(os.environ, {campo: valor}):
                http = Mock()
                status = whatsapp.obter_status_whatsapp(cliente_http=http)
                self.assertFalse(status["connected"])
                self.assertTrue(status["last_error"])
                self.assertNotIn("credencial-ficticia", str(status))
                self.assertFalse(whatsapp.garantir_bridge_whatsapp_local())
                with self.assertRaises(whatsapp.ErroWhatsAppDefinitivo):
                    whatsapp.enviar_mensagem_whatsapp(jid=JID, texto="Teste", cliente_http=http)
                http.assert_not_called()

    def test_nao_envia_para_contato_individual(self):
        http = Mock()
        with self.assertRaises(whatsapp.ErroWhatsAppDefinitivo):
            whatsapp.enviar_mensagem_whatsapp(jid="123@s.whatsapp.net", texto="Teste", cliente_http=http)
        http.assert_not_called()

    def test_timeout_id_ausente_ou_grupo_diferente_exigem_conciliacao(self):
        for resultado in (TimeoutError(), BytesIO(b"{"), resposta({}), resposta({"key": {"id": 0}}),
                          resposta({"key": {"id": "1", "remoteJid": "432@g.us"}})):
            http = Mock(side_effect=[resultado])
            with self.assertRaises(whatsapp.ErroWhatsAppIncerto):
                whatsapp.enviar_mensagem_whatsapp(jid=JID, texto="Teste", cliente_http=http)
            http.assert_called_once()

    def test_distingue_recusa_e_incerteza_sem_expor_corpo_do_erro(self):
        for codigo in (401, 403, 408, 500, 502):
            erro = HTTPError("https://evolution.example", codigo, "erro", {}, BytesIO(b"credencial-ficticia"))
            classe = whatsapp.ErroWhatsAppDefinitivo if codigo in (401, 403) else whatsapp.ErroWhatsAppIncerto
            with self.assertRaises(classe) as exc:
                whatsapp.enviar_mensagem_whatsapp(jid=JID, texto="Teste", cliente_http=Mock(side_effect=erro))
            self.assertNotIn("credencial-ficticia", str(exc.exception))


class ServicosTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create(username="operador", is_staff=True))
        self.grupo = CanalDestino.objects.create(
            nome="Grupo", tipo="whatsapp", identificador_externo=JID, envio_automatico_whatsapp=True,
            aceita_shopee=True, operar_24h=True, enviar_foto=False,
        )

    def capturar(self):
        self.grupo.vinculo_whatsapp = whatsapp.identidade_provedor()
        self.grupo.save(update_fields=["vinculo_whatsapp"])
        capturar_oferta_1clique(dict(
            url="https://shopee.com.br/product/99/123", titulo="Chaleira 2 L 220V",
            preco="100,00", url_afiliado="https://s.shopee.com.br/test123",
            canais_ids=[self.grupo.pk], aprovar_direto=True,
        ))
        return Publicacao.objects.get()

    @patch.dict(os.environ, EVOLUTION)
    def test_qr_somente_na_conexao_e_status_sem_segredos(self):
        qr = "data:image/png;base64,YWJj"
        with patch("catalogo.provedores.evolution.abrir_http", side_effect=[
            resposta({"base64": qr, "code": "privado"}),
            resposta({"instance": {"state": "connecting"}}),
            resposta({"instance": {"state": "open"}}),
            resposta([{"id": JID, "subject": "Grupo", "announce": False}]),
        ]) as http:
            resp = self.client.post(reverse("hub_api_whatsapp_acao"), {"acao": "conectar"}, content_type="application/json")
            self.assertEqual(resp.json()["whatsapp"]["qr_data_url"], qr)
            self.assertNotIn("privado", resp.content.decode())
            self.assertIn("no-store", resp["Cache-Control"])
            status = self.client.get(reverse("hub_api_whatsapp_status"), {"incluir_grupos": "1"}).json()
            self.assertTrue(status["whatsapp"]["connected"])
            self.assertEqual(status["grupos"][0]["jid"], JID)
            self.assertEqual(http.call_count, 4)

    @patch.dict(os.environ, EVOLUTION)
    def test_confirmacao_do_grupo_na_nova_instancia_mantem_pausa(self):
        self.assertTrue(self.grupo.requer_confirmacao_whatsapp)
        dados = {"acao": "confirmar_conexao_grupo", "canal_id": self.grupo.pk}
        with patch("catalogo.provedores.evolution.abrir_http", side_effect=[
            resposta([]), resposta([{"id": JID, "subject": "Grupo", "announce": False}]),
        ]):
            self.client.post(reverse("hub_acao_post"), dados)
            self.grupo.refresh_from_db()
            self.assertTrue(self.grupo.requer_confirmacao_whatsapp)
            self.client.post(reverse("hub_acao_post"), dados)
            self.grupo.refresh_from_db()
            self.assertFalse(self.grupo.requer_confirmacao_whatsapp)
            self.assertTrue(self.grupo.pausado)
            self.assertNotIn("credencial", self.grupo.vinculo_whatsapp)

    @patch.dict(os.environ, EVOLUTION)
    def test_troca_de_instancia_ou_provedor_exige_revisao(self):
        self.capturar()
        for alteracao in ({"ACHADINHOS_EVOLUTION_INSTANCIA": "outra"}, {"ACHADINHOS_WHATSAPP_PROVEDOR": "bridge"}):
            with patch.dict(os.environ, alteracao):
                self.assertEqual(planejar_fila_motor()[0].acao, "bloqueada_revisao")

    @patch.dict(os.environ, EVOLUTION)
    def test_motor_reserva_e_registra_id_da_evolution(self):
        pub = self.capturar()
        http = Mock(return_value=resposta({"key": {"id": "EVO-01"}}))
        ciclo = executar_ciclo_motor(simular=False, cliente_http=http)
        self.assertEqual(ciclo.enviadas, 1)
        pub.refresh_from_db()
        self.assertEqual((pub.estado, pub.id_mensagem_externa), ("publicada", "EVO-01"))
        self.assertEqual(json.loads(http.call_args.args[0].data)["text"], pub.texto_mensagem)

    @patch.dict(os.environ, EVOLUTION)
    def test_foto_incerta_nao_dispara_texto_adicional(self):
        self.grupo.enviar_foto = True
        self.grupo.save()
        pub = self.capturar()
        pub.oferta.imagem_url = "https://exemplo.com/foto.jpg"
        pub.oferta.save()
        http = Mock(side_effect=TimeoutError())
        with patch("catalogo.entregas.baixar_e_preparar_foto_oferta", return_value=b"jpg"):
            ciclo = executar_ciclo_motor(simular=False, cliente_http=http)
        self.assertEqual(ciclo.erros, 1)
        http.assert_called_once()
        self.assertIn("/message/sendMedia/", http.call_args.args[0].full_url)
        pub.refresh_from_db()
        self.assertEqual(pub.estado, "envio_incerto")

    @patch.dict(os.environ, EVOLUTION)
    def test_busca_nao_reautoriza_grupo_herdado_da_ponte(self):
        with patch.dict(os.environ, {"ACHADINHOS_WHATSAPP_PROVEDOR": "bridge"}):
            pub = self.capturar()
            pub.delete()
        BuscaSalva.objects.create(
            nome="Busca", termo="Chaleira", plataforma="shopee", canal_destino=self.grupo,
            abastecer_fila=True, auto_aprovar=True, modo_revisao=False,
        )
        http = Mock()
        ciclo = executar_ciclo_motor(simular=False, cliente_http=http)
        self.assertEqual(ciclo.abastecidas, 0)
        self.assertFalse(Publicacao.objects.exists())
        http.assert_not_called()

    @patch.dict(os.environ, EVOLUTION)
    def test_motor_nao_repete_envio_incerto(self):
        pub = self.capturar()
        http = Mock(side_effect=TimeoutError())
        for _ in range(2):
            executar_ciclo_motor(simular=False, cliente_http=http)
        pub.refresh_from_db()
        self.assertEqual(pub.estado, "envio_incerto")
        http.assert_called_once()

    @patch.dict(os.environ, EXTERNO)
    def test_hub_externo_nao_cria_processo_nem_executa_ciclo_real(self):
        pausar_automacao_hub()
        with patch("catalogo.automacao_hub.subprocess.Popen") as processo, patch(
            "catalogo.automacao_hub.executar_ciclo_motor"
        ) as ciclo:
            for acao in ("ativar_automacao", "rodar_ciclo_agora"):
                self.client.post(reverse("hub_acao_post"), {"acao": acao, "modo": "executar"})
            self.assertFalse(ConfiguracaoMotor.obter().pausa_global)
            status = self.client.get(reverse("hub_api_automacao")).json()
            self.assertTrue(status["motor_externo"])
            self.assertFalse(status["servico_ativo"])
            processo.assert_not_called()
            ciclo.assert_not_called()

    @patch.dict(os.environ, EXTERNO)
    def test_busca_solicitada_com_envios_pausados_processada_pelo_motor(self):
        pausar_automacao_hub()
        busca = BuscaSalva.objects.create(
            nome="Busca", termo="casa", plataforma="shopee", canal_destino=self.grupo,
            coletar_shopee_automaticamente=True, abastecer_fila=True,
        )
        with patch("catalogo.motor.obter_credenciais_shopee", return_value=("id", "segredo")), patch(
            "catalogo.motor.executar_coleta_shopee"
        ) as coleta, patch("catalogo.management.commands.rodar_motor.executar_ciclo_motor") as ciclo:
            coleta.return_value.novas = 0
            self.client.post(reverse("hub_acao_post"), {"acao": "buscar_agora", "busca_id": busca.pk})
            coleta.assert_not_called()
            call_command("rodar_motor", "--executar", "--ciclos", "1", stdout=StringIO())
            coleta.assert_called_once()
            ciclo.assert_not_called()
            self.assertEqual(coleta.call_args.kwargs["canais_para_link"], [])
            busca.refresh_from_db()
            self.assertIsNone(busca.coleta_solicitada_em)

    @patch.dict(os.environ, EXTERNO)
    def test_processos_concorrentes_e_limpeza_de_sinal(self):
        with registrar_servico(servico_hub=None, continuo=True, simular=False):
            self.assertTrue(self.client.get(reverse("hub_api_automacao")).json()["servico_ativo"])
            with self.assertRaises(CommandError):
                call_command("rodar_motor", "--executar", "--ciclos", "1", stdout=StringIO())
            with self.assertRaises(ValidationError), exclusividade_motor():
                self.fail("Admitiu segundo processo")
        self.assertFalse(self.client.get(reverse("hub_api_automacao")).json()["servico_ativo"])

    @patch.dict(os.environ, EXTERNO)
    def test_pausa_e_retomada_sem_reiniciar_o_servico(self):
        pausar_automacao_hub()
        with patch("catalogo.management.commands.rodar_motor.time.sleep", side_effect=lambda _: ativar_automacao_hub()), patch(
            "catalogo.management.commands.rodar_motor.garantir_bridge_whatsapp_local"
        ) as ponte:
            call_command("rodar_motor", "--executar", "--ciclos", "2", stdout=StringIO())
            ponte.assert_not_called()
        self.assertEqual(ExecucaoMotor.objects.count(), 1)
        self.assertEqual(ConfiguracaoMotor.obter().servico_id, "")
        self.assertIsNone(ConfiguracaoMotor.obter().servico_visto_em)
