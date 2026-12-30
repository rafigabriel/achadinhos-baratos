from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from catalogo.cupons import CalculoCupom
from catalogo.models import Observacao, Oferta
from catalogo.pontuacao import classificar_shopee, pontuar_oferta


class PontuacaoTests(TestCase):
    def setUp(self):
        self.agora = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
        self.dados = dict(
            plataforma="shopee", anuncio_id="77", vendedor_id="11", variante="padrao",
            titulo="Pote", categoria="Cozinha", url="https://shopee.com.br/product/11/77",
        )
        self.oferta = Oferta.objects.create(**self.dados)
        self.preco = Decimal("100.00")
        self.sem_cupom = CalculoCupom(None, self.preco, self.preco, Decimal(0), False)
        self.obs = Observacao(
            oferta=self.oferta, observado_em=self.agora, preco=self.preco, disponivel=True,
            preco_minimo_shopee=True,
        )

    def test_ausencia_de_dados_nao_vira_bonificacao(self):
        nota = pontuar_oferta(self.obs, self.sem_cupom)
        self.assertEqual(nota.total, 0)
        self.assertIsNone(nota.ganho_estimado)
        self.assertIn("sem avaliação", " ".join(nota.motivos))
        self.obs.taxa_comissao = Decimal("100")
        self.assertEqual(pontuar_oferta(self.obs, self.sem_cupom).total, 13)

    def test_limites_e_comissao_sobre_o_preco_liquido(self):
        obs = self.obs
        obs.preco_minimo_shopee = False
        obs.preco_original = Decimal("300")
        obs.avaliacao = Decimal("5")
        obs.vendas = 1_000_000
        obs.estoque_confirmado = True
        obs.imagem_url = "https://cf.shopee.com.br/file/pote"
        obs.taxa_comissao = Decimal("25")
        calculo = CalculoCupom(None, self.preco, Decimal("80"), Decimal("20"), True)
        nota = pontuar_oferta(obs, calculo, Decimal("200"))
        self.assertEqual(nota.total, 100)
        self.assertEqual(nota.ganho_estimado, Decimal("20.00"))
        self.assertEqual(nota, pontuar_oferta(obs, calculo, Decimal("200")))

    def test_historico_separa_minimo_variante_e_dias_com_uma_consulta_por_lote(self):
        def amostra(dias, minimo=True):
            return Observacao(
                oferta=self.oferta, preco=Decimal("150"), disponivel=True, preco_minimo_shopee=minimo,
                observado_em=self.agora - timedelta(days=dias),
            )

        Observacao.objects.bulk_create([amostra(i) for i in range(1, 7)] + [
            amostra(7, False), amostra(31), amostra(1.01), amostra(-2),
        ])
        dados = dict(self.dados, preco=self.preco, preco_minimo_shopee=True, preco_maximo_shopee=None,
                     avaliacao=None, vendas=None, imagem_url="", estoque_confirmado=None,
                     taxa_comissao=None, desconto_loja_percentual=None)
        lote = [(dict(dados, anuncio_id=str(i)), self.sem_cupom) for i in range(40, 80)]
        with self.assertNumQueries(1):
            self.assertTrue(all(nota.total == 0 for _, _, nota in classificar_shopee(lote, self.agora, 6)))
        amostra(8).save()
        with self.assertNumQueries(1):
            classificacao = classificar_shopee(lote, self.agora, 6)
        self.assertEqual(classificacao[0][0]["anuncio_id"], "77")
        self.assertEqual(classificacao[0][2].total, 10)
        self.assertIn("mínimos do anúncio", " ".join(classificacao[0][2].motivos))
        self.assertEqual(classificacao[1][2].total, 0)
