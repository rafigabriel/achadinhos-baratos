"""Testes unitários do carregador automático de .env local."""

import os
import tempfile
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from achadinhos.env import carregar_dotenv


class CarregarDotenvTests(SimpleTestCase):
    def test_carrega_chaves_com_aspas_comentarios_e_nao_sobrescreve_shell(self):
        conteudo = (
            "# Comentário inicial\n"
            "ACHADINHOS_TESTE_UM=valor_simples\n"
            'ACHADINHOS_TESTE_DOIS="valor com espaco"\n'
            "ACHADINHOS_TESTE_TRES='aspas_simples'\n"
            "ACHADINHOS_TESTE_QUATRO=sem_aspas # comentario inline\n"
            "export ACHADINHOS_TESTE_CINCO=exportado\n"
            "ACHADINHOS_JA_DEFINIDA=do_arquivo\n"
        )
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta) / ".env"
            caminho.write_text(conteudo, encoding="utf-8")
            ambiente_limpo = {
                "ACHADINHOS_CARREGAR_ENV_EM_TESTE": "1",
                "ACHADINHOS_JA_DEFINIDA": "do_shell",
            }
            with mock.patch.dict(os.environ, ambiente_limpo, clear=True):
                carregar_dotenv(caminho)
                self.assertEqual(os.environ["ACHADINHOS_TESTE_UM"], "valor_simples")
                self.assertEqual(os.environ["ACHADINHOS_TESTE_DOIS"], "valor com espaco")
                self.assertEqual(os.environ["ACHADINHOS_TESTE_TRES"], "aspas_simples")
                self.assertEqual(os.environ["ACHADINHOS_TESTE_QUATRO"], "sem_aspas")
                self.assertEqual(os.environ["ACHADINHOS_TESTE_CINCO"], "exportado")
                self.assertEqual(os.environ["ACHADINHOS_JA_DEFINIDA"], "do_shell")
