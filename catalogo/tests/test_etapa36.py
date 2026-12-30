from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
import io
import json
import os
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalogo.apresentacao import limpar_titulo_seo_deterministico
from catalogo.conciliacao import sincronizar_conversoes_shopee
from catalogo.conectores.shopee import (
    ErroShopee,
    buscar_conversoes_shopee,
    extrair_sub_ids_utm,
    normalizar_status_conversao_shopee,
)
from catalogo.editorial import ficha_produto
from catalogo.entregas import ResultadoEntrega, despachar_midia_ou_texto_whatsapp
from catalogo.models import (
    CanalDestino,
    ConfiguracaoMotor,
    ContaAfiliado,
    ConversaoShopee,
    EstadoPublicacao,
    EstiloMensagemCanal,
    ModoEntregaPublicacao,
    Plataforma,
    Publicacao,
    StatusConversaoShopee,
    TipoCanal,
)
from catalogo.motor import executar_ciclo_motor
from catalogo.provedores.bridge import PonteLocal
from catalogo.relevancia import incompatibilidade_busca
from catalogo.servicos import (
    aprovar_publicacao,
    enfileirar_para_curadoria,
    publicar_manualmente,
    publicar_no_whatsapp,
    registrar_link_afiliado,
    registrar_observacao,
)


