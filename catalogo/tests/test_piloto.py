import os
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from catalogo.models import (
    BuscaSalva,
    CanalDestino,
    ContaAfiliado,
    EstadoPublicacao,
    ExecucaoColeta,
    Oferta,
    Publicacao,
)
from catalogo.servicos import aprovar_publicacao, registrar_link_afiliado


class PilotoMercadoLivreTests(TestCase):
    def test_coleta_pelo_painel_alimenta_busca_vincula_link_e_aprova_com_elegibilidade(self):
        operador = get_user_model().objects.create(username="operador", is_staff=True, is_superuser=True)
        self.client.force_login(operador)
        categoria = "MLB1574"
        item = "MLB7000001"
        api = {
            f"/highlights/MLB/category/{categoria}": {
                "query_data": {"id": categoria, "highlight_type": "BEST_SELLER", "criteria": "CATEGORY"},
                "content": [{"type": "ITEM", "id": item, "position": 4}],
            },
            f"/items/{item}": {
                "id": item,
                "site_id": "MLB",
                "category_id": categoria,
                "seller_id": 17,
                "title": "Chaleira de teste",
                "status": "active",
                "available_quantity": 2,
                "permalink": f"https://produto.mercadolivre.com.br/{item}",
                "variations": [],
            },
            f"/items/{item}/sale_price?context=channel_marketplace": {"amount": 89, "currency_id": "BRL"},
        }
        url = reverse("admin:catalogo_coletar_categoria")
        formulario = {"categoria": categoria, "limite": 3, "coleta_id": str(uuid4())}
        with patch.dict(os.environ, {"ACHADINHOS_ML_ACCESS_TOKEN": "teste-local"}), patch(
            "catalogo.conectores.mercado_livre._transporte_http", return_value=api.__getitem__,
        ):
            simulacao = self.client.post(url, {**formulario, "simular": "on"})
            self.assertContains(simulacao, "Resultado da simulação")
            self.assertFalse(ExecucaoColeta.objects.exists())
            gravacao = self.client.post(url, formulario, follow=True)
            self.assertContains(gravacao, "Criar busca nesta categoria")
        atalho = gravacao.context["url_criar_busca"]
        self.assertEqual(self.client.get(atalho).context["adminform"].form.initial["categoria"], categoria)
        canal = CanalDestino.objects.create(
            nome="Cozinha", tipo="telegram", publico=True, aceita_mercado_livre=True
        )
        conta = ContaAfiliado.objects.create(nome="Teste ML", plataforma="mercado_livre")
        busca = BuscaSalva.objects.create(
            nome="Cozinha até R$ 100",
            plataforma="mercado_livre",
            categoria=categoria,
            preco_maximo=100,
            canal_destino=canal,
        )
        oferta = Oferta.objects.get()
        self.assertEqual(busca.resultados().get().pk, oferta.pk)
        self.assertIsNone(oferta.observacoes.get().elegivel)
        link, _ = registrar_link_afiliado(
            oferta=oferta,
            conta=conta,
            canal=canal,
            url_afiliado="https://meli.la/exemplo-local",
            confirmar_elegibilidade=True,
        )
        self.assertTrue(oferta.observacoes.get().elegivel)
        destino = reverse("admin:catalogo_buscasalva_enfileirar", args=[busca.pk, oferta.pk])
        resposta = self.client.post(destino)
        self.assertEqual(resposta.status_code, 302)
        revisao = Publicacao.objects.get()
        self.assertEqual(revisao.estado, EstadoPublicacao.EM_REVISAO)
        self.assertIn(link.url_afiliado, revisao.texto_mensagem)
        aprovada = aprovar_publicacao(revisao)
        self.assertEqual(aprovada.estado, EstadoPublicacao.APROVADA)

    def test_visitante_sem_permissao_de_coleta_nao_dispara_consulta(self):
        leitor = get_user_model().objects.create(username="leitor", is_staff=True)
        self.client.force_login(leitor)
        with patch("catalogo.admin_coleta.executar_coleta") as coleta:
            self.assertEqual(self.client.post(reverse("admin:catalogo_coletar_categoria")).status_code, 403)
            coleta.assert_not_called()
