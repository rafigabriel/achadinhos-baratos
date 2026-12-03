import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from catalogo.cupons import avaliar_cupom_em_oferta, selecionar_melhor_cupom
from catalogo.models import (
    BuscaSalva,
    CanalDestino,
    ContaAfiliado,
    Cupom,
    EscopoCupom,
    EstadoPublicacao,
    Plataforma,
    TipoCanal,
    TipoDescontoCupom,
)
from catalogo.motor import executar_ciclo_motor
from catalogo.servicos import (
    aprovar_publicacao,
    enfileirar_para_curadoria,
    publicar_no_telegram,
    registrar_link_afiliado,
    registrar_observacao,
)


class _RespostaTelegramSucesso:
    def __init__(self, message_id: int = 701):
        self._dados = json.dumps({"ok": True, "result": {"message_id": message_id}}).encode("utf-8")

    def read(self):
        return self._dados

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class CuponsInteligentesTests(TestCase):
    base_em = datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)

    @classmethod
    def setUpTestData(cls):
        cls.conta_sh = ContaAfiliado.objects.create(
            nome="Shopee Oficial",
            plataforma=Plataforma.SHOPEE,
        )
        cls.conta_ml = ContaAfiliado.objects.create(
            nome="ML Oficial",
            plataforma=Plataforma.MERCADO_LIVRE,
        )
        cls.canal_tg = CanalDestino.objects.create(
            nome="Telegram Casa",
            tipo=TipoCanal.TELEGRAM,
            identificador_externo="@achados_casa_cupom",
            publico=True,
            aceita_mercado_livre=True,
            aceita_shopee=True,
            operar_24h=True,
        )

    def registrar_chaleira(self, preco="89.90", instante=None, **extras):
        dados = dict(
            plataforma=Plataforma.SHOPEE,
            anuncio_id="SH-CHAL-89",
            vendedor_id="loja-inox",
            variante="127V",
            titulo="Chaleira Elétrica Inox 1,8L",
            categoria="Casa e cozinha",
            url="https://shopee.com.br/product/10/8990",
            observado_em=instante or self.base_em,
            preco=Decimal(preco),
            disponivel=True,
            posicao=4,
            elegivel=True,
        )
        dados.update(extras)
        obs, _ = registrar_observacao(**dados)
        registrar_link_afiliado(
            oferta=obs.oferta,
            conta=self.conta_sh if obs.oferta.plataforma == Plataforma.SHOPEE else self.conta_ml,
            canal=self.canal_tg,
            url_afiliado=(
                "https://s.shopee.com.br/chaleira89"
                if obs.oferta.plataforma == Plataforma.SHOPEE
                else "https://meli.la/chaleira89"
            ),
            etiqueta="tg_casa",
            gerado_em=dados["observado_em"],
            substituir_ativo=True,
        )
        return obs

    def test_calculo_percentual_teto_fixo_minimo_e_primeira_compra(self):
        obs = self.registrar_chaleira(preco="89.90")

        # 1) 20% sem teto sobre R$ 89,90 -> R$ 71,92 (desconto R$ 17,98)
        cupom_20 = Cupom.objects.create(
            nome="20% Casa",
            codigo="CASA20",
            plataforma=Plataforma.SHOPEE,
            tipo_desconto=TipoDescontoCupom.PERCENTUAL,
            valor_desconto=Decimal("20.00"),
            pedido_minimo=Decimal("50.00"),
            escopo=EscopoCupom.CATEGORIA,
            categoria="Casa e cozinha",
            valido_ate=self.base_em + timedelta(hours=4),
        )
        calc_sem_teto = selecionar_melhor_cupom(
            obs.oferta, preco_bruto=obs.preco, agora=self.base_em
        )
        self.assertTrue(calc_sem_teto.aplicavel)
        self.assertEqual(calc_sem_teto.preco_final, Decimal("71.92"))
        self.assertEqual(calc_sem_teto.desconto_reais, Decimal("17.98"))
        self.assertEqual(calc_sem_teto.codigo_efetivo, "CASA20")

        # 2) Com teto de R$ 10,00 -> R$ 79,90
        cupom_20.teto_desconto = Decimal("10.00")
        cupom_20.save(update_fields=["teto_desconto"])
        calc_com_teto = selecionar_melhor_cupom(
            obs.oferta, preco_bruto=obs.preco, agora=self.base_em
        )
        self.assertEqual(calc_com_teto.preco_final, Decimal("79.90"))
        self.assertEqual(calc_com_teto.desconto_reais, Decimal("10.00"))

        # 3) Pedido mínimo R$ 100,00 rejeita oferta de R$ 89,90 -> sai a R$ 89,90
        cupom_20.pedido_minimo = Decimal("100.00")
        cupom_20.save(update_fields=["pedido_minimo"])
        calc_minimo = selecionar_melhor_cupom(
            obs.oferta, preco_bruto=obs.preco, agora=self.base_em
        )
        self.assertFalse(calc_minimo.aplicavel)
        self.assertEqual(calc_minimo.preco_final, Decimal("89.90"))

        # 4) Cupom exclusivo de 1ª compra nunca reduz o preço principal anunciado ao grupo
        cupom_1a = Cupom.objects.create(
            nome="R$ 25 Primeira Compra",
            codigo="NOVO25",
            plataforma=Plataforma.SHOPEE,
            tipo_desconto=TipoDescontoCupom.FIXO,
            valor_desconto=Decimal("25.00"),
            somente_primeira_compra=True,
        )
        av_1a = avaliar_cupom_em_oferta(cupom_1a, obs.oferta, preco_bruto=obs.preco, agora=self.base_em)
        self.assertFalse(av_1a.aplicavel)
        self.assertEqual(
            selecionar_melhor_cupom(obs.oferta, preco_bruto=obs.preco, agora=self.base_em).preco_final,
            Decimal("89.90"),
        )

    def test_escopo_lista_anuncios_e_preferencia_maior_desconto(self):
        obs = self.registrar_chaleira(preco="89.90")
        Cupom.objects.create(
            nome="Cupom Geral R$ 8",
            codigo="GERAL8",
            plataforma=Plataforma.SHOPEE,
            tipo_desconto=TipoDescontoCupom.FIXO,
            valor_desconto=Decimal("8.00"),
        )
        Cupom.objects.create(
            nome="Lista VIP R$ 15",
            codigo="VIP15",
            plataforma=Plataforma.SHOPEE,
            tipo_desconto=TipoDescontoCupom.FIXO,
            valor_desconto=Decimal("15.00"),
            escopo=EscopoCupom.LISTA_ANUNCIOS,
            anuncios_ids="OUTRO-123, sh-chal-89",
            somente_pix=True,
        )
        melhor = selecionar_melhor_cupom(obs.oferta, preco_bruto=obs.preco, agora=self.base_em)
        self.assertTrue(melhor.aplicavel)
        self.assertEqual(melhor.codigo_efetivo, "VIP15")
        self.assertEqual(melhor.preco_final, Decimal("74.90"))
        self.assertIn("Use o cupom: VIP15 (no Pix)", melhor.instrucao_mensagem)

    def test_cupom_vencido_na_fila_recalcula_sem_codigo_no_disparo(self):
        obs = self.registrar_chaleira(preco="89.90")
        Cupom.objects.create(
            nome="Relâmpago 20%",
            codigo="FLASH20",
            plataforma=Plataforma.SHOPEE,
            tipo_desconto=TipoDescontoCupom.PERCENTUAL,
            valor_desconto=Decimal("20.00"),
            valido_ate=self.base_em + timedelta(minutes=30),
        )
        busca = BuscaSalva.objects.create(
            nome="Cozinha até R$ 100",
            plataforma=Plataforma.SHOPEE,
            categoria="Casa e cozinha",
            preco_maximo=Decimal("100.00"),
            canal_destino=self.canal_tg,
        )

        pub, _ = enfileirar_para_curadoria(
            oferta=obs.oferta,
            canal=self.canal_tg,
            busca_origem=busca,
            criada_em=self.base_em,
        )
        pub = aprovar_publicacao(pub, agora=self.base_em + timedelta(minutes=5))
        self.assertEqual(pub.preco_final, Decimal("71.92"))
        self.assertEqual(pub.codigo_cupom_aplicado, "FLASH20")
        self.assertIn("De R$ 89,90 por R$ 71,92", pub.texto_mensagem)
        self.assertIn("FLASH20", pub.texto_mensagem)

        # 1 hora depois: cupom venceu, mas R$ 89,90 ainda cabe no teto R$ 100 da busca!
        textos_enviados: list[str] = []

        def cliente_captura(req, timeout=10):
            carga = json.loads(req.data.decode("utf-8"))
            textos_enviados.append(carga["text"])
            return _RespostaTelegramSucesso(888)

        execucao = executar_ciclo_motor(
            simular=False,
            agora=self.base_em + timedelta(hours=1),
            canal_id=self.canal_tg.pk,
            token_telegram="123:TOKEN_TESTE",
            cliente_http=cliente_captura,
        )
        self.assertEqual(execucao.enviadas, 1)
        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.PUBLICADA)
        self.assertIsNone(pub.cupom_id)
        self.assertEqual(pub.codigo_cupom_aplicado, "")
        self.assertEqual(pub.preco_final, Decimal("89.90"))
        self.assertEqual(len(textos_enviados), 1)
        self.assertNotIn("FLASH20", textos_enviados[0])
        self.assertIn("R$ 89,90", textos_enviados[0])
        self.assertNotIn("71,92", textos_enviados[0])

    def test_cupom_vencido_retem_em_revisao_quando_preco_cheio_estoura_busca(self):
        obs = self.registrar_chaleira(preco="110.00")
        Cupom.objects.create(
            nome="Cupom 20% Teto Busca",
            codigo="ENTRA20",
            plataforma=Plataforma.SHOPEE,
            tipo_desconto=TipoDescontoCupom.PERCENTUAL,
            valor_desconto=Decimal("20.00"),
            valido_ate=self.base_em + timedelta(minutes=20),
        )
        busca = BuscaSalva.objects.create(
            nome="Cozinha até R$ 100 estrito",
            plataforma=Plataforma.SHOPEE,
            categoria="Casa e cozinha",
            preco_maximo=Decimal("100.00"),
            considerar_cupom_no_preco_maximo=True,
            canal_destino=self.canal_tg,
        )
        # Com cupom vigente (R$ 110 -> R$ 88), entra na busca até R$ 100
        self.assertTrue(busca.resultados(agora=self.base_em).filter(pk=obs.oferta.pk).exists())

        pub, _ = enfileirar_para_curadoria(
            oferta=obs.oferta,
            canal=self.canal_tg,
            busca_origem=busca,
            criada_em=self.base_em,
        )
        pub = aprovar_publicacao(pub, agora=self.base_em + timedelta(minutes=5))
        self.assertEqual(pub.preco_final, Decimal("88.00"))

        # Após o cupom vencer, R$ 110 excede R$ 100 -> motor devolve para revisão e NÃO dispara!
        chamadas = []

        def cliente_nunca_chamado(req, timeout=10):
            chamadas.append(req)
            return _RespostaTelegramSucesso(999)

        execucao = executar_ciclo_motor(
            simular=False,
            agora=self.base_em + timedelta(minutes=45),
            canal_id=self.canal_tg.pk,
            token_telegram="123:TOKEN_TESTE",
            cliente_http=cliente_nunca_chamado,
        )
        self.assertEqual(execucao.enviadas, 0)
        self.assertEqual(execucao.devolvidas_revisao, 1)
        self.assertEqual(len(chamadas), 0)

        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.EM_REVISAO)
        self.assertIsNone(pub.cupom_id)
        self.assertEqual(pub.preco_final, Decimal("110.00"))
        self.assertNotIn("ENTRA20", pub.texto_mensagem)

        # Pelo envio direto em publicar_no_telegram também bloqueia e devolve para revisão
        pub_direta, _ = enfileirar_para_curadoria(
            oferta=obs.oferta, canal=self.canal_tg, busca_origem=busca, criada_em=self.base_em
        )
        self.assertEqual(pub_direta.pk, pub.pk)
        with self.assertRaises(ValidationError):
            publicar_no_telegram(
                pub,
                token="123:TOKEN_TESTE",
                cliente_http=cliente_nunca_chamado,
                agora=self.base_em + timedelta(minutes=50),
            )

    def test_validacao_cupom_e_listagem_admin(self):
        cupom_invalido = Cupom(
            nome="Sem código nem condição",
            codigo="",
            observacao_condicao="",
            plataforma=Plataforma.MERCADO_LIVRE,
            tipo_desconto=TipoDescontoCupom.PERCENTUAL,
            valor_desconto=Decimal("100.00"),
            escopo=EscopoCupom.CATEGORIA,
            categoria="",
        )
        with self.assertRaises(ValidationError) as ctx:
            cupom_invalido.full_clean()
        self.assertIn("codigo", ctx.exception.message_dict)
        self.assertIn("valor_desconto", ctx.exception.message_dict)
        self.assertIn("categoria", ctx.exception.message_dict)

        admin_user = get_user_model().objects.create_superuser("admin_cupom", "a@b.com", "senha123")
        self.client.force_login(admin_user)
        Cupom.objects.create(
            nome="ML 10 OFF",
            codigo="meli10",
            plataforma=Plataforma.MERCADO_LIVRE,
            tipo_desconto=TipoDescontoCupom.FIXO,
            valor_desconto=Decimal("10.00"),
        )
        resp = self.client.get(reverse("admin:catalogo_cupom_changelist"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "MELI10")
