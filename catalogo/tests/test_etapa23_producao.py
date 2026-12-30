from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.management import call_command, CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from achadinhos.producao import configurar
from catalogo.instalacao import exigir_instalacao, vincular_instalacao
from catalogo.models import ConfiguracaoMotor, Instalacao
from deploy.cliente import gerar


class ConfiguracaoTest(SimpleTestCase):
    def test_gerador_nao_reutiliza_segredos_entre_clientes(self):
        with TemporaryDirectory() as pasta:
            dados = []
            for nome, porta in (("loja1", 8501), ("loja2", 8502)):
                env, proxy = gerar(nome, f"{nome}.example.org", porta, Path(pasta))
                self.assertIn(f"127.0.0.1:{porta}", proxy.read_text())
                dados.append(dict(linha.split("=", 1) for linha in env.read_text().splitlines() if "=" in linha))
            for campo in ("PGPASSWORD", "POSTGRES_PASSWORD", "ACHADINHOS_SECRET_KEY"):
                self.assertNotEqual(dados[0][campo], dados[1][campo])
            with self.assertRaises(FileExistsError):
                gerar("loja1", "outra.example.org", 8501, Path(pasta))
            with self.assertRaises(ValueError):
                gerar("../loja", "outra.example.org", 8501, Path(pasta))

    @patch.dict(os.environ, {"ACHADINHOS_MOTOR_MODO": "externo", "ACHADINHOS_WHATSAPP_PROVEDOR": "desativado",
                              "ACHADINHOS_EXTENSAO_TOKEN": ""})
    def test_producao_rejeita_configuracoes_inseguras(self):
        config = dict(CLIENTE="loja1", DOMINIO="loja1.example.org", SECRET_KEY="abcdefghij0123456789" * 3,
                      EXTENSAO_ID="", MIDDLEWARE=[], AUTH_PASSWORD_VALIDATORS=[{}, {}],
                      DATABASES={"default": dict(NAME="achadinhos_loja1", USER="app_loja1", PASSWORD="x" * 34)})
        for invalida in ({"DOMINIO": "*"}, {"CLIENTE": "loja2"}, {"SECRET_KEY": "a" * 60}, {"EXTENSAO_ID": "abc"}):
            with self.subTest(invalida=invalida), self.assertRaises(ImproperlyConfigured):
                configurar({**config, **invalida})
        configurar(config)
        self.assertTrue(config["SESSION_COOKIE_SECURE"])
        self.assertTrue(config["CSRF_COOKIE_SECURE"])
        self.assertTrue(config["SECURE_SSL_REDIRECT"])


@override_settings(PRODUCAO=True, CLIENTE="loja1", DOMINIO="loja1.example.org",
                   MIDDLEWARE=[*settings.MIDDLEWARE, "achadinhos.protecao.ProtecaoInstalacao"])
class ProducaoTest(TestCase):
    def setUp(self):
        self.assertTrue(vincular_instalacao())

    def test_instalacao_nova_pausada_e_reinicio_preserva_decisao(self):
        self.assertTrue(ConfiguracaoMotor.obter().pausa_global)
        ConfiguracaoMotor.objects.update(pausa_global=False)
        self.assertFalse(vincular_instalacao())
        self.assertFalse(ConfiguracaoMotor.obter().pausa_global)

    def test_troca_de_cliente_ou_dominio_bloqueia_web_e_motor(self):
        for mudanca in ({"CLIENTE": "outro"}, {"DOMINIO": "vizinho.example.org"}):
            with override_settings(**mudanca):
                self.assertEqual(self.client.get("/hub/").status_code, 503)
                self.assertEqual(self.client.get("/saude/").status_code, 503)
                with self.assertRaises(ValidationError):
                    vincular_instalacao()
                with self.assertRaises(CommandError):
                    call_command("rodar_motor", "--simular", "--uma-vez", stdout=StringIO())
        self.assertEqual(Instalacao.objects.get().cliente, "loja1")
        exigir_instalacao()

    def test_saude_nao_expoe_dados(self):
        resposta = self.client.get("/saude/")
        self.assertEqual(resposta.status_code, 204)
        self.assertEqual(resposta.content, b"")
        self.assertIn("no-store", resposta["Cache-Control"])
        with self.assertRaises(CommandError):
            call_command("saude_motor", stdout=StringIO())

    @patch("catalogo.management.commands.criar_operador.getpass", return_value="Unico-xP7?!85q6t")
    def test_operador_sem_permissoes_de_administracao(self, senha):
        call_command("criar_operador", "lojista", stdout=StringIO())
        usuario = get_user_model().objects.get(username="lojista")
        self.assertFalse(usuario.is_staff)
        self.assertFalse(usuario.is_superuser)
        self.assertTrue(usuario.has_perm("catalogo.operar_hub"))
        self.client.force_login(usuario)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)
        self.assertEqual(self.client.get(reverse("hub_api_automacao")).status_code, 200)

    def test_limite_compartilhado_entre_admin_e_hub(self):
        for _ in range(10):
            self.assertEqual(self.client.post(reverse("hub_login"), {}).status_code, 200)
        self.assertEqual(self.client.post(reverse("admin:login"), {}).status_code, 429)
        self.assertEqual(self.client.post(reverse("hub_login"), {}, HTTP_X_REAL_IP="192.0.2.2").status_code, 200)

    @override_settings(EXTENSAO_ID="a" * 32)
    @patch.dict(os.environ, {"ACHADINHOS_EXTENSAO_TOKEN": "credencial" * 5})
    def test_extensao_exige_token_e_filtra_origem_mesmo_para_staff(self):
        self.client.force_login(get_user_model().objects.create(username="staff", is_staff=True))
        url = reverse("api_extensao_contexto")
        origem = "chrome-extension://" + "a" * 32
        headers = {"HTTP_X_REQUESTED_WITH": "AchadinhosExtensao", "HTTP_ORIGIN": origem}
        self.assertEqual(self.client.get(url, **headers).status_code, 401)
        headers["HTTP_X_ACHADINHOS_TOKEN"] = "credencial" * 5
        resposta = self.client.get(url, **headers)
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta["Access-Control-Allow-Origin"], origem)
        headers["HTTP_ORIGIN"] = "chrome-extension://" + "b" * 32
        resposta = self.client.get(url, **headers)
        self.assertEqual(resposta.status_code, 401)
        self.assertNotIn("Access-Control-Allow-Origin", resposta)