class _RespostaHttpFake:
    def __init__(self, payload: dict):
        self._dados = json.dumps(payload).encode("utf-8")

    def read(self, *_args):
        return self._dados

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class Etapa36TelemetriaEntregaTests(TestCase):
    def setUp(self):
        self.agora = timezone.now()
        self.canal = CanalDestino.objects.create(
            nome="Grupo Vitrine",
            tipo=TipoCanal.WHATSAPP,
            identificador_externo="120363000000000001@g.us",
            aceita_shopee=True,
            envio_automatico_whatsapp=True,
            enviar_foto=True,
            estilo_mensagem=EstiloMensagemCanal.VITRINE_DESCONTO,
            operar_24h=True,
            pausado=False,
            usar_gancho_ia=False,
        )
        ConfiguracaoMotor.objects.update_or_create(pk=1, defaults={"pausa_global": False})
        self.obs, _ = registrar_observacao(
            plataforma=Plataforma.SHOPEE,
            vendedor_id="408653169",
            anuncio_id="52858085838",
            variante="padrao",
            titulo="Garrafa Térmica Cabo Madeira Para Café 1l",
            categoria="Casa e cozinha",
            url="https://shopee.com.br/product/408653169/52858085838",
            imagem_url="https://cf.shopee.com.br/file/teste.jpg",
            observado_em=self.agora,
            preco=Decimal("44.99"),
            preco_minimo_shopee=True,
            disponivel=True,
            elegivel=True,
        )
        self.conta = ContaAfiliado.objects.create(nome="Shopee", plataforma=Plataforma.SHOPEE)
        self.link, _ = registrar_link_afiliado(
            oferta=self.obs.oferta,
            canal=self.canal,
            conta=self.conta,
            url_afiliado="https://s.shopee.com.br/garrafa1l",
            etiqueta=self.canal.sub_id_shopee(),
        )

    def test_ponte_local_mapeia_delivery_mode_cartao_foto_texto_e_legado(self):
        for delivery_mode, foto, esperado in (
            ("card", b"jpeg", "cartao"),
            ("photo", b"jpeg", "foto"),
            ("text", None, "texto"),
            ("", b"jpeg", "foto"),
            ("", None, "texto"),
        ):
            payload = {"ok": True, "message_id": "MSG-1"}
            if delivery_mode:
                payload["delivery_mode"] = delivery_mode
            provedor = PonteLocal(
                base_url="http://127.0.0.1:3001",
                cliente_http=lambda _req, timeout=12, p=payload: _RespostaHttpFake(p),
            )
            msg_id = provedor.enviar(self.canal.identificador_externo, "Oferta", foto, 10)
            self.assertEqual(str(msg_id), "MSG-1")
            self.assertEqual(msg_id.modo_entrega, esperado)

    @patch("catalogo.servicos.conferir_anuncio_shopee")
    @patch("catalogo.entregas.baixar_e_preparar_foto_oferta", return_value=b"\xff\xd8\xff\xd9")
    def test_publicar_no_whatsapp_registra_modo_cartao_e_fallback_foto(self, _mock_foto, _mock_reval):
        pub, _ = enfileirar_para_curadoria(oferta=self.obs.oferta, canal=self.canal)
        aprovar_publicacao(pub, agora=self.agora)
        pub_env, enviada = publicar_no_whatsapp(
            pub,
            cliente_http=lambda _req, timeout=22: _RespostaHttpFake(
                {"ok": True, "message_id": "WA-CARD-1", "delivery_mode": "card"}
            ),
            agora=self.agora,
        )
        self.assertTrue(enviada)
        self.assertTrue(pub_env.enviada_com_foto)
        self.assertEqual(pub_env.modo_entrega, ModoEntregaPublicacao.CARTAO)

        res = despachar_midia_ou_texto_whatsapp(
            jid=self.canal.identificador_externo,
            texto="Oferta teste",
            imagem_url="https://cf.shopee.com.br/file/teste.jpg",
            enviar_foto=True,
            cliente_http=lambda _req, timeout=22: _RespostaHttpFake(
                {"ok": True, "message_id": "WA-PHOTO-1", "delivery_mode": "photo"}
            ),
        )
        self.assertEqual(res, ("WA-PHOTO-1", True))
        self.assertEqual(res.modo_entrega, "foto")

    def test_publicar_manualmente_registra_modo_manual(self):
        self.canal.envio_automatico_whatsapp = False
        self.canal.save(update_fields=["envio_automatico_whatsapp"])
        pub, _ = enfileirar_para_curadoria(oferta=self.obs.oferta, canal=self.canal)
        aprovar_publicacao(pub, agora=self.agora)
        pub_env, enviada = publicar_manualmente(pub, agora=self.agora)
        self.assertTrue(enviada)
        self.assertEqual(pub_env.modo_entrega, ModoEntregaPublicacao.MANUAL)

    @patch("catalogo.motor.conferir_anuncio_shopee")
    @patch("catalogo.motor.despachar_oferta")
    def test_motor_registra_modo_cartao_e_detalhe_legivel(self, mock_despacho, _mock_reval):
        mock_despacho.return_value = ResultadoEntrega("WA-MOTOR-1", True, "cartao")
        pub, _ = enfileirar_para_curadoria(oferta=self.obs.oferta, canal=self.canal)
        aprovar_publicacao(pub, agora=self.agora)
        execucao = executar_ciclo_motor(simular=False, agora=self.agora)
        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.PUBLICADA)
        self.assertEqual(pub.modo_entrega, ModoEntregaPublicacao.CARTAO)
        self.assertTrue(any("como cartão clicável" in d.get("detalhe", "") for d in execucao.decisoes))


