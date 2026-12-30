from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalogo.models import BuscaSalva, CanalDestino, ConfiguracaoMotor, EstadoPublicacao, Oferta, Plataforma, Publicacao
from catalogo.motor import coletar_fontes_automaticas_do_motor, planejar_fila_motor
from catalogo.captura import capturar_oferta_1clique
from catalogo.conectores.mercado_livre import ErroColeta, ItemRadarML, ResultadoRadarML
from catalogo.servicos import enfileirar_para_curadoria


class InterfaceHubTests(TestCase):
    def setUp(self):
        self.usuario = get_user_model().objects.create_user("operadora", password="apenas-teste")
        self.usuario.user_permissions.add(Permission.objects.get(codename="operar_hub"))
        self.client.force_login(self.usuario)
        self.grupo = CanalDestino.objects.create(
            nome="Grupo de teste", tipo="telegram", identificador_externo="-123",
            aceita_shopee=True, aceita_mercado_livre=True, aceita_amazon=True, operar_24h=True,
        )

    def test_operadora_acessa_hub_sem_entrar_no_admin(self):
        resposta = self.client.get(reverse("hub_dashboard"))
        self.assertContains(resposta, "Busca automática", count=2)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)

    def test_retoma_e_coleta_so_a_busca_escolhida_com_envios_pausados(self):
        cfg = ConfiguracaoMotor.obter()
        cfg.pausa_global = True
        cfg.save(update_fields=["pausa_global"])
        anterior = timezone.now() - timedelta(minutes=2)
        busca = BuscaSalva.objects.create(
            nome="Produtos Pet", plataforma=Plataforma.SHOPEE, termo="pet",
            canal_destino=self.grupo, coletar_shopee_automaticamente=True,
            modo_revisao=False, ultima_coleta_remota_em=anterior,
        )
        outra = BuscaSalva.objects.create(
            nome="Outra busca", plataforma=Plataforma.SHOPEE,
            canal_destino=self.grupo, abastecer_fila=True, coletar_shopee_automaticamente=True,
        )
        with (
            patch("catalogo.motor.obter_credenciais_shopee", return_value=("id", "segredo")),
            patch("catalogo.motor.executar_coleta_shopee") as coleta,
        ):
            coleta.return_value.novas = 0
            self.client.post(reverse("hub_acao_post"), {"acao": "retomar_busca", "busca_id": busca.pk})
        coleta.assert_called_once()
        self.assertEqual(coleta.call_args.kwargs["keyword"], "pet")
        self.assertEqual(coleta.call_args.kwargs["canais_para_link"], [])
        busca.refresh_from_db()
        outra.refresh_from_db()
        cfg.refresh_from_db()
        self.assertTrue(busca.abastecer_fila)
        self.assertTrue(busca.auto_aprovar)
        self.assertGreater(busca.ultima_coleta_remota_em, anterior)
        self.assertIsNone(busca.coleta_solicitada_em)
        self.assertIsNone(outra.ultima_coleta_remota_em)
        self.assertTrue(cfg.pausa_global)
        self.assertFalse(Publicacao.objects.exists())

    def test_buscar_agora_com_motor_ativo_preserva_historico_e_pula_intervalo(self):
        agora = timezone.now()
        cfg = ConfiguracaoMotor.obter()
        cfg.pausa_global = False
        cfg.servico_visto_em = agora
        cfg.save(update_fields=["pausa_global", "servico_visto_em"])
        busca = BuscaSalva.objects.create(
            nome="Produtos Pet", plataforma=Plataforma.SHOPEE, termo="pet", canal_destino=self.grupo,
            abastecer_fila=True, coletar_shopee_automaticamente=True, ultima_coleta_remota_em=agora,
        )
        with (
            patch("catalogo.motor.obter_credenciais_shopee", return_value=("id", "segredo")),
            patch("catalogo.motor.executar_coleta_shopee") as coleta,
        ):
            coleta.return_value.novas = 0
            self.client.post(reverse("hub_acao_post"), {"acao": "buscar_agora", "busca_id": busca.pk})
            coleta.assert_not_called()
            busca.refresh_from_db()
            self.assertEqual(busca.ultima_coleta_remota_em, agora)
            self.assertIsNotNone(busca.coleta_solicitada_em)
            rodada = agora + timedelta(seconds=3)
            coletar_fontes_automaticas_do_motor(agora=rodada)
            coletar_fontes_automaticas_do_motor(agora=rodada + timedelta(seconds=15))
        coleta.assert_called_once()
        busca.refresh_from_db()
        self.assertEqual(busca.ultima_coleta_remota_em, rodada)
        self.assertIsNone(busca.coleta_solicitada_em)

    def test_buscar_agora_coleta_mercado_livre_com_busca_pausada(self):
        anterior = timezone.now()
        busca = BuscaSalva.objects.create(
            nome="Ofertas de informática", plataforma=Plataforma.MERCADO_LIVRE,
            categoria_radar="MLB1648", canal_destino=self.grupo, modo_revisao=False,
            ultima_coleta_remota_em=anterior,
        )
        self.assertContains(self.client.get(reverse("hub_automacao")), "Buscar agora em Ofertas de informática")
        with patch("catalogo.motor.executar_coleta") as coleta:
            coleta.return_value.novas = 0
            resposta = self.client.post(reverse("hub_acao_post"), {
                "acao": "buscar_agora", "busca_id": busca.pk, "next": reverse("hub_automacao"),
            }, follow=True)

        coleta.assert_called_once()
        self.assertEqual(coleta.call_args.kwargs["categoria_id"], "MLB1648")
        self.assertContains(resposta, "Busca concluída.")
        busca.refresh_from_db()
        self.assertGreater(busca.ultima_coleta_remota_em, anterior)
        self.assertFalse(busca.abastecer_fila)
        self.assertFalse(busca.auto_aprovar)
        self.assertIsNone(busca.coleta_solicitada_em)
        self.assertFalse(Publicacao.objects.exists())

    def test_buscar_agora_amazon_aplica_filtros_ao_catalogo_local(self):
        busca = BuscaSalva.objects.create(
            nome="Cafeteiras da Amazon", plataforma=Plataforma.AMAZON, termo="cafeteira",
            canal_destino=self.grupo, preco_maximo=Decimal("100.00"),
        )
        for codigo, preco in (("B012345670", "90.00"), ("B012345671", "110.00")):
            oferta = Oferta.objects.create(
                plataforma=Plataforma.AMAZON, anuncio_id=codigo, variante="padrao", titulo="Cafeteira",
                url=f"https://www.amazon.com.br/dp/{codigo}", categoria="Cozinha",
            )
            oferta.observacoes.create(
                observado_em=timezone.now(), preco=Decimal(preco), disponivel=True,
                titulo=oferta.titulo, url=oferta.url, categoria=oferta.categoria,
            )
        self.assertContains(self.client.get(reverse("hub_automacao")), "Buscar agora em Cafeteiras da Amazon")
        with patch("catalogo.automacao_hub.coletar_fontes_automaticas_do_motor") as coleta:
            resposta = self.client.post(reverse("hub_acao_post"), {
                "acao": "buscar_agora", "busca_id": busca.pk, "next": reverse("hub_automacao"),
            }, follow=True)
        coleta.assert_not_called()
        self.assertContains(resposta, "1 oferta corresponde aos filtros no catálogo do Hub.")
        self.assertFalse(Publicacao.objects.exists())

    def test_aba_mercado_livre_renderiza_resultado_tipado_do_radar(self):
        radar = ResultadoRadarML("MLB1574", [ItemRadarML(
            posicao=1, tipo="PRODUCT", identificador="MLB1234567", titulo="Organizador de gaveta",
            url="https://www.mercadolivre.com.br/p/MLB1234567",
        )])
        with patch("catalogo.views_hub.consultar_radar_top20_ml", return_value=radar):
            resposta = self.client.get(reverse("hub_garimpo"), {"aba": "radar_ml"})
        self.assertContains(resposta, "Organizador de gaveta")
        self.assertContains(resposta, "Preço exibido na página do anúncio")

    def test_aba_mercado_livre_continua_disponivel_sem_api(self):
        with patch("catalogo.views_hub.consultar_radar_top20_ml", side_effect=ErroColeta("API indisponível")):
            resposta = self.client.get(reverse("hub_garimpo"), {"aba": "radar_ml"})
        self.assertContains(resposta, "O radar do Mercado Livre está indisponível.")
        self.assertContains(resposta, "Adicionar pelo link")

    def test_salva_grupo_pausado_com_horario_e_intervalo(self):
        with patch("catalogo.views_hub.verificar_destino_telegram", return_value={"id": "-456", "publico": False}):
            resposta = self.client.post(reverse("hub_canais"), {
                "tipo": "telegram", "nome": "Casa", "identificador_externo": "-456",
                "dias": ["0", "3"], "janela_inicio": "21:00", "janela_fim": "01:00",
                "limite_diario": 10, "intervalo": 30, "aceita_shopee": "on",
            })
        self.assertRedirects(resposta, reverse("hub_canais"), fetch_redirect_response=False)
        casa = CanalDestino.objects.get(nome="Casa")
        self.assertTrue(casa.pausado)
        self.assertEqual(casa.dias_ativos, "0,3")
        self.assertEqual(casa.intervalo_minimo_segundos, 1800)
        self.assertEqual(casa.janela_fim.hour, 1)

    def test_busca_de_dois_grupos_retorna_sem_ativar_aprovacao_automatica(self):
        outro = CanalDestino.objects.create(nome="Segundo", tipo="whatsapp", aceita_shopee=True)
        resposta = self.client.post(reverse("hub_automacao"), {
            "nome": "Organizadores", "plataforma": "shopee", "termo": "organizador",
            "preco_maximo": "80,00", "ordenacao_shopee": 2, "intervalo_coleta_minutos": 45,
            "modo": "revisar", "destinos": [self.grupo.pk, outro.pk],
        })
        self.assertRedirects(resposta, reverse("hub_automacao"), fetch_redirect_response=False)
        busca = BuscaSalva.objects.get(nome="Organizadores")
        self.assertEqual({c.pk for c in busca.canais_alvo_ativos()}, {self.grupo.pk, outro.pk})
        self.assertEqual(busca.preco_maximo, Decimal("80.00"))
        for _ in range(2):
            self.client.post(reverse("hub_acao_post"), {"acao": "alternar_busca", "busca_id": busca.pk})
        busca.refresh_from_db()
        self.assertTrue(busca.abastecer_fila)
        self.assertFalse(busca.auto_aprovar)

    def test_ativar_automacao_duas_vezes_reserva_um_processo(self):
        with patch("catalogo.automacao_hub.subprocess.Popen") as processo:
            for _ in range(2):
                self.client.post(reverse("hub_acao_post"), {"acao": "ativar_automacao"})
        processo.assert_called_once()
        self.assertTrue(ConfiguracaoMotor.obter().servico_id)
        self.assertFalse(self.client.get(reverse("hub_api_automacao")).json()["servico_ativo"])

    def test_excluir_busca_cancela_pendencias_preserva_historico_e_permite_restaurar(self):
        busca = BuscaSalva.objects.create(
            nome="Automação de teste", canal_destino=self.grupo, plataforma=Plataforma.SHOPEE,
            abastecer_fila=True, auto_aprovar=True, modo_revisao=False,
        )
        agora = timezone.now()

        def publicacao(estado, *, origem=busca):
            item_id = Oferta.objects.count() + 1
            oferta = Oferta.objects.create(
                titulo=f"Item {item_id}", plataforma=Plataforma.SHOPEE, anuncio_id=str(item_id),
                vendedor_id="99", variante="padrao", categoria="Casa", url=f"https://shopee.com.br/product/99/{item_id}",
            )
            return Publicacao.objects.create(
                oferta=oferta, canal=self.grupo, busca_origem=origem, estado=estado, preco_referencia=Decimal("30.00"),
                publicada_em=agora if estado == EstadoPublicacao.PUBLICADA else None,
                envio_reservado_em=agora if estado == EstadoPublicacao.ENVIO_INCERTO else None,
            )

        aprovada = publicacao(EstadoPublicacao.APROVADA)
        revisao = publicacao(EstadoPublicacao.EM_REVISAO)
        enviada = publicacao(EstadoPublicacao.PUBLICADA)
        reservada = publicacao(EstadoPublicacao.ENVIO_INCERTO)
        manual = publicacao(EstadoPublicacao.APROVADA, origem=None)

        def acao(nome):
            return self.client.post(reverse("hub_acao_post"), {
                "acao": nome, "busca_id": busca.pk, "next": reverse("hub_automacao"),
            })

        self.assertEqual(acao("excluir_busca").status_code, 302)
        busca.refresh_from_db()
        self.assertIsNotNone(busca.excluida_em)
        self.assertFalse(busca.abastecer_fila)
        for pub, estado in (
            (aprovada, EstadoPublicacao.DESCARTADA), (revisao, EstadoPublicacao.DESCARTADA),
            (enviada, EstadoPublicacao.PUBLICADA), (reservada, EstadoPublicacao.ENVIO_INCERTO),
            (manual, EstadoPublicacao.APROVADA),
        ):
            pub.refresh_from_db()
            self.assertEqual(pub.estado, estado)
        self.assertEqual(acao("retomar_busca").status_code, 404)
        self.assertContains(self.client.get(reverse("hub_automacao")), "Buscas excluídas")
        self.assertEqual(acao("restaurar_busca").status_code, 302)
        busca.refresh_from_db()
        self.assertIsNone(busca.excluida_em)
        self.assertFalse(busca.abastecer_fila)
        self.assertFalse(busca.modo_revisao)

    def test_excluir_e_restaurar_grupo_preserva_historico_e_remove_pendencias(self):
        agora = timezone.now()
        busca = BuscaSalva.objects.create(nome="Busca vinculada", canal_destino=self.grupo, abastecer_fila=True)
        outro_grupo = CanalDestino.objects.create(nome="Outro grupo", tipo="telegram", aceita_shopee=True)

        def publicacao(indice, estado, *, grupo=self.grupo, reservada=False):
            oferta = Oferta.objects.create(
                plataforma=Plataforma.SHOPEE, anuncio_id=str(indice), vendedor_id="99", variante="padrao",
                titulo=f"Item {indice}", url=f"https://shopee.com.br/product/99/{indice}",
            )
            return Publicacao.objects.create(
                oferta=oferta, canal=grupo, estado=estado, preco_referencia=Decimal("30.00"),
                publicada_em=agora if estado == EstadoPublicacao.PUBLICADA else None,
                envio_reservado_em=agora if reservada else None,
            )

        aprovada = publicacao(1, EstadoPublicacao.APROVADA)
        revisao = publicacao(2, EstadoPublicacao.EM_REVISAO)
        enviada = publicacao(3, EstadoPublicacao.PUBLICADA)
        reservada = publicacao(4, EstadoPublicacao.ENVIO_INCERTO, reservada=True)
        outro_envio = publicacao(5, EstadoPublicacao.APROVADA, grupo=outro_grupo)
        url_grupos = reverse("hub_canais")
        previa = self.client.get(url_grupos, {"excluir": self.grupo.pk})

        def acao(nome):
            return self.client.post(reverse("hub_acao_post"), {
                "acao": nome, "canal_id": self.grupo.pk, "next": url_grupos,
                "confirmacao": previa.context["confirmacao"],
            })

        self.assertContains(self.client.get(url_grupos), "Excluir Grupo de teste")
        self.assertEqual(acao("excluir_grupo").status_code, 302)
        self.assertEqual(acao("excluir_grupo").status_code, 302)
        arquivado = CanalDestino.objects.get(pk=self.grupo.pk)
        self.assertIsNotNone(arquivado.excluido_em)
        self.assertFalse(arquivado.ativo)
        self.assertTrue(arquivado.pausado)
        busca.refresh_from_db()
        self.assertEqual(busca.canais_alvo_ativos(), [])
        self.assertEqual(self.client.get(reverse("hub_editar_canal", args=[arquivado.pk])).status_code, 404)
        self.assertEqual(acao("alternar_pausa_canal").status_code, 404)
        self.assertEqual(acao("testar_grupo").status_code, 404)
        self.assertContains(self.client.get(url_grupos), "Restaurar Grupo de teste")
        self.assertContains(self.client.get(reverse("hub_automacao")), "Edite a busca para escolher um grupo disponível.")
        self.assertContains(self.client.get(reverse("hub_fila"), {"aba": "publicada"}), "Grupo de teste (excluído)")
        with self.assertRaises(ValidationError):
            enfileirar_para_curadoria(oferta=aprovada.oferta, canal=self.grupo)
        for pub, estado in (
            (aprovada, EstadoPublicacao.DESCARTADA), (revisao, EstadoPublicacao.DESCARTADA),
            (enviada, EstadoPublicacao.PUBLICADA), (reservada, EstadoPublicacao.ENVIO_INCERTO),
            (outro_envio, EstadoPublicacao.APROVADA),
        ):
            pub.refresh_from_db()
            self.assertEqual(pub.estado, estado)

        self.assertEqual(acao("restaurar_grupo").status_code, 302)
        self.grupo.refresh_from_db()
        busca.refresh_from_db()
        self.assertIsNone(self.grupo.excluido_em)
        self.assertTrue(self.grupo.ativo)
        self.assertTrue(self.grupo.pausado)
        self.assertEqual(busca.canais_alvo_ativos(), [self.grupo])
        aprovada.refresh_from_db()
        self.assertEqual(aprovada.estado, EstadoPublicacao.DESCARTADA)

    def test_confirmacao_lista_buscas_afetadas_e_pede_revisao_se_vinculos_mudarem(self):
        grupo_restante = CanalDestino.objects.create(
            nome="Grupo que permanece", tipo="telegram", aceita_shopee=True, pausado=True,
        )
        BuscaSalva.objects.create(nome="Destino único", canal_destino=self.grupo)
        varios = BuscaSalva.objects.create(
            nome="Vários destinos", plataforma=Plataforma.SHOPEE, canal_destino=grupo_restante,
        )
        varios.canais_extras.add(self.grupo)
        BuscaSalva.objects.create(nome="Busca independente", canal_destino=grupo_restante)
        BuscaSalva.objects.create(nome="Busca excluída", canal_destino=self.grupo, excluida_em=timezone.now())

        previa = self.client.get(reverse("hub_canais"), {"excluir": self.grupo.pk, "popup": "1"})
        self.assertTemplateUsed(previa, "catalogo/hub/exclusao_grupo_conteudo.html")
        self.assertContains(previa, 'name="em_dialogo" value="1"')
        self.assertContains(previa, "Ficará sem destino", count=1)
        self.assertContains(previa, "Destino único")
        self.assertContains(previa, "Ficará sem destino", count=1)
        self.assertContains(previa, "Vários destinos")
        self.assertContains(previa, "Grupo que permanece (pausado)")
        self.assertNotContains(previa, "Busca independente")
        self.assertNotContains(previa, "Busca excluída")

        grupo_restante.ativo = False
        grupo_restante.save(update_fields=["ativo"])
        resposta = self.client.post(reverse("hub_acao_post"), {
            "acao": "excluir_grupo", "canal_id": self.grupo.pk,
            "confirmacao": previa.context["confirmacao"], "next": reverse("hub_canais"),
        }, follow=True)
        self.assertContains(resposta, "Ficará sem destino", count=2)
        self.assertContains(resposta, "Confira quais buscas usam o grupo")
        self.grupo.refresh_from_db()
        self.assertIsNone(self.grupo.excluido_em)

    def test_excluir_com_substituto_atualiza_todas_as_buscas_e_seus_formularios(self):
        substituto = CanalDestino.objects.create(
            nome="Novo destino", tipo="telegram", identificador_externo="-567",
            aceita_shopee=True, aceita_mercado_livre=True,
        )
        outro = CanalDestino.objects.create(
            nome="Destino preservado", tipo="telegram", identificador_externo="-678",
            aceita_shopee=True, aceita_mercado_livre=True,
        )
        incompativel = CanalDestino.objects.create(
            nome="Somente Shopee", tipo="telegram", identificador_externo="-789", aceita_shopee=True,
        )
        principal = BuscaSalva.objects.create(
            nome="Busca principal", plataforma=Plataforma.SHOPEE, canal_destino=self.grupo, abastecer_fila=True,
        )
        principal.canais_extras.add(substituto, outro)
        extra = BuscaSalva.objects.create(
            nome="Busca com destino extra", plataforma=Plataforma.MERCADO_LIVRE, canal_destino=outro,
        )
        extra.canais_extras.add(self.grupo)

        previa = self.client.get(reverse("hub_canais"), {"excluir": self.grupo.pk})
        self.assertContains(previa, "Grupo substituto")
        self.assertNotContains(previa, "Somente Shopee")
        params = {
            "acao": "excluir_grupo", "canal_id": self.grupo.pk, "confirmacao": previa.context["confirmacao"],
            "grupo_substituto": incompativel.pk, "next": reverse("hub_canais"),
        }
        self.client.post(reverse("hub_acao_post"), params)
        self.grupo.refresh_from_db()
        self.assertIsNone(self.grupo.excluido_em)

        params["grupo_substituto"] = substituto.pk
        self.assertRedirects(self.client.post(reverse("hub_acao_post"), params), reverse("hub_canais"))
        self.grupo.refresh_from_db()
        principal.refresh_from_db()
        extra.refresh_from_db()
        self.assertIsNotNone(self.grupo.excluido_em)
        self.assertEqual(principal.canal_destino_id, substituto.pk)
        self.assertEqual(set(principal.canais_extras.all()), {outro})
        self.assertEqual(extra.canal_destino_id, outro.pk)
        self.assertEqual(set(extra.canais_extras.all()), {substituto})
        self.assertTrue(principal.abastecer_fila)
        self.assertFalse(extra.abastecer_fila)

        pagina = self.client.get(reverse("hub_editar_busca", args=[principal.pk]))
        destinos = pagina.context["form_busca"]["destinos"]
        self.assertNotIn(self.grupo, destinos.field.queryset)
        self.assertEqual(set(destinos.value()), {substituto.pk, outro.pk})
        self.assertNotContains(pagina, "Grupo de teste")
        self.assertContains(pagina, "Novo destino")

    def test_amazon_assistida_e_revezamento_pelo_ultimo_envio(self):
        agora = timezone.now()
        dados = (
            ("https://shopee.com.br/product/99/456", "https://s.shopee.com.br/teste101"),
            ("https://produto.mercadolivre.com.br/MLB-1234567-produto", "https://meli.la/teste101"),
            ("https://www.amazon.com.br/dp/B012345678", "https://www.amazon.com.br/dp/B012345678?tag=teste-20"),
        )
        pubs = []
        for i, (url, link) in enumerate(dados):
            res = capturar_oferta_1clique({
                "url": url, "url_afiliado": link, "titulo": f"Produto {i}", "preco": "39,00",
                "aprovar_direto": True, "canais_ids": [self.grupo.pk],
            }, agora=agora - timedelta(minutes=15 - i))
            pubs.append(Publicacao.objects.get(pk=res.publicacoes[0].publicacao_id))
        self.assertEqual(pubs[2].oferta.plataforma, Plataforma.AMAZON)
        self.assertIn("Ver na Amazon", pubs[2].texto_mensagem)
        Publicacao.objects.filter(pk=pubs[0].pk).update(
            estado=EstadoPublicacao.PUBLICADA, publicada_em=agora - timedelta(minutes=10),
        )
        plano = planejar_fila_motor(agora=agora, token_telegram="teste")
        self.assertEqual([d.publicacao_id for d in plano], [pubs[1].pk, pubs[2].pk])
        self.assertEqual(plano[0].acao, "pronta_agora")
