from datetime import datetime, timezone
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from catalogo.models import (
    BuscaSalva,
    CanalDestino,
    ContaAfiliado,
    LinkAfiliado,
    OrigemLink,
    Plataforma,
    TipoCanal,
)
from catalogo.servicos import registrar_link_afiliado, registrar_observacao


class AfiliadosTests(TestCase):
    instante = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)

    @classmethod
    def setUpTestData(cls):
        obs_ml, _ = registrar_observacao(
            plataforma=Plataforma.MERCADO_LIVRE,
            anuncio_id="MLB-100",
            vendedor_id="loja-ml",
            variante="127v",
            titulo="Chaleira elétrica 1,7 L",
            categoria="Casa e cozinha",
            url="https://produto.mercadolivre.com.br/MLB-100-chaleira",
            observado_em=cls.instante,
            preco=Decimal("89.90"),
            disponivel=True,
            elegivel=True,
        )
        obs_sh, _ = registrar_observacao(
            plataforma=Plataforma.SHOPEE,
            anuncio_id="SH-200",
            vendedor_id="loja-sh",
            variante="padrao",
            titulo="Balança digital 10 kg",
            categoria="Casa e cozinha",
            url="https://shopee.com.br/product/10/200",
            observado_em=cls.instante,
            preco=Decimal("39.90"),
            disponivel=True,
            elegivel=True,
        )
        cls.oferta_ml = obs_ml.oferta
        cls.oferta_sh = obs_sh.oferta
        cls.conta_ml = ContaAfiliado.objects.create(
            nome="ML Principal",
            plataforma=Plataforma.MERCADO_LIVRE,
            identificador_externo="etiqueta_padrao",
        )
        cls.conta_sh = ContaAfiliado.objects.create(
            nome="Shopee Principal",
            plataforma=Plataforma.SHOPEE,
            identificador_externo="afiliado_sh",
        )
        cls.canal_telegram = CanalDestino.objects.create(
            nome="Telegram Cozinha",
            tipo=TipoCanal.TELEGRAM,
            identificador_externo="",  # Permite preparar antes da criação do canal.
            publico=True,
            aceita_mercado_livre=True,
            aceita_shopee=True,
        )
        cls.canal_whatsapp = CanalDestino.objects.create(
            nome="WhatsApp Cozinha",
            tipo=TipoCanal.WHATSAPP,
            publico=True,
            aceita_mercado_livre=False,
            aceita_shopee=True,
        )

    def test_canal_fechado_nao_pode_habilitar_mercado_livre(self):
        canal = CanalDestino(
            nome="Grupo fechado",
            tipo=TipoCanal.WHATSAPP,
            publico=False,
            aceita_mercado_livre=True,
        )
        with self.assertRaises(ValidationError):
            canal.full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            canal.save()

    def test_registro_oficial_nas_duas_lojas_e_idempotencia(self):
        link_ml, criado_ml = registrar_link_afiliado(
            oferta=self.oferta_ml,
            conta=self.conta_ml,
            canal=self.canal_telegram,
            url_afiliado="https://mercadolivre.com/sec/1AbCdEf",
            etiqueta="tg_cozinha",
            origem=OrigemLink.PORTAL_MANUAL,
            gerado_em=self.instante,
        )
        repetido, criado_novamente = registrar_link_afiliado(
            oferta=self.oferta_ml,
            conta=self.conta_ml,
            canal=self.canal_telegram,
            url_afiliado="https://mercadolivre.com/sec/1AbCdEf",
            etiqueta="tg_cozinha",
            origem=OrigemLink.PORTAL_MANUAL,
            gerado_em=self.instante,
        )
        link_sh, criado_sh = registrar_link_afiliado(
            oferta=self.oferta_sh,
            conta=self.conta_sh,
            canal=self.canal_telegram,
            url_afiliado="https://s.shopee.com.br/9XyZ123",
            etiqueta="tg_cozinha_sh",
            gerado_em=self.instante,
        )
        self.assertTrue(criado_ml)
        self.assertFalse(criado_novamente)
        self.assertEqual(link_ml.pk, repetido.pk)
        self.assertEqual(link_ml.url_original, self.oferta_ml.url)
        self.assertTrue(criado_sh)
        self.assertEqual(link_sh.etiqueta, "tg_cozinha_sh")

    def test_substituicao_de_link_ativo_e_multiplos_canais(self):
        antigo, _ = registrar_link_afiliado(
            oferta=self.oferta_sh,
            conta=self.conta_sh,
            canal=self.canal_telegram,
            url_afiliado="https://s.shopee.com.br/antigo1",
            etiqueta="tg_v1",
        )
        # Outro canal pode ter sua própria etiqueta ativa simultaneamente.
        outro_canal, criado_wa = registrar_link_afiliado(
            oferta=self.oferta_sh,
            conta=self.conta_sh,
            canal=self.canal_whatsapp,
            url_afiliado="https://shope.ee/whats1",
            etiqueta="wa_v1",
        )
        self.assertTrue(criado_wa)
        self.assertTrue(outro_canal.ativo)

        with self.assertRaises(ValidationError):
            registrar_link_afiliado(
                oferta=self.oferta_sh,
                conta=self.conta_sh,
                canal=self.canal_telegram,
                url_afiliado="https://s.shopee.com.br/novo2",
                etiqueta="tg_v2",
            )

        novo, criado_novo = registrar_link_afiliado(
            oferta=self.oferta_sh,
            conta=self.conta_sh,
            canal=self.canal_telegram,
            url_afiliado="https://s.shopee.com.br/novo2",
            etiqueta="tg_v2",
            substituir_ativo=True,
        )
        antigo.refresh_from_db()
        self.assertTrue(criado_novo)
        self.assertFalse(antigo.ativo)
        self.assertTrue(novo.ativo)
        self.assertEqual(LinkAfiliado.objects.filter(oferta=self.oferta_sh, ativo=True).count(), 2)

    def test_rejeita_conta_canal_ou_url_incompativeis(self):
        conta_inativa = ContaAfiliado.objects.create(
            nome="ML Antiga", plataforma=Plataforma.MERCADO_LIVRE, ativa=False
        )
        casos = [
            # Conta de outra plataforma.
            dict(oferta=self.oferta_ml, conta=self.conta_sh, canal=self.canal_telegram,
                 url_afiliado="https://mercadolivre.com/sec/1AbCdEf"),
            # Conta inativa.
            dict(oferta=self.oferta_ml, conta=conta_inativa, canal=self.canal_telegram,
                 url_afiliado="https://mercadolivre.com/sec/1AbCdEf"),
            # Canal não habilitado para Mercado Livre.
            dict(oferta=self.oferta_ml, conta=self.conta_ml, canal=self.canal_whatsapp,
                 url_afiliado="https://mercadolivre.com/sec/1AbCdEf"),
            # Colou a própria URL direta do produto em vez do link de afiliado.
            dict(oferta=self.oferta_ml, conta=self.conta_ml, canal=self.canal_telegram,
                 url_afiliado=self.oferta_ml.url),
            # Encurtador de terceiros ou domínio não oficial.
            dict(oferta=self.oferta_ml, conta=self.conta_ml, canal=self.canal_telegram,
                 url_afiliado="https://bit.ly/chaleira"),
            dict(oferta=self.oferta_ml, conta=self.conta_ml, canal=self.canal_telegram,
                 url_afiliado="https://mercadolivre.com/item-sem-sec"),
            dict(oferta=self.oferta_sh, conta=self.conta_sh, canal=self.canal_telegram,
                 url_afiliado="http://s.shopee.com.br/sem-https"),
        ]
        for parametros in casos:
            with self.subTest(parametros=parametros), self.assertRaises(ValidationError):
                registrar_link_afiliado(**parametros)
        self.assertFalse(LinkAfiliado.objects.exists())

    def test_impede_reaproveitar_mesmo_link_em_outro_anuncio(self):
        registrar_link_afiliado(
            oferta=self.oferta_sh,
            conta=self.conta_sh,
            canal=self.canal_telegram,
            url_afiliado="https://s.shopee.com.br/exclusivo1",
        )
        outra_obs, _ = registrar_observacao(
            plataforma=Plataforma.SHOPEE,
            anuncio_id="SH-999",
            vendedor_id="loja-sh",
            variante="padrao",
            titulo="Pote hermético",
            categoria="Casa e cozinha",
            url="https://shopee.com.br/product/10/999",
            observado_em=self.instante,
            preco=Decimal("24.90"),
            disponivel=True,
        )
        with self.assertRaises(ValidationError):
            registrar_link_afiliado(
                oferta=outra_obs.oferta,
                conta=self.conta_sh,
                canal=self.canal_whatsapp,
                url_afiliado="https://s.shopee.com.br/exclusivo1",
            )

    def test_busca_salva_valida_canal_e_indica_presenca_de_link_no_destino(self):
        busca_invalida = BuscaSalva(
            nome="ML em canal só Shopee",
            plataforma=Plataforma.MERCADO_LIVRE,
            canal_destino=self.canal_whatsapp,
        )
        with self.assertRaises(ValidationError):
            busca_invalida.full_clean()

        registrar_link_afiliado(
            oferta=self.oferta_sh,
            conta=self.conta_sh,
            canal=self.canal_telegram,
            url_afiliado="https://s.shopee.com.br/apenas-tg",
        )
        busca_tg = BuscaSalva.objects.create(nome="Cozinha TG", canal_destino=self.canal_telegram)
        busca_wa = BuscaSalva.objects.create(nome="Cozinha WA", canal_destino=self.canal_whatsapp)

        status_tg = dict(busca_tg.resultados().values_list("anuncio_id", "tem_link_ativo"))
        status_wa = dict(busca_wa.resultados().values_list("anuncio_id", "tem_link_ativo"))
        self.assertEqual(status_tg, {"SH-200": True, "MLB-100": False})
        self.assertEqual(status_wa, {"SH-200": False, "MLB-100": False})