class Etapa36TitulosERelevanciaTests(TestCase):
    def test_limpar_titulo_remove_cauda_truncada_e_ruido_preservando_modelo(self):
        fone = (
            "Senbenbao X55 Fones De Ouvido TWS Sono Sem Fio Bluetooth Display Led "
            "Alta Fidelidade Estéreo Cancelamento Ruído À Prova"
        )
        limpo_fone = limpar_titulo_seo_deterministico(fone, limite_chars=92)
        self.assertLessEqual(len(limpo_fone), 92)
        self.assertFalse(limpo_fone.endswith("À Prova"))
        for termo in ("X55", "TWS", "Bluetooth", "Led"):
            self.assertIn(termo, limpo_fone)

        bone = "Boné de Beisebol Unissex de Tecido Respirável Macio com Aba Curva - Ultraleve, Cores Disponíveis"
        limpo_bone = limpar_titulo_seo_deterministico(bone, limite_chars=92)
        self.assertLessEqual(len(limpo_bone), 92)
        self.assertNotIn("Cores Disponíveis", limpo_bone)
        self.assertIn("Boné de Beisebol", limpo_bone)
        self.assertIn("Aba Curva", limpo_bone)

    def test_limpar_titulo_nao_remove_medida_no_final(self):
        titulo_medida = (
            "Cobertor Antialérgico Estampado Microfibra Super Confortável Toque Macio "
            "Quarto Casal Padrão Extra Grande 200x180 cm"
        )
        limpo = limpar_titulo_seo_deterministico(titulo_medida, limite_chars=92)
        self.assertIn("200x180 cm", limpo)

    def test_ficha_produto_encurta_titulo_longo_sem_perder_especificacoes(self):
        oferta = SimpleNamespace(anuncio_id="40331456554", plataforma="shopee", variante="padrao")
        obs = SimpleNamespace(
            titulo=(
                "Senbenbao X55 Fones De Ouvido TWS Sono Sem Fio Bluetooth Display Led "
                "Alta Fidelidade Estéreo Cancelamento Ruído À Prova"
            )
        )
        ficha = ficha_produto(oferta, obs)
        self.assertLessEqual(len(ficha["produto"]), 92)
        self.assertIn("X55", ficha["produto"])
        self.assertNotIn("À Prova", ficha["produto"])

    def test_relevancia_bloqueia_infantil_em_pet_lenco_em_toalha_e_acessorio_avulso(self):
        # Piloto 2: brinquedo infantil em formato de cachorro em busca pet.
        self.assertTrue(
            incompatibilidade_busca(
                "brinquedo cachorro",
                "Brinquedo Cachorro Pelúcia Anda e Late Infantil Crianças Presente",
            )
        )
        self.assertEqual(
            incompatibilidade_busca(
                "brinquedo cachorro",
                "Mordedor Para Cachorro Filhote Borracha Natural Pet",
            ),
            "",
        )
        self.assertEqual(
            incompatibilidade_busca(
                "brinquedo gato",
                "Bola Interativa Automática para Gatos e Cães Brinquedo Elétrico",
            ),
            "",
        )

        # Piloto 3: toalha umedecida de bebê em busca por toalha de banho.
        self.assertTrue(
            incompatibilidade_busca(
                "toalha de banho",
                "Kit 5 Toalhas Umedecidas Turminha da Bagunça 120 Folhas com Tampa Lenço Umedecido",
            )
        )
        self.assertTrue(
            incompatibilidade_busca(
                "toalha de banho",
                "Toalha Umedecida Meu Bebê Ultra 500 Folhas",
            )
        )
        self.assertEqual(
            incompatibilidade_busca(
                "toalha de banho",
                "Toalha Banhão Gigante E Rosto 100% Algodão Alta Absorção",
            ),
            "",
        )
        self.assertEqual(
            incompatibilidade_busca(
                "toalha umedecida bebe",
                "Toalha Umedecida Meu Bebê Ultra 500 Folhas",
            ),
            "",
        )

        # Acessório/refil quando a busca pede o produto principal.
        self.assertTrue(
            incompatibilidade_busca(
                "fone bluetooth",
                "Capa Case Silicone Protetora para Fone Bluetooth TWS",
            )
        )
        self.assertTrue(
            incompatibilidade_busca(
                "garrafa termica",
                "Refil Ampola de Vidro para Garrafa Térmica 1L",
            )
        )
        self.assertEqual(
            incompatibilidade_busca(
                "garrafa termica",
                "Garrafa Térmica Inox 800ml com Tampa e Canudo",
            ),
            "",
        )
        self.assertEqual(
            incompatibilidade_busca(
                "capa fone bluetooth",
                "Capa Case Silicone Protetora para Fone Bluetooth TWS",
            ),
            "",
        )


