from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO
from unittest import TestCase
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from catalogo.conectores.mercado_livre import (
    ErroColeta,
    ErroHTTP,
    SemRedirecionamento,
    coletar_categoria,
)


CATEGORIA = "MLB123"
RANKING = f"/highlights/MLB/category/{CATEGORIA}"
INSTANTE = datetime(2026, 11, 30, tzinfo=timezone.utc)
ITEM = "/items/MLB100"
PRECO = ITEM + "/sale_price?context=channel_marketplace"


def respostas(tipo="ITEM", ident="MLB100"):
    return {
        RANKING: {
            "query_data": {"id": CATEGORIA, "criteria": "CATEGORY", "highlight_type": "BEST_SELLER"},
            "content": [{"id": ident, "type": tipo, "position": 3}],
        },
        ITEM: {
            "id": "MLB100",
            "title": "Jarra 1 L",
            "site_id": "MLB",
            "category_id": CATEGORIA,
            "seller_id": 45,
            "variations": [],
            "available_quantity": 6,
            "status": "active",
            "permalink": "https://produto.mercadolivre.com.br/MLB-100-jarra",
        },
        PRECO: {"amount": Decimal("58.90"), "currency_id": "BRL"},
    }


def rodar(roteiro, *, limite=20):
    def transporte(caminho):
        valor = roteiro[caminho]
        if isinstance(valor, Exception):
            raise valor
        return valor

    return coletar_categoria(
        CATEGORIA, token=None, observado_em=INSTANTE, limite=limite, transporte=transporte
    )


