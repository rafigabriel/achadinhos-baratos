from datetime import time, timedelta
from decimal import Decimal
from hashlib import sha256
from unittest.mock import patch

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from catalogo.conectores.shopee import ErroShopee
from catalogo.curadoria import diagnosticar_lote, diagnosticar_publicacao
from catalogo.models import (
    BuscaSalva, CanalDestino, ContaAfiliado, Cupom, ExecucaoColeta, LinkAfiliado, Oferta, Publicacao,
)
from catalogo.motor import abastecer_fila_pelas_buscas, coletar_fontes_automaticas_do_motor, planejar_fila_motor
from catalogo.servicos import (
    aprovar_publicacao, descartar_publicacao, enfileirar_para_curadoria, registrar_link_afiliado, registrar_observacao,
)
from catalogo.tests.test_garimpo_shopee import item, pagina


class CapacidadeFilaTests(TestCase):
    def setUp(self):
        self.agora = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
        self.grupo = self.criar_grupo("A")
        self.busca = BuscaSalva.objects.create(
            nome="Casa", termo="casa", plataforma="shopee", canal_destino=self.grupo,
            abastecer_fila=True, auto_aprovar=True, coletar_shopee_automaticamente=True,
        )
        self.links = []
        self.itens = [item(i) for i in range(1, 9)]

    def criar_grupo(self, nome):
        return CanalDestino.objects.create(
            nome=nome, tipo="telegram", identificador_externo=f"@teste_{nome}", aceita_shopee=True,
            operar_24h=True, sub_id_padrao=nome, limite_diario=4, variacao_maxima_segundos=0,
        )

    def fonte(self, query):
        if "generateShortLink" in query:
            self.links.append(query)
            codigo = sha256(query.encode()).hexdigest()[:12]
            return {"data": {"generateShortLink": {"shortLink": f"https://s.shopee.com.br/{codigo}"}}}
        return pagina(*self.itens)

    def coletar(self):
        coletar_fontes_automaticas_do_motor(agora=self.agora, transporte_shopee=self.fonte)
        self.assertFalse(self.links)
        self.assertFalse(LinkAfiliado.objects.exists())

    def abastecer(self, **kwargs):
        return abastecer_fila_pelas_buscas(
            agora=self.agora, emitir_links_shopee=True, transporte_shopee=self.fonte, **kwargs,
        )

    def test_quatro_melhores_reposicao_e_texto_fora_da_gravacao(self):
        self.grupo.termos_preferidos = "panela"
        self.grupo.usar_gancho_ia = True
        self.grupo.estilo_mensagem = "vitrine_desconto"
        self.grupo.save()
        self.itens[-1] = item(8, productName="Panela de pressão")
        self.itens[-2] = item(7, sales=2000, ratingStar=5)
        self.coletar()
        self.assertEqual(Oferta.objects.count(), 8)
        profundidade = len(connection.atomic_blocks)

        def texto(oferta, obs, canal):
            self.assertEqual(len(connection.atomic_blocks), profundidade)
            return "PARA SUA COZINHA", obs.titulo

        with patch("catalogo.motor._resolver_copy_canal", side_effect=texto) as gerar:
            self.assertEqual(self.abastecer(), 4)
            self.assertEqual(self.abastecer(), 0)
            self.assertEqual(gerar.call_count, 4)
            self.assertEqual(len(self.links), 4)
            self.assertEqual(list(Publicacao.objects.order_by("pk").values_list(
                "oferta__anuncio_id", flat=True,
            )), ["8", "7", "1", "2"])
            descartar_publicacao(Publicacao.objects.get(oferta__anuncio_id="7"))
            self.assertEqual(self.abastecer(), 1)
            self.assertEqual(gerar.call_count, 5)
            self.assertEqual(len(self.links), 5)
            self.assertTrue(Publicacao.objects.filter(oferta__anuncio_id="3", estado="aprovada").exists())

    @override_settings(ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS=4)
    def test_remetente_e_buscas_compartilham_vagas_e_reaproveitam_texto(self):
        outro = self.criar_grupo("B")
        self.busca.canais_extras.add(outro)
        self.coletar()
        with patch("catalogo.motor._resolver_copy_canal", return_value=("", "")) as gerar:
            self.assertEqual(self.abastecer(), 4)
            self.assertEqual(gerar.call_count, 2)
        self.assertEqual(len(self.links), 4)
        for grupo in (self.grupo, outro):
            self.assertEqual(Publicacao.objects.filter(canal=grupo).count(), 2)
        self.assertEqual(self.abastecer(canal_id=outro.pk), 0)
        plano = planejar_fila_motor(agora=self.agora, token_telegram="teste")
        self.assertEqual([d.horario_previsto for d in plano], [self.agora + timedelta(minutes=i) for i in range(4)])

    def test_sem_vaga_na_janela_e_validade_da_promocao_e_cupom(self):
        self.grupo.operar_24h = False
        self.grupo.janela_inicio = time(13)
        self.grupo.save()
        self.itens[0] = item(1, periodEndTime=int(self.agora.timestamp()) + 100)
        Cupom.objects.create(
            plataforma="shopee", nome="Temporário", codigo="CASA10", valor_desconto=10,
            valido_ate=self.agora + timedelta(minutes=1), escopo="lista_anuncios", anuncios_ids="2",
        )
        self.coletar()
        self.assertEqual(self.abastecer(), 0)
        self.assertFalse(self.links)
        self.grupo.janela_inicio = time(12, 2)
        self.grupo.janela_fim = time(12, 4)
        self.grupo.save()
        self.assertEqual(self.abastecer(), 2)
        self.assertEqual(len(self.links), 2)
        self.assertSetEqual(set(Publicacao.objects.values_list("oferta__anuncio_id", flat=True)), {"3", "4"})
        motivos = " ".join(ExecucaoColeta.objects.get().recusas_fila[str(self.grupo.pk)])
        self.assertIn("promoção", motivos)
        self.assertIn("cupom", motivos)

    def test_agendamento_e_cota_do_dia_sao_preservados(self):
        self.grupo.limite_diario = 1
        self.grupo.save()
        self.coletar()
        self.assertEqual(self.abastecer(), 1)
        agendada = self.agora + timedelta(hours=1)
        Publicacao.objects.update(agendada_para=agendada)
        self.assertEqual(self.abastecer(), 0)
        self.assertEqual(len(self.links), 1)
        self.assertEqual(Publicacao.objects.get().agendada_para, agendada)

    def test_remetente_atende_primeiro_o_grupo_com_janela_aberta(self):
        self.grupo.operar_24h = False
        self.grupo.janela_inicio = time(12, 14)
        self.grupo.save()
        outro = self.criar_grupo("B")
        self.busca.canais_extras.add(outro)
        self.coletar()
        self.assertEqual(self.abastecer(), 5)
        self.assertEqual(Publicacao.objects.filter(canal=outro).count(), 4)
        self.assertEqual(Publicacao.objects.order_by("pk").last().canal, self.grupo)

    def test_duas_buscas_concorrem_pela_mesma_vaga(self):
        self.grupo.limite_diario = 1
        self.grupo.save()
        BuscaSalva.objects.create(
            nome="Especial", termo="especial", plataforma="shopee", canal_destino=self.grupo,
            abastecer_fila=True, auto_aprovar=True, coletar_shopee_automaticamente=True,
        )

        def fonte(query):
            return pagina(item(99, ratingStar=5, sales=2000)) if "especial" in query else self.fonte(query)

        coletar_fontes_automaticas_do_motor(agora=self.agora, transporte_shopee=fonte)
        self.assertEqual(self.abastecer(), 1)
        self.assertEqual(Publicacao.objects.get().oferta.anuncio_id, "99")
        self.assertEqual(len(self.links), 1)

    def test_revisao_sem_link_permanece_manual_sem_ia(self):
        self.busca.auto_aprovar = False
        self.busca.save()
        self.coletar()
        with patch("catalogo.motor._resolver_copy_canal") as texto:
            self.assertEqual(abastecer_fila_pelas_buscas(agora=self.agora), 4)
            texto.assert_not_called()
        pub = Publicacao.objects.first()
        self.assertEqual(pub.estado, "em_revisao")
        self.assertIsNone(pub.link_afiliado_id)
        self.assertFalse(diagnosticar_publicacao(pub, agora=self.agora).pronta)
        self.assertFalse(planejar_fila_motor(agora=self.agora))

    def test_revisao_conta_e_mudanca_de_perfil_invalida_texto(self):
        self.busca.auto_aprovar = False
        self.busca.save()
        self.coletar()

        def mudar(*args):
            CanalDestino.objects.filter(pk=self.grupo.pk).update(estilo_mensagem="destaque")
            return "", ""

        with patch("catalogo.motor._resolver_copy_canal", side_effect=mudar):
            self.assertEqual(self.abastecer(), 0)
        self.assertFalse(Publicacao.objects.exists())
        self.assertEqual(len(self.links), 1)
        self.assertEqual(self.abastecer(), 4)
        self.assertEqual(len(self.links), 4)
        self.assertEqual(self.abastecer(), 0)
        self.assertEqual(Publicacao.objects.filter(estado="em_revisao").count(), 4)

    def test_falha_de_link_nao_dispara_tentativas_para_o_lote_todo(self):
        self.coletar()
        with patch("catalogo.motor.emitir_link_shopee_para_canal", side_effect=ErroShopee("timeout")) as gerar:
            self.assertEqual(self.abastecer(), 0)
            gerar.assert_called_once()
        self.assertFalse(Publicacao.objects.exists())
        self.assertEqual(self.abastecer(), 4)


