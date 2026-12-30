"""Cenários R01 a R10 do relatório de revisão. Nenhum transporte real."""
import os
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalogo.apresentacao import _sanitizar_gancho_ia, _sanitizar_titulo_limpo_ia
from catalogo.captura import capturar_oferta_1clique
from catalogo.models import BuscaSalva, CanalDestino, Cupom, EstadoPublicacao, Oferta, Publicacao
from catalogo.motor import (
    abastecer_fila_pelas_buscas, coletar_fontes_automaticas_do_motor, executar_ciclo_motor,
    planejar_fila_motor,
)
from catalogo.whatsapp import ErroWhatsAppDefinitivo
from catalogo.servicos import (
    aprovar_publicacao, confirmar_envio_incerto, descartar_publicacao, liberar_reenvio_apos_incerteza,
)


class RegressaoOperacaoTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create(username="teste", is_staff=True))
        self.agora = timezone.now() - timedelta(seconds=5)
        self.grupo = self.criar_grupo(1)

    def criar_grupo(self, numero):
        return CanalDestino.objects.create(
            nome=f"Grupo {numero}", tipo="whatsapp", aceita_shopee=True,
            envio_automatico_whatsapp=True, identificador_externo=f"{numero}12345@g.us",
            operar_24h=True, enviar_foto=False,
        )

    def capturar(self, **campos):
        dados = dict(
            url="https://shopee.com.br/product/99/123", titulo="Chaleira 2 L 220V",
            preco="100,00", url_afiliado="https://s.shopee.com.br/test123",
            canais_ids=[self.grupo.pk], aprovar_direto=False,
        )
        resultado = capturar_oferta_1clique({**dados, **campos}, agora=self.agora)
        return Publicacao.objects.get(pk=resultado.publicacoes[0].publicacao_id)

    def busca(self, **campos):
        return BuscaSalva.objects.create(
            nome="Auto", termo="Chaleira", plataforma="shopee", canal_destino=self.grupo,
            abastecer_fila=True, auto_aprovar=True, modo_revisao=False, **campos,
        )

    def post(self, pub, rota="regerar_copy_ia", **dados):
        return self.client.post(reverse("hub_api_" + rota, args=[pub.pk]), dados, content_type="application/json")

    def test_r01_nenhuma_selecao_nao_significa_todos(self):
        self.criar_grupo(2)
        for escolha in ([], None, [self.grupo.pk, 999], [True]):
            with self.subTest(escolha=escolha), self.assertRaises(ValidationError):
                self.capturar(canais_ids=escolha, aprovar_direto=True)
        with self.assertRaises(ValidationError):
            self.capturar(aprovar_direto="false")
        self.assertFalse(Oferta.objects.exists())

    def test_r02_preserva_revisao_e_descarte(self):
        pub = self.capturar()
        self.busca()
        abastecer_fila_pelas_buscas()
        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.EM_REVISAO)
        descartar_publicacao(pub)
        abastecer_fila_pelas_buscas()
        self.assertEqual(Publicacao.objects.count(), 1)

    def test_r03_pausa_e_remocao_do_destino(self):
        busca = self.busca()
        pub = self.capturar(aprovar_direto=True)
        pub.busca_origem = busca
        pub.save()
        busca.abastecer_fila = busca.auto_aprovar = False
        busca.save()
        self.assertNotEqual(planejar_fila_motor()[0].acao, "pronta_agora")
        busca.abastecer_fila = True
        busca.canal_destino = self.criar_grupo(2)
        busca.save()
        self.assertNotEqual(planejar_fila_motor()[0].acao, "pronta_agora")

    def test_r03_mudanca_do_endereco_invalida_aba_antiga(self):
        pub = self.capturar(aprovar_direto=True)
        previa = self.post(pub).json()["previa"]
        self.grupo.identificador_externo = "987654@g.us"
        self.grupo.save()
        for acao, token in (("aprovar", previa), ("disparar", ""), ("copiar", "")):
            resp = self.post(pub, "salvar_texto_pub", acao=acao, previa=token, texto_mensagem=pub.texto_mensagem)
            self.assertEqual(resp.status_code, 409, resp.content)
        self.assertNotEqual(planejar_fila_motor()[0].acao, "pronta_agora")

    @patch("catalogo.views_hub._status_rapido_whatsapp", return_value={})
    def test_r03_aba_antiga_nao_desfaz_aprovacao_em_outro_dispositivo(self, status):
        pub = self.capturar()
        pagina = self.client.get(reverse("hub_fila"))
        versao = pagina.context["itens_fila"][0]["versao_estudio"]
        self.assertContains(pagina, f'data-versao="{versao}"')
        aprovar_publicacao(pub)
        resp = self.post(pub, "salvar_texto_pub", acao="salvar", versao_base=versao,
                         texto_base=pub.texto_mensagem, texto_mensagem=pub.texto_mensagem)
        self.assertEqual(resp.status_code, 409)
        pub.refresh_from_db()
        self.assertEqual(pub.estado, "aprovada")

    def test_r04_bloqueia_divergencia_e_preserva_link(self):
        pub = self.capturar()
        self.assertNotIn("Publicidade", pub.texto_mensagem)
        for alterado in (pub.texto_mensagem.replace("100,00", "1,00"),
                         pub.texto_mensagem + "?outra=1", pub.texto_mensagem.replace("220V", "110V")):
            with self.subTest(alterado=alterado), self.assertRaises(ValidationError):
                aprovar_publicacao(pub, texto_mensagem=alterado)

    def test_r04_troca_de_variante_com_o_mesmo_preco_exige_nova_previa(self):
        pub = self.capturar(aprovar_direto=True)
        Oferta.objects.filter(pk=pub.oferta_id).update(variante="110V")
        self.assertNotEqual(planejar_fila_motor()[0].acao, "pronta_agora")
        resp = self.post(pub, "salvar_texto_pub", acao="copiar", texto_mensagem=pub.texto_mensagem)
        self.assertEqual(resp.status_code, 409)
        with self.assertRaises(ValidationError):
            aprovar_publicacao(pub)

    def test_r05_previa_sem_cupom_so_persiste_ao_salvar(self):
        Cupom.objects.create(nome="Teste", codigo="TESTE", plataforma="shopee", valor_desconto=Decimal("10"))
        pub = self.capturar()
        dados = self.post(pub, cupom_id="nenhum").json()
        self.assertEqual(dados["codigo_cupom"], "")
        pub.refresh_from_db()
        self.assertEqual(pub.preco_final, Decimal("90"))
        resp = self.post(pub, "salvar_texto_pub", texto_base=pub.texto_mensagem, acao="aprovar",
                         texto_mensagem=dados["texto_mensagem"], previa=dados["previa"])
        self.assertEqual(resp.status_code, 200, resp.content)
        pub.refresh_from_db()
        self.assertEqual(pub.preco_final, Decimal("100"))
        self.assertIsNone(pub.cupom_id)
        self.assertEqual(planejar_fila_motor()[0].acao, "pronta_agora")

    def test_r05_cupom_escolhido_nao_e_substituido(self):
        escolhido = Cupom.objects.create(nome="Um", codigo="DEZ", plataforma="shopee", valor_desconto=Decimal("10"))
        Cupom.objects.create(nome="Dois", codigo="VINTE", plataforma="shopee", valor_desconto=Decimal("20"))
        pub = self.capturar()
        dados = self.post(pub, cupom_id=escolhido.pk).json()
        self.assertEqual(dados["codigo_cupom"], "DEZ")
        resp = self.post(pub, "salvar_texto_pub", acao="aprovar",
                         texto_mensagem=dados["texto_mensagem"], previa=dados["previa"] + "x")
        self.assertEqual(resp.status_code, 409)
        resp = self.post(pub, "salvar_texto_pub", acao="aprovar",
                         texto_mensagem=dados["texto_mensagem"], previa=dados["previa"])
        self.assertEqual(resp.status_code, 200, resp.content)
        pub.refresh_from_db()
        self.assertEqual((pub.modo_cupom, pub.preco_final), ("especifico", Decimal("90")))
        escolhido.ativo = False
        escolhido.save()
        self.assertEqual(self.post(pub, cupom_id=escolhido.pk).status_code, 400)
        self.assertNotEqual(planejar_fila_motor()[0].acao, "pronta_agora")

    def test_r05_erro_na_previa_nao_altera_historico(self):
        pub = self.capturar(aprovar_direto=True)
        Publicacao.objects.filter(pk=pub.pk).update(estado="publicada", publicada_em=self.agora)
        resp = self.post(pub, preco_original="200", estilo="destaque", salvar_estilo_canal=True)
        self.assertEqual(resp.status_code, 400)
        self.assertIsNone(pub.oferta.observacoes.get().preco_original)
        self.grupo.refresh_from_db()
        self.assertEqual(self.grupo.estilo_mensagem, "classico")

    def test_r06_nao_concilia_em_voo(self):
        pub = self.capturar(aprovar_direto=True)
        def responder(**kwargs):
            for acao in (liberar_reenvio_apos_incerteza, confirmar_envio_incerto):
                for segundos in (1, 181):
                    with self.assertRaises(ValidationError):
                        acao(pub, agora=self.agora + timedelta(seconds=segundos))
            return "id-ficticio", False
        with patch("catalogo.entregas.despachar_midia_ou_texto_whatsapp", side_effect=responder):
            ciclo = executar_ciclo_motor(simular=False, agora=self.agora)
        pub.refresh_from_db()
        self.assertEqual((ciclo.enviadas, pub.estado), (1, "publicada"))

    def test_r06_retorno_tardio_nao_registra_sucesso_falso(self):
        pub = self.capturar(aprovar_direto=True)
        def responder(**kwargs):
            Publicacao.objects.filter(pk=pub.pk).update(estado="aprovada", envio_reservado_em=None)
            return "id-ficticio", False
        with patch("catalogo.entregas.despachar_midia_ou_texto_whatsapp", side_effect=responder):
            ciclo = executar_ciclo_motor(simular=False, agora=self.agora)
        self.assertEqual((ciclo.enviadas, ciclo.erros), (0, 1))
        pub.refresh_from_db()
        self.assertEqual(pub.estado, "envio_incerto")

    def test_r06_liberacao_vencida_limpa_reserva(self):
        pub = self.capturar(aprovar_direto=True)
        Publicacao.objects.filter(pk=pub.pk).update(estado="envio_incerto", envio_reservado_em=self.agora)
        with self.assertRaises(ValidationError):
            liberar_reenvio_apos_incerteza(pub, agora=self.agora + timedelta(days=1))
        pub.refresh_from_db()
        self.assertEqual(pub.estado, "em_revisao")
        self.assertIsNone(pub.envio_reservado_em)

    def test_r06_conciliacao_antiga_sem_corpo_protegido_volta_para_revisao(self):
        pub = self.capturar(aprovar_direto=True)
        Publicacao.objects.filter(pk=pub.pk).update(
            estado="envio_incerto", envio_reservado_em=self.agora, texto_padrao="", produto_revisado=[],
        )
        liberar_reenvio_apos_incerteza(pub, agora=self.agora + timedelta(minutes=3))
        pub.refresh_from_db()
        self.assertEqual(pub.estado, "em_revisao")
        self.assertIsNone(pub.envio_reservado_em)

    def test_r07_admin_e_controle_respeitam_pausa_e_reservam_apos_salvar(self):
        self.grupo.tipo = "telegram"
        self.grupo.envio_automatico_whatsapp = False
        self.grupo.identificador_externo = "@teste"
        self.grupo.pausado = True
        self.grupo.save()
        pub = self.capturar()
        self.client.force_login(get_user_model().objects.create(username="admin", is_staff=True, is_superuser=True))
        url = reverse("admin:catalogo_publicacao_change", args=[pub.pk])
        campos = {"texto_mensagem": pub.texto_mensagem, "_publicar_telegram": "Enviar"}
        with patch("catalogo.motor.obter_token_telegram", return_value="token"), patch(
            "catalogo.entregas.despachar_midia_ou_texto_telegram", return_value=(111, False)
        ) as transporte:
            self.client.post(reverse("acao_controle_mobile"), {"acao": "disparar_agora", "pub_id": pub.pk})
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.client.post(url, campos).status_code, 302)
            transporte.assert_not_called()
            pub.refresh_from_db()
            self.assertEqual(pub.estado, "em_revisao")
            self.grupo.pausado = False
            self.grupo.save()
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.client.post(url, campos).status_code, 302)
                transporte.assert_not_called()
            transporte.assert_called_once()
        pub.refresh_from_db()
        self.assertEqual((pub.estado, pub.id_mensagem_externa), ("publicada", "111"))

    def test_r07_envio_imediato_negado_nao_agenda(self):
        pub = self.capturar()
        self.grupo.pausado = True
        self.grupo.save()
        resp = self.post(pub, "salvar_texto_pub", acao="disparar", texto_mensagem=pub.texto_mensagem)
        self.assertEqual(resp.status_code, 400)
        pub.refresh_from_db()
        self.assertEqual(pub.estado, "em_revisao")
        self.client.post(reverse("hub_acao_post"), {"acao": "disparar_agora", "pub_id": pub.pk})
        pub.refresh_from_db()
        self.assertEqual(pub.estado, "em_revisao")

    def test_r07_recusa_do_provedor_e_nova_tentativa_explicita(self):
        pub = self.capturar()
        with patch("catalogo.entregas.despachar_midia_ou_texto_whatsapp",
                   side_effect=[ErroWhatsAppDefinitivo("Grupo indisponível"), ("id-1", False)]) as transporte:
            for status, estado in ((400, "em_revisao"), (200, "publicada")):
                resp = self.post(pub, "salvar_texto_pub", acao="disparar", texto_mensagem=pub.texto_mensagem)
                self.assertEqual(resp.status_code, status, resp.content)
                pub.refresh_from_db()
                self.assertEqual(pub.estado, estado)
                self.assertIsNone(pub.envio_reservado_em)
            self.assertEqual(transporte.call_count, 2)
            self.assertEqual(pub.id_mensagem_externa, "id-1")

    def test_r08_avancar_paginas_preserva_oferta_ainda_valida(self):
        busca = self.busca(coletar_shopee_automaticamente=True, intervalo_coleta_minutos=5)
        for i in (1, 2):
            def fonte(query):
                if "generateShortLink" in query:
                    return {"data": {"generateShortLink": {"shortLink": f"https://s.shopee.com.br/item{i}"}}}
                item = dict(itemId=i, shopId=99, productName="Produto", priceMin="100", commissionRate="0.1")
                return {"data": {"productOfferV2": {"nodes": [item], "pageInfo": {"hasNextPage": False}}}}
            rodada = self.agora + timedelta(minutes=i * 6)
            coletar_fontes_automaticas_do_motor(agora=rodada, transporte_shopee=fonte)
            abastecer_fila_pelas_buscas(agora=rodada, emitir_links_shopee=True, transporte_shopee=fonte)
        plano = planejar_fila_motor(agora=rodada)
        self.assertEqual(len(plano), 2)
        self.assertEqual(plano[0].acao, "pronta_agora")
        busca.preco_maximo = Decimal("50")
        busca.save(update_fields=["preco_maximo"])
        self.assertTrue(all(d.acao == "bloqueada_revisao" for d in planejar_fila_motor(agora=rodada)))

    def test_r09_simulacao_nao_chama_gemini(self):
        pub = self.capturar()
        pub.delete()
        self.grupo.usar_gancho_ia = True
        self.grupo.estilo_mensagem = "vitrine_desconto"
        self.grupo.save()
        self.busca()
        with patch.dict(os.environ, {"ACHADINHOS_GEMINI_API_KEY": "teste"}), patch("catalogo.apresentacao.build_opener") as api:
            ciclo = executar_ciclo_motor(simular=True)
        self.assertEqual(ciclo.abastecidas, 1)
        api.assert_not_called()
        self.assertFalse(Publicacao.objects.exists())

    def test_r10_rejeita_outra_familia_e_perda_de_unidade(self):
        for titulo in ("Cafeteira 2 L", "Cafeteira 2 L 220V", "Chaleira 2 L", "Chaleira 2 ml 220V"):
            self.assertEqual(_sanitizar_titulo_limpo_ia(titulo, "Chaleira 2 L 220V"), "")
        self.assertEqual(_sanitizar_gancho_ia("Ideal para preparar o café", "Fone Bluetooth"), "")