class ConectorMercadoLivreTest(TestCase):
    def test_item_usa_venda_mlb_posicao_e_estoque(self):
        dados = respostas()
        dados[ITEM].update(price=9999, variations=[{"id": 981, "available_quantity": 0}])
        result = rodar(dados)
        self.assertEqual(result.ignorados, [])
        (registro,) = result.registros
        self.assertEqual(registro["preco"], Decimal("58.90"))
        self.assertEqual(registro["variante"], "981")
        self.assertEqual(registro["posicao"], 3)
        self.assertEqual(registro["vendedor_id"], "45")
        self.assertFalse(registro["disponivel"])
        self.assertIsNone(registro["elegivel"])

    def test_multiplas_variacoes_uniformes_importam_por_variante_e_divergentes_descartam(self):
        dados = respostas()
        dados[ITEM]["variations"] = [
            {"id": 101, "available_quantity": 4, "price": Decimal("58.90")},
            {"id": 102, "available_quantity": 0, "price": Decimal("58.90")},
        ]
        resultado = rodar(dados)
        self.assertEqual(resultado.ignorados, [])
        self.assertEqual(
            [(r["variante"], r["disponivel"], r["preco"]) for r in resultado.registros],
            [("101", True, Decimal("58.90")), ("102", False, Decimal("58.90"))],
        )

        # Se as variações tiverem preços nominais divergentes, descarta com segurança.
        dados[ITEM]["variations"][1]["price"] = Decimal("64.90")
        divergente = rodar(dados)
        self.assertFalse(divergente.registros)
        self.assertEqual(len(divergente.ignorados), 1)

    def test_produto_resolve_vencedor_sem_transplantar_ranking(self):
        dados = respostas("PRODUCT", "MLB200")
        dados["/products/MLB200"] = {
            "id": "MLB200",
            "buy_box_winner": {"item_id": "MLB100", "seller_id": 45},
        }
        dados[ITEM]["catalog_product_id"] = "MLB200"
        (registro,) = rodar(dados).registros
        self.assertEqual(registro["anuncio_id"], "MLB100")
        self.assertIsNone(registro["posicao"])
        dados[ITEM]["seller_id"] = 46
        self.assertFalse(rodar(dados).registros)

    def test_categoria_do_ranking_pode_ser_ancestral_da_categoria_do_item(self):
        dados = respostas()
        dados[ITEM]["category_id"] = "MLB987"
        self.assertEqual(rodar(dados).registros[0]["categoria"], CATEGORIA)

    def test_destaque_sem_posicao_e_vencedor_sem_campo_vendedor(self):
        dados = respostas("PRODUCT", "MLB200")
        del dados[RANKING]["content"][0]["position"]
        dados["/products/MLB200"] = {"id": "MLB200", "buy_box_winner": {"item_id": "MLB100"}}
        dados[ITEM]["catalog_product_id"] = "MLB200"
        (registro,) = rodar(dados).registros
        self.assertEqual(registro["vendedor_id"], "45")
        self.assertIsNone(registro["posicao"])

    def test_user_product_resolve_vendedor_variante_e_anuncio(self):
        dados = respostas("USER_PRODUCT", "MLBU200")
        dados["/user-products/MLBU200"] = {"id": "MLBU200", "user_id": 45}
        rota = "/users/45/items/search?user_product_id=MLBU200&status=active&limit=1"
        dados[rota] = {"results": ["MLB100"]}
        dados[ITEM]["user_product_id"] = "MLBU200"
        (registro,) = rodar(dados).registros
        self.assertEqual(registro["variante"], "MLBU200")
        self.assertIsNone(registro["posicao"])
        dados[ITEM]["user_product_id"] = "MLBU210"
        self.assertFalse(rodar(dados).registros)
        dados[rota] = ErroHTTP(403)
        self.assertIn("HTTP 403", rodar(dados).ignorados[0])

    def test_descarta_dados_incompletos_e_urls_externas(self):
        for campo, valor in (
            ("variations", [{}, {}]),
            ("variations", None),
            ("available_quantity", None),
            ("site_id", "MLA"),
            ("permalink", "https://mercadolivre.com.br.example.com/x"),
        ):
            with self.subTest(campo=campo, valor=valor):
                dados = respostas()
                dados[ITEM][campo] = valor
                resultado = rodar(dados)
                self.assertFalse(resultado.registros)
                self.assertEqual(len(resultado.ignorados), 1)
        dados = respostas()
        dados[PRECO]["currency_id"] = "USD"
        self.assertFalse(rodar(dados).registros)

    def test_limite_e_deduplicacao_preservam_ranking_do_item(self):
        dados = respostas("PRODUCT", "MLB200")
        dados["/products/MLB200"] = {
            "id": "MLB200",
            "buy_box_winner": {"item_id": "MLB100", "seller_id": 45},
        }
        dados[ITEM]["catalog_product_id"] = "MLB200"
        dados[RANKING]["content"].append({"id": "MLB100", "type": "ITEM", "position": 4})
        self.assertIsNone(rodar(dados, limite=1).registros[0]["posicao"])
        (registro,) = rodar(dados).registros
        self.assertEqual(registro["posicao"], 4)

    def test_ranking_divergente_e_erros_transitorios_interrompem(self):
        dados = respostas()
        dados[RANKING]["query_data"]["id"] = "MLB999"
        with self.assertRaises(ErroColeta):
            rodar(dados)
        for rota, cod in ((RANKING, 403), (ITEM, 429), (PRECO, 401), (PRECO, 500)):
            with self.subTest(rota=rota, cod=cod):
                dados = respostas()
                dados[rota] = ErroHTTP(cod)
                with self.assertRaisesRegex(ErroHTTP, str(cod)):
                    rodar(dados)

    @patch("catalogo.conectores.mercado_livre.build_opener")
    def test_transporte_autentica_sem_expor_segredos_no_erro(self, criar):
        cliente = MagicMock()
        criar.return_value = cliente
        segredo = "token-de-teste"
        cliente.open.side_effect = HTTPError("https://x.invalid", 401, segredo, {}, BytesIO())
        with self.assertRaises(ErroHTTP) as ctx:
            coletar_categoria(CATEGORIA, token=segredo, observado_em=INSTANTE)
        (chamar,) = cliente.open.call_args.args
        self.assertEqual(chamar.full_url, "https://api.mercadolibre.com" + RANKING)
        self.assertEqual(chamar.get_header("Authorization"), "Bearer " + segredo)
        self.assertGreater(cliente.open.call_args.kwargs["timeout"], 0)
        self.assertNotIn(segredo, str(ctx.exception))
        self.assertIsInstance(criar.call_args.args[0], SemRedirecionamento)
