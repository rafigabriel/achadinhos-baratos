import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from catalogo.coleta import executar_coleta_shopee
from catalogo.conectores.shopee import (
    ErroShopee,
    assinar_requisicao_shopee,
    buscar_ofertas_shopee,
    gerar_link_curto_shopee,
)
from catalogo.models import (
    BuscaSalva,
    CanalDestino,
    EscopoQuarentena,
    EstadoPublicacao,
    ExecucaoColeta,
    LinkAfiliado,
    Oferta,
    OrdenacaoColetaShopee,
    OrigemLink,
    Plataforma,
    Publicacao,
    TipoCanal,
)
from catalogo.motor import abastecer_fila_pelas_buscas, coletar_fontes_automaticas_do_motor, executar_ciclo_motor


class _RespostaTelegramOk:
    def __init__(self, msg_id: int):
        self._dados = json.dumps({"ok": True, "result": {"message_id": msg_id}}).encode("utf-8")

    def read(self):
        return self._dados

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class ShopeeEtapa4Tests(TestCase):
    dia1 = datetime(2026, 12, 8, 13, 0, tzinfo=timezone.utc)

    def test_assinatura_sha256_oficial_shopee(self):
        payload = '{"query":"{ productOfferV2(limit: 1) { nodes { itemId } } }"}'
        cabecalho, ts = assinar_requisicao_shopee(
            app_id="1830001",
            secret="segredo_teste",
            payload_json=payload,
            timestamp=1796775800,
        )
        esperado = hashlib.sha256(
            f"18300011796775800{payload}segredo_teste".encode("utf-8")
        ).hexdigest()
        self.assertEqual(ts, "1796775800")
        self.assertEqual(
            cabecalho,
            f"SHA256 Credential=1830001, Timestamp=1796775800, Signature={esperado}",
        )

    def test_busca_envia_query_inline_e_assina_o_corpo_http(self):
        with (
            patch("catalogo.conectores.shopee.build_opener") as criar_opener,
            patch("catalogo.conectores.shopee.time.time", return_value=1796775800),
        ):
            abrir = criar_opener.return_value.open
            abrir.return_value.__enter__.return_value.read.return_value = (
                b'{"data":{"productOfferV2":{"nodes":[]}}}'
            )
            buscar_ofertas_shopee(
                observado_em=self.dia1,
                keyword='  fogão "compacto"  ',
                limite=3,
                app_id="1830001",
                secret="segredo_teste",
            )

        abrir.assert_called_once()
        requisicao = abrir.call_args.args[0]
        self.assertEqual(requisicao.get_header("Content-type"), "application/json")
        payload = json.loads(requisicao.data)
        self.assertEqual(set(payload), {"query"})
        self.assertIn(
            r'productOfferV2(keyword: "fogão \"compacto\"", listType: 0, sortType: 2, limit: 3, page: 1)',
            payload["query"],
        )
        assinatura = hashlib.sha256(
            b"18300011796775800" + requisicao.data + b"segredo_teste"
        ).hexdigest()
        self.assertEqual(
            requisicao.get_header("Authorization"),
            f"SHA256 Credential=1830001, Timestamp=1796775800, Signature={assinatura}",
        )

    def test_busca_repete_system_error_uma_vez_com_nova_assinatura(self):
        for erro in (
            {"message": "error [10000]: System Error"},
            {"message": "System Error", "extensions": {"code": 10000}},
        ):
            with (
                self.subTest(erro=erro),
                patch("catalogo.conectores.shopee.build_opener") as criar_opener,
                patch("catalogo.conectores.shopee.time.time", side_effect=[1796775800, 1796775802]),
                patch("catalogo.conectores.shopee.time.sleep") as esperar,
            ):
                abrir = criar_opener.return_value.open
                ler = abrir.return_value.__enter__.return_value.read
                ler.side_effect = [
                    json.dumps({"errors": [erro]}).encode("utf-8"),
                    b'{"data":{"productOfferV2":{"nodes":[]}}}',
                ]

                resultado = buscar_ofertas_shopee(
                    observado_em=self.dia1,
                    keyword="cozinha",
                    limite=3,
                    app_id="1830001",
                    secret="segredo_teste",
                )

                self.assertEqual(resultado.registros, [])
                esperar.assert_called_once_with(2)
                primeira, segunda = [chamada.args[0] for chamada in abrir.call_args_list]
                self.assertEqual(primeira.data, segunda.data)
                self.assertIn("Timestamp=1796775802", segunda.get_header("Authorization"))

    def test_busca_limita_tentativas_e_preserva_codigo_do_erro(self):
        for codigo, tentativas in ((10000, 2), (10020, 1)):
            with (
                self.subTest(codigo=codigo),
                patch("catalogo.conectores.shopee.build_opener") as criar_opener,
                patch("catalogo.conectores.shopee.time.sleep"),
            ):
                abrir = criar_opener.return_value.open
                abrir.return_value.__enter__.return_value.read.return_value = json.dumps(
                    {"errors": [{"message": "Falha", "extensions": {"code": codigo}}]}
                ).encode("utf-8")

                with self.assertRaisesRegex(ErroShopee, rf"\[{codigo}\] Falha"):
                    buscar_ofertas_shopee(
                        observado_em=self.dia1,
                        app_id="1830001",
                        secret="segredo_teste",
                    )

                self.assertEqual(abrir.call_count, tentativas)

    def test_conector_normaliza_ofertas_filtra_comissao_e_gera_shortlink_com_subid(self):
        chamadas = []

        def transporte_falso(query, variables=None):
            chamadas.append((query, variables))
            if "productOfferV2" in query:
                return {
                    "data": {
                        "productOfferV2": {
                            "nodes": [
                                {
                                    "itemId": 45963749827,
                                    "shopId": 1350045638,
                                    "productName": "Copo Térmico Inox 1200ml",
                                    "priceMin": "34.98",
                                    "commissionRate": "0.11",
                                    "sales": 7686,
                                    "imageUrl": "https://cf.shopee.com.br/file/br-11134207-copo",
                                    "productLink": "https://shopee.com.br/product/1350045638/45963749827",
                                    "offerLink": "https://s.shopee.com.br/LpQOYV0Cg",
                                },
                                {
                                    "itemId": 22598638728,
                                    "shopId": 959519311,
                                    "productName": "Item comissão baixa",
                                    "priceMin": "69.98",
                                    "commissionRate": "0.04",
                                    "sales": 320,
                                    "imageUrl": "https://cf.shopee.com.br/file/br-vestido",
                                    "productLink": "https://shopee.com.br/product/959519311/22598638728",
                                },
                                {
                                    "itemId": 99999,
                                    "shopId": 88888,
                                    "productName": "Item caro",
                                    "priceMin": "250.00",
                                    "commissionRate": "0.18",
                                    "sales": 50,
                                    "productLink": "https://shopee.com.br/product/88888/99999",
                                },
                            ]
                        }
                    }
                }
            import re as _re
            m_sub = _re.search(r'subIds:\s*\["([^"]+)"', query)
            sub_principal = m_sub.group(1) if m_sub else "padrao"
            return {
                "data": {
                    "generateShortLink": {
                        "shortLink": f"https://s.shopee.com.br/curto_{sub_principal}"
                    }
                }
            }

        lote = buscar_ofertas_shopee(
            observado_em=self.dia1,
            keyword="copo",
            categoria_destino="Casa e cozinha",
            sort_type=2,
            limite=10,
            preco_maximo=Decimal("100.00"),
            comissao_minima_pct=Decimal("10.00"),
            transporte=transporte_falso,
        )
        self.assertEqual(len(lote.registros), 1)
        self.assertEqual(len(lote.ignorados), 2)
        reg = lote.registros[0]
        self.assertEqual(reg["anuncio_id"], "45963749827")
        self.assertEqual(reg["preco"], Decimal("34.98"))
        self.assertEqual(reg["taxa_comissao"], Decimal("11.00"))
        self.assertEqual(reg["vendas"], 7686)
        self.assertEqual(reg["imagem_url"], "https://cf.shopee.com.br/file/br-11134207-copo")

        curto = gerar_link_curto_shopee(
            reg["url"],
            sub_ids=["@Bene_Benito!", "busca-1"],
            transporte=transporte_falso,
        )
        self.assertEqual(curto, "https://s.shopee.com.br/curto_BeneBenito")

    def test_busca_repoe_fila_com_paginas_seguintes_e_guarda_o_progresso(self):
        grupo = CanalDestino.objects.create(
            nome="Ofertas Pet", tipo=TipoCanal.TELEGRAM, identificador_externo="@ofertas_pet",
            aceita_shopee=True, limite_diario=10, permitir_republicacao_queda=False,
        )
        busca = BuscaSalva.objects.create(
            nome="Pet", plataforma=Plataforma.SHOPEE, termo="produtos pet", canal_destino=grupo,
            abastecer_fila=True, auto_aprovar=True, coletar_shopee_automaticamente=True,
            intervalo_coleta_minutos=10, preco_maximo=Decimal("50"), comissao_minima_percentual=Decimal("10"),
        )
        antiga = Oferta.objects.create(
            plataforma=Plataforma.SHOPEE, vendedor_id="77", anuncio_id="1001", variante="padrao",
            titulo="Pote para cachorro", categoria="Pet", url="https://shopee.com.br/product/77/1001",
        )
        Publicacao.objects.create(
            oferta=antiga, canal=grupo, estado=EstadoPublicacao.PUBLICADA,
            preco_referencia=Decimal("30"), publicada_em=self.dia1 - timedelta(hours=1),
        )
        paginas = []

        def transporte(query, variables=None):
            if "generateShortLink" in query:
                item = re.search(r"/product/77/(\d+)", query).group(1)
                return {"data": {"generateShortLink": {"shortLink": f"https://s.shopee.com.br/pet{item}"}}}
            pagina = int(re.search(r"page: (\d+)", query).group(1))
            paginas.append(pagina)
            self.assertIn('keyword: "produtos pet"', query)
            itens = {1: [1001], 2: [1001, 2002], 3: [1001], 4: [3003]}[pagina]
            return {"data": {"productOfferV2": {
                "nodes": [
                    {"itemId": item, "shopId": 77, "productName": f"Acessório {item}",
                     "priceMin": "30.00", "commissionRate": "0.12"}
                    for item in itens
                ],
                "pageInfo": {"hasNextPage": pagina < 4},
            }}}

        coletar_fontes_automaticas_do_motor(agora=self.dia1, transporte_shopee=transporte)
        abastecer_fila_pelas_buscas(agora=self.dia1, emitir_links_shopee=True, transporte_shopee=transporte)
        self.assertEqual(paginas, [1, 2, 3])
        coleta = ExecucaoColeta.objects.get(pk=busca.identificador_coleta_automatica(self.dia1))
        self.assertEqual(coleta.proxima_pagina_shopee, 4)
        self.assertEqual(coleta.ofertas_encontradas.count(), 2)
        self.assertEqual(
            list(Publicacao.objects.filter(estado=EstadoPublicacao.APROVADA).values_list("oferta__anuncio_id", flat=True)),
            ["2002"],
        )
        self.assertEqual(Oferta.objects.get(anuncio_id="2002").observacoes.get().posicao, 17)

        rodada = self.dia1 + timedelta(minutes=10)
        coletar_fontes_automaticas_do_motor(agora=rodada, transporte_shopee=transporte)
        abastecer_fila_pelas_buscas(agora=rodada, emitir_links_shopee=True, transporte_shopee=transporte)
        self.assertEqual(paginas, [1, 2, 3, 4])
        self.assertEqual(ExecucaoColeta.objects.get(pk=busca.identificador_coleta_automatica(rodada)).proxima_pagina_shopee, 1)
        self.assertEqual(Publicacao.objects.filter(estado=EstadoPublicacao.APROVADA).count(), 2)

    def test_falha_na_pagina_seguinte_preserva_ofertas_e_pagina_para_retomada(self):
        def transporte(query):
            if "page: 2" in query:
                raise ErroShopee("Falha temporária na API.")
            return {"data": {"productOfferV2": {
                "nodes": [{
                    "itemId": 1001, "shopId": 77, "productName": "Pote para cachorro",
                    "priceMin": "30.00", "commissionRate": "0.12",
                }],
                "pageInfo": {"hasNextPage": True},
            }}}

        resultado = executar_coleta_shopee(
            coleta_id="pet-teste", keyword="pet", agora=self.dia1, max_paginas=3, transporte=transporte,
        )
        coleta = ExecucaoColeta.objects.get(pk="pet-teste")
        self.assertEqual(resultado.novas, 1)
        self.assertEqual(coleta.ofertas_encontradas.count(), 1)
        self.assertEqual(coleta.proxima_pagina_shopee, 2)

    def test_ciclo_autonomo_2_dias_com_catalogo_e_fila_vazios_em_2_grupos(self):
        """Critério de aceite da Etapa 4: catálogo e fila vazios -> 2 dias seguidos sem ação manual."""
        self.assertEqual(Oferta.objects.count(), 0)
        self.assertEqual(Publicacao.objects.count(), 0)

        grupo_a = CanalDestino.objects.create(
            nome="Telegram Casa A",
            tipo=TipoCanal.TELEGRAM,
            identificador_externo="@grupo_casa_a",
            sub_id_padrao="tg_casa_a",
            identidade_remetente="@bot_unico",
            publico=True,
            aceita_shopee=True,
            operar_24h=True,
            intervalo_minimo_segundos=60,
            variacao_maxima_segundos=0,
            quarentena_horas=72,
            escopo_quarentena=EscopoQuarentena.ANUNCIO,
            permitir_republicacao_queda=False,
        )
        grupo_b = CanalDestino.objects.create(
            nome="Telegram Casa B",
            tipo=TipoCanal.TELEGRAM,
            identificador_externo="@grupo_casa_b",
            sub_id_padrao="tg_casa_b",
            identidade_remetente="@bot_unico",
            publico=True,
            aceita_shopee=True,
            operar_24h=True,
            intervalo_minimo_segundos=60,
            variacao_maxima_segundos=0,
            quarentena_horas=72,
            escopo_quarentena=EscopoQuarentena.ANUNCIO,
            permitir_republicacao_queda=False,
        )

        busca = BuscaSalva.objects.create(
            nome="Shopee Casa até R$ 100",
            plataforma=Plataforma.SHOPEE,
            categoria="Casa e cozinha",
            termo="produtos para cozinha",
            preco_maximo=Decimal("100.00"),
            comissao_minima_percentual=Decimal("8.00"),
            apenas_disponiveis=True,
            apenas_elegiveis=True,
            canal_destino=grupo_a,
            abastecer_fila=True,
            auto_aprovar=True,
            coletar_shopee_automaticamente=True,
            ordenacao_shopee=OrdenacaoColetaShopee.MAIS_VENDIDOS,
            intervalo_coleta_minutos=60,
        )
        busca.canais_extras.add(grupo_b)

        rodada_api = {"dia": 1}

        def transporte_shopee_2_dias(query, variables=None):
            if "productOfferV2" in query:
                if "itemId:" in query:
                    self.assertNotIn("keyword:", query)
                    self.assertIn("shopId:", query)
                else:
                    self.assertIn('keyword: "produtos para cozinha"', query)
                if rodada_api["dia"] == 1:
                    nodos = [
                        {
                            "itemId": 1001,
                            "shopId": 501,
                            "productName": "Copo Térmico Inox Dia 1",
                            "priceMin": "34.90",
                            "commissionRate": "0.12",
                            "sales": 5000,
                            "imageUrl": "https://cf.shopee.com.br/file/copo-dia1",
                            "productLink": "https://shopee.com.br/product/501/1001",
                        }
                    ]
                else:
                    nodos = [
                        {
                            "itemId": 1001,
                            "shopId": 501,
                            "productName": "Copo Térmico Inox Dia 1",
                            "priceMin": "34.90",
                            "commissionRate": "0.12",
                            "sales": 5100,
                            "imageUrl": "https://cf.shopee.com.br/file/copo-dia1",
                            "productLink": "https://shopee.com.br/product/501/1001",
                        },
                        {
                            "itemId": 2002,
                            "shopId": 602,
                            "productName": "Balança Digital Inox Cozinha Dia 2",
                            "priceMin": "27.90",
                            "commissionRate": "0.15",
                            "sales": 3200,
                            "imageUrl": "https://cf.shopee.com.br/file/balanca-dia2",
                            "productLink": "https://shopee.com.br/product/602/2002",
                        },
                    ]
                return {"data": {"productOfferV2": {"nodes": nodos}}}

            import re as _re
            m_sub = _re.search(r'subIds:\s*\["([^"]+)"', query)
            sub = m_sub.group(1) if m_sub else "geral"
            m_url = _re.search(r'originUrl:\s*"([^"]+)"', query)
            orig_url = m_url.group(1) if m_url else ""
            item_final = orig_url.rstrip("/").split("/")[-1]
            return {
                "data": {
                    "generateShortLink": {
                        "shortLink": f"https://s.shopee.com.br/{sub}_{item_final}"
                    }
                }
            }

        envios_telegram = []

        def cliente_tg(req, timeout=10):
            carga = json.loads(req.data.decode("utf-8"))
            envios_telegram.append((carga["chat_id"], carga["text"]))
            return _RespostaTelegramOk(len(envios_telegram) + 100)

        # DIA 1 - Ciclo 1 (13:00): descobre item 1001, gera links para A e B, dispara no Grupo A e retém B por cadência 60s
        c1_d1 = executar_ciclo_motor(
            simular=False,
            agora=self.dia1,
            token_telegram="123:TOK",
            cliente_http=cliente_tg,
            transporte_shopee=transporte_shopee_2_dias,
        )
        self.assertEqual(Oferta.objects.count(), 1)
        self.assertEqual(LinkAfiliado.objects.filter(origem=OrigemLink.API_OFICIAL).count(), 2)
        self.assertEqual(c1_d1.enviadas, 1)
        self.assertEqual(c1_d1.retidas, 1)

        # DIA 1 - Ciclo 2 (13:01:05, +65s): respeitou 60s do remetente e disparou no Grupo B (sem recoletar antes dos 60 min)
        c2_d1 = executar_ciclo_motor(
            simular=False,
            agora=self.dia1 + timedelta(seconds=65),
            token_telegram="123:TOK",
            cliente_http=cliente_tg,
            transporte_shopee=transporte_shopee_2_dias,
        )
        self.assertEqual(c2_d1.enviadas, 1)
        self.assertEqual(len(envios_telegram), 2)
        self.assertIn("https://s.shopee.com.br/tgcasaa_1001", envios_telegram[0][1])
        self.assertIn("https://s.shopee.com.br/tgcasab_1001", envios_telegram[1][1])

        # DIA 2 (+24h): API traz item 1001 (bloqueado pelas 72h) + item novo 2002 -> envia só o 2002 nos 2 grupos!
        rodada_api["dia"] = 2
        dia2 = self.dia1 + timedelta(days=1)
        c1_d2 = executar_ciclo_motor(
            simular=False,
            agora=dia2,
            token_telegram="123:TOK",
            cliente_http=cliente_tg,
            transporte_shopee=transporte_shopee_2_dias,
        )
        self.assertEqual(Oferta.objects.count(), 2)
        self.assertEqual(c1_d2.enviadas, 1)

        c2_d2 = executar_ciclo_motor(
            simular=False,
            agora=dia2 + timedelta(seconds=65),
            token_telegram="123:TOK",
            cliente_http=cliente_tg,
            transporte_shopee=transporte_shopee_2_dias,
        )
        self.assertEqual(c2_d2.enviadas, 1)
        self.assertEqual(Publicacao.objects.filter(estado=EstadoPublicacao.PUBLICADA).count(), 4)
        self.assertIn("Balança Digital Inox Cozinha Dia 2", envios_telegram[2][1])
        self.assertIn("https://s.shopee.com.br/tgcasaa_2002", envios_telegram[2][1])
        self.assertIn("https://s.shopee.com.br/tgcasab_2002", envios_telegram[3][1])

    def test_tela_admin_coletar_shopee_renderiza_com_permissao(self):
        admin_user = get_user_model().objects.create_superuser("adm_sh", "s@b.com", "senha123")
        self.client.force_login(admin_user)
        resp = self.client.get(reverse("admin:catalogo_coletar_shopee"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Garimpar ofertas na Shopee Open API")

        resultado = executar_coleta_shopee(
            coleta_id="coleta-sh-simulada",
            keyword="copo",
            categoria_destino="Casa e cozinha",
            simular=True,
            transporte=lambda q, v=None: {"data": {"productOfferV2": {"nodes": []}}},
        )
        self.assertEqual(resultado.novas, 0)
