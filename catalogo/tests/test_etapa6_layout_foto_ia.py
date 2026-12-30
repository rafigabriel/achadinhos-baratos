import io
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.error import URLError

from django.core.exceptions import ValidationError
from django.test import TestCase
from PIL import Image

from catalogo.apresentacao import gerar_gancho_oferta, normalizar_imagem_oferta
from catalogo.models import (
    CanalDestino,
    ContaAfiliado,
    Cupom,
    EstadoPublicacao,
    EstiloMensagemCanal,
    Plataforma,
    TipoCanal,
    TipoDescontoCupom,
)
from catalogo.motor import executar_ciclo_motor
from catalogo.servicos import (
    aprovar_publicacao,
    encerrar_publicacao,
    enfileirar_para_curadoria,
    registrar_link_afiliado,
    registrar_observacao,
)


def _gerar_png_teste(cor=(40, 120, 200)) -> bytes:
    img = Image.new("RGB", (500, 500), cor)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _RespBytes:
    def __init__(self, bruto: bytes):
        self._bruto = bruto

    def read(self, n=-1):
        return self._bruto if n < 0 else self._bruto[:n]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _RespJson(_RespBytes):
    def __init__(self, carga: dict):
        super().__init__(json.dumps(carga).encode("utf-8"))


class Etapa6LayoutFotoIATests(TestCase):
    base_em = datetime(2026, 12, 9, 11, 0, tzinfo=timezone.utc)

    @classmethod
    def setUpTestData(cls):
        cls.conta_sh = ContaAfiliado.objects.create(
            nome="Shopee Oficial",
            plataforma=Plataforma.SHOPEE,
        )
        cls.canal_destaque = CanalDestino.objects.create(
            nome="Telegram Destaque",
            tipo=TipoCanal.TELEGRAM,
            identificador_externo="@BeneBenito",
            publico=True,
            aceita_shopee=True,
            aceita_mercado_livre=True,
            operar_24h=True,
            estilo_mensagem=EstiloMensagemCanal.DESTAQUE,
            ordem_blocos="publicidade,gancho,titulo,preco,cupom,link",
            enviar_foto=True,
            carimbar_marca_foto=True,
            texto_marca_foto="@BeneBenito",
            usar_gancho_ia=False,
        )

    def _criar_oferta_com_link(self, *, titulo="Câmera Wi-Fi Externa Segurança", preco="89.90", imagem_url="https://cf.shopee.com.br/file/cam1"):
        obs, _ = registrar_observacao(
            plataforma=Plataforma.SHOPEE,
            anuncio_id="SH-CAM-01",
            vendedor_id="loja-seg",
            variante="Full HD",
            titulo=titulo,
            categoria="Casa e segurança",
            url="https://shopee.com.br/product/10/901",
            imagem_url=imagem_url,
            observado_em=self.base_em,
            preco=Decimal(preco),
            disponivel=True,
            elegivel=True,
        )
        registrar_link_afiliado(
            oferta=obs.oferta,
            conta=self.conta_sh,
            canal=self.canal_destaque,
            url_afiliado="https://s.shopee.com.br/cam901",
            etiqueta="BeneBenito",
            gerado_em=self.base_em,
            substituir_ativo=True,
        )
        return obs

    def test_layout_destaque_respeita_blocos_honestidade_de_por_e_cupom(self):
        obs = self._criar_oferta_com_link(preco="89.90")

        # Sem mediana de 7 dias e sem cupom -> anuncia "Por R$ 89,90" sem inventar "De R$ ..."
        pub_sem_cupom, _ = enfileirar_para_curadoria(
            oferta=obs.oferta,
            canal=self.canal_destaque,
            criada_em=self.base_em,
        )
        self.assertIn("Casa e segurança", pub_sem_cupom.texto_mensagem)
        self.assertNotIn("Publicidade", pub_sem_cupom.texto_mensagem)
        self.assertIn("Mais segurança pra sua casa", pub_sem_cupom.texto_mensagem)
        self.assertNotIn("De R$", pub_sem_cupom.texto_mensagem)
        self.assertIn("Por R$ 89,90", pub_sem_cupom.texto_mensagem)
        self.assertIn("Compre aqui: https://s.shopee.com.br/cam901", pub_sem_cupom.texto_mensagem)

        # Com cupom ativo -> exibe De / Por honesto + linha "Use o cupom:"
        Cupom.objects.create(
            nome="Segurança 10 OFF",
            codigo="SEG10",
            plataforma=Plataforma.SHOPEE,
            tipo_desconto=TipoDescontoCupom.FIXO,
            valor_desconto=Decimal("10.00"),
        )
        pub_atualizada = aprovar_publicacao(pub_sem_cupom, agora=self.base_em + timedelta(minutes=2))
        self.assertIn("De R$ 89,90\nPor R$ 79,90", pub_atualizada.texto_mensagem)
        self.assertIn("Use o cupom: SEG10", pub_atualizada.texto_mensagem)

        # A categoria é opcional e layouts antigos podem incluir o bloco de comissão removido.
        canal_sem_categoria = CanalDestino(
            nome="Sem categoria",
            tipo=TipoCanal.TELEGRAM,
            ordem_blocos="gancho,titulo,preco,link,aviso_comissao",
        )
        canal_sem_categoria.full_clean()
        self.assertEqual(canal_sem_categoria.blocos_layout_efetivos(), ("gancho", "titulo", "preco", "link"))
        canal_sem_categoria.ordem_blocos = "gancho,titulo,preco"
        with self.assertRaises(ValidationError) as ctx:
            canal_sem_categoria.full_clean()
        self.assertIn("ordem_blocos", ctx.exception.message_dict)

    def test_gancho_ia_bloqueia_alucinacao_de_preco_e_faz_fallback_em_erro(self):
        # 1) Resposta limpa da IA é aceita
        def ia_limpa(req, timeout=6):
            return _RespJson(
                {"candidates": [{"content": {"parts": [{"text": "Proteja sua família com visão noturna nítida!"}]}}]}
            )

        gancho_ok = gerar_gancho_oferta(
            titulo="Câmera Wi-Fi com visão noturna",
            categoria="Segurança",
            usar_ia=True,
            api_key="chave_falsa",
            cliente_http=ia_limpa,
        )
        self.assertEqual(gancho_ok, "Proteja sua família com visão noturna nítida!")

        # 2) Se a IA tentar inventar preço, porcentagem ou cupom, descarta e cai no fallback determinístico
        def ia_alucinada(req, timeout=6):
            return _RespJson(
                {"candidates": [{"content": {"parts": [{"text": "Aproveite 50% OFF por R$ 19,90 com cupom!"}]}}]}
            )

        gancho_seguro = gerar_gancho_oferta(
            titulo="Câmera Wi-Fi Segurança",
            categoria="Segurança",
            usar_ia=True,
            api_key="chave_falsa",
            cliente_http=ia_alucinada,
        )
        self.assertNotIn("50%", gancho_seguro)
        self.assertNotIn("19,90", gancho_seguro)
        self.assertTrue(
            "segurança" in gancho_seguro.lower() or "proteção" in gancho_seguro.lower()
        )

        # 3) Se a rede/API da IA falhar, entrega fallback sem levantar exceção
        def ia_offline(req, timeout=6):
            raise URLError("timeout IA")

        gancho_offline = gerar_gancho_oferta(
            titulo="Copo Térmico Inox",
            categoria="Cozinha",
            usar_ia=True,
            api_key="chave_falsa",
            cliente_http=ia_offline,
        )
        self.assertTrue(len(gancho_offline) > 10)

    def test_foto_sem_carimbo_no_motor_editcaption_e_fallback_texto(self):
        png_origem = _gerar_png_teste((230, 230, 230))
        jpeg_normalizado = normalizar_imagem_oferta(png_origem)
        self.assertTrue(jpeg_normalizado.startswith(b"\xff\xd8"))
        with Image.open(io.BytesIO(jpeg_normalizado)) as img_out:
            self.assertEqual(img_out.format, "JPEG")
            self.assertEqual(img_out.size, (500, 500))

        # Fluxo 1: Motor envia com sendPhoto multipart e encerramento usa editMessageCaption
        obs = self._criar_oferta_com_link()
        pub, _ = enfileirar_para_curadoria(
            oferta=obs.oferta,
            canal=self.canal_destaque,
            criada_em=self.base_em,
        )
        texto_previa = pub.texto_mensagem
        pub = aprovar_publicacao(pub, agora=self.base_em + timedelta(minutes=1))

        requisicoes_tg = []

        def cliente_tg(req, timeout=15):
            requisicoes_tg.append((req.full_url, req.headers.get("Content-type", ""), req.data))
            return _RespJson({"ok": True, "result": {"message_id": 554 + len(requisicoes_tg)}})

        execucao = executar_ciclo_motor(
            simular=False,
            agora=self.base_em + timedelta(minutes=2),
            canal_id=self.canal_destaque.pk,
            token_telegram="123:TOK",
            cliente_http=cliente_tg,
            cliente_imagem=lambda req, timeout=10: _RespBytes(png_origem),
        )
        self.assertEqual(execucao.enviadas, 1)
        pub.refresh_from_db()
        self.assertTrue(pub.enviada_com_foto)
        self.assertEqual(pub.id_mensagem_externa, "555")
        self.assertIn("/sendPhoto", requisicoes_tg[0][0])
        self.assertIn("multipart/form-data", requisicoes_tg[0][1])
        # Prévia e legenda entregue no sendPhoto são idênticas
        self.assertIn(texto_previa.encode("utf-8"), requisicoes_tg[0][2])
        self.assertIn(jpeg_normalizado, requisicoes_tg[0][2])

        # Ao encerrar uma publicação que saiu com foto, o sistema usa editMessageCaption
        encerrar_publicacao(
            pub,
            motivo="Esgotou",
            atualizar_telegram=True,
            token="123:TOK",
            cliente_http=cliente_tg,
            agora=self.base_em + timedelta(minutes=10),
        )
        self.assertIn("/editMessageCaption", requisicoes_tg[1][0])

        # Fluxo 2: Falha ao baixar a imagem faz fallback automático para sendMessage sem parar a fila!
        obs2, _ = registrar_observacao(
            plataforma=Plataforma.SHOPEE,
            anuncio_id="SH-POTE-02",
            vendedor_id="loja-pote",
            variante="padrao",
            titulo="Kit Potes Herméticos Cozinha",
            categoria="Casa e cozinha",
            url="https://shopee.com.br/product/20/902",
            imagem_url="https://cf.shopee.com.br/file/quebrada",
            observado_em=self.base_em + timedelta(minutes=20),
            preco=Decimal("39.90"),
            disponivel=True,
            elegivel=True,
        )
        registrar_link_afiliado(
            oferta=obs2.oferta,
            conta=self.conta_sh,
            canal=self.canal_destaque,
            url_afiliado="https://s.shopee.com.br/pote902",
            etiqueta="BeneBenito",
            gerado_em=self.base_em + timedelta(minutes=20),
        )
        pub2, _ = enfileirar_para_curadoria(
            oferta=obs2.oferta,
            canal=self.canal_destaque,
            criada_em=self.base_em + timedelta(minutes=20),
        )
        aprovar_publicacao(pub2, agora=self.base_em + timedelta(minutes=21))

        def imagem_quebrada(req, timeout=10):
            raise URLError("CDN indisponivel")

        exec2 = executar_ciclo_motor(
            simular=False,
            agora=self.base_em + timedelta(minutes=25),
            canal_id=self.canal_destaque.pk,
            token_telegram="123:TOK",
            cliente_http=cliente_tg,
            cliente_imagem=imagem_quebrada,
        )
        self.assertEqual(exec2.enviadas, 1)
        pub2.refresh_from_db()
        self.assertFalse(pub2.enviada_com_foto)
        self.assertEqual(pub2.estado, EstadoPublicacao.PUBLICADA)
        self.assertIn("/sendMessage", requisicoes_tg[2][0])
