from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalogo.curadoria import diagnosticar_publicacao
from catalogo.forms_hub import GrupoHubForm
from catalogo.models import BuscaSalva, CanalDestino, Cupom, ExecucaoColeta, LinkAfiliado, Oferta, Publicacao
from catalogo.motor import abastecer_fila_pelas_buscas, coletar_fontes_automaticas_do_motor, planejar_fila_motor
from catalogo.preferencias import historicos_grupos, restricao_grupo
from catalogo.servicos import conferir_anuncio_shopee, enfileirar_para_curadoria, publicar_manualmente, registrar_observacao
from catalogo.tests.test_garimpo_shopee import item, pagina


class PreferenciasGrupoTests(TestCase):
    def setUp(self):
        self.agora = timezone.now()
        self.a = self.grupo("A", termos_preferidos="CAFÉ, garrafa térmica", diversidade_posts=1)
        self.b = self.grupo("B", termos_preferidos="panela")
        self.busca = BuscaSalva.objects.create(
            nome="Ofertas", plataforma="shopee", termo="casa", canal_destino=self.a,
            abastecer_fila=True, auto_aprovar=True, coletar_shopee_automaticamente=True,
        )
        self.busca.canais_extras.add(self.b)
        self.lote = pagina(
            item(1, productName="Garrafa Térmica Inox 500ml Preta"),
            item(2, productName="Garrafa termica inox 750ml azul"),
            item(3, productName="Panela de pressão elétrica", sales=2000),
        )

    def grupo(self, nome, **opcoes):
        return CanalDestino.objects.create(
            nome=nome, tipo="telegram", identificador_externo=f"@grupo_{nome}", aceita_shopee=True,
            operar_24h=True, sub_id_padrao=nome, **opcoes,
        )

    def carregar(self):
        def transporte(query):
            if "generateShortLink" in query:
                codigo = sha256(query.encode()).hexdigest()[:12]
                return {"data": {"generateShortLink": {"shortLink": f"https://s.shopee.com.br/{codigo}"}}}
            return self.lote

        coletar_fontes_automaticas_do_motor(agora=self.agora, transporte_shopee=transporte)
        return abastecer_fila_pelas_buscas(agora=self.agora, emitir_links_shopee=True, transporte_shopee=transporte)

    def plano(self, grupo):
        return planejar_fila_motor(agora=self.agora, canal_id=grupo.pk, token_telegram="123:TESTE")

    def ids(self, grupo):
        return [d.oferta_id for d in self.plano(grupo)]

    def test_mesma_busca_ordens_distintas_e_deterministicas(self):
        self.assertEqual(self.carregar(), 6)
        g1, g2, panela = Oferta.objects.order_by("anuncio_id")
        self.assertEqual(self.ids(self.a), [g1.pk, panela.pk, g2.pk])
        self.assertEqual(self.ids(self.b), [panela.pk, g1.pk, g2.pk])
        plano = self.plano(self.a)
        self.assertIn("garrafa termica", plano[0].motivo_grupo)
        self.assertIn("Intercalado", plano[1].para_json()["motivo_grupo"])
        self.assertGreater(plano[1].nota.total, plano[0].nota.total)
        self.assertFalse(Publicacao.objects.filter(texto_mensagem__contains="Intercalado").exists())
        self.assertEqual(self.plano(self.a), plano)

    def test_historico_do_grupo_e_alternativa_unica(self):
        self.carregar()
        pub = Publicacao.objects.get(canal=self.a, oferta__anuncio_id="1")
        Publicacao.objects.filter(pk=pub.pk).update(estado="publicada", publicada_em=self.agora - timedelta(hours=1))
        with self.assertNumQueries(1):
            historicos = historicos_grupos([self.a, self.b], self.agora)
        self.assertEqual(len(historicos[self.a.pk]), 1)
        self.assertNotIn(self.b.pk, historicos)
        outro = Publicacao.objects.get(canal=self.a, oferta__anuncio_id="3")
        self.assertEqual(self.plano(self.a)[0].publicacao_id, outro.pk)
        Publicacao.objects.filter(pk=outro.pk).update(estado="descartada")
        unica = self.plano(self.a)[0]
        self.assertIn("Sem alternativa", unica.motivo_grupo)
        self.assertEqual(unica.acao, "pronta_agora")

    def test_agendadas_e_escolhas_manuais_nao_trocam_de_posicao(self):
        self.carregar()
        panela = Publicacao.objects.get(canal=self.a, oferta__anuncio_id="3")
        # A admissão já aplica a prioridade do grupo. Fixe a escolha manual na primeira posição.
        Publicacao.objects.filter(pk=panela.pk).update(
            busca_origem=None, consulta_shopee=[], criada_em=self.agora - timedelta(minutes=1),
        )
        self.assertEqual(self.plano(self.a)[0].publicacao_id, panela.pk)
        futuro = self.agora + timedelta(hours=2)
        Publicacao.objects.filter(pk=panela.pk).update(busca_origem=self.busca, agendada_para=futuro)
        self.assertEqual(self.plano(self.a)[-1].horario_previsto, futuro)

    def test_exclusao_e_limites_por_grupo_com_cupom_e_revalidacao(self):
        self.a.termos_excluidos = "pressao"
        self.a.preco_minimo_grupo = self.a.preco_maximo_grupo = Decimal("80")
        self.a.ganho_minimo_shopee = Decimal("9.60")
        self.a.save()
        Cupom.objects.create(
            nome="Desconto", codigo="CASA20", plataforma="shopee", valor_desconto=20,
            valido_ate=self.agora + timedelta(minutes=10),
        )
        self.assertEqual(self.carregar(), 5)
        self.assertEqual(LinkAfiliado.objects.filter(canal=self.a).count(), 2)
        self.assertEqual(LinkAfiliado.objects.filter(canal=self.b).count(), 3)
        self.assertIn("pressao", " ".join(ExecucaoColeta.objects.get().recusas_fila[str(self.a.pk)]))
        pub = Publicacao.objects.filter(canal=self.a).first()
        self.assertEqual(pub.preco_final, Decimal("80"))
        diag = diagnosticar_publicacao(pub, agora=self.agora + timedelta(minutes=11))
        self.assertIn("máximo", diag.restricao_grupo)
        self.a.ganho_minimo_shopee = Decimal("9.61")
        self.a.save()
        with self.assertRaisesRegex(ValidationError, "Ganho estimado"):
            publicar_manualmente(pub, agora=self.agora)
        self.assertTrue(all(d.acao == "bloqueada_revisao" for d in self.plano(self.a)))
        self.assertIn("desconhecida", restricao_grupo(self.a, "shopee", "Pote", Decimal("80"), None))
        self.assertFalse(restricao_grupo(self.a, "amazon", "Pote", Decimal("80"), None))

    def test_mudanca_na_taxa_remota_barra_a_oferta_antes_do_envio(self):
        self.a.ganho_minimo_shopee = Decimal("10")
        self.a.save()
        self.carregar()
        pub = Publicacao.objects.get(canal=self.a, oferta__anuncio_id="1")
        self.assertTrue(diagnosticar_publicacao(pub, agora=self.agora).pronta)
        with self.assertRaisesRegex(ValidationError, "Ganho estimado"):
            conferir_anuncio_shopee(pub, self.agora, lambda q: pagina(
                item(1, productName=pub.oferta.titulo, commissionRate="0.09")
            ))

    def test_janela_por_anuncio_nao_trata_outra_variante_como_queda(self):
        self.a.escopo_quarentena = "anuncio"
        self.a.save()
        self.carregar()
        pub = Publicacao.objects.get(canal=self.a, oferta__anuncio_id="1")
        obs, _ = registrar_observacao(
            plataforma="shopee", anuncio_id="1", vendedor_id="77", variante="Menor",
            preco=Decimal("20"), observado_em=self.agora, disponivel=True, elegivel=True,
            url=pub.oferta.url, categoria="Casa", titulo="Garrafa 100ml",
        )
        with self.assertRaisesRegex(ValidationError, "variante"):
            enfileirar_para_curadoria(oferta=obs.oferta, canal=self.a, busca_origem=self.busca, automatica=True)
        Publicacao.objects.filter(pk=pub.pk).update(estado="publicada", publicada_em=self.agora)
        sonda = Publicacao(oferta=obs.oferta, canal=self.a, preco_referencia=obs.preco)
        diag = diagnosticar_publicacao(sonda, agora=self.agora)
        self.assertIn("Outra variante", " ".join(diag.bloqueios))
        self.assertFalse(diag.motivo_republicacao)

    def test_previa_mostra_posicoes_e_recusas_sem_gravar(self):
        self.a.termos_excluidos = "panela de pressão"
        self.a.save()
        self.client.force_login(get_user_model().objects.create_superuser("teste", password="abc"))
        rota = reverse("hub_api_garimpar_shopee")
        with patch("catalogo.views_hub.shopee_api_configurada", return_value=True), patch(
            "catalogo.conectores.shopee.criar_transporte_shopee", return_value=lambda q: self.lote,
        ):
            res = self.client.post(rota, {"destinos": [self.a.pk, self.b.pk]}, content_type="application/json")
            a, b = res.json()["previas_grupos"]
            self.assertEqual([len(a["ordem"]), len(b["ordem"])], [2, 3])
            self.assertIn("panela de pressao", a["ignorados"][0])
            self.assertIn("panela", b["ordem"][0]["motivo"])
            res = self.client.post(rota, {"canal_id": self.a.pk}, content_type="application/json")
            self.assertEqual(res.json()["total"], 2)
            self.assertEqual(res.json()["ignorados_total"], 1)
        self.assertFalse(Oferta.objects.exists())

    def test_formulario_valida_faixa_termos_e_configuracao_de_repeticao(self):
        campos = dict(
            tipo="telegram", nome="Casa", identificador_externo="@destino", dias=["1"],
            janela_inicio="09:00", janela_fim="15:00", intervalo=30, limite_diario=10,
            termos_preferidos="Café, panela", termos_excluidos="cafe", preco_minimo_grupo="20,50",
            preco_maximo_grupo="10", diversidade_posts="11", quarentena_horas=48, escopo_quarentena="anuncio",
        )
        form = GrupoHubForm(campos)
        self.assertTrue({"preco_maximo_grupo", "termos_excluidos", "diversidade_posts"} <= set(form.errors))
        campos.update(termos_excluidos="café solúvel", preco_maximo_grupo="80", diversidade_posts=3)
        form = GrupoHubForm(campos)
        self.assertTrue(form.is_valid(), form.errors)
        canal = form.save()
        self.assertEqual(canal.preco_minimo_grupo, Decimal("20.50"))
        self.assertFalse(canal.permitir_republicacao_queda)
        self.assertEqual(canal.quarentena_horas, 48)
        self.assertFalse(restricao_grupo(canal, "shopee", "Café expresso", Decimal("50"), None))
        self.assertIn("excluído", restricao_grupo(canal, "shopee", "CAFÉ-SOLÚVEL", Decimal("50"), None))