class Etapa36ConciliacaoShopeeTests(TestCase):
    def setUp(self):
        self.agora = datetime(2026, 12, 29, 23, 0, tzinfo=dt_timezone.utc)
        self.canal_teste = CanalDestino.objects.create(
            nome="teste achadinhos",
            tipo=TipoCanal.WHATSAPP,
            identificador_externo="120363000000000001@g.us",
            aceita_shopee=True,
        )
        self.canal_casa = CanalDestino.objects.create(
            nome="Casa VIP",
            tipo=TipoCanal.TELEGRAM,
            identificador_externo="@casavip",
            sub_id_padrao="casavip",
            aceita_shopee=True,
        )

    def test_parsers_utm_e_status(self):
        self.assertEqual(extrair_sub_ids_utm("----"), [])
        self.assertEqual(
            extrair_sub_ids_utm("120363000000000001gus-piloto3---"),
            ["120363000000000001gus", "piloto3"],
        )
        self.assertEqual(normalizar_status_conversao_shopee("PENDING"), "pendente")
        self.assertEqual(normalizar_status_conversao_shopee("COMPLETED"), "aprovada")
        self.assertEqual(normalizar_status_conversao_shopee("UNPAID"), "cancelada")
        self.assertEqual(normalizar_status_conversao_shopee("UNKNOWN_X"), "outro")

    def test_buscar_conversoes_paginacao_scroll_e_fallback_campo_opcional(self):
        chamadas = []

        def transporte(query: str) -> dict:
            chamadas.append(query)
            if "orders {" in query:
                raise ErroShopee(
                    'Shopee Open API recusou a consulta: [10010] Cannot query field "orders" on type "ConversionReport".',
                    codigo="10010",
                )
            if "scrollId:" not in query:
                return {
                    "data": {
                        "conversionReport": {
                            "nodes": [
                                {
                                    "conversionId": 1001,
                                    "conversionStatus": "PENDING",
                                    "clickTime": int((self.agora - timedelta(hours=2)).timestamp()),
                                    "purchaseTime": int((self.agora - timedelta(hours=1)).timestamp()),
                                    "totalCommission": "4.5678",
                                    "netCommission": "4.5678",
                                    "utmContent": "120363000000000001gus-piloto3---",
                                }
                            ],
                            "pageInfo": {"scrollId": "SCR-2", "hasNextPage": True},
                        }
                    }
                }
            return {
                "data": {
                    "conversionReport": {
                        "nodes": [
                            {
                                "conversionId": 1002,
                                "conversionStatus": "COMPLETED",
                                "clickTime": int((self.agora - timedelta(hours=3)).timestamp()),
                                "purchaseTime": int((self.agora - timedelta(hours=2)).timestamp()),
                                "totalCommission": "12.50",
                                "utmContent": "----",
                            }
                        ],
                        "pageInfo": {"scrollId": "", "hasNextPage": False},
                    }
                }
            }

        res = buscar_conversoes_shopee(
            inicio=self.agora - timedelta(days=7),
            fim=self.agora,
            transporte=transporte,
        )
        self.assertEqual(res.paginas_consultadas, 2)
        self.assertEqual(len(res.registros), 2)
        self.assertEqual(res.registros[0]["conversion_id"], "1001")
        self.assertEqual(res.registros[0]["sub_ids"], ["120363000000000001gus", "piloto3"])
        self.assertEqual(res.registros[1]["status"], "aprovada")
        self.assertEqual(len(chamadas), 3)

    def test_sincronizar_conversoes_idempotente_atribuicao_e_metricas_ui(self):
        ts_compra = int((self.agora - timedelta(days=2)).timestamp())
        ts_clique = ts_compra - 60

        def lote_inicial(_query: str) -> dict:
            return {
                "data": {
                    "conversionReport": {
                        "nodes": [
                            {
                                "conversionId": "9001",
                                "conversionStatus": "PENDING",
                                "clickTime": ts_clique,
                                "purchaseTime": ts_compra,
                                "totalCommission": "5.2500",
                                "utmContent": "120363000000000001gus-piloto3---",
                                "orders": [
                                    {
                                        "orderId": "ORD-1",
                                        "orderStatus": "PENDING",
                                        "items": [
                                            {"itemId": 1, "itemName": "Boné Aba Curva", "actualAmount": "39.90", "qty": 1}
                                        ],
                                    }
                                ],
                            },
                            {
                                "conversionId": "9002",
                                "conversionStatus": "COMPLETED",
                                "clickTime": ts_clique,
                                "purchaseTime": ts_compra,
                                "totalCommission": "10.0000",
                                "utmContent": "casavip----",
                            },
                            {
                                "conversionId": "9003",
                                "conversionStatus": "UNPAID",
                                "clickTime": ts_clique,
                                "purchaseTime": ts_compra,
                                "totalCommission": "3.1000",
                                "utmContent": "----",
                            },
                        ],
                        "pageInfo": {"scrollId": "", "hasNextPage": False},
                    }
                }
            }

        res1 = sincronizar_conversoes_shopee(dias=7, transporte=lote_inicial, agora=self.agora)
        self.assertEqual((res1.criadas, res1.atualizadas, res1.atribuidas, res1.sem_atribuicao), (3, 0, 2, 1))
        self.assertEqual(ConversaoShopee.objects.count(), 3)

        # Segunda importação do mesmo período com atualização de status em 9001 — zero duplicatas!
        def lote_atualizado(_query: str) -> dict:
            dados = lote_inicial(_query)
            dados["data"]["conversionReport"]["nodes"][0]["conversionStatus"] = "COMPLETED"
            dados["data"]["conversionReport"]["nodes"][0]["totalCommission"] = "5.5000"
            return dados

        res2 = sincronizar_conversoes_shopee(dias=7, transporte=lote_atualizado, agora=self.agora)
        self.assertEqual((res2.criadas, res2.atualizadas), (0, 3))
        self.assertEqual(ConversaoShopee.objects.count(), 3)

        conv_9001 = ConversaoShopee.objects.get(conversion_id="9001")
        self.assertEqual(conv_9001.canal, self.canal_teste)
        self.assertEqual(conv_9001.status, StatusConversaoShopee.APROVADA)
        self.assertEqual(conv_9001.comissao_total, Decimal("5.5000"))
        self.assertEqual(conv_9001.valor_pedido, Decimal("39.90"))
        self.assertEqual(conv_9001.resumo_item, "Boné Aba Curva")

        conv_9002 = ConversaoShopee.objects.get(conversion_id="9002")
        self.assertEqual(conv_9002.canal, self.canal_casa)

        conv_9003 = ConversaoShopee.objects.get(conversion_id="9003")
        self.assertIsNone(conv_9003.canal)
        self.assertEqual(conv_9003.status, StatusConversaoShopee.CANCELADA)

        # Conferir tela de Métricas e endpoint POST de sincronização.
        user = get_user_model().objects.create_user(username="op36", is_staff=True)
        self.client.force_login(user)
        with patch("catalogo.views_hub.timezone.now", return_value=self.agora):
            resp = self.client.get(reverse("hub_metricas") + "?periodo=7")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Comissões Shopee por grupo (7 dias)")
        self.assertContains(resp, "teste achadinhos")
        self.assertContains(resp, "Casa VIP")
        self.assertContains(resp, "Sem atribuição")
        self.assertContains(resp, "15,50")
        self.assertContains(resp, "3,10")

        with patch.dict(os.environ, {"ACHADINHOS_SHOPEE_APP_ID": "id", "ACHADINHOS_SHOPEE_SECRET": "sec"}), \
             patch("catalogo.views_hub.sincronizar_conversoes_shopee", return_value=res2):
            post_json = self.client.post(
                reverse("hub_api_sincronizar_conversoes_shopee"),
                json.dumps({"periodo": 7}),
                content_type="application/json",
            )
        self.assertEqual(post_json.status_code, 200)
        self.assertTrue(post_json.json()["ok"])
        self.assertEqual(post_json.json()["atualizadas"], 3)

    def test_comando_sincronizar_conversoes_shopee(self):
        with self.assertRaises(CommandError):
            call_command("sincronizar_conversoes_shopee", "--dias", "120")
        saida = io.StringIO()
        with patch(
            "catalogo.management.commands.sincronizar_conversoes_shopee.sincronizar_conversoes_shopee"
        ) as mock_sync:
            mock_sync.return_value = SimpleNamespace(
                total_processadas=4,
                criadas=3,
                atualizadas=1,
                atribuidas=2,
                sem_atribuicao=2,
                paginas_consultadas=1,
                truncado=False,
            )
            call_command("sincronizar_conversoes_shopee", "--dias", "7", stdout=saida)
        self.assertIn("4 conversões", saida.getvalue())
        self.assertIn("2 sem atribuição", saida.getvalue())
