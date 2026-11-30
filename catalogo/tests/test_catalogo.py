from datetime import datetime, timedelta, timezone
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from catalogo.models import BuscaSalva, Observacao, Oferta
from catalogo.servicos import registrar_observacao


class CatalogoTests(TestCase):
    instante = datetime(2026, 10, 1, 10, tzinfo=timezone.utc)

    def registrar(self, dias=0, **alteracoes):
        campos = dict(
            plataforma="shopee", anuncio_id="abc", vendedor_id="loja", variante="127v",
            titulo="Chaleira elétrica", categoria="Cozinha", url="https://shopee.com.br/produto",
            observado_em=self.instante + timedelta(days=dias), preco=Decimal("79.90"),
            disponivel=True, posicao=15, elegivel=True,
        )
        campos.update(alteracoes)
        return registrar_observacao(**campos)

    def test_repeticao_em_fusos_diferentes_preserva_preco_e_quantidade(self):
        primeira, criada = self.registrar()
        mesmo_instante = self.instante.astimezone(timezone(-timedelta(hours=3)))
        repetida, duplicada_criada = self.registrar(observado_em=mesmo_instante)
        self.assertTrue(criada)
        self.assertFalse(duplicada_criada)
        self.assertEqual(primeira.pk, repetida.pk)
        for alteracoes in ({"preco": Decimal("10.00")}, {"titulo": "Outro produto"}):
            with self.subTest(alteracoes=alteracoes), self.assertRaises(ValidationError):
                self.registrar(**alteracoes)
        self.assertEqual(Observacao.objects.get().preco, Decimal("79.90"))

    def test_observacao_fora_de_ordem_preserva_metadados_recentes(self):
        self.registrar(dias=1, titulo="Chaleira nova", posicao=6, preco=Decimal("69.90"))
        self.registrar()
        oferta = Oferta.objects.com_ultima_observacao().get()
        self.assertEqual(oferta.titulo, "Chaleira nova")
        self.assertEqual(oferta.preco_atual, Decimal("69.90"))
        self.assertEqual(oferta.subida, 9)

    def test_filtros_consideram_ultima_observacao_da_variante(self):
        self.registrar()
        self.registrar(dias=1, posicao=5, preco=Decimal("75.00"))
        self.registrar(variante="220v", posicao=None, elegivel=None)
        self.registrar(anuncio_id="sem-estoque", disponivel=False)
        busca = BuscaSalva.objects.create(
            nome="Cozinha em alta", categoria="cozinha", termo="CHALEIRA", plataforma="shopee",
            posicao_maxima=5, subida_minima=10, preco_maximo=Decimal("75.00"),
            apenas_elegiveis=True,
        )
        self.assertEqual(list(busca.resultados().values_list("variante", flat=True)), ["127v"])
        self.registrar(dias=2, disponivel=False, posicao=1)
        self.assertFalse(busca.resultados().exists())
        self.assertEqual(BuscaSalva().resultados().count(), 1)

    def test_categoria_incomparavel_ausencia_de_ranking_e_primeira_coleta(self):
        self.registrar()
        self.assertIsNone(Oferta.objects.com_ultima_observacao().get().subida)
        self.registrar(dias=1, categoria="Casa", posicao=2)
        self.assertIsNone(Oferta.objects.com_ultima_observacao().get().subida)
        self.registrar(dias=2, categoria="Casa", posicao=None)
        self.registrar(dias=3, categoria="Casa", posicao=1)
        self.assertIsNone(Oferta.objects.com_ultima_observacao().get().subida)

    def test_campo_obrigatorio_desconhecido_nao_satisfaz_filtro(self):
        self.registrar(elegivel=None, posicao=None)
        self.assertTrue(BuscaSalva().resultados().exists())
        self.assertFalse(BuscaSalva(apenas_elegiveis=True).resultados().exists())
        self.assertFalse(BuscaSalva(posicao_maxima=10).resultados().exists())

    def test_entrada_invalida_reverte_criacao_da_oferta(self):
        for alteracoes in (
            {"preco": Decimal("0")}, {"preco": Decimal("2.555")}, {"posicao": 0},
            {"disponivel": "false"}, {"observado_em": self.instante.replace(tzinfo=None)},
            {"url": "https://www.mercadolivre.com.br/item"}, {"url": "https://shopee.com.br.falso.test/p"},
            {"vendedor_id": " "}, {"plataforma": "desconhecida"},
        ):
            with self.subTest(alteracoes=alteracoes), self.assertRaises(ValidationError):
                self.registrar(**alteracoes)
        self.assertFalse(Oferta.objects.exists())
        self.assertFalse(Observacao.objects.exists())
