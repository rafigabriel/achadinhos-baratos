from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from catalogo.coleta import executar_coleta
from catalogo.conectores.mercado_livre import ErroColeta
from catalogo.models import ExecucaoColeta, Observacao, Oferta
from catalogo.servicos import registrar_observacao


class TestExecucaoColeta(TestCase):
    parametros = dict(categoria_id="MLB123", coleta_id="piloto-01", limite=1, token="teste")

    def registro(self, **alteracoes):
        campos = dict(
            plataforma="mercado_livre",
            anuncio_id="MLB789",
            vendedor_id="456",
            variante="padrao",
            titulo="Chaleira",
            categoria="MLB123",
            url="https://produto.mercadolivre.com.br/MLB-789",
            disponivel=True,
            preco=Decimal("79.90"),
            observado_em=datetime(2026, 1, 1, tzinfo=timezone.utc),
            posicao=1,
            elegivel=None,
        )
        return {**campos, **alteracoes}

    def setUp(self):
        remendo = patch("catalogo.coleta.coletar_categoria")
        self.consultar = remendo.start()
        self.addCleanup(remendo.stop)
        self.consultar.return_value = SimpleNamespace(registros=[self.registro()], ignorados=[])

    def test_conclusao_repetida_reutiliza_sem_token_ou_rede(self):
        self.assertEqual(executar_coleta(**self.parametros).novas, 1)
        resultado = executar_coleta(**{**self.parametros, "token": ""})
        self.assertTrue(resultado.reutilizada)
        self.consultar.assert_called_once()
        obs = Observacao.objects.get()
        self.assertEqual(obs.coleta_id, "piloto-01")
        self.assertIsNone(obs.elegivel)
        self.assertEqual(obs.coleta.estado, "concluida")
        for mudanca in ({"limite": 2}, {"categoria_id": "MLB999"}):
            with self.subTest(mudanca=mudanca), self.assertRaises(ValidationError):
                executar_coleta(**{**self.parametros, **mudanca})
        self.consultar.assert_called_once()

    def test_falha_na_rede_e_retomada_posterior(self):
        self.consultar.side_effect = ErroColeta("Acesso temporariamente indisponível.")
        with self.assertRaises(ErroColeta):
            executar_coleta(**self.parametros)
        execucao = ExecucaoColeta.objects.get()
        self.assertEqual(execucao.estado, "falha")
        self.assertIn("temporariamente", execucao.erro)
        self.assertFalse(Observacao.objects.exists())
        primeira_consulta = self.consultar.call_args.kwargs["observado_em"]
        proxima = primeira_consulta + timedelta(hours=2)
        self.consultar.side_effect = None
        with patch("catalogo.coleta.timezone.now", return_value=proxima):
            executar_coleta(**self.parametros)
        self.assertEqual(Observacao.objects.get().observado_em, proxima)
        execucao.refresh_from_db()
        self.assertEqual(execucao.erro, "")

    def test_observacao_invalida_reverte_inclusive_metadados_anteriores(self):
        obs, _ = registrar_observacao(**self.registro(titulo="Título original", elegivel=True))
        self.consultar.return_value.registros.append(
            self.registro(anuncio_id="MLB000", preco=Decimal("-1.00"))
        )
        with self.assertRaises(ValidationError):
            executar_coleta(**self.parametros)
        self.assertEqual(Observacao.objects.count(), 1)
        obs.refresh_from_db()
        self.assertIsNone(obs.coleta_id)
        self.assertTrue(obs.elegivel)
        self.assertEqual(Oferta.objects.get().titulo, "Título original")
        self.assertEqual(ExecucaoColeta.objects.get().estado, "falha")

    def test_simulacao_exibe_descartes_e_nao_grava(self):
        self.consultar.return_value.ignorados = ["MLB345: sem estoque conhecido."]
        saida = StringIO()
        with patch.dict("os.environ", {"ACHADINHOS_ML_ACCESS_TOKEN": "teste"}):
            call_command(
                "coletar_mercado_livre",
                "--categoria",
                "MLB123",
                "--coleta-id",
                "sim",
                "--simular",
                stdout=saida,
            )
        self.assertIn("Simulação", saida.getvalue())
        self.assertIn("MLB345", saida.getvalue())
        self.assertFalse(ExecucaoColeta.objects.exists())
        self.assertFalse(Oferta.objects.exists())
        self.assertFalse(Observacao.objects.exists())

    def test_sem_credencial_ou_parametros_invalidos_nao_consulta(self):
        with patch.dict("os.environ", {"ACHADINHOS_ML_ACCESS_TOKEN": ""}):
            with self.assertRaisesMessage(CommandError, "ACHADINHOS_ML_ACCESS_TOKEN"):
                call_command("coletar_mercado_livre", "--categoria", "MLB123", "--coleta-id", "ausente")
        for mudanca in ({"categoria_id": "MLA1"}, {"limite": 21}, {"coleta_id": " "}, {"limite": 0}):
            with self.subTest(mudanca=mudanca), self.assertRaises(ValidationError):
                executar_coleta(**{**self.parametros, **mudanca})
        self.consultar.assert_not_called()
        self.assertEqual(ExecucaoColeta.objects.count(), 1)

    def test_outro_processo_conclui_enquanto_consulta_e_descarta_resultado_tardio(self):
        def consultar_primeiro(*args, **kwargs):
            self.consultar.side_effect = None
            executar_coleta(**self.parametros)
            return SimpleNamespace(registros=[self.registro(preco=Decimal("150.00"))], ignorados=[])

        self.consultar.side_effect = consultar_primeiro
        resultado = executar_coleta(**self.parametros)
        self.assertTrue(resultado.reutilizada)
        self.assertEqual(Observacao.objects.get().preco, Decimal("79.90"))
