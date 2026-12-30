from datetime import timedelta
from hashlib import sha256
from decimal import Decimal
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalogo.conectores.shopee import ErroShopee, buscar_ofertas_shopee
from catalogo.curadoria import diagnosticar_publicacao, montar_mensagem_oferta
from catalogo.models import (
    BuscaSalva, CanalDestino, Cupom, EstiloMensagemCanal, ExecucaoColeta,
    Observacao, Oferta, Publicacao, TipoDescontoCupom,
)
from catalogo.motor import (
    abastecer_fila_pelas_buscas, coletar_fontes_automaticas_do_motor, executar_ciclo_motor, planejar_fila_motor,
)


def item(numero=12, **campos):
    return {
        "shopId": 77, "itemId": numero, "productName": f"Kit de potes {numero}",
        "priceMin": "100.00", "priceMax": "125", "ratingStar": "4.7", "sales": 120,
        "commissionRate": "0.12", "priceDiscountRate": 33, "productCatIds": [321, 1234],
        **campos,
    }


def pagina(*itens, mais=False):
    return {"data": {"productOfferV2": {"nodes": list(itens), "pageInfo": {"hasNextPage": mais}}}}


class GarimpoShopeeTests(TestCase):
    def setUp(self):
        self.agora = timezone.now()
        self.canal = self.grupo("a")

    def grupo(self, nome):
        return CanalDestino.objects.create(
            nome=nome, tipo="telegram", identificador_externo=f"@teste_{nome}",
            aceita_shopee=True, operar_24h=True, sub_id_padrao=f"grupo{nome}",
        )

    def busca(self, termo="", **kwargs):
        return BuscaSalva.objects.create(
            nome=termo or "Por categoria", plataforma="shopee", termo=termo,
            categoria_shopee_id=321, canal_destino=self.canal, abastecer_fila=True,
            auto_aprovar=True, coletar_shopee_automaticamente=True, intervalo_coleta_minutos=10,
            vendas_minimas=120, avaliacao_minima=Decimal("4.7"), desconto_minimo_percentual=33,
            **kwargs,
        )

    def coletar(self, fonte, instante=None):
        def transporte(query):
            if "generateShortLink" in query:
                codigo = sha256(query.encode()).hexdigest()[:10]
                return {"data": {"generateShortLink": {"shortLink": f"https://s.shopee.com.br/{codigo}"}}}
            return fonte(query)

        agora = instante or self.agora
        coletar_fontes_automaticas_do_motor(agora=agora, transporte_shopee=transporte)
        return abastecer_fila_pelas_buscas(agora=agora, emitir_links_shopee=True, transporte_shopee=transporte)

    def test_pet_separa_material_de_animais_e_respeita_intencao(self):
        itens = pagina(
            item(1, productName="Bombona/Galão PET 5 litros - 2 unidades"),
            item(2, productName="Garrafa PET para cães 500ml"),
            item(3, productName="Mordedor de plástico pet"),
            item(4, productName="Kit 20 frascos PET de 100 ml"),
            item(5, productName="Brinquedo de gato com molas e pena"),
        )
        for termo, ids in (("Produtos PET", ["2", "3", "5"]), ("garrafa pet", ["1", "2", "3", "4", "5"]),
                           ("", ["1", "2", "3", "4", "5"])):
            with self.subTest(termo=termo):
                resultado = buscar_ofertas_shopee(
                    observado_em=self.agora, keyword=termo, categoria_shopee_id=321, transporte=lambda _: itens,
                )
                self.assertEqual([r["anuncio_id"] for r in resultado.registros], ids)
                if termo == "Produtos PET":
                    self.assertEqual(len(resultado.ignorados), 2)
                    self.assertIn("material ou embalagem", resultado.ignorados[0])

    def test_dados_invalidos_nao_inviabilizam_a_pagina(self):
        fonte = Mock(return_value=pagina(
            item(1, ratingStar=None), item(2, sales=119), item(3, priceDiscountRate=29),
            item(4, stock=0), item(5, priceMax="99"), item(6, priceDiscountRate=101),
            item(7, periodEndTime=int(self.agora.timestamp())), item(8, productCatIds=[500]),
            item(9, commissionRate="NaN"), item(10, periodStartTime=int(self.agora.timestamp()) + 10),
            item(11, priceMin="Infinity"), item(), item(), item(13, stock=4),
        ))
        lote = buscar_ofertas_shopee(
            observado_em=self.agora, transporte=fonte, keyword="casa", **self.busca().filtros_shopee(),
        )
        query = fonte.call_args.args[0]
        self.assertIn("productCatId: 321", query)
        self.assertIn('keyword: "casa"', query)
        self.assertEqual([r["anuncio_id"] for r in lote.registros], ["12", "13"])
        self.assertEqual(len(lote.ignorados), 12)
        self.assertIsNone(lote.registros[0]["preco_original"])
        self.assertIsNone(lote.registros[0]["estoque_confirmado"])
        self.assertTrue(lote.registros[1]["estoque_confirmado"])

    @patch.dict("os.environ", {"ACHADINHOS_SHOPEE_CAMPO_ESTOQUE": "stock"})
    def test_estoque_quando_suportado_exige_resposta_positiva(self):
        fonte = Mock(return_value=pagina(item(1), item(2, stock=0), item(3, stock=7)))
        lote = buscar_ofertas_shopee(observado_em=self.agora, transporte=fonte)
        self.assertIn(" stock ", fonte.call_args.args[0])
        self.assertEqual([r["anuncio_id"] for r in lote.registros], ["3"])
        self.assertEqual(len(lote.ignorados), 2)

    def test_fallback_nao_relaxa_filtro(self):
        fonte = Mock(side_effect=[ErroShopee("Cannot query field ratingStar"), pagina(item(ratingStar=None))])
        lote = buscar_ofertas_shopee(observado_em=self.agora, transporte=fonte, avaliacao_minima=4)
        self.assertNotIn("ratingStar", fonte.call_args.args[0])
        self.assertFalse(lote.registros)
        self.assertIn("avaliação", lote.ignorados[0])

    def test_tres_paginas_duas_buscas_dois_grupos_sem_perder_origem_ou_ordem(self):
        grupo_b = self.grupo("b")
        a, b = self.busca(), self.busca("cozinha")
        for busca in (a, b):
            busca.canais_extras.add(grupo_b)

        def fonte(query):
            self.assertIn("productCatId: 321", query)
            if "page: 1" in query:
                return pagina(item(1 if "keyword" in query else 2), mais=True)
            if "page: 2" in query:
                return pagina(item(2), item(1), mais=True)
            return pagina(item(3))

        self.assertEqual(self.coletar(fonte), 6)
        self.assertEqual(Observacao.objects.count(), 3)
        for busca, ordem in ((a, ["2", "1", "3"]), (b, ["1", "2", "3"])):
            busca.refresh_from_db()
            self.assertEqual([o.anuncio_id for o in busca.resultados()], ordem)
        self.assertTrue(all(c.ignorados for c in ExecucaoColeta.objects.all()))
        coleta_b = ExecucaoColeta.objects.get(pk=b.identificador_coleta_automatica(self.agora))
        self.assertEqual(len(coleta_b.recusas_fila[str(grupo_b.pk)]), 3)
        self.assertIn("já existe publicação", coleta_b.recusas_fila[str(grupo_b.pk)][0])
        depois = self.agora + timedelta(minutes=11)
        self.assertEqual(self.coletar(lambda q: pagina(), depois), 0)
        self.assertEqual(Publicacao.objects.count(), 6)
        for pub in Publicacao.objects.all():
            diag = diagnosticar_publicacao(pub, agora=depois)
            self.assertFalse(diag.bloqueios)
            self.assertFalse(diag.deve_voltar_revisao)

    def test_link_conflitante_isola_o_item_e_expoe_o_motivo(self):
        busca = self.busca()

        def transporte(query):
            if "generateShortLink" in query:
                return {"data": {"generateShortLink": {"shortLink": "https://s.shopee.com.br/igual"}}}
            return pagina(item(1), item(2), item(3, productLink="https://shopee.com.br/product/77/4"))

        coletar_fontes_automaticas_do_motor(agora=self.agora, transporte_shopee=transporte)
        busca.refresh_from_db()
        coleta = ExecucaoColeta.objects.get(pk=busca.identificador_coleta_automatica(self.agora))
        self.assertEqual(coleta.novas, 2)
        self.assertIn("outro produto", " ".join(coleta.ignorados))
        self.assertEqual(abastecer_fila_pelas_buscas(
            agora=self.agora, emitir_links_shopee=True, transporte_shopee=transporte,
        ), 1)
        coleta.refresh_from_db()
        self.assertIn("outro anúncio", " ".join(coleta.recusas_fila[str(self.canal.pk)]))

    def test_pontuacao_compara_todas_as_paginas_e_preserva_empates(self):
        busca = self.busca()

        def fonte(query):
            self.assertIn("sortType: 2", query)
            if "page: 1" in query:
                return pagina(item(8), mais=True)
            if "page: 2" in query:
                return pagina(item(1), mais=True)
            return pagina(item(5, ratingStar=5, sales=2000, priceDiscountRate=55))

        self.assertEqual(self.coletar(fonte), 3)
        busca.refresh_from_db()
        self.assertEqual([o.anuncio_id for o in busca.resultados()], ["5", "8", "1"])
        publicada = Publicacao.objects.get(oferta__anuncio_id="5")
        self.assertNotIn("Pontuação", publicada.texto_mensagem)
        ciclo = executar_ciclo_motor(simular=True, agora=self.agora, token_telegram="123:TESTE")
        self.assertEqual(ciclo.decisoes[0]["publicacao_id"], publicada.pk)
        self.assertGreater(ciclo.decisoes[0]["pontuacao"], ciclo.decisoes[1]["pontuacao"])
        self.assertEqual(len(ciclo.decisoes[0]["motivos_pontuacao"]), 8)
        self.client.force_login(get_user_model().objects.create_superuser("curador", password="abc"))
        fila = self.client.get(reverse("hub_fila"), {"aba": "aprovada"})
        self.assertContains(fila, "Pontuação atual", count=3)
        self.assertContains(fila, "Ganho estimado")

    def test_cupom_expirado_muda_prioridade_sem_mover_agendamento(self):
        self.busca()
        Cupom.objects.create(
            nome="Só um anúncio", plataforma="shopee", codigo="POTE20", valor_desconto=20,
            escopo="lista_anuncios", anuncios_ids="1", valido_ate=self.agora + timedelta(minutes=2),
        )
        self.coletar(lambda q: pagina(item(1), item(2, sales=1000), item(3)))
        um = Publicacao.objects.get(oferta__anuncio_id="1")
        dois = Publicacao.objects.get(oferta__anuncio_id="2")
        tres = Publicacao.objects.get(oferta__anuncio_id="3")
        tres.agendada_para = self.agora + timedelta(hours=2)
        tres.save(update_fields=["agendada_para"])

        def plano(minutos):
            return planejar_fila_motor(agora=self.agora + timedelta(minutes=minutos), token_telegram="123:TESTE")

        antes, depois = plano(1), plano(3)
        self.assertEqual([d.publicacao_id for d in antes], [um.pk, dois.pk, tres.pk])
        self.assertEqual([d.publicacao_id for d in depois], [dois.pk, um.pk, tres.pk])
        self.assertGreater(antes[0].nota.total, depois[1].nota.total)
        self.assertIn("sem cupom aplicável", " ".join(depois[1].nota.motivos))
        self.assertEqual(depois[2].horario_previsto, tres.agendada_para)

    def test_ordem_explicita_continua_valendo_na_previa_e_no_motor(self):
        self.busca(ordenacao_shopee=4)
        lote = pagina(item(1, priceMin=40), item(2, ratingStar=5, priceDiscountRate=60, sales=3000))
        self.coletar(lambda q: lote)
        plano = planejar_fila_motor(agora=self.agora, token_telegram="123:TESTE")
        self.assertEqual(plano[0].oferta_id, Oferta.objects.get(anuncio_id="1").pk)
        self.assertLess(plano[0].nota.total, plano[1].nota.total)
        self.client.force_login(get_user_model().objects.create_superuser("teste", password="abc"))
        fonte = Mock(return_value=lote)
        with patch("catalogo.views_hub.shopee_api_configurada", return_value=True), patch(
            "catalogo.conectores.shopee.criar_transporte_shopee", return_value=fonte
        ):
            for parametros, primeiro, api in (({}, "2", 2), ({"sort_type": 4}, "1", 4)):
                resposta = self.client.post(reverse("hub_api_garimpar_shopee"), parametros, content_type="application/json")
                self.assertIn(f"sortType: {api}", fonte.call_args.args[0])
                card = resposta.json()["ofertas"][0]
                self.assertEqual(card["anuncio_id"], primeiro)
                nota = plano[int(primeiro) - 1].nota
                self.assertEqual(card["pontuacao"], nota.total)
                self.assertEqual(card["motivos_pontuacao"], list(nota.motivos))

    def test_consulta_individual_bloqueia_antes_do_transporte(self):
        self.busca()
        self.assertEqual(self.coletar(lambda q: pagina(item())), 1)
        pub = Publicacao.objects.get()
        for retorno, motivo in (
            (ErroShopee("timeout"), "indisponível"), (pagina(), "indisponível"),
            (pagina(item(99)), "diferente"), (pagina(item(stock=0)), "estoque"),
            (pagina(item(priceMin="109")), "preço"), (pagina(item(priceMax="150")), "faixa"),
            (pagina(item(commissionRate="0")), "comissão"), (pagina(item(sales=50)), "vendas"),
            (pagina(item(periodEndTime=int(self.agora.timestamp()) + 10)), "expirada"),
        ):
            with self.subTest(motivo=motivo):
                Publicacao.objects.filter(pk=pub.pk).update(estado="aprovada")
                fonte = Mock(side_effect=[retorno])
                cliente = Mock()
                ciclo = executar_ciclo_motor(
                    simular=False, agora=self.agora + timedelta(minutes=1),
                    transporte_shopee=fonte, token_telegram="123:TESTE", cliente_http=cliente,
                )
                cliente.assert_not_called()
                consulta = fonte.call_args.args[0]
                self.assertIn("shopId: 77", consulta)
                self.assertIn("itemId: 12", consulta)
                self.assertNotIn("keyword:", consulta)
                self.assertIn(motivo, ciclo.decisoes[0]["detalhe"])
                pub.refresh_from_db()
                self.assertEqual(pub.estado, "aprovada" if isinstance(retorno, ErroShopee) else "em_revisao")

    def test_mensagens_nao_prometem_kit_ranking_ou_preco_riscado(self):
        self.busca()
        self.coletar(lambda q: pagina(item()))
        oferta = Oferta.objects.get()
        for estilo in EstiloMensagemCanal.values:
            self.canal.estilo_mensagem = estilo
            texto = montar_mensagem_oferta(oferta, canal=self.canal)
            self.assertIn("A partir de R$ 100,00", texto)
            self.assertNotIn("149,25", texto)
            self.assertNotIn("ranking", texto)

    def test_hub_previa_com_cupom_fila_e_busca_por_categoria(self):
        self.client.force_login(get_user_model().objects.create_superuser("teste", password="abc"))
        Cupom.objects.create(
            nome="Oferta", codigo="PROMO", plataforma="shopee", tipo_desconto=TipoDescontoCupom.PERCENTUAL,
            valor_desconto=Decimal("20"), valido_ate=self.agora + timedelta(minutes=5),
        )
        filtros = dict(categoria_shopee_id="321", avaliacao_minima="4,7", vendas_minimas="120",
                       desconto_minimo_percentual="33", preco_maximo="80,00", comissao_minima="10")
        with patch("catalogo.views_hub.shopee_api_configurada", return_value=True), patch(
            "catalogo.conectores.shopee.criar_transporte_shopee", return_value=lambda q: pagina(item(), item(13, priceMin=115))
        ):
            rota = reverse("hub_api_garimpar_shopee")
            resp = self.client.post(rota, filtros, content_type="application/json")
            self.assertEqual(resp.status_code, 200, resp.content)
            self.assertEqual(self.client.post(rota, {"avaliacao_minima": 6}, content_type="application/json").status_code, 400)
        card = resp.json()["ofertas"][0]
        self.assertEqual(card["categorias"], [321, 1234])
        self.assertEqual(card["preco_final_fmt"], "80,00")
        self.assertIn("PROMO", card["cupom"])
        self.assertIn("teto", resp.json()["ignorados"][0])
        self.assertFalse(Oferta.objects.exists())
        resposta = self.client.post(reverse("hub_automacao"), {
            **filtros, "nome": "Casa", "plataforma": "shopee", "destinos": [self.canal.pk],
            "modo": "revisar", "ordenacao_shopee": 2, "intervalo_coleta_minutos": 15,
        })
        self.assertEqual(resposta.status_code, 302)
        busca = BuscaSalva.objects.get()
        self.assertEqual(busca.categoria_shopee_id, 321)
        self.assertEqual(busca.avaliacao_minima, Decimal("4.70"))
        with patch("catalogo.captura.shopee_api_configurada", return_value=False):
            for token, codigo in [(card["card"] + "x", 400), (card["card"], 200)]:
                resposta = self.client.post(reverse("hub_api_enviar_card_fila"), {
                    "card": token, "canal_id": self.canal.pk, "preco": "0.01",
                }, content_type="application/json")
                self.assertEqual(resposta.status_code, codigo, resposta.content)
        pub = Publicacao.objects.get()
        self.assertEqual(pub.preco_final, Decimal("80"))
        self.assertTrue(pub.oferta.observacoes.get().preco_minimo_shopee)
        self.assertEqual(self.coletar(lambda q: pagina(item()), self.agora + timedelta(seconds=30)), 0)
        busca.refresh_from_db()
        self.assertEqual(busca.resultados(agora=self.agora + timedelta(minutes=1)).count(), 1)
        self.assertFalse(busca.resultados(agora=self.agora + timedelta(minutes=6)).exists())
