import io
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.error import HTTPError, URLError

from django.core.exceptions import ValidationError
from django.test import TestCase

from django.core.management import call_command

from catalogo.curadoria import calcular_historico_30_dias
from catalogo.models import (
    BuscaSalva,
    CanalDestino,
    ContaAfiliado,
    EstadoPublicacao,
    Plataforma,
    TipoCanal,
)
from catalogo.servicos import (
    aprovar_publicacao,
    conciliar_envio_telegram,
    confirmar_envio_incerto,
    descartar_publicacao,
    encerrar_publicacao,
    enfileirar_para_curadoria,
    liberar_reenvio_apos_incerteza,
    publicar_manualmente,
    publicar_no_telegram,
    registrar_link_afiliado,
    registrar_observacao,
)


class _RespostaHttpFalsa:
    def __init__(self, carga: dict):
        self._dados = json.dumps(carga).encode("utf-8")

    def read(self):
        return self._dados

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class CuradoriaPublicacaoTests(TestCase):
    base_em = datetime(2026, 11, 1, 14, tzinfo=timezone.utc)

    @classmethod
    def setUpTestData(cls):
        cls.conta_sh = ContaAfiliado.objects.create(
            nome="Shopee Oficial", plataforma=Plataforma.SHOPEE
        )
        cls.conta_ml = ContaAfiliado.objects.create(
            nome="ML Oficial", plataforma=Plataforma.MERCADO_LIVRE
        )
        cls.canal_tg = CanalDestino.objects.create(
            nome="Telegram Cozinha",
            tipo=TipoCanal.TELEGRAM,
            identificador_externo="@achados_cozinha",
            publico=True,
            aceita_mercado_livre=True,
            aceita_shopee=True,
        )
        cls.canal_wa = CanalDestino.objects.create(
            nome="WhatsApp Cozinha",
            tipo=TipoCanal.WHATSAPP,
            publico=True,
            aceita_mercado_livre=True,
            aceita_shopee=True,
        )

    def registrar_balanca(self, dias=0, preco="49.90", **extras):
        dados = dict(
            plataforma=Plataforma.SHOPEE,
            anuncio_id="SH-BAL-1",
            vendedor_id="loja-sh",
            variante="inox",
            titulo="Balança digital de cozinha 10 kg",
            categoria="Casa e cozinha",
            url="https://shopee.com.br/product/1/100",
            observado_em=self.base_em + timedelta(days=dias),
            preco=Decimal(preco),
            disponivel=True,
            posicao=None,
            elegivel=True,
        )
        dados.update(extras)
        return registrar_observacao(**dados)[0]

    def test_mediana_30_dias_exige_sete_dias_distintos_para_anunciar_queda(self):
        for dia in range(5):
            self.registrar_balanca(dias=dia, preco="49.90")
        sexto = self.registrar_balanca(dias=5, preco="39.90")
        resumo_curto = calcular_historico_30_dias(sexto.oferta)
        self.assertEqual(resumo_curto.dias_distintos, 6)
        self.assertFalse(resumo_curto.queda_comprovada)

        self.registrar_balanca(
            dias=5, observado_em=self.base_em + timedelta(days=5, hours=2), preco="49.90"
        )
        self.registrar_balanca(dias=6, preco="49.90")
        oitavo = self.registrar_balanca(dias=7, preco="39.90")

        resumo = calcular_historico_30_dias(oitavo.oferta)
        self.assertEqual(resumo.dias_distintos, 8)
        self.assertTrue(resumo.queda_comprovada)
        self.assertEqual(resumo.mediana_30d, Decimal("49.90"))
        self.assertEqual(resumo.queda_percentual, 20)

        registrar_link_afiliado(
            oferta=oitavo.oferta,
            conta=self.conta_sh,
            canal=self.canal_wa,
            url_afiliado="https://s.shopee.com.br/balanca39",
            etiqueta="wa_cozinha",
            gerado_em=oitavo.observado_em,
        )
        pub, criada = enfileirar_para_curadoria(
            oferta=oitavo.oferta, canal=self.canal_wa, criada_em=oitavo.observado_em
        )
        self.assertTrue(criada)
        self.assertIn("Casa e cozinha\n", pub.texto_mensagem)
        self.assertIn("(inox) — R$ 39,90", pub.texto_mensagem)
        self.assertIn("últimos 30 dias foi de R$ 49,90 (queda de 20%)", pub.texto_mensagem)
        self.assertIn("https://s.shopee.com.br/balanca39", pub.texto_mensagem)
        self.assertFalse(pub.texto_mensagem.startswith("Publicidade"))
        self.assertNotIn("Posso receber comissão", pub.texto_mensagem)
        aviso_antigo = "Publicidade · Link de afiliado. Posso receber comissão pela compra."
        pub.texto_mensagem = pub.texto_padrao = aviso_antigo + "\n\n" + pub.texto_mensagem
        self.assertFalse(pub.texto_protegido())

    def test_bloqueia_aprovacao_sem_link_ou_sem_elegibilidade(self):
        obs = self.registrar_balanca(elegivel=None)
        pub, _ = enfileirar_para_curadoria(
            oferta=obs.oferta, canal=self.canal_wa, criada_em=self.base_em
        )

        with self.assertRaises(ValidationError):
            aprovar_publicacao(pub, agora=self.base_em + timedelta(minutes=15))

        registrar_link_afiliado(
            oferta=obs.oferta,
            conta=self.conta_sh,
            canal=self.canal_wa,
            url_afiliado="https://s.shopee.com.br/balancaok",
            gerado_em=self.base_em,
        )
        with self.assertRaises(ValidationError):
            aprovar_publicacao(pub, agora=self.base_em + timedelta(minutes=20))

        instante_confirmado = self.base_em + timedelta(days=1)
        self.registrar_balanca(observado_em=instante_confirmado, elegivel=True)
        aprovada = aprovar_publicacao(pub, agora=instante_confirmado + timedelta(minutes=10))
        self.assertEqual(aprovada.estado, EstadoPublicacao.APROVADA)
        self.assertIn("https://s.shopee.com.br/balancaok", aprovada.texto_mensagem)

        texto_editado = "Para sua cozinha!\n\n" + aprovada.texto_mensagem
        atualizada = aprovar_publicacao(
            aprovada,
            texto_mensagem=texto_editado,
            agora=instante_confirmado + timedelta(minutes=15),
        )
        self.assertEqual(atualizada.texto_mensagem, texto_editado)
        with self.assertRaises(ValidationError):
            aprovar_publicacao(
                aprovada,
                texto_mensagem="Oferta sem o link oficial",
                agora=instante_confirmado + timedelta(minutes=15),
            )

    def test_conferencia_vencida_impede_aprovar_e_devolve_aprovada_para_revisao(self):
        obs = self.registrar_balanca(preco="44.90")
        registrar_link_afiliado(
            oferta=obs.oferta,
            conta=self.conta_sh,
            canal=self.canal_wa,
            url_afiliado="https://s.shopee.com.br/frescor1",
            gerado_em=self.base_em,
        )
        pub, _ = enfileirar_para_curadoria(
            oferta=obs.oferta, canal=self.canal_wa, criada_em=self.base_em
        )

        # Se tentar aprovar após 7h (> 6h), permanece em revisão.
        sete_horas_depois = self.base_em + timedelta(hours=7)
        with self.assertRaisesRegex(ValidationError, "validade máxima de 6h"):
            aprovar_publicacao(pub, agora=sete_horas_depois)
        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.EM_REVISAO)

        # Aprovada enquanto recente (1h após coleta), mas enviada somente após vencer (7h).
        aprovada = aprovar_publicacao(pub, agora=self.base_em + timedelta(hours=1))
        self.assertEqual(aprovada.estado, EstadoPublicacao.APROVADA)

        with self.assertRaisesRegex(ValidationError, "devolvida para revisão"):
            publicar_manualmente(aprovada, agora=sete_horas_depois)
        aprovada.refresh_from_db()
        self.assertEqual(aprovada.estado, EstadoPublicacao.EM_REVISAO)

        # Nova conferência recente libera novamente a aprovação e publicação.
        self.registrar_balanca(observado_em=sete_horas_depois, preco="44.90")
        publicada, enviada = publicar_manualmente(
            aprovada, agora=sete_horas_depois + timedelta(minutes=5)
        )
        self.assertTrue(enviada)
        self.assertEqual(publicada.estado, EstadoPublicacao.PUBLICADA)

    def test_revalidacao_antes_do_envio_devolve_para_revisao_quando_preco_sobe(self):
        busca = BuscaSalva.objects.create(
            nome="Cozinha até 50",
            categoria="Casa e cozinha",
            preco_maximo=Decimal("50.00"),
            canal_destino=self.canal_wa,
        )
        obs = self.registrar_balanca(preco="45.00")
        registrar_link_afiliado(
            oferta=obs.oferta,
            conta=self.conta_sh,
            canal=self.canal_wa,
            url_afiliado="https://s.shopee.com.br/revalidar1",
            gerado_em=self.base_em,
        )
        pub, _ = enfileirar_para_curadoria(
            oferta=obs.oferta,
            canal=self.canal_wa,
            busca_origem=busca,
            criada_em=self.base_em,
        )
        pub = aprovar_publicacao(pub, agora=self.base_em + timedelta(minutes=10))
        self.assertEqual(pub.estado, EstadoPublicacao.APROVADA)

        nova_coleta = self.base_em + timedelta(hours=2)
        self.registrar_balanca(observado_em=nova_coleta, preco="59.90")
        with self.assertRaisesRegex(ValidationError, "devolvida para revisão"):
            publicar_manualmente(pub, agora=nova_coleta + timedelta(minutes=5))

        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.EM_REVISAO)
        self.assertEqual(pub.preco_referencia, Decimal("59.90"))
        self.assertIn("59,90", pub.texto_mensagem)

    def test_quarentena_72h_inclui_expiradas_e_exige_nova_queda_de_10_porcento(self):
        obs = self.registrar_balanca(preco="100.00")
        registrar_link_afiliado(
            oferta=obs.oferta,
            conta=self.conta_sh,
            canal=self.canal_wa,
            url_afiliado="https://s.shopee.com.br/quarentena1",
            gerado_em=self.base_em,
        )
        primeira, _ = enfileirar_para_curadoria(
            oferta=obs.oferta, canal=self.canal_wa, criada_em=self.base_em
        )
        primeira_pub, _ = publicar_manualmente(primeira, agora=self.base_em)

        # Mesmo após marcar a publicação anterior como EXPIRADA, ela continua contando nas 72h!
        encerrar_publicacao(
            primeira_pub,
            motivo="Promoção relâmpago encerrada",
            agora=self.base_em + timedelta(hours=3),
        )
        primeira_pub.refresh_from_db()
        self.assertEqual(primeira_pub.estado, EstadoPublicacao.EXPIRADA)

        em_24h = self.base_em + timedelta(hours=24)
        self.registrar_balanca(observado_em=em_24h, preco="95.00")
        segunda, _ = enfileirar_para_curadoria(
            oferta=obs.oferta, canal=self.canal_wa, criada_em=em_24h
        )
        with self.assertRaisesRegex(ValidationError, "72h"):
            aprovar_publicacao(segunda, agora=em_24h + timedelta(minutes=5))

        # Nova coleta com queda >= 10% (R$ 89,90) libera antes de 72h e registra o motivo.
        em_30h = self.base_em + timedelta(hours=30)
        self.registrar_balanca(observado_em=em_30h, preco="89.90")
        publicada, enviada = publicar_manualmente(segunda, agora=em_30h + timedelta(minutes=5))
        self.assertTrue(enviada)
        self.assertEqual(publicada.estado, EstadoPublicacao.PUBLICADA)
        self.assertIn("Nova queda de 10%", publicada.motivo_republicacao)

        # Após 72h da última publicação, pode publicar novamente mesmo sem nova queda de 10%.
        apos_72h = em_30h + timedelta(hours=73)
        self.registrar_balanca(observado_em=apos_72h, preco="89.90")
        terceira, _ = enfileirar_para_curadoria(
            oferta=obs.oferta, canal=self.canal_wa, criada_em=apos_72h
        )
        terceira_pub, enviada_terceira = publicar_manualmente(
            terceira, agora=apos_72h + timedelta(minutes=5)
        )
        self.assertTrue(enviada_terceira)
        self.assertEqual(terceira_pub.motivo_republicacao, "")

    def test_telegram_diferencia_erro_4xx_de_envio_incerto_e_exige_conferencia(self):
        obs, _ = registrar_observacao(
            plataforma=Plataforma.MERCADO_LIVRE,
            anuncio_id="MLB-555",
            vendedor_id="loja-ml",
            variante="127v",
            titulo="Cafeteira elétrica",
            categoria="Casa e cozinha",
            url="https://produto.mercadolivre.com.br/MLB-555-cafeteira",
            observado_em=self.base_em,
            preco=Decimal("99.90"),
            disponivel=True,
            posicao=4,
            elegivel=True,
        )
        registrar_link_afiliado(
            oferta=obs.oferta,
            conta=self.conta_ml,
            canal=self.canal_tg,
            url_afiliado="https://mercadolivre.com/sec/cafe555",
            etiqueta="tg_cozinha",
            gerado_em=self.base_em,
        )
        pub, _ = enfileirar_para_curadoria(
            oferta=obs.oferta, canal=self.canal_tg, criada_em=self.base_em
        )
        instante_envio = self.base_em + timedelta(minutes=15)

        # Sem token configurado -> falha definitiva antes do envio (continua aprovada).
        with self.assertRaisesRegex(ValidationError, "ACHADINHOS_TELEGRAM_TOKEN"):
            publicar_no_telegram(pub, token="", agora=instante_envio)

        segredo = "999999:SEGREDO_SUPER_PRIVADO"

        # Erro HTTP 400 -> recusa definitiva da API (certamente não saiu no canal, continua APROVADA).
        def cliente_400(req, timeout=10):
            corpo = io.BytesIO(b'{"ok": false, "description": "Bad Request: chat not found"}')
            raise HTTPError(req.full_url, 400, "Bad Request", hdrs=None, fp=corpo)

        with self.assertRaisesRegex(ValidationError, "400"):
            publicar_no_telegram(pub, token=segredo, cliente_http=cliente_400, agora=instante_envio)
        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.APROVADA)

        # Queda de rede / timeout -> resultado incerto! Marca ENVIO_INCERTO, oculta segredo e bloqueia reenvio.
        tentativas_rede = 0
        def cliente_queda_rede(req, timeout=10):
            nonlocal tentativas_rede
            tentativas_rede += 1
            raise URLError(f"Conexão perdida em {req.full_url}")

        with self.assertRaisesRegex(ValidationError, "envio incerto") as ctx_erro:
            publicar_no_telegram(
                pub, token=segredo, cliente_http=cliente_queda_rede, agora=instante_envio
            )
        texto_erro = " ".join(ctx_erro.exception.messages)
        self.assertNotIn(segredo, texto_erro)
        self.assertIn("[TOKEN_OCULTO]", texto_erro)

        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.ENVIO_INCERTO)
        self.assertNotIn(segredo, pub.detalhe_incerteza)
        self.assertEqual(tentativas_rede, 1)

        # Nova chamada sem conferência humana é bloqueada sem abrir nova requisição HTTP!
        with self.assertRaisesRegex(ValidationError, "resultado incerto"):
            publicar_no_telegram(
                pub, token=segredo, cliente_http=cliente_queda_rede, agora=instante_envio
            )
        self.assertEqual(tentativas_rede, 1)

        # Também impede descartar sem antes resolver se saiu no canal.
        with self.assertRaises(ValidationError):
            descartar_publicacao(pub, agora=instante_envio)

        # Operador confere que NÃO saiu no canal e libera reenvio -> volta para APROVADA.
        liberada = liberar_reenvio_apos_incerteza(pub, agora=instante_envio + timedelta(minutes=5))
        self.assertEqual(liberada.estado, EstadoPublicacao.APROVADA)
        self.assertEqual(liberada.detalhe_incerteza, "")

        # Agora o envio funciona, guarda message_id e é idempotente.
        chamadas = []
        def cliente_ok(req, timeout=10):
            chamadas.append((req.full_url, json.loads(req.data.decode("utf-8"))))
            return _RespostaHttpFalsa({"ok": True, "result": {"message_id": 7890}})

        enviada, nova = publicar_no_telegram(
            liberada,
            token=segredo,
            cliente_http=cliente_ok,
            agora=instante_envio + timedelta(minutes=10),
        )
        self.assertTrue(nova)
        self.assertEqual(enviada.estado, EstadoPublicacao.PUBLICADA)
        self.assertEqual(enviada.id_mensagem_externa, "7890")
        self.assertEqual(len(chamadas), 1)

        repetida, nova_repeticao = publicar_no_telegram(
            enviada,
            token=segredo,
            cliente_http=cliente_ok,
            agora=instante_envio + timedelta(minutes=11),
        )
        self.assertFalse(nova_repeticao)
        self.assertEqual(repetida.id_mensagem_externa, "7890")
        self.assertEqual(len(chamadas), 1)

        # Ao encerrar uma oferta antiga o aviso anterior não deve voltar ao canal.
        antigo = "Publicidade · Link de afiliado. Posso receber comissão pela compra."
        enviada.texto_mensagem = antigo + "\n\n" + enviada.texto_mensagem
        enviada.save(update_fields=["texto_mensagem"])
        encerrada = encerrar_publicacao(
            enviada,
            motivo="Estoque esgotou na conferência da tarde",
            atualizar_telegram=True,
            token=segredo,
            cliente_http=cliente_ok,
            agora=self.base_em + timedelta(hours=4),
        )
        self.assertEqual(encerrada.estado, EstadoPublicacao.EXPIRADA)
        self.assertTrue(encerrada.texto_mensagem.startswith("[OFERTA ENCERRADA]"))
        self.assertEqual(len(chamadas), 2)
        self.assertIn("editMessageText", chamadas[1][0])
        self.assertNotIn(antigo, chamadas[1][1]["text"])
        self.assertNotIn("Publicidade", chamadas[1][1]["text"])

    def test_confirmar_envio_incerto_marca_publicada_sem_reenviar(self):
        obs = self.registrar_balanca()
        registrar_link_afiliado(
            oferta=obs.oferta,
            conta=self.conta_sh,
            canal=self.canal_tg,
            url_afiliado="https://s.shopee.com.br/incerto1",
            gerado_em=self.base_em,
        )
        pub, _ = enfileirar_para_curadoria(
            oferta=obs.oferta, canal=self.canal_tg, criada_em=self.base_em
        )

        def cliente_timeout(req, timeout=10):
            raise TimeoutError("Tempo esgotado aguardando confirmação")

        with self.assertRaises(ValidationError):
            publicar_no_telegram(
                pub,
                token="123:ABC",
                cliente_http=cliente_timeout,
                agora=self.base_em + timedelta(minutes=5),
            )
        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.ENVIO_INCERTO)

        confirmada = confirmar_envio_incerto(
            pub,
            id_mensagem_externa="4455",
            agora=self.base_em + timedelta(minutes=10),
        )
        self.assertEqual(confirmada.estado, EstadoPublicacao.PUBLICADA)
        self.assertEqual(confirmada.id_mensagem_externa, "4455")
        self.assertEqual(confirmada.detalhe_incerteza, "")

    def test_descarte_registra_motivo_e_libera_fila_aberta(self):
        obs = self.registrar_balanca()
        pub, _ = enfileirar_para_curadoria(
            oferta=obs.oferta, canal=self.canal_wa, criada_em=self.base_em
        )
        descartada = descartar_publicacao(
            pub,
            motivo="Avaliação do vendedor abaixo do esperado",
            agora=self.base_em + timedelta(minutes=10),
        )
        self.assertEqual(descartada.estado, EstadoPublicacao.DESCARTADA)
        self.assertIn("vendedor", descartada.motivo_decisao)

        nova_fila, criada = enfileirar_para_curadoria(
            oferta=obs.oferta, canal=self.canal_wa, criada_em=self.base_em + timedelta(minutes=15)
        )
        self.assertTrue(criada)
        self.assertNotEqual(nova_fila.pk, descartada.pk)

    def test_reserva_duravel_persiste_antes_do_http_e_concilia_apos_dois_minutos(self):
        obs = self.registrar_balanca()
        registrar_link_afiliado(
            oferta=obs.oferta,
            conta=self.conta_sh,
            canal=self.canal_tg,
            url_afiliado="https://s.shopee.com.br/reserva1",
            gerado_em=self.base_em,
        )
        pub, _ = enfileirar_para_curadoria(
            oferta=obs.oferta, canal=self.canal_tg, criada_em=self.base_em
        )
        instante_envio = self.base_em + timedelta(minutes=5)

        # Simula queda abrupta do processo durante o envio HTTP (fora de ErroTelegram).
        class QuedaAbrupta(RuntimeError):
            pass

        def cliente_interrompido(req, timeout=10):
            # Confere que no exato instante da chamada HTTP a reserva já está gravada no banco.
            no_banco = type(pub).objects.get(pk=pub.pk)
            self.assertEqual(no_banco.estado, EstadoPublicacao.ENVIO_INCERTO)
            self.assertEqual(no_banco.envio_reservado_em, instante_envio)
            raise QuedaAbrupta("Processo interrompido durante chamada externa")

        with self.assertRaises(QuedaAbrupta):
            publicar_no_telegram(
                pub, token="123:SEG", cliente_http=cliente_interrompido, agora=instante_envio
            )

        # Após reiniciar, qualquer tentativa de reenvio automático fica retida.
        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.ENVIO_INCERTO)
        self.assertEqual(pub.envio_reservado_em, instante_envio)

        chamadas = []

        def cliente_ok(req, timeout=10):
            chamadas.append(req.full_url)
            return _RespostaHttpFalsa({"ok": True, "result": {"message_id": 9100}})

        with self.assertRaisesRegex(ValidationError, "pendente de conferência"):
            publicar_no_telegram(pub, token="123:SEG", cliente_http=cliente_ok, agora=instante_envio)
        self.assertEqual(chamadas, [])

        # Conciliação CLI exige aguardar pelo menos 2 minutos antes de liberar ausência.
        with self.assertRaisesRegex(ValidationError, "dois minutos"):
            conciliar_envio_telegram(pub.pk, confirmar_ausencia=True, agora=instante_envio)

        conciliada = conciliar_envio_telegram(
            pub.pk, confirmar_ausencia=True, agora=instante_envio + timedelta(minutes=3)
        )
        self.assertEqual(conciliada.estado, EstadoPublicacao.EM_REVISAO)
        self.assertIsNone(conciliada.envio_reservado_em)

        # Se na tentativa seguinte ficar retida mas a mensagem tiver saído, o comando grava o ID.
        with self.assertRaises(QuedaAbrupta):
            publicar_no_telegram(
                conciliada,
                token="123:SEG",
                cliente_http=cliente_interrompido,
                agora=instante_envio,
            )
        saida_cli = io.StringIO()
        call_command("conciliar_telegram", str(pub.pk), "--mensagem-id", "9101", stdout=saida_cli)
        pub.refresh_from_db()
        self.assertEqual(pub.estado, EstadoPublicacao.PUBLICADA)
        self.assertEqual(pub.id_mensagem_externa, "9101")
        self.assertIsNone(pub.envio_reservado_em)

    def test_validade_em_minutos_data_futura_e_queda_de_preco_apos_aprovar(self):
        obs = self.registrar_balanca(preco="80.00")
        registrar_link_afiliado(
            oferta=obs.oferta,
            conta=self.conta_sh,
            canal=self.canal_wa,
            url_afiliado="https://s.shopee.com.br/minutos1",
            gerado_em=self.base_em,
        )
        pub, _ = enfileirar_para_curadoria(
            oferta=obs.oferta, canal=self.canal_wa, criada_em=self.base_em
        )
        with self.settings(ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS=10):
            with self.assertRaisesRegex(ValidationError, "data futura"):
                aprovar_publicacao(pub, agora=self.base_em - timedelta(seconds=1))

            vencida_em = self.base_em + timedelta(minutes=10, seconds=1)
            with self.assertRaisesRegex(ValidationError, "Observação vencida"):
                aprovar_publicacao(pub, agora=vencida_em)

            aprovada = aprovar_publicacao(pub, agora=self.base_em + timedelta(minutes=5))
            self.assertEqual(aprovada.estado, EstadoPublicacao.APROVADA)

            # Se o preço cair após aprovar, devolve para revisão já com o preço novo atualizado.
            instante_queda = self.base_em + timedelta(minutes=6)
            self.registrar_balanca(observado_em=instante_queda, preco="69.90")
            with self.assertRaisesRegex(ValidationError, "preço caiu"):
                publicar_manualmente(aprovada, agora=instante_queda + timedelta(minutes=1))
            aprovada.refresh_from_db()
            self.assertEqual(aprovada.estado, EstadoPublicacao.EM_REVISAO)
            self.assertEqual(aprovada.preco_referencia, Decimal("69.90"))
            self.assertIn("69,90", aprovada.texto_mensagem)

