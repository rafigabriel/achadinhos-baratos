"""Testes da Etapa 7: API e Extensão 1-Clique, Auto-Token + Radar ML e Controle Mobile."""

from decimal import Decimal
import json
import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalogo.captura import capturar_oferta_1clique, extrair_identidade_url_oferta
from catalogo.conectores.mercado_livre import (
    ErroHTTP,
    consultar_radar_top20_ml,
    limpar_cache_token_ml,
    obter_token_ml_automatico,
)
from catalogo.models import (
    CanalDestino,
    ConfiguracaoMotor,
    Cupom,
    EstadoPublicacao,
    EstiloMensagemCanal,
    OrigemLink,
    Plataforma,
    Publicacao,
    TipoCanal,
)
from catalogo.motor import executar_ciclo_motor


class Etapa7ExtensaoMobileRadarTests(TestCase):
    def setUp(self):
        limpar_cache_token_ml()
        User = get_user_model()
        self.staff = User.objects.create_user(
            username="operador_etapa7",
            password="senha-forte-local-123",
            is_staff=True,
        )
        self.canal = CanalDestino.objects.create(
            nome="Telegram Teste BeneBenito",
            tipo=TipoCanal.TELEGRAM,
            identificador_externo="@BeneBenito",
            publico=True,
            aceita_mercado_livre=True,
            aceita_shopee=True,
            sub_id_padrao="tg_bene",
            operar_24h=True,
            estilo_mensagem=EstiloMensagemCanal.DESTAQUE,
            enviar_foto=False,
        )

    def tearDown(self):
        limpar_cache_token_ml()

    def test_seguranca_autenticacao_e_cors_api_extensao(self):
        url_ctx = reverse("api_extensao_contexto")

        with mock.patch.dict(os.environ, {"ACHADINHOS_EXTENSAO_TOKEN": "segredo-local-777"}):
            # 1. Sem token -> 401
            r_sem = self.client.get(url_ctx)
            self.assertEqual(r_sem.status_code, 401)

            # 2. Token errado -> 401
            r_err = self.client.get(url_ctx, HTTP_X_ACHADINHOS_TOKEN="errado")
            self.assertEqual(r_err.status_code, 401)

            # 3. Sessão staff SEM cabeçalho anti-CSRF -> 401 (protege contra CSRF de sites externos)
            self.client.force_login(self.staff)
            r_csrf = self.client.get(url_ctx)
            self.assertEqual(r_csrf.status_code, 401)
            self.client.logout()

            # 4. Token válido + Origin chrome-extension:// -> 200 e CORS restrito à extensão
            origem_ext = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
            r_ok = self.client.get(
                url_ctx,
                HTTP_X_ACHADINHOS_TOKEN="segredo-local-777",
                HTTP_ORIGIN=origem_ext,
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(r_ok["Access-Control-Allow-Origin"], origem_ext)
            dados = r_ok.json()
            self.assertTrue(dados["ok"])
            self.assertEqual(len(dados["canais"]), 1)

            # 5. Origin de site externo comum nunca recebe Access-Control-Allow-Origin
            r_site = self.client.get(
                url_ctx,
                HTTP_X_ACHADINHOS_TOKEN="segredo-local-777",
                HTTP_ORIGIN="https://site-malicioso.exemplo",
            )
            self.assertNotIn("Access-Control-Allow-Origin", r_site)

    def test_captura_1clique_ml_com_cupom_e_disparo_pelo_motor_sem_chrome(self):
        url_cap = reverse("api_extensao_capturar")
        payload = {
            "url": "https://www.mercadolivre.com.br/fone-bluetooth-esportivo/up/MLBU5659825187?pdp_filters=item_id:MLB888777666#polycard",
            "titulo": "Fone Bluetooth Esportivo Prova D'água",
            "preco": "R$ 89,90",
            "categoria": "Eletrônicos",
            "url_afiliado": "https://meli.la/2TesteEtapa7",
            "canais_ids": [self.canal.pk],
            "aprovar_direto": True,
            "cupom": {
                "codigo": "som20",
                "tipo_desconto": "percentual",
                "valor_desconto": "20",
                "teto_desconto": "10,00",
                "somente_pix": True,
            },
        }

        with mock.patch.dict(
            os.environ,
            {
                "ACHADINHOS_EXTENSAO_TOKEN": "tok-etapa7",
                "ACHADINHOS_TELEGRAM_TOKEN": "123456:TOKEN_FAKE_TESTE",
            },
        ):
            resp = self.client.post(
                url_cap,
                data=json.dumps(payload),
                content_type="application/json",
                HTTP_X_ACHADINHOS_TOKEN="tok-etapa7",
            )
            self.assertEqual(resp.status_code, 200, resp.content)
            corpo = resp.json()
            self.assertTrue(corpo["ok"])
            self.assertEqual(corpo["anuncio_id"], "MLB888777666")
            self.assertEqual(corpo["cupom_codigo"], "SOM20")
            self.assertEqual(len(corpo["publicacoes"]), 1)

            pub_info = corpo["publicacoes"][0]
            self.assertEqual(pub_info["estado"], EstadoPublicacao.APROVADA)
            self.assertEqual(pub_info["preco_referencia"], "89.90")
            self.assertEqual(pub_info["preco_final"], "79.90")

            pub = Publicacao.objects.select_related("link_afiliado").get(pk=pub_info["publicacao_id"])
            self.assertEqual(pub.link_afiliado.origem, OrigemLink.EXTENSAO_CHROME)
            self.assertIn("SOM20", pub.texto_mensagem)
            self.assertIn("https://meli.la/2TesteEtapa7", pub.texto_mensagem)

            # Com o Chrome fechado, o motor despacha a oferta capturada automaticamente
            import io

            envios_tg = []

            def transporte_tg_falso(requisicao, timeout=None):
                envios_tg.append(requisicao.full_url)
                msg_id = 900 + len(envios_tg)
                return io.BytesIO(
                    json.dumps({"ok": True, "result": {"message_id": msg_id}}).encode("utf-8")
                )

            ciclo = executar_ciclo_motor(
                simular=False,
                canal_id=self.canal.pk,
                cliente_http=transporte_tg_falso,
            )
            self.assertEqual(ciclo.enviadas, 1)
            pub.refresh_from_db()
            self.assertEqual(pub.estado, EstadoPublicacao.PUBLICADA)
            self.assertEqual(pub.id_mensagem_externa, "901")
            self.assertEqual(len(envios_tg), 1)

            # No dia seguinte (+8h, sem reconferência), o motor respeita a validade da observação e não envia preço velho
            payload_dia2 = {
                **payload,
                "url": "https://produto.mercadolivre.com.br/MLB-777666555-caixa-som-bluetooth",
                "titulo": "Caixa de Som Bluetooth Portátil",
                "url_afiliado": "https://meli.la/2CaixaSom7",
            }
            resp2 = self.client.post(
                url_cap,
                data=json.dumps(payload_dia2),
                content_type="application/json",
                HTTP_X_ACHADINHOS_TOKEN="tok-etapa7",
            )
            pub2_id = resp2.json()["publicacoes"][0]["publicacao_id"]
            amanha = timezone.now() + timezone.timedelta(hours=8)
            ciclo_vencido = executar_ciclo_motor(
                simular=False,
                agora=amanha,
                canal_id=self.canal.pk,
                cliente_http=transporte_tg_falso,
            )
            self.assertEqual(ciclo_vencido.enviadas, 0)
            pub2 = Publicacao.objects.get(pk=pub2_id)
            self.assertEqual(pub2.estado, EstadoPublicacao.EM_REVISAO)

    def test_captura_1clique_shopee_gera_shortlink_automatico_e_alinha_identidade(self):
        ident = extrair_identidade_url_oferta(
            "https://shopee.com.br/Copo-Termico-Inox-i.1350045638.45963749827?sp_atk=abc"
        )
        self.assertEqual(ident["plataforma"], Plataforma.SHOPEE)
        self.assertEqual(ident["vendedor_id"], "1350045638")
        self.assertEqual(ident["anuncio_id"], "45963749827")
        self.assertEqual(ident["url"], "https://shopee.com.br/product/1350045638/45963749827")

        def transporte_sh_falso(query):
            self.assertIn("generateShortLink", query)
            self.assertIn("tgbene", query)
            return {
                "data": {
                    "generateShortLink": {
                        "shortLink": "https://s.shopee.com.br/Auto777Link"
                    }
                }
            }

        resultado = capturar_oferta_1clique(
            {
                "url": "https://shopee.com.br/Copo-Termico-Inox-i.1350045638.45963749827",
                "titulo": "Copo Térmico Inox 1200ml",
                "preco": "34,98",
                "categoria": "Casa e cozinha",
                "canais_ids": [self.canal.pk],
                "aprovar_direto": True,
            },
            transporte_shopee=transporte_sh_falso,
        )
        self.assertEqual(len(resultado.publicacoes), 1)
        self.assertEqual(resultado.publicacoes[0].estado, EstadoPublicacao.APROVADA)
        self.assertEqual(resultado.publicacoes[0].url_afiliado, "https://s.shopee.com.br/Auto777Link")

    def test_importacao_cupons_avulsos_via_api(self):
        url_cp = reverse("api_extensao_cupons")
        with mock.patch.dict(os.environ, {"ACHADINHOS_EXTENSAO_TOKEN": "tok-cp"}):
            r = self.client.post(
                url_cp,
                data=json.dumps(
                    {
                        "cupons": [
                            {
                                "plataforma": "shopee",
                                "codigo": "achado15",
                                "tipo_desconto": "fixo",
                                "valor_desconto": "15,00",
                                "pedido_minimo": "60,00",
                                "valido_ate_horas": 12,
                            }
                        ]
                    }
                ),
                content_type="application/json",
                HTTP_X_ACHADINHOS_TOKEN="tok-cp",
            )
            self.assertEqual(r.status_code, 200, r.content)
            dados = r.json()
            self.assertEqual(dados["importados"], 1)
            cupom = Cupom.objects.get(codigo="ACHADO15")
            self.assertEqual(cupom.valor_desconto, Decimal("15.00"))
            self.assertEqual(cupom.pedido_minimo, Decimal("60.00"))
            self.assertIsNotNone(cupom.valido_ate)

    def test_auto_token_client_credentials_e_radar_top20_ml_resiliente_a_403(self):
        chamadas_oauth = []

        def oauth_falso(app_id, secret):
            chamadas_oauth.append((app_id, secret))
            return {"access_token": "APP_USR-TOKEN-AUTO-123", "expires_in": 21600}

        with mock.patch.dict(
            os.environ,
            {"ACHADINHOS_ML_APP_ID": "111222", "ACHADINHOS_ML_SECRET": "segredo-ml"},
            clear=False,
        ):
            t1 = obter_token_ml_automatico(transporte_oauth=oauth_falso)
            t2 = obter_token_ml_automatico(transporte_oauth=oauth_falso)
            self.assertEqual(t1, "APP_USR-TOKEN-AUTO-123")
            self.assertEqual(t2, "APP_USR-TOKEN-AUTO-123")
            self.assertEqual(len(chamadas_oauth), 1)  # Reaproveitou do cache em memória!

        def api_ml_falsa(caminho):
            if caminho == "/highlights/MLB/category/MLB1574":
                return {
                    "query_data": {
                        "id": "MLB1574",
                        "highlight_type": "BEST_SELLER",
                        "criteria": "CATEGORY",
                    },
                    "content": [
                        {"id": "MLB17001072", "position": 1, "type": "PRODUCT"},
                        {"id": "MLB4002919471", "position": 2, "type": "ITEM"},
                        {"id": "MLBU3419246078", "position": 3, "type": "USER_PRODUCT"},
                    ],
                }
            if caminho == "/products/MLB17001072":
                return {
                    "id": "MLB17001072",
                    "name": "Lava Roupas Líquido Omo 7L",
                    "permalink": "",
                    "domain_id": "MLB-LAUNDRY_DETERGENTS",
                    "buy_box_winner": None,
                    "pictures": [{"url": "http://http2.mlstatic.com/D_NQ_NP_123-F.jpg"}],
                }
            raise ErroHTTP(403)  # Simula PolicyAgent bloqueando /items e /user-products

        radar = consultar_radar_top20_ml("MLB1574", limite=5, transporte=api_ml_falsa)
        self.assertEqual(len(radar.itens), 3)
        self.assertEqual(radar.itens[0].titulo, "Lava Roupas Líquido Omo 7L")
        self.assertEqual(radar.itens[0].url, "https://www.mercadolivre.com.br/p/MLB17001072")
        self.assertEqual(radar.itens[0].imagem_url, "https://http2.mlstatic.com/D_NQ_NP_123-F.jpg")
        self.assertFalse(radar.itens[0].detalhe_restrito)

        # Mesmo com HTTP 403 do PolicyAgent, os itens #2 e #3 continuam clicáveis no Radar!
        self.assertTrue(radar.itens[1].detalhe_restrito)
        self.assertEqual(radar.itens[1].url, "https://produto.mercadolivre.com.br/MLB-4002919471")
        self.assertTrue(radar.itens[2].detalhe_restrito)
        self.assertEqual(radar.itens[2].url, "https://www.mercadolivre.com.br/up/MLBU3419246078")

    def test_painel_controle_mobile_pausa_captura_e_acoes(self):
        # Exige login staff
        r_anon = self.client.get(reverse("painel_controle_mobile"))
        self.assertEqual(r_anon.status_code, 302)

        self.client.force_login(self.staff)
        r_get = self.client.get(reverse("painel_controle_mobile"))
        self.assertEqual(r_get.status_code, 200)
        self.assertContains(r_get, "Telegram Teste BeneBenito")

        # Pausa global em 1 toque
        self.client.post(
            reverse("acao_controle_mobile"),
            {"acao": "alternar_pausa_global", "aba": "aprovada"},
        )
        self.assertTrue(ConfiguracaoMotor.obter().pausa_global)

        # Pausa canal individual em 1 toque
        self.client.post(
            reverse("acao_controle_mobile"),
            {"acao": "alternar_pausa_canal", "canal_id": self.canal.pk, "aba": "aprovada"},
        )
        self.canal.refresh_from_db()
        self.assertTrue(self.canal.pausado)

        # Captura rápida pelo formulário mobile
        r_cap = self.client.post(
            reverse("capturar_controle_mobile"),
            {
                "url": "https://produto.mercadolivre.com.br/MLB-123456789-luminaria-mesa-led",
                "titulo": "Luminária de Mesa LED Articulada",
                "preco": "45,90",
                "categoria": "Casa",
                "url_afiliado": "https://meli.la/2LumLed",
                "canais_ids": [self.canal.pk],
                "modo_fila": "aprovar",
            },
        )
        self.assertEqual(r_cap.status_code, 302)
        pub = Publicacao.objects.get(oferta__anuncio_id="MLB123456789")
        self.assertEqual(pub.estado, EstadoPublicacao.APROVADA)

        # Descarta em 1 toque pelo mobile
        self.client.post(
            reverse("acao_controle_mobile"),
            {"acao": "descartar_pub", "pub_id": pub.pk, "aba": "aprovada"},
        )
        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.DESCARTADA)
