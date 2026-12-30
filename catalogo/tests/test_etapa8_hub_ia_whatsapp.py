import base64
import io
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.error import URLError
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import get_commands
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from PIL import Image

from catalogo.apresentacao import (
    formatar_gancho_publicacao,
    gerar_copy_conversao_oferta,
    gerar_gancho_oferta,
    limpar_titulo_seo_deterministico,
    normalizar_imagem_oferta,
)
from catalogo.conectores.shopee import buscar_ofertas_shopee
from catalogo.models import (
    BuscaSalva,
    CanalDestino,
    ContaAfiliado,
    Cupom,
    EstadoPublicacao,
    EstiloMensagemCanal,
    Oferta,
    Plataforma,
    Publicacao,
    TipoCanal,
    TipoDescontoCupom,
)
from catalogo.motor import executar_ciclo_motor
from catalogo.servicos import (
    aprovar_publicacao,
    enfileirar_para_curadoria,
    publicar_no_whatsapp,
    registrar_link_afiliado,
    registrar_observacao,
)
from catalogo.whatsapp import ErroWhatsAppIncerto
from catalogo.provedores.bridge import _requisitar_bridge


def _png_bytes_teste() -> bytes:
    img = Image.new("RGB", (420, 420), (30, 140, 90))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _RespMock:
    def __init__(self, bruto: bytes):
        self._bruto = bruto

    def read(self, n=-1):
        return self._bruto if n < 0 else self._bruto[:n]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _RespJsonMock(_RespMock):
    def __init__(self, obj: dict):
        super().__init__(json.dumps(obj).encode("utf-8"))


class InicializacaoBridgeTests(SimpleTestCase):
    def test_runserver_do_hub_tem_precedencia_sobre_staticfiles(self):
        self.assertEqual(get_commands()["runserver"], "catalogo")

    def test_timeout_apos_iniciar_ponte_mantem_resultado_do_envio_incerto(self):
        with (
            patch("catalogo.provedores.bridge.abrir_http", side_effect=[
                URLError(ConnectionRefusedError()), TimeoutError(),
            ]) as http,
            patch("catalogo.provedores.bridge.garantir_bridge_whatsapp_local", return_value=True) as iniciar,
            self.assertRaises(ErroWhatsAppIncerto),
        ):
            _requisitar_bridge("/send", metodo="POST", operacao_envio=True)

        self.assertEqual(http.call_count, 2)
        iniciar.assert_called_once()


