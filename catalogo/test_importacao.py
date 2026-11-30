import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from catalogo.models import Observacao, Oferta


EXEMPLO = Path(__file__).resolve().parents[1] / "exemplos" / "ofertas.json"


class ImportacaoTest(TestCase):
    def importar(self, caminho, **opcoes):
        saida = StringIO()
        call_command("importar_ofertas", str(caminho), stdout=saida, **opcoes)
        return saida.getvalue()

    def importar_texto(self, texto):
        with TemporaryDirectory() as diretorio:
            caminho = Path(diretorio) / "lote.json"
            caminho.write_text(texto, encoding="utf-8-sig")
            return self.importar(caminho)

    def test_exemplo_idempotente(self):
        self.assertIn("Novas observações: 3", self.importar(EXEMPLO))
        self.assertIn("Já existentes: 3", self.importar(EXEMPLO))
        self.assertEqual(Oferta.objects.count(), 2)
        self.assertEqual(Observacao.objects.count(), 3)

    def test_simulacao_valida_lote_sem_persistir(self):
        self.assertIn("Novas observações: 3", self.importar(EXEMPLO, simular=True))
        self.assertFalse(Oferta.objects.exists())
        self.assertFalse(Observacao.objects.exists())

    def test_dados_invalidos_no_fim_revertem_lote(self):
        exemplo = json.loads(EXEMPLO.read_text(encoding="utf-8"))
        for campo, invalido in (
            ("preco", 12.30),
            ("disponivel", "false"),
            ("posicao", True),
            ("observado_em", "2026-11-28T10:00:00"),
            ("elegivel", "sim"),
            ("plataforma", "desconhecida"),
            ("campoo", "erro"),
        ):
            with self.subTest(campo=campo):
                ultimo = {**exemplo[-1], campo: invalido}
                with self.assertRaisesRegex(CommandError, "Registro 2"):
                    self.importar_texto(json.dumps([exemplo[0], ultimo]))
                self.assertFalse(Oferta.objects.exists())

    def test_conflito_no_mesmo_instante_reverte_lote(self):
        primeiro = json.loads(EXEMPLO.read_text(encoding="utf-8"))[0]
        conflito = {**primeiro, "preco": "59.90"}
        with self.assertRaisesRegex(CommandError, "Registro 2"):
            self.importar_texto(json.dumps([primeiro, conflito]))
        self.assertFalse(Observacao.objects.exists())

    def test_rejeita_campo_duplicado(self):
        with self.assertRaisesRegex(CommandError, "duplicado"):
            self.importar_texto('[{"preco": "55.00", "preco": "45.00"}]')
