import json
import os
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalogo.apresentacao import EMOJIS_GANCHO, sem_ia_externa
from catalogo.cupons import CalculoCupom
from catalogo.curadoria import montar_mensagem_oferta
from catalogo.editorial import ficha_produto, gerar_abertura
from catalogo.forms_hub import GrupoHubForm
from catalogo.models import CanalDestino, ConsumoIA, ContaAfiliado, Publicacao
from catalogo.servicos import enfileirar_para_curadoria, registrar_link_afiliado, registrar_observacao


def resposta(frase):
    return {
        "modelVersion": "gemini-3.5-flash-lite-001",
        "usageMetadata": {"totalTokenCount": 120},
        "candidates": [{"content": {"parts": [{"text": json.dumps({
            "gancho": frase, "titulo_limpo": "Cafeteira de 5 L",
        })}]}}],
    }


@patch.dict(os.environ, {"ACHADINHOS_GEMINI_API_KEY": "chave-ficticia"})
class EditorialTests(TestCase):
    def setUp(self):
        self.canal = CanalDestino.objects.create(
            nome="Casa", tipo="telegram", aceita_shopee=True, identificador_externo="@casa",
            estilo_mensagem="vitrine_desconto", usar_gancho_ia=True, limite_ia_diario=2,
            nicho_editorial="Cozinha", modelo_ia="gemini-3.5-flash-lite",
        )
        self.obs, _ = registrar_observacao(
            plataforma="shopee", vendedor_id="111", anuncio_id="222", variante="Azul",
            titulo="Chaleira elétrica de inox 2 L 220V", categoria="Casa",
            url="https://shopee.com.br/product/111/222", observado_em=timezone.now(),
            preco=Decimal("79.90"), disponivel=True, elegivel=True,
        )
        self.oferta = self.obs.oferta
        conta = ContaAfiliado.objects.create(nome="Minha loja", plataforma="shopee")
        self.link, _ = registrar_link_afiliado(
            oferta=self.oferta, canal=self.canal, conta=conta, url_afiliado="https://s.shopee.com.br/teste",
        )

    def gerar(self):
        return gerar_abertura(self.oferta, self.obs, self.canal)

    def post(self, pub, rota="regerar_copy_ia", **dados):
        return self.client.post(reverse("hub_api_" + rota, args=[pub.pk]), dados, content_type="application/json")

    @patch("catalogo.editorial.build_opener")
    def test_ficha_separada_do_prompt_e_partes_comerciais_protegidas(self, abrir):
        abrir.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(
            resposta("Uma chaleira de 2 L para aquecer água")
        ).encode()
        pub, _ = enfileirar_para_curadoria(oferta=self.oferta, canal=self.canal)
        req = abrir.return_value.open.call_args.args[0]
        self.assertIn("gemini-3.5-flash-lite:generateContent", req.full_url)
        self.assertNotIn("chave-ficticia", req.full_url)
        dados = json.loads(req.data)
        produto = json.loads(dados["contents"][0]["parts"][0]["text"])
        self.assertIn("systemInstruction", dados)
        self.assertEqual(produto["ficha"]["medidas"], ["2 L", "220V"])
        self.assertEqual(produto["ficha"]["variante"], "Azul")
        self.assertNotIn(self.link.url_afiliado, str(dados))
        self.assertEqual(pub.editorial["origem"], "ia")
        self.assertEqual(pub.editorial["modelo"], "gemini-3.5-flash-lite-001")
        self.assertIn("220V", pub.texto_mensagem)
        self.assertIn("79,90", pub.texto_mensagem)
        self.assertIn(self.link.url_afiliado, pub.texto_mensagem)
        self.assertNotIn("Cafeteira", pub.texto_mensagem)
        self.assertEqual(ConsumoIA.objects.get().aceitas, 1)

    @patch("catalogo.editorial._consultar")
    def test_recusa_dados_inventados_exclusoes_e_exageros(self, api):
        self.canal.limite_ia_diario = 50
        self.canal.evitar_na_abertura = "rotina"
        for frase in (
            "Uma chaleira de 2 ml", "Uma chaleira de 110V", "Uma chaleira de 5 L",
            "Minha chaleira, eu testei!", "Última chaleira do estoque", "Chaleira impermeável",
            "Chaleira para a sua rotina", "Chaleira por apenas R$ 9", "Uma cafeteira de inox",
            "Chaleira para pets", "Chaleira em exemplo.com", "Chaleira para sempre",
        ):
            with self.subTest(frase=frase):
                api.return_value = resposta(frase)
                texto = self.gerar()
                self.assertEqual(texto.registro["origem"], "local")
                self.assertTrue(texto.registro["motivo"])
                self.assertNotIn("rotina", texto.gancho)
        self.assertEqual(ConsumoIA.objects.get().aceitas, 0)

    @patch("catalogo.editorial._consultar")
    def test_limite_inclui_erros_e_tokens_da_resposta_recusada(self, api):
        api.side_effect = [TimeoutError(), resposta("Uma chaleira de 127V")]
        self.assertIn("indisponível", self.gerar().registro["motivo"])
        self.assertEqual(self.gerar().registro["origem"], "local")
        self.assertIn("Limite", self.gerar().registro["motivo"])
        self.assertEqual(api.call_count, 2)
        uso = ConsumoIA.objects.get()
        self.assertEqual((uso.chamadas, uso.tokens, uso.aceitas), (2, 120, 0))

    @patch("catalogo.editorial._consultar")
    def test_simulacao_ia_desligada_amazon_e_classico_sem_consumo(self, api):
        with sem_ia_externa():
            self.assertEqual(self.gerar().registro["origem"], "local")
        self.canal.limite_ia_diario = 0
        self.gerar()
        self.canal.limite_ia_diario = 2
        self.canal.usar_gancho_ia = False
        self.gerar()
        self.canal.usar_gancho_ia = True
        self.canal.estilo_mensagem = "classico"
        self.assertFalse(self.gerar().gancho)
        self.canal.estilo_mensagem = "destaque"
        self.oferta.plataforma = "amazon"
        self.assertFalse(self.gerar().gancho)
        api.assert_not_called()
        self.assertFalse(ConsumoIA.objects.exists())

    @patch("catalogo.editorial._consultar", return_value=resposta("Para aquecer água na chaleira"))
    def test_estudio_assina_origem_e_salva_sem_segunda_consulta(self, api):
        self.client.force_login(get_user_model().objects.create_user(username="e", is_staff=True))
        with sem_ia_externa():
            pub, _ = enfileirar_para_curadoria(oferta=self.oferta, canal=self.canal)
        dados = self.post(pub).json()
        self.assertEqual(dados["editorial"]["origem"], "ia")
        self.assertIn("Gemini", dados["resumo_editorial"])
        pub.refresh_from_db()
        self.assertEqual(pub.editorial["origem"], "local")
        resp = self.post(pub, "salvar_texto_pub", previa=dados["previa"], texto_mensagem=dados["texto_mensagem"],
                         editorial={"origem": "falsa"})
        self.assertEqual(resp.status_code, 200, resp.content)
        pub.refresh_from_db()
        self.assertEqual(pub.editorial["origem"], "ia")
        api.assert_called_once()
        self.assertContains(self.client.get(reverse("hub_fila")), "Abertura do Gemini")
        with patch("catalogo.views_hub.obter_status_whatsapp", return_value={}):
            tela = self.client.get(reverse("hub_canais"))
        self.assertContains(tela, "1 de 2 consultas")
        self.assertContains(tela, "120 tokens informados")
        self.assertNotContains(tela, "chave-ficticia")

    @patch("catalogo.editorial._consultar")
    def test_estudio_sem_ia_e_perfil_alterado_invalida_previa(self, api):
        self.canal.usar_gancho_ia = False
        self.canal.save()
        self.client.force_login(get_user_model().objects.create_user(username="e", is_staff=True))
        pub, _ = enfileirar_para_curadoria(oferta=self.oferta, canal=self.canal)
        dados = self.post(pub).json()
        self.assertNotEqual(dados["gancho"], pub.gancho_criativo)
        self.canal.tom_editorial = "animado"
        self.canal.save()
        resp = self.post(pub, "salvar_texto_pub", previa=dados["previa"], texto_mensagem=dados["texto_mensagem"])
        self.assertEqual(resp.status_code, 409)
        api.assert_not_called()

    @patch("catalogo.editorial._consultar", return_value=resposta("Uma opção para aquecer água"))
    def test_repeticao_considera_apenas_o_grupo(self, api):
        Publicacao.objects.create(canal=self.canal, oferta=self.oferta, preco_referencia=79,
                                  gancho_criativo="Uma opção para aquecer água!")
        resultado = self.gerar()
        self.assertIn("recente", resultado.registro["motivo"])
        self.canal = CanalDestino.objects.create(nome="Outro", tipo="telegram", aceita_shopee=True,
                                                estilo_mensagem="direto_rapido", usar_gancho_ia=True)
        self.assertEqual(self.gerar().registro["origem"], "ia")

    def test_perfil_no_formulario_e_emojis(self):
        form = GrupoHubForm(dict(
            tipo="telegram", nome="Grupo B", identificador_externo="@grupo_b", dias=["1"],
            janela_inicio="08:00", janela_fim="22:00", intervalo=10, limite_diario=8,
            estilo_mensagem="direto_rapido", usar_gancho_ia="on", limite_ia_diario=0,
            tamanho_abertura=55, emojis_editoriais="sem", tom_editorial="animado", aceita_shopee="on",
        ))
        self.assertTrue(form.is_valid(), form.errors)
        canal = form.save()
        self.assertEqual(canal.limite_ia_diario, 0)
        frase = gerar_abertura(self.oferta, self.obs, canal)
        self.assertIn("?", frase.gancho)
        for modo, total in (("sem", 0), ("discreto", 1)):
            canal.emojis_editoriais = modo
            texto = montar_mensagem_oferta(self.oferta, self.link, canal=canal, gancho_criativo=frase.gancho)
            self.assertEqual(len(EMOJIS_GANCHO.findall(texto)), total)
            self.assertIn(self.link.url_afiliado, texto)

    def test_acessorio_nao_herda_funcao_e_nicho_nao_prova_beneficio(self):
        obs = SimpleNamespace(titulo="Capa para fone de ouvido", categoria="Música")
        self.assertFalse(ficha_produto(self.oferta, obs)["uso"])

    def test_vitrine_exemplos_e_alternancia_de_emojis(self):
        self.canal.tipo = "whatsapp"
        anteriores = ()
        emojis = set()
        for i, (titulo, tema) in enumerate((
            ("Kit colcha cobre leito 300 fios 3 peças", r"cama|quarto"),
            ("Kit 4 caixas organizadoras", r"organização|lugar|bagunça"),
            ("Jogo de banho 5 peças", r"banho|toalha"),
            ("Conjunto de 5 tigelas de inox", r"tigela|cozinha"),
        )):
            oferta = SimpleNamespace(anuncio_id=str(i), plataforma="shopee", variante="padrao")
            texto = gerar_abertura(oferta, SimpleNamespace(titulo=titulo), self.canal,
                                   permitir_ia=False, anteriores=anteriores)
            self.assertRegex(texto.gancho.lower(), tema)
            self.assertEqual(texto.titulo, titulo)
            emoji = EMOJIS_GANCHO.search(texto.gancho)[0]
            self.assertNotIn(emoji, emojis)
            emojis.add(emoji)
            anteriores = (texto.gancho,) + anteriores

    def test_piloto_pet_continua_com_gancho_sem_gemini_e_preserva_medidas(self):
        self.canal.tipo = "whatsapp"
        self.canal.limpar_titulo_ia = True
        self.oferta.variante = "padrao"
        titulo = ("Gato Molas Brinquedos Corda Tubulação Com Pena Primavera Elástico Brinquedo "
                  "Do Interativo Coçar Pet Catnip Produtos gato")
        texto = gerar_abertura(self.oferta, SimpleNamespace(titulo=titulo), self.canal, permitir_ia=False)
        self.assertRegex(texto.gancho, r"gato|gatinho|bichano")
        self.assertEqual(texto.titulo, "Brinquedo interativo para gatos com molas e pena")
        modificado = SimpleNamespace(titulo=titulo + " 45 cm")
        self.assertIn("45 cm", gerar_abertura(self.oferta, modificado, self.canal, permitir_ia=False).titulo)

    @patch("catalogo.editorial._consultar")
    def test_segunda_frase_do_gemini_sem_consulta_extra(self, api):
        self.canal.tipo = "whatsapp"
        dados = resposta("")
        dados["candidates"][0]["content"]["parts"][0]["text"] = json.dumps({
            "gancho": "Última chance de comprar por R$ 19",
            "alternativa": "Vai um chazinho por aí?",
        })
        api.return_value = dados
        texto = self.gerar()
        self.assertEqual(texto.registro["origem"], "ia")
        self.assertTrue(texto.gancho.startswith("Vai um chazinho por aí?"))
        self.assertEqual(api.call_count, 1)
        self.assertEqual(ConsumoIA.objects.get().chamadas, 1)
        self.assertEqual(ConsumoIA.objects.get().aceitas, 1)

    def test_vitrine_aberturas_das_categorias_de_referencia(self):
        self.canal.tipo = "whatsapp"
        for titulo, tema, emoji in (
            ("Kit 4 Camiseta Dry-fit Sandrini Masculina Academia Caminhada", "dry-fit", "🏃💪"),
            ("Sandália Feminina Slide Casual Leve Confortável Original", "slide", "🩴✨"),
            ("Boné Brasileira Bordado Aba Curva Ajustável Unissex Frase", "boné", "🧢✨"),
            ("Jogo De Panelas 8 Peças Teflon Antiaderente C Tampa De Vidro", "panelas", "🍳✨"),
        ):
            with self.subTest(titulo=titulo):
                texto = gerar_abertura(self.oferta, SimpleNamespace(titulo=titulo), self.canal,
                                       permitir_ia=False, anteriores=())
                self.assertIn(tema, texto.gancho.lower())
                self.assertTrue(texto.gancho.endswith(emoji), texto.gancho)

    def test_vitrine_mercado_livre_e_preco_anterior_invalido(self):
        self.canal.tipo = "whatsapp"
        titulo = "Boné Brasileira Bordado Aba Curva Ajustável Unissex Frase"
        obs, _ = registrar_observacao(
            plataforma="mercado_livre", vendedor_id="loja", anuncio_id="MLB123999", variante="padrao",
            titulo=titulo, categoria="Moda", url="https://produto.mercadolivre.com.br/MLB-123999",
            observado_em=timezone.now(), preco=Decimal("28.60"), preco_original=Decimal("64.90"),
            disponivel=True, elegivel=True,
        )
        link = SimpleNamespace(url_afiliado="https://meli.la/exemplo")

        def mensagem():
            return montar_mensagem_oferta(obs.oferta, link, canal=self.canal, titulo_exibicao=titulo,
                                          gancho_criativo="Boné pra completar o look! 🧢✨")

        self.assertEqual(mensagem(), (
            "*BONÉ PRA COMPLETAR O LOOK!* 🧢✨\n\n"
            f"🛍️ {titulo}\n\n"
            "De: ~R$ 64,90~\n💥 *Por: R$ 28,60*\n\n"
            "🛒 *Compre aqui:* https://meli.la/exemplo\n\n"
            "⚠️ *Promoção sujeita à alteração de preço e estoque do site*"
        ))
        obs.preco = Decimal("141.52")
        for anterior in ("129.99", "141.52"):
            obs.preco_original = Decimal(anterior)
            obs.save()
            texto = mensagem()
            self.assertNotIn("De: ~", texto)
            self.assertIn("💥 *Por: R$ 141,52*", texto)

    def test_vitrine_sem_gancho_preserva_condicao_do_cupom(self):
        self.canal.tipo = "whatsapp"
        cupom = CalculoCupom(
            cupom=SimpleNamespace(codigo="CASA10"), preco_bruto=self.obs.preco,
            preco_final=Decimal("69.90"), desconto_reais=Decimal("10.00"),
            aplicavel=True, aviso_condicao="no Pix",
        )
        texto = montar_mensagem_oferta(
            self.oferta, self.link, canal=self.canal, gancho_criativo="", calculo_cupom=cupom,
        )
        self.assertTrue(texto.startswith("🛍️ Chaleira"))
        self.assertIn("De: ~R$ 79,90~\n💥 *Por: R$ 69,90*\n🎟️ Cupom: *CASA10* (no Pix)\n\n🛒", texto)

    def test_vitrine_preco_minimo_link_e_modos_de_emoji(self):
        self.canal.tipo = "whatsapp"
        self.obs.preco_minimo_shopee = True
        self.obs.preco_maximo_shopee = Decimal("99.00")
        self.obs.save()
        for modo in ("padrao", "discreto", "sem"):
            self.canal.emojis_editoriais = modo
            gancho = gerar_abertura(self.oferta, self.obs, self.canal, permitir_ia=False).gancho
            texto = montar_mensagem_oferta(self.oferta, self.link, canal=self.canal, gancho_criativo=gancho)
            primeira = texto.splitlines()[0]
            self.assertTrue(primeira.startswith("*") and primeira.isupper())
            self.assertIn("*A partir de R$ 79,90*", texto)
            self.assertNotIn("De: ~", texto)
            self.assertNotIn("Publicidade", texto)
            self.assertEqual(texto.count(self.link.url_afiliado), 1)
            self.assertIn(f"*Compre aqui:* {self.link.url_afiliado}\n\n", texto)
            self.assertTrue(texto.endswith("*Promoção sujeita à alteração de preço e estoque do site*"))
            self.assertEqual(len(EMOJIS_GANCHO.findall(texto)), {"padrao": 5, "discreto": 1, "sem": 0}[modo])

    def test_cinquenta_anuncios_de_cinco_nichos(self):
        grupos = {
            "Cozinha": [
                ("Chaleira elétrica 220V", "aquecer água"), ("Cafeteira italiana 300 ml", "preparar o café"),
                ("Jogo de potes herméticos 6 peças", "guardar alimentos"), ("Panela de pressão 4 L", "refeições"),
                ("Air fryer digital 5 L", "preparar receitas"), ("Garrafa térmica 1 L", "guardar bebidas"),
                ("Copo térmico 400 ml", "levar sua bebida"), ("Liquidificador 1000 W", "sucos"),
                ("Panela de inox 24 cm", "refeições"), ("Fritadeira elétrica 127V", "receitas"),
            ],
            "Tecnologia": [
                ("Fone Bluetooth estéreo", "ouvir música"), ("Caixa de som 15 W", "ouvir suas músicas"),
                ("Carregador USB 20 W", "recarregar"), ("Teclado mecânico", "digitar"),
                ("Mouse óptico", "navegar"), ("Fones de ouvido sem fio", "música"),
                ("Headphone dobrável", "música"), ("Carregador veicular", "bateria"),
                ("Teclado compacto sem fio", "computador"), ("Mouse ergonômico", "computador"),
            ],
            "Casa": [
                ("Cabide de madeira", "roupas"), ("Prateleira 20 x 30 cm", "objetos"),
                ("Aspirador de pó 1500 W", "poeira"), ("Mop giratório", "piso"),
                ("Cesto de roupa dobrável", "roupas"), ("Toalha de banho algodão", "banho"),
                ("Neutralizador de odores 500 ml", "odores"), ("Organizador de mala", "bagagem"),
                ("Sacos a vácuo para viagem", "bagagem"), ("Cabides de veludo", "roupas"),
            ],
            "Moda e beleza": [
                ("Vestido midi", "look"), ("Blusa de algodão", "look"), ("Tênis de corrida", "look"),
                ("Secador de cabelo 110V", "secar o cabelo"), ("Pincel de maquiagem", "aplicar"),
                ("Escova de cabelo redonda", "pentear"), ("Necessaire de viagem", "itens pessoais"),
                ("Espelho de maquiagem", "conferir"), ("Camiseta de treino", "look"),
                ("Calça jeans", "look"),
            ],
            "Pets": [
                ("Comedouro de inox", "ração"), ("Bebedouro para gatos", "água"),
                ("Coleira para cachorro", "passear"), ("Arranhador de sisal", "gato"),
                ("Caminha para gatos", "acomodar"), ("Bebedouro para cães", "água"),
                ("Comedouro duplo", "ração"), ("Caminha de cachorro tamanho P", "acomodar"),
                ("Arranhador com torre", "gato"), ("Coleira ajustável", "passear"),
            ],
        }
        self.canal.usar_gancho_ia = False
        for categoria, produtos in grupos.items():
            for i, (produto, evidencia) in enumerate(produtos):
                with self.subTest(produto=produto):
                    obs = SimpleNamespace(titulo=produto, categoria=categoria)
                    oferta = SimpleNamespace(variante="padrao", plataforma="shopee", anuncio_id=str(i))
                    texto = gerar_abertura(oferta, obs, self.canal, anteriores=())
                    self.assertIn(evidencia, texto.gancho)
                    self.assertEqual(texto.titulo, obs.titulo)
                    self.assertLessEqual(len(texto.gancho), self.canal.tamanho_abertura)