class HubCopyIAWhatsAppTests(TestCase):
    base_em = datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc)

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.staff = User.objects.create_superuser(
            username="operador_hub",
            email="op@local.test",
            password="senha_forte_teste_123",
        )
        cls.conta_sh = ContaAfiliado.objects.create(
            nome="Shopee Hub",
            plataforma=Plataforma.SHOPEE,
        )
        cls.conta_ml = ContaAfiliado.objects.create(
            nome="ML Hub",
            plataforma=Plataforma.MERCADO_LIVRE,
        )
        cls.canal_wa_vitrine = CanalDestino.objects.create(
            nome="WhatsApp VIP #1",
            tipo=TipoCanal.WHATSAPP,
            identificador_externo="120363000111222@g.us",
            envio_automatico_whatsapp=True,
            publico=True,
            aceita_shopee=True,
            aceita_mercado_livre=True,
            operar_24h=True,
            intervalo_minimo_segundos=180,
            estilo_mensagem=EstiloMensagemCanal.VITRINE_DESCONTO,
            texto_marca_foto="@VipAchados",
            usar_gancho_ia=False,
        )
        cls.canal_wa_direto = CanalDestino.objects.create(
            nome="WhatsApp VIP #2",
            tipo=TipoCanal.WHATSAPP,
            identificador_externo="120363000333444@g.us",
            envio_automatico_whatsapp=True,
            publico=True,
            aceita_shopee=True,
            aceita_mercado_livre=True,
            operar_24h=True,
            intervalo_minimo_segundos=180,
            estilo_mensagem=EstiloMensagemCanal.DIRETO_RAPIDO,
            usar_gancho_ia=False,
        )

    def test_copy_ia_json_frase_natural_e_bloqueio_de_numeros_inventados(self):
        # 1. JSON válido do Gemini com gancho + título enxuto preservando números reais
        def gemini_ok(req, timeout=8):
            texto_json = json.dumps(
                {
                    "gancho": "Pra organizar a mala é uma beleza 🛍️",
                    "titulo_limpo": "Sacos a Vácuo Kit 10 Unidades",
                }
            )
            return _RespJsonMock(
                {"candidates": [{"content": {"parts": [{"text": texto_json}]}}]}
            )

        res = gerar_copy_conversao_oferta(
            titulo="Saco A Vácuo Kit 10 Unidades Organizador Roupa Mala Viagem Envio Imediato Promoção",
            categoria="Casa e organização",
            usar_ia=True,
            api_key="chave_teste",
            cliente_http=gemini_ok,
        )
        self.assertTrue(res.usou_ia)
        self.assertEqual(res.gancho, "Pra organizar a mala é uma beleza")
        self.assertEqual(res.titulo_limpo, "Sacos a Vácuo Kit 10 Unidades")

        # 2. Se a IA alucinar preço no gancho e inventar "Kit 50" ausente do original -> fallback seguro!
        def gemini_alucinado(req, timeout=8):
            texto_json = json.dumps(
                {
                    "gancho": "SÓ R$ 19,90 COM 70% OFF HOJE!",
                    "titulo_limpo": "Sacos a Vácuo Kit 50 Unidades",
                }
            )
            return _RespJsonMock(
                {"candidates": [{"content": {"parts": [{"text": texto_json}]}}]}
            )

        res_seguro = gerar_copy_conversao_oferta(
            titulo="Saco A Vácuo Kit 10 Unidades Organizador Mala Envio Imediato",
            categoria="Viagem",
            usar_ia=True,
            api_key="chave_teste",
            cliente_http=gemini_alucinado,
        )
        self.assertFalse(res_seguro.usou_ia)
        self.assertNotIn("19,90", res_seguro.gancho)
        self.assertNotIn("50", res_seguro.titulo_limpo)
        self.assertIn("10", res_seguro.titulo_limpo)

    def test_copy_de_neutralizador_rejeita_promessas_e_indicacao_para_pet_sem_evidencia(self):
        titulo = "Neutralizador de Odores Hydeall Soft Premium 2 Litros"
        alternativas = (
            "Casa sem cheiro de pet nunca mais",
            "Adequado para ambientes com cachorros",
            "Elimina todos os odores da casa",
        )
        for gancho in alternativas:
            with self.subTest(gancho=gancho):
                def gemini(req, timeout=8):
                    texto = json.dumps({"gancho": gancho, "titulo_limpo": titulo})
                    return _RespJsonMock({"candidates": [{"content": {"parts": [{"text": texto}]}}]})

                resultado = gerar_copy_conversao_oferta(
                    titulo=titulo, categoria="Produtos Pet", usar_ia=True, api_key="teste", cliente_http=gemini,
                )
                self.assertEqual(resultado.gancho, "Um aliado para controlar odores no dia a dia")
                self.assertEqual(resultado.titulo_limpo, titulo)

    def test_gancho_simples_usa_mesma_validacao_e_aceita_utilidade_confirmada(self):
        titulo = "Neutralizador de Odores para Ambientes com Pets 2 Litros"

        def gerar(texto):
            def gemini(req, timeout=6):
                return _RespJsonMock({"candidates": [{"content": {"parts": [{"text": texto}]}}]})

            return gerar_gancho_oferta(
                titulo=titulo, categoria="Produtos Pet", usar_ia=True, api_key="teste", cliente_http=gemini,
            )

        self.assertEqual(gerar("Cheiro de pet nunca mais"), "Um aliado para controlar odores no dia a dia")
        self.assertEqual(gerar("Para ajudar a controlar odores em ambientes com pets"), "Para ajudar a controlar odores em ambientes com pets")

    def test_ganchos_variam_por_oferta_e_desconto_forte_sobrescreve_a_variacao(self):
        origem = "UM ALIADO PARA CONTROLAR ODORES NO DIA A DIA 🐶✨"
        frase = "Um aliado para controlar odores no dia a dia"
        estilos = {
            formatar_gancho_publicacao(origem, identidade=str(produto), desconto_pct=39)
            for produto in range(12)
        }
        self.assertEqual(estilos, {frase, f"{frase} 🛍️", f"{frase.upper()} ✨"})
        self.assertEqual(
            formatar_gancho_publicacao(origem, identidade="0", desconto_pct=40, negrito=True),
            f"🔥 *{frase.upper()}*",
        )
        self.assertEqual(
            formatar_gancho_publicacao(origem, identidade="0", desconto_pct=40),
            f"🔥 {frase.upper()}",
        )

    def test_templates_vitrine_desconto_e_direto_rapido_no_whatsapp(self):
        # Caso 1: Estilo Vitrine Desconto (Shopee c/ 28% OFF da loja: De R$ 89,90 Por R$ 64,73)
        obs_sh, _ = registrar_observacao(
            plataforma=Plataforma.SHOPEE,
            anuncio_id="SH-CONJ-01",
            vendedor_id="loja-moda",
            variante="padrao",
            titulo="Conjunto Feminino Colete Invertido e Short Saia G2 Crepe Premium Envio Imediato",
            categoria="Moda feminina",
            url="https://shopee.com.br/product/11/22",
            imagem_url="https://cf.shopee.com.br/file/conj1",
            observado_em=self.base_em,
            preco=Decimal("64.73"),
            preco_original=Decimal("89.90"),
            desconto_loja_percentual=28,
            disponivel=True,
            elegivel=True,
        )
        registrar_link_afiliado(
            oferta=obs_sh.oferta,
            conta=self.conta_sh,
            canal=self.canal_wa_vitrine,
            url_afiliado="https://s.shopee.com.br/3qPJtrNfvh",
            gerado_em=self.base_em,
        )
        pub_vitrine, _ = enfileirar_para_curadoria(
            oferta=obs_sh.oferta,
            canal=self.canal_wa_vitrine,
            criada_em=self.base_em,
        )
        self.assertNotIn("28% DE DESCONTO", pub_vitrine.texto_mensagem)
        self.assertTrue(pub_vitrine.texto_mensagem.startswith("*"))
        self.assertFalse(pub_vitrine.texto_mensagem.startswith("🔥 "))
        self.assertIn("De: ~R$ 89,90~", pub_vitrine.texto_mensagem)
        self.assertIn("💥 *Por: R$ 64,73*", pub_vitrine.texto_mensagem)
        self.assertIn("🛒 *Compre aqui:* https://s.shopee.com.br/3qPJtrNfvh", pub_vitrine.texto_mensagem)
        self.assertNotIn("publicidade", pub_vitrine.texto_mensagem.lower())
        self.assertNotIn("Posso receber comissão", pub_vitrine.texto_mensagem)

        # Caso 2: Estilo Direto / Lobão (ML c/ preço riscado R$ 85 -> R$ 40 + Cupom R$ 9 = R$ 31 / -64%)
        Cupom.objects.create(
            nome="Meli Super",
            codigo="MELISUPERCLUB",
            plataforma=Plataforma.MERCADO_LIVRE,
            tipo_desconto=TipoDescontoCupom.FIXO,
            valor_desconto=Decimal("9.00"),
        )
        obs_ml, _ = registrar_observacao(
            plataforma=Plataforma.MERCADO_LIVRE,
            anuncio_id="MLB123999",
            vendedor_id="loja-ml",
            variante="padrao",
            titulo="Sacos A Vácuo Kit 10 Unidades Viagem Mala",
            categoria="Viagem",
            url="https://produto.mercadolivre.com.br/MLB-123999",
            observado_em=self.base_em,
            preco=Decimal("40.00"),
            preco_original=Decimal("85.00"),
            disponivel=True,
            elegivel=True,
        )
        registrar_link_afiliado(
            oferta=obs_ml.oferta,
            conta=self.conta_ml,
            canal=self.canal_wa_direto,
            url_afiliado="https://meli.la/1QHuQbW",
            gerado_em=self.base_em,
        )
        pub_direta, _ = enfileirar_para_curadoria(
            oferta=obs_ml.oferta,
            canal=self.canal_wa_direto,
            criada_em=self.base_em,
        )
        self.assertIn("💵 De ~R$ 85,00~ por *R$ 31,00* (-64%)", pub_direta.texto_mensagem)
        primeira_linha = pub_direta.texto_mensagem.splitlines()[0]
        self.assertTrue(primeira_linha.startswith("🔥 *"))
        self.assertTrue(primeira_linha.endswith("*"))
        self.assertTrue(primeira_linha.isupper())
        self.assertIn("🎟️ Cupom: *MELISUPERCLUB*", pub_direta.texto_mensagem)
        self.assertIn("👉 https://meli.la/1QHuQbW", pub_direta.texto_mensagem)
        self.assertNotIn("Publicidade", pub_direta.texto_mensagem)
        self.assertNotIn("Posso receber comissão", pub_direta.texto_mensagem)

    def test_shopee_conector_nao_inventa_preco_original_por_price_discount_rate(self):
        def transporte_falso(query: str) -> dict:
            self.assertIn("priceDiscountRate", query)
            return {
                "data": {
                    "productOfferV2": {
                        "nodes": [
                            {
                                "itemId": "555001",
                                "shopId": "88801",
                                "productName": "Conjunto Feminino Plus",
                                "priceMin": "64.73",
                                "priceDiscountRate": 28,
                                "commissionRate": "0.12",
                                "sales": 410,
                                "imageUrl": "https://cf.shopee.com.br/file/abc",
                                "productLink": "https://shopee.com.br/product/88801/555001",
                            }
                        ]
                    }
                }
            }

        lote = buscar_ofertas_shopee(observado_em=self.base_em, transporte=transporte_falso)
        self.assertEqual(len(lote.registros), 1)
        reg = lote.registros[0]
        self.assertEqual(reg["desconto_loja_percentual"], 28)
        self.assertIsNone(reg["preco_original"])

    def test_transporte_whatsapp_motor_reserva_duravel_cadencia_chip_e_foto_sem_carimbo(self):
        # Cria 1 oferta aprovada em cada um dos 2 grupos de WhatsApp do mesmo chip (whatsapp:padrao)
        for idx, canal in enumerate((self.canal_wa_vitrine, self.canal_wa_direto), start=1):
            obs, _ = registrar_observacao(
                plataforma=Plataforma.SHOPEE,
                anuncio_id=f"SH-WA-{idx}",
                vendedor_id="loja-wa",
                variante="padrao",
                titulo=f"Garrafa Térmica Inox {idx}00ml",
                categoria="Cozinha",
                url=f"https://shopee.com.br/product/99/100{idx}",
                imagem_url="https://cf.shopee.com.br/file/garrafa",
                observado_em=self.base_em,
                preco=Decimal("49.90"),
                disponivel=True,
                elegivel=True,
            )
            registrar_link_afiliado(
                oferta=obs.oferta,
                conta=self.conta_sh,
                canal=canal,
                url_afiliado=f"https://s.shopee.com.br/wa{idx}",
                gerado_em=self.base_em,
            )
            pub, _ = enfileirar_para_curadoria(oferta=obs.oferta, canal=canal, criada_em=self.base_em)
            aprovar_publicacao(pub, agora=self.base_em + timedelta(seconds=5))

        disparos_bridge = []

        def bridge_ok(req, timeout=22):
            corpo = json.loads(req.data.decode("utf-8"))
            disparos_bridge.append((req.full_url, corpo))
            return _RespJsonMock({"ok": True, "message_id": f"WA-MSG-{len(disparos_bridge)}"})

        img_mock = lambda req, timeout=10: _RespMock(_png_bytes_teste())

        # Ciclo 1: envia apenas no Grupo 1 (com foto em base64) e retém o Grupo 2 pela cadência anti-ban do mesmo chip!
        t_ciclo1 = self.base_em + timedelta(minutes=1)
        exec1 = executar_ciclo_motor(
            simular=False,
            agora=t_ciclo1,
            cliente_http=bridge_ok,
            cliente_imagem=img_mock,
        )
        self.assertEqual(exec1.enviadas, 1)
        self.assertEqual(exec1.retidas, 1)
        self.assertEqual(len(disparos_bridge), 1)
        self.assertTrue(disparos_bridge[0][0].endswith("/send-media"))
        self.assertEqual(disparos_bridge[0][1]["jid"], "120363000111222@g.us")
        self.assertEqual(
            base64.b64decode(disparos_bridge[0][1]["imagem_base64"]),
            normalizar_imagem_oferta(_png_bytes_teste()),
        )

        # Ciclo 2 após 4 minutos (> 180s + variação): libera e envia no Grupo 2!
        t_ciclo2 = t_ciclo1 + timedelta(minutes=4)
        exec2 = executar_ciclo_motor(
            simular=False,
            agora=t_ciclo2,
            cliente_http=bridge_ok,
            cliente_imagem=img_mock,
        )
        self.assertEqual(exec2.enviadas, 1)
        self.assertEqual(len(disparos_bridge), 2)
        self.assertEqual(disparos_bridge[1][1]["jid"], "120363000333444@g.us")

        # Se a ponte local estiver desligada (ConnectionRefusedError), não trava em ENVIO_INCERTO: mantém APROVADA!
        obs3, _ = registrar_observacao(
            plataforma=Plataforma.SHOPEE,
            anuncio_id="SH-WA-OFFLINE",
            vendedor_id="loja-wa",
            variante="padrao",
            titulo="Pote Hermético Vidro",
            categoria="Cozinha",
            url="https://shopee.com.br/product/99/3003",
            observado_em=t_ciclo2,
            preco=Decimal("29.90"),
            disponivel=True,
            elegivel=True,
        )
        registrar_link_afiliado(
            oferta=obs3.oferta,
            conta=self.conta_sh,
            canal=self.canal_wa_vitrine,
            url_afiliado="https://s.shopee.com.br/wa3003",
            gerado_em=t_ciclo2,
        )
        pub3, _ = enfileirar_para_curadoria(oferta=obs3.oferta, canal=self.canal_wa_vitrine, criada_em=t_ciclo2)
        pub3 = aprovar_publicacao(pub3, agora=t_ciclo2 + timedelta(seconds=5))

        def bridge_desligada(req, timeout=18):
            raise ConnectionRefusedError(10061, "Conexão recusada em 127.0.0.1:3001")

        with self.assertRaises(Exception):
            publicar_no_whatsapp(pub3, agora=t_ciclo2 + timedelta(minutes=5), cliente_http=bridge_desligada)
        pub3.refresh_from_db()
        self.assertEqual(pub3.estado, EstadoPublicacao.APROVADA)

    def test_telas_e_apis_do_achadinhos_hub_respondem_com_sucesso(self):
        self.client.force_login(self.staff)

        for rota in (
            reverse("hub_dashboard"),
            reverse("hub_garimpo"),
            reverse("hub_fila"),
            reverse("hub_canais"),
            reverse("hub_automacao"),
            reverse("hub_metricas"),
        ):
            resp = self.client.get(rota)
            self.assertEqual(resp.status_code, 200, f"Falha ao carregar {rota}")

        # Salvar regra de Piloto 24h direto pelo botão do Garimpo Shopee no Hub
        resp_regra = self.client.post(
            reverse("hub_api_salvar_regra_shopee"),
            data=json.dumps(
                {
                    "keyword": "organizador mala",
                    "preco_maximo": "99,90",
                    "comissao_minima": "8",
                    "sort_type": 2,
                    "canal_id": self.canal_wa_vitrine.pk,
                    "auto_aprovar": True,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(resp_regra.status_code, 200)
        self.assertTrue(resp_regra.json()["ok"])
        self.assertTrue(BuscaSalva.objects.filter(termo="organizador mala", abastecer_fila=True).exists())

        # Enviar card para a fila + Regerar Copy no Estúdio
        with patch("catalogo.captura.shopee_api_configurada", return_value=False):
            resp_card = self.client.post(
                reverse("hub_api_enviar_card_fila"),
                data=json.dumps(
                    {
                        "plataforma": "shopee",
                        "url": "https://shopee.com.br/product/123/456",
                        "titulo": "Luminária Mesa LED Recarregável Envio Imediato",
                        "preco": "34.90",
                        "preco_original": "59.90",
                        "url_afiliado": "https://s.shopee.com.br/lum456",
                        "canal_id": self.canal_wa_vitrine.pk,
                        "aprovar_direto": False,
                    }
                ),
                content_type="application/json",
            )
        self.assertEqual(resp_card.status_code, 200)
        dados_card = resp_card.json()
        self.assertTrue(dados_card["ok"])
        pub_id = dados_card["publicacoes"][0]["id"]

        resp_regerar = self.client.post(
            reverse("hub_api_regerar_copy_ia", args=[pub_id]),
            data=json.dumps({"estilo": "direto_rapido", "salvar_estilo_canal": False}),
            content_type="application/json",
        )
        self.assertEqual(resp_regerar.status_code, 200)
        self.assertIn("💵 De ~R$ 59,90~ por *R$ 34,90*", resp_regerar.json()["texto_mensagem"])
