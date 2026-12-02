from datetime import datetime, timedelta, timezone
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone as dj_timezone

from catalogo.models import (
    BuscaSalva,
    CanalDestino,
    ContaAfiliado,
    EstadoPublicacao,
    LinkAfiliado,
    Oferta,
    OrigemLink,
    Plataforma,
    Publicacao,
    TipoCanal,
)
from catalogo.servicos import registrar_link_afiliado, registrar_observacao


class TestesDoPainel(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.usuario = get_user_model().objects.create_user("curadora", is_staff=True)
        cls.busca = BuscaSalva.objects.create(nome="Até cinquenta reais", preco_maximo=Decimal("50"))
        for anuncio, titulo, preco in [
            ("BASE123", "Balança no orçamento", "29.99"),
            ("BASE456", "Balança profissional", "75.00"),
        ]:
            obs, _ = registrar_observacao(
                plataforma="mercado_livre",
                anuncio_id=anuncio,
                vendedor_id="loja",
                variante="preta",
                titulo=titulo,
                categoria="cozinha",
                url=f"https://produto.mercadolivre.com.br/{anuncio}",
                observado_em=datetime(2025, 1, 2, 12, tzinfo=timezone.utc),
                preco=Decimal(preco),
                disponivel=True,
            )
            if anuncio == "BASE123":
                cls.oferta_id = obs.oferta_id

    def conceder(self, *nomes):
        permissoes = Permission.objects.filter(content_type__app_label="catalogo", codename__in=nomes)
        self.usuario.user_permissions.add(*permissoes)

    def setUp(self):
        self.url = reverse("admin:catalogo_buscasalva_previa", args=[self.busca.pk])

    def test_previa_exige_login_e_permissoes_para_os_dados_mostrados(self):
        self.assertRedirects(
            self.client.get(self.url),
            f"{reverse('admin:login')}?next={self.url}",
            fetch_redirect_response=False,
        )
        self.client.force_login(self.usuario)
        self.conceder("view_buscasalva", "view_oferta")
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.conceder("view_observacao")
        resposta = self.client.get(self.url)
        self.assertContains(resposta, "Balança no orçamento")
        self.assertNotContains(resposta, "Balança profissional")

    def test_historico_abre_somente_as_observacoes_da_oferta_escolhida(self):
        self.client.force_login(self.usuario)
        self.conceder("view_oferta", "view_observacao")
        url = reverse("admin:catalogo_observacao_changelist")
        resposta = self.client.get(url, {"oferta__id__exact": self.oferta_id})
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual([r.oferta_id for r in resposta.context["cl"].result_list], [self.oferta_id])

    def test_busca_criada_no_painel_filtra_o_catalogo_e_exibe_valores_em_reais(self):
        self.client.force_login(self.usuario)
        self.conceder("view_oferta", "view_observacao", "view_buscasalva", "add_buscasalva")
        ofertas = self.client.get(reverse("admin:catalogo_oferta_changelist"))
        self.assertContains(ofertas, "29,99")
        resposta = self.client.post(
            reverse("admin:catalogo_buscasalva_add"),
            {"nome": "Cozinha econômica", "categoria": "cozinha", "preco_maximo": "40", "apenas_disponiveis": "on"},
        )
        self.assertEqual(resposta.status_code, 302)
        busca = BuscaSalva.objects.get(nome="Cozinha econômica")
        resposta = self.client.get(reverse("admin:catalogo_buscasalva_previa", args=[busca.pk]))
        self.assertContains(resposta, "R$ 29,99")
        self.assertNotContains(resposta, "Balança profissional")

    def test_inclusao_de_observacao_pelo_admin_e_bloqueada(self):
        self.client.force_login(self.usuario)
        self.conceder("add_observacao", "change_observacao", "delete_observacao")
        url = reverse("admin:catalogo_observacao_add")
        self.assertEqual(self.client.post(url, {}).status_code, 403)

    def test_entrada_assistida_exige_permissao_e_encaminha_para_link_afiliado(self):
        self.client.force_login(self.usuario)
        url_nova = reverse("admin:catalogo_oferta_registrar")
        self.conceder("view_oferta", "view_observacao")
        self.assertEqual(self.client.get(url_nova).status_code, 403)

        self.conceder("registrar_observacao_manual", "add_linkafiliado")
        url_variante = reverse("admin:catalogo_oferta_registrar_variante", args=[self.oferta_id])
        pagina = self.client.get(url_variante)
        self.assertContains(pagina, "BASE123")
        self.assertContains(pagina, "https://produto.mercadolivre.com.br/BASE123")

        resposta = self.client.post(
            url_nova,
            {
                "plataforma": "shopee",
                "anuncio_id": "SH-777",
                "vendedor_id": "loja-sh",
                "variante": "branca",
                "titulo": "Jarra medidora",
                "categoria": "cozinha",
                "url": "https://shopee.com.br/product/1/777",
                "observado_em": "2026-11-30T14:30",
                "preco": "34,90",
                "disponivel": "on",
                "posicao": "8",
                "elegivel": "true",
                "_vincular_link": "Salvar e vincular link de afiliado",
            },
        )
        nova_oferta = Oferta.objects.get(anuncio_id="SH-777")
        self.assertRedirects(
            resposta,
            f"{reverse('admin:catalogo_linkafiliado_add')}?oferta={nova_oferta.pk}",
            fetch_redirect_response=False,
        )

        # Também extrai MLB e MLBU automaticamente da URL moderna do navegador quando deixados em branco.
        resposta_auto = self.client.post(
            reverse("admin:catalogo_oferta_registrar"),
            {
                "plataforma": "mercado_livre",
                "anuncio_id": "",
                "vendedor_id": "",
                "variante": "Branco G",
                "titulo": "Camiseta Dry Fit Corrida",
                "categoria": "Moda e Esporte",
                "url": (
                    "https://www.mercadolivre.com.br/camiseta-dry-fit/up/MLBU5659825187"
                    "?pdp_filters=item_id%3AMLB7891075750#polycard_client=search-desktop"
                ),
                "observado_em": "2026-11-30T14:45",
                "preco": "28,99",
                "disponivel": "on",
                "elegivel": "true",
            },
        )
        self.assertEqual(resposta_auto.status_code, 302)
        oferta_auto = Oferta.objects.get(anuncio_id="MLB7891075750")
        self.assertEqual(oferta_auto.vendedor_id, "MLBU5659825187")
        self.assertNotIn("#", oferta_auto.url)

    def test_cadastro_assistido_de_link_afiliado_preenche_apoio_e_substitui_ativo(self):
        conta = ContaAfiliado.objects.create(nome="ML Oficial", plataforma=Plataforma.MERCADO_LIVRE)
        canal = CanalDestino.objects.create(
            nome="Telegram Casa",
            tipo=TipoCanal.TELEGRAM,
            publico=True,
            aceita_mercado_livre=True,
        )
        self.client.force_login(self.usuario)
        self.conceder("view_oferta", "view_observacao", "view_linkafiliado", "add_linkafiliado")

        url_add = f"{reverse('admin:catalogo_linkafiliado_add')}?oferta={self.oferta_id}"
        pagina = self.client.get(url_add)
        self.assertContains(pagina, "https://produto.mercadolivre.com.br/BASE123")
        self.assertEqual(pagina.context["adminform"].form.initial["conta"], conta.pk)
        self.assertEqual(pagina.context["adminform"].form.initial["canal"], canal.pk)

        dados = {
            "oferta": str(self.oferta_id),
            "conta": str(conta.pk),
            "canal": str(canal.pk),
            "url_original": "",
            "url_afiliado": "https://mercadolivre.com/sec/1Primeiro",
            "etiqueta": "tg_casa",
            "origem": OrigemLink.PORTAL_MANUAL,
            "gerado_em_0": "30/11/2026",
            "gerado_em_1": "15:00:00",
            "ativo": "on",
        }
        resposta = self.client.post(reverse("admin:catalogo_linkafiliado_add"), dados)
        self.assertEqual(resposta.status_code, 302)
        primeiro = LinkAfiliado.objects.get()
        self.assertEqual(primeiro.url_original, "https://produto.mercadolivre.com.br/BASE123")

        # Sem marcar substituição, o segundo link ativo para o mesmo canal é recusado no formulário.
        segundo_dados = {**dados, "url_afiliado": "https://mercadolivre.com/sec/2Segundo"}
        conflito = self.client.post(reverse("admin:catalogo_linkafiliado_add"), segundo_dados)
        self.assertEqual(conflito.status_code, 200)
        self.assertContains(conflito, "Já existe um link ativo")

        # Com substituir_ativo marcado, o anterior é desativado e o novo permanece ativo.
        substituido = self.client.post(
            reverse("admin:catalogo_linkafiliado_add"),
            {**segundo_dados, "substituir_ativo": "on"},
        )
        self.assertEqual(substituido.status_code, 302)
        primeiro.refresh_from_db()
        self.assertFalse(primeiro.ativo)
        self.assertEqual(
            LinkAfiliado.objects.get(ativo=True).url_afiliado,
            "https://mercadolivre.com/sec/2Segundo",
        )

    def test_fluxo_curadoria_pela_previa_aprova_e_confirma_publicacao_manual(self):
        conta = ContaAfiliado.objects.create(nome="ML Curadoria", plataforma=Plataforma.MERCADO_LIVRE)
        canal = CanalDestino.objects.create(
            nome="WhatsApp Achados",
            tipo=TipoCanal.WHATSAPP,
            publico=True,
            aceita_mercado_livre=True,
        )
        busca_com_canal = BuscaSalva.objects.create(
            nome="Cozinha WA",
            categoria="cozinha",
            preco_maximo=Decimal("50"),
            canal_destino=canal,
        )
        # Confirma elegibilidade na observação mais recente e registra link oficial.
        agora_recente = dj_timezone.now() - timedelta(minutes=20)
        obs_elegivel, _ = registrar_observacao(
            plataforma="mercado_livre",
            anuncio_id="BASE123",
            vendedor_id="loja",
            variante="preta",
            titulo="Balança no orçamento",
            categoria="cozinha",
            url="https://produto.mercadolivre.com.br/BASE123",
            observado_em=agora_recente,
            preco=Decimal("29.99"),
            disponivel=True,
            elegivel=True,
        )
        registrar_link_afiliado(
            oferta=obs_elegivel.oferta,
            conta=conta,
            canal=canal,
            url_afiliado="https://mercadolivre.com/sec/waBase123",
            etiqueta="wa_cozinha",
        )

        self.client.force_login(self.usuario)
        self.conceder(
            "view_oferta",
            "view_observacao",
            "view_buscasalva",
            "view_publicacao",
            "add_publicacao",
            "change_publicacao",
        )

        url_enfileirar = reverse(
            "admin:catalogo_buscasalva_enfileirar",
            args=[busca_com_canal.pk, self.oferta_id],
        )
        self.assertEqual(self.client.get(url_enfileirar).status_code, 405)

        enfileirada = self.client.post(url_enfileirar)
        pub = Publicacao.objects.get()
        url_revisao = reverse("admin:catalogo_publicacao_change", args=[pub.pk])
        self.assertRedirects(enfileirada, url_revisao, fetch_redirect_response=False)

        pagina_revisao = self.client.get(url_revisao)
        self.assertContains(pagina_revisao, "Copiar mensagem")
        self.assertContains(pagina_revisao, "https://mercadolivre.com/sec/waBase123")

        # Aprova e em seguida confirma publicação manual (fluxo WhatsApp).
        self.client.post(
            url_revisao,
            {
                "busca_origem": str(busca_com_canal.pk),
                "texto_mensagem": pub.texto_mensagem,
                "motivo_decisao": "",
                "_aprovar": "Aprovar publicação",
            },
        )
        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.APROVADA)

        self.client.post(
            url_revisao,
            {
                "busca_origem": str(busca_com_canal.pk),
                "texto_mensagem": pub.texto_mensagem,
                "motivo_decisao": "Compartilhada no canal público de WhatsApp",
                "_publicar_manual": "Confirmar publicação manual / WhatsApp",
            },
        )
        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.PUBLICADA)
        self.assertIsNotNone(pub.publicada_em)
        self.assertIn("WhatsApp", pub.motivo_decisao)

    def test_painel_permite_resolver_envio_incerto_sem_reenviar(self):
        conta = ContaAfiliado.objects.create(nome="ML TG", plataforma=Plataforma.MERCADO_LIVRE)
        canal = CanalDestino.objects.create(
            nome="Telegram Achados",
            tipo=TipoCanal.TELEGRAM,
            identificador_externo="@canal_teste",
            publico=True,
            aceita_mercado_livre=True,
        )
        obs, _ = registrar_observacao(
            plataforma="mercado_livre",
            anuncio_id="BASE123",
            vendedor_id="loja",
            variante="preta",
            titulo="Balança no orçamento",
            categoria="cozinha",
            url="https://produto.mercadolivre.com.br/BASE123",
            observado_em=dj_timezone.now() - timedelta(minutes=15),
            preco=Decimal("29.99"),
            disponivel=True,
            elegivel=True,
        )
        link, _ = registrar_link_afiliado(
            oferta=obs.oferta,
            conta=conta,
            canal=canal,
            url_afiliado="https://mercadolivre.com/sec/tgBase123",
        )
        pub = Publicacao.objects.create(
            oferta=obs.oferta,
            canal=canal,
            link_afiliado=link,
            estado=EstadoPublicacao.ENVIO_INCERTO,
            preco_referencia=Decimal("29.99"),
            texto_mensagem="Publicidade · cozinha\nVer → https://mercadolivre.com/sec/tgBase123",
            tentativa_envio_em=dj_timezone.now() - timedelta(minutes=5),
            detalhe_incerteza="Falha de rede durante a comunicação com o Telegram",
        )

        self.client.force_login(self.usuario)
        self.conceder("view_oferta", "view_observacao", "view_publicacao", "change_publicacao")

        url_revisao = reverse("admin:catalogo_publicacao_change", args=[pub.pk])
        pagina = self.client.get(url_revisao)
        self.assertContains(pagina, "Envio com resultado incerto")
        self.assertContains(pagina, "Confirmar que saiu no canal")

        self.client.post(
            url_revisao,
            {
                "id_mensagem_externa": "8899",
                "motivo_decisao": "Conferida visualmente no canal",
                "_confirmar_incerto": "Confirmar que saiu no canal",
            },
        )
        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.PUBLICADA)
        self.assertEqual(pub.id_mensagem_externa, "8899")
        self.assertEqual(pub.detalhe_incerteza, "")