class ConsultasFilaTests(TestCase):
    def test_quarenta_aprovadas_com_cupom(self):
        agora = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
        grupo = CanalDestino.objects.create(
            nome="Ofertas", tipo="whatsapp", identificador_externo="123456@g.us", aceita_shopee=True,
            envio_automatico_whatsapp=True, operar_24h=True, limite_diario=100,
        )
        busca = BuscaSalva.objects.create(
            nome="Cozinha", plataforma="shopee", termo="Chaleira", abastecer_fila=True,
            preco_maximo=Decimal("95"), canal_destino=grupo,
        )
        conta = ContaAfiliado.objects.create(nome="Loja", plataforma="shopee")
        Cupom.objects.create(
            plataforma="shopee", nome="Loja", codigo="CASA10", tipo_desconto="percentual", valor_desconto=10,
        )
        for i in range(1, 41):
            obs, _ = registrar_observacao(
                plataforma="shopee", vendedor_id="77", anuncio_id=str(i), variante="padrao",
                titulo=f"Chaleira {i}", categoria="Casa", url=f"https://shopee.com.br/product/77/{i}",
                observado_em=agora, preco=Decimal("100"), disponivel=True, elegivel=True,
            )
            registrar_link_afiliado(
                oferta=obs.oferta, canal=grupo, conta=conta, url_afiliado=f"https://s.shopee.com.br/teste{i}",
            )
            pub, _ = enfileirar_para_curadoria(oferta=obs.oferta, canal=grupo, busca_origem=busca, criada_em=agora)
            aprovar_publicacao(pub, agora=agora)
        with CaptureQueriesContext(connection) as sql:
            plano = planejar_fila_motor(agora=agora)
        self.assertLessEqual(len(sql), 100)
        self.assertEqual(len(plano), 40)
        self.assertTrue(all(d.horario_previsto for d in plano))
        self.assertEqual(plano, planejar_fila_motor(agora=agora))
        publicacoes = list(Publicacao.objects.all())
        lote = diagnosticar_lote(publicacoes, agora)
        for pub in publicacoes:
            self.assertEqual(lote[pub.pk], diagnosticar_publicacao(pub, agora=agora))
