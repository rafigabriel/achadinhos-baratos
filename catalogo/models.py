from hashlib import sha256
import re
from datetime import time
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Case, Exists, F, IntegerField, OuterRef, Subquery, When
from django.utils import timezone
from django.utils.timezone import is_aware


DIAS_SEMANA_OPCOES = (
    ("0", "Segunda-feira"),
    ("1", "Terça-feira"),
    ("2", "Quarta-feira"),
    ("3", "Quinta-feira"),
    ("4", "Sexta-feira"),
    ("5", "Sábado"),
    ("6", "Domingo"),
)


class EscopoQuarentena(models.TextChoices):
    VARIANTE = "variante", "Por variante (oferta exata)"
    ANUNCIO = "anuncio", "Por anúncio (todas as variantes)"


class Plataforma(models.TextChoices):
    MERCADO_LIVRE = "mercado_livre", "Mercado Livre"
    SHOPEE = "shopee", "Shopee"
    AMAZON = "amazon", "Amazon"


class TipoCanal(models.TextChoices):
    TELEGRAM = "telegram", "Canal de Telegram"
    WHATSAPP = "whatsapp", "Canal ou grupo de WhatsApp"
    VITRINE = "vitrine", "Vitrine própria"


class OrigemLink(models.TextChoices):
    PORTAL_MANUAL = "portal_manual", "Portal oficial (entrada assistida)"
    API_OFICIAL = "api_oficial", "API oficial"
    EXTENSAO_CHROME = "extensao_chrome", "Extensão Chrome (1 clique)"


class TipoDescontoCupom(models.TextChoices):
    PERCENTUAL = "percentual", "Percentual (%)"
    FIXO = "fixo", "Valor fixo (R$)"


class EscopoCupom(models.TextChoices):
    PLATAFORMA = "plataforma", "Toda a loja / plataforma"
    CATEGORIA = "categoria", "Categoria específica"
    LISTA_ANUNCIOS = "lista_anuncios", "Lista de IDs de anúncios"


class OrdenacaoColetaShopee(models.IntegerChoices):
    PONTUACAO = 6, "Maior pontuação"
    RELEVANCIA = 1, "Relevância"
    MAIS_VENDIDOS = 2, "Mais vendidos"
    MENOR_PRECO = 4, "Menor preço"
    MAIOR_COMISSAO = 5, "Maior taxa de comissão"

    @classmethod
    def para_api(cls, valor):
        # A pontuação é local. A Shopee fornece o lote inicial de mais vendidos.
        return cls.MAIS_VENDIDOS if valor == cls.PONTUACAO else valor


class EstiloMensagemCanal(models.TextChoices):
    CLASSICO = "classico", "Clássico editorial (título + preço na mesma linha)"
    DESTAQUE = "destaque", "Destaque achadinhos (gancho + blocos separados)"
    DIRETO_RAPIDO = "direto_rapido", "Direto / Flash (gancho CAIXA ALTA + De/Por em 1 linha)"
    VITRINE_DESCONTO = "vitrine_desconto", "Vitrine Desconto (% OFF + preço riscado + CTA)"


BLOCOS_LAYOUT_VALIDOS = (
    "categoria",
    "gancho",
    "titulo",
    "preco",
    "cupom",
    "sinais",
    "conferencia",
    "link",
)
ORDEM_BLOCOS_PADRAO = "categoria,gancho,titulo,preco,cupom,sinais,link"


class EstadoPublicacao(models.TextChoices):
    EM_REVISAO = "em_revisao", "Em revisão"
    APROVADA = "aprovada", "Aprovada"
    ENVIO_INCERTO = "envio_incerto", "Envio incerto (conferir no canal)"
    PUBLICADA = "publicada", "Publicada"
    DESCARTADA = "descartada", "Descartada"
    EXPIRADA = "expirada", "Expirada"


ESTADOS_PUBLICACAO_ABERTA = (
    EstadoPublicacao.EM_REVISAO,
    EstadoPublicacao.APROVADA,
    EstadoPublicacao.ENVIO_INCERTO,
)


def _validar_estrutura_https(url):
    try:
        partes = urlsplit(url)
    except (ValueError, TypeError):
        return None
    if (
        partes.scheme != "https"
        or partes.username is not None
        or partes.password is not None
        or partes.port is not None
        or "\\" in url
    ):
        return None
    return partes


def validar_url_produto(plataforma, url):
    dominios = {Plataforma.MERCADO_LIVRE: "mercadolivre.com.br", Plataforma.SHOPEE: "shopee.com.br", Plataforma.AMAZON: "amazon.com.br"}
    dominio = dominios.get(plataforma)
    if not dominio:
        return  # O campo plataforma tem validação independente.
    partes = _validar_estrutura_https(url)
    host = (partes.hostname or "") if partes else ""
    permitido = bool(partes and (host == dominio or host.endswith("." + dominio)))
    if not permitido:
        raise ValidationError({"url": "Use uma URL HTTPS do domínio brasileiro da plataforma."})


def validar_url_afiliado(plataforma, url):
    if plataforma not in Plataforma.values:
        return
    partes = _validar_estrutura_https(url)
    host = (partes.hostname or "") if partes else ""
    caminho = (partes.path or "").strip("/") if partes else ""
    permitido = False
    if partes and caminho:
        if plataforma == Plataforma.MERCADO_LIVRE:
            em_sec_global = (
                host in {"mercadolivre.com", "www.mercadolivre.com"}
                and partes.path.startswith("/sec/")
                and len(caminho) > 4
            )
            em_dominio_br = host == "mercadolivre.com.br" or host.endswith(".mercadolivre.com.br")
            em_curto_meli = host == "meli.la"
            permitido = em_sec_global or em_dominio_br or em_curto_meli
        elif plataforma == Plataforma.SHOPEE:
            em_curto_shopee = host in {"s.shopee.com.br", "shope.ee"}
            em_dominio_br = host == "shopee.com.br" or host.endswith(".shopee.com.br")
            permitido = em_curto_shopee or em_dominio_br
        elif plataforma == Plataforma.AMAZON:
            permitido = host in {"amazon.com.br", "www.amazon.com.br"} and bool(
                parse_qs(partes.query).get("tag", [""])[0]
            )
    if not permitido:
        raise ValidationError({"url_afiliado": "Use um link HTTPS oficial de afiliado da plataforma."})


class OfertasQuerySet(models.QuerySet):
    def com_ultima_observacao(self):
        historico = Observacao.objects.filter(oferta_id=OuterRef("pk")).order_by("-observado_em")
        atuais = {
            nome: Subquery(historico.values(campo)[:1])
            for nome, campo in (
                ("preco_atual", "preco"),
                ("preco_original_atual", "preco_original"),
                ("desconto_loja_atual", "desconto_loja_percentual"),
                ("disponivel_atual", "disponivel"),
                ("posicao_atual", "posicao"),
                ("elegivel_atual", "elegivel"),
                ("taxa_comissao_atual", "taxa_comissao"),
                ("vendas_atuais", "vendas"),
                ("avaliacao_atual", "avaliacao"),
                ("oferta_ate_atual", "oferta_ate"),
                ("ultima_coleta", "observado_em"),
            )
        }
        return self.annotate(**atuais).alias(
            categoria_anterior=Subquery(historico.values("categoria")[1:2]),
            posicao_anterior=Subquery(historico.values("posicao")[1:2]),
        ).annotate(
            subida=Case(
                When(
                    categoria_anterior=F("categoria"),
                    then=F("posicao_anterior") - F("posicao_atual"),
                ),
                output_field=IntegerField(),
            )
        )

    def com_status_link(self, canal=None):
        filtro = models.Q(oferta_id=OuterRef("pk"), ativo=True)
        anotacoes = {}
        if canal is not None:
            filtro &= models.Q(canal=canal)
            abertas = Publicacao.objects.filter(
                oferta_id=OuterRef("pk"),
                canal=canal,
                estado__in=ESTADOS_PUBLICACAO_ABERTA,
            )
            anotacoes["publicacao_aberta_id"] = Subquery(abertas.values("pk")[:1])
        anotacoes["tem_link_ativo"] = Exists(LinkAfiliado.objects.filter(filtro))
        return self.annotate(**anotacoes)


class Oferta(models.Model):
    plataforma = models.CharField(max_length=20, choices=Plataforma.choices)
    anuncio_id = models.CharField("ID do anúncio", max_length=120)
    vendedor_id = models.CharField("ID do vendedor", max_length=120)
    variante = models.CharField(max_length=160)
    titulo = models.CharField("título", max_length=300)
    categoria = models.CharField(max_length=160)
    url = models.URLField("URL original do produto", max_length=2048)
    imagem_url = models.URLField("URL da foto do produto", max_length=2048, blank=True)
    objects = OfertasQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["plataforma", "anuncio_id", "vendedor_id", "variante"],
                name="oferta_identidade_unica",
            ),
        ]
        permissions = [
            ("registrar_observacao_manual", "Pode registrar observação assistida no painel"),
        ]

    def clean(self):
        super().clean()
        validar_url_produto(self.plataforma, self.url)
        if self.imagem_url:
            if not _validar_estrutura_https(self.imagem_url):
                raise ValidationError({"imagem_url": "Use uma URL HTTPS válida para a foto do produto."})

    def __str__(self):
        return f"{self.titulo} · {self.variante} ({self.get_plataforma_display()})"


class ExecucaoColeta(models.Model):
    """Uma consulta oficial de descoberta (Mercado Livre ou Shopee Open API)."""

    class Estado(models.TextChoices):
        PENDENTE = "pendente", "Pendente"
        FALHA = "falha", "Falha"
        CONCLUIDA = "concluida", "Concluída"

    identificador = models.CharField("ID da coleta", max_length=80, primary_key=True)
    plataforma = models.CharField(
        max_length=20,
        choices=Plataforma.choices,
        default=Plataforma.MERCADO_LIVRE,
    )
    categoria_id = models.CharField("categoria ou filtro da coleta", max_length=160)
    limite = models.PositiveSmallIntegerField("limite de candidatos")
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.PENDENTE)
    iniciada_em = models.DateTimeField("primeira tentativa", default=timezone.now)
    concluida_em = models.DateTimeField("concluída em", null=True, blank=True)
    novas = models.PositiveIntegerField("observações novas", default=0)
    existentes = models.PositiveIntegerField("observações já existentes", default=0)
    ignorados = models.JSONField("motivos de descarte", default=list, blank=True)
    erro = models.TextField("última falha", blank=True)
    ofertas_encontradas = models.ManyToManyField(Oferta, blank=True, related_name="coletas_com_oferta")
    ordem_shopee = models.JSONField(default=list, blank=True, editable=False)
    recusas_fila = models.JSONField(default=dict, blank=True, editable=False)
    proxima_pagina_shopee = models.PositiveIntegerField(default=1, db_default=1, editable=False)

    class Meta:
        verbose_name = "execução de coleta"
        verbose_name_plural = "execuções de coleta"
        ordering = ["-iniciada_em"]

    def __str__(self):
        return f"{self.identificador} · {self.get_plataforma_display()} · {self.categoria_id} ({self.get_estado_display()})"


class Observacao(models.Model):
    oferta = models.ForeignKey(Oferta, on_delete=models.CASCADE, related_name="observacoes")
    coleta = models.ForeignKey(
        ExecucaoColeta,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="observacoes",
        verbose_name="coleta de origem",
    )
    observado_em = models.DateTimeField("observado em")
    preco = models.DecimalField(
        "preço (R$)", max_digits=12, decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    preco_original = models.DecimalField(
        "preço original / riscado na loja (R$)",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    desconto_loja_percentual = models.PositiveSmallIntegerField(
        "desconto oficial na loja (%)",
        null=True,
        blank=True,
        validators=[MaxValueValidator(99)],
    )
    # Disponibilidade do anúncio e saldo físico são evidências distintas.
    preco_minimo_shopee = models.BooleanField(default=False)
    preco_maximo_shopee = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    estoque_confirmado = models.BooleanField(null=True, blank=True)
    avaliacao = models.DecimalField("avaliação", max_digits=3, decimal_places=2, null=True, blank=True,
                                    validators=[MinValueValidator(0), MaxValueValidator(5)])
    oferta_ate = models.DateTimeField("fim da oferta", null=True, blank=True)
    disponivel = models.BooleanField("disponível")
    titulo = models.CharField("título observado", max_length=300)
    categoria = models.CharField("categoria observada", max_length=160)
    url = models.URLField("URL observada", max_length=2048)
    imagem_url = models.URLField("URL da foto observada", max_length=2048, blank=True)
    posicao = models.PositiveIntegerField(
        "posição no ranking", null=True, blank=True, validators=[MinValueValidator(1)],
    )
    elegivel = models.BooleanField("elegível para comissão", null=True, blank=True)
    taxa_comissao = models.DecimalField(
        "taxa de comissão (%)",
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    vendas = models.PositiveIntegerField("vendas acumuladas", null=True, blank=True)

    class Meta:
        verbose_name = "observação"
        verbose_name_plural = "observações"
        ordering = ["-observado_em"]
        constraints = [
            models.UniqueConstraint(fields=["oferta", "observado_em"], name="oferta_instante_unico"),
            models.CheckConstraint(condition=models.Q(preco__gt=0), name="observacao_preco_positivo"),
            models.CheckConstraint(
                condition=models.Q(posicao__isnull=True) | models.Q(posicao__gte=1),
                name="observacao_posicao_valida",
            ),
            models.CheckConstraint(
                condition=models.Q(taxa_comissao__isnull=True) | models.Q(taxa_comissao__gte=0),
                name="observacao_comissao_nao_negativa",
            ),
        ]

    def __str__(self):
        return f"{self.oferta} · R$ {self.preco}"


class ContaAfiliado(models.Model):
    nome = models.CharField(max_length=160, unique=True)
    plataforma = models.CharField(max_length=20, choices=Plataforma.choices)
    identificador_externo = models.CharField(
        "identificador no programa",
        max_length=120,
        blank=True,
        help_text="Apelido, etiqueta padrão ou ID da sua conta no portal de afiliados.",
    )
    ativa = models.BooleanField(default=True)

    class Meta:
        verbose_name = "conta de afiliado"
        verbose_name_plural = "contas de afiliado"
        ordering = ["plataforma", "nome"]

    def clean(self):
        super().clean()
        if isinstance(self.nome, str):
            self.nome = self.nome.strip()
        if isinstance(self.identificador_externo, str):
            self.identificador_externo = self.identificador_externo.strip()
        if not self.nome:
            raise ValidationError({"nome": "Informe um nome válido para a conta."})

    def __str__(self):
        return f"{self.nome} ({self.get_plataforma_display()})"


class CanalDestino(models.Model):
    recusas_envio = models.PositiveIntegerField(default=0, editable=False)
    retomar_envio_em = models.DateTimeField(null=True, blank=True, editable=False)
    nome = models.CharField(max_length=160, unique=True)
    tipo = models.CharField(max_length=20, choices=TipoCanal.choices)
    identificador_externo = models.CharField(
        "endereço ou ID do canal",
        max_length=500,
        blank=True,
        help_text="Opcional até o canal ser criado, por exemplo @seu_canal ou URL pública.",
    )
    publico = models.BooleanField(
        "público e aberto",
        default=True,
        help_text="O Mercado Livre exige que WhatsApp e Telegram sejam públicos e abertos.",
    )
    aceita_mercado_livre = models.BooleanField("habilitado para Mercado Livre", default=False)
    aceita_shopee = models.BooleanField("habilitado para Shopee", default=False)
    aceita_amazon = models.BooleanField("destino validado para Amazon", default=False)
    alternar_lojas = models.BooleanField("alternar lojas nas publicações", default=True)
    sub_id_padrao = models.CharField(
        "Sub_id / etiqueta padrão do canal",
        max_length=50,
        blank=True,
        help_text="Opcional (ex.: tg_casa). Na Shopee, é gravado automaticamente como Sub_id do link curto.",
    )
    ativo = models.BooleanField(default=True)
    excluido_em = models.DateTimeField("excluído em", null=True, blank=True, editable=False)
    pausado = models.BooleanField(
        "envio automático pausado",
        default=False,
        help_text="Retém disparos do motor neste canal sem bloquear vínculos de link ou curadoria.",
    )
    identidade_remetente = models.CharField(
        "identidade do remetente (bot ou número)",
        max_length=120,
        blank=True,
        help_text="Opcional (ex.: @meu_bot ou chip-wa-01). Canais com o mesmo remetente compartilham o intervalo entre envios.",
    )
    fuso_horario = models.CharField(
        "fuso horário",
        max_length=64,
        default="America/Sao_Paulo",
        help_text="Identificador IANA do fuso horário usado na janela e na cota diária.",
    )
    dias_ativos = models.CharField(
        "dias ativos da semana",
        max_length=20,
        default="0,1,2,3,4,5,6",
        help_text="Códigos de 0 (Segunda) a 6 (Domingo) separados por vírgula.",
    )
    operar_24h = models.BooleanField(
        "operar 24 horas nos dias ativos",
        default=False,
    )
    janela_inicio = models.TimeField("abertura da janela", default=time(8, 0))
    janela_fim = models.TimeField("fechamento da janela", default=time(22, 0))
    limite_diario = models.PositiveSmallIntegerField(
        "limite diário de envios",
        default=20,
        validators=[MinValueValidator(1), MaxValueValidator(500)],
    )
    intervalo_minimo_segundos = models.PositiveIntegerField(
        "intervalo mínimo entre envios (segundos)",
        default=60,
        validators=[MinValueValidator(60), MaxValueValidator(86400)],
        help_text="Mínimo de 60 segundos (máximo de 1 mensagem por minuto por canal e por número/bot).",
    )
    variacao_maxima_segundos = models.PositiveIntegerField(
        "variação adicional máxima (segundos)",
        default=20,
        validators=[MaxValueValidator(3600)],
    )
    termos_preferidos = models.CharField("Priorizar no título", max_length=500, blank=True)
    termos_excluidos = models.CharField("Excluir do título", max_length=500, blank=True)
    preco_minimo_grupo = models.DecimalField(
        "Preço mínimo (R$)", max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    preco_maximo_grupo = models.DecimalField(
        "Preço máximo (R$)", max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    ganho_minimo_shopee = models.DecimalField(
        "Comissão estimada mínima por venda na Shopee (R$)", max_digits=12, decimal_places=2,
        null=True, blank=True, validators=[MinValueValidator(Decimal("0.01"))],
    )
    diversidade_posts = models.PositiveSmallIntegerField(
        "Posts recentes a comparar", default=0, validators=[MaxValueValidator(10)],
        help_text="Use de 1 a 10 para intercalar produtos semelhantes. Zero desativa a comparação.",
    )
    quarentena_horas = models.PositiveSmallIntegerField(
        "janela sem repetir oferta (horas)",
        default=72,
        validators=[MinValueValidator(1), MaxValueValidator(168)],
        help_text="Período mínimo antes de repetir a mesma oferta/anúncio neste canal (1h a 168h = 7 dias).",
    )
    escopo_quarentena = models.CharField(
        "escopo da janela de repetição",
        max_length=16,
        choices=EscopoQuarentena.choices,
        default=EscopoQuarentena.VARIANTE,
    )
    permitir_republicacao_queda = models.BooleanField(
        "permitir republicar antes da janela se cair >= 10%",
        default=True,
        help_text="Desmarque para bloquear qualquer repetição durante toda a janela (1h a 7 dias), mesmo com nova queda de preço.",
    )
    estilo_mensagem = models.CharField(
        "estilo da mensagem",
        max_length=24,
        choices=EstiloMensagemCanal.choices,
        default=EstiloMensagemCanal.CLASSICO,
        help_text="Escolha Vitrine Desconto ou Direto/Flash para usar copy de alta conversão com gancho em CAIXA ALTA.",
    )
    ordem_blocos = models.CharField(
        "ordem dos blocos (modo Destaque)",
        max_length=240,
        default=ORDEM_BLOCOS_PADRAO,
        help_text=(
            "Blocos separados por vírgula: categoria, gancho, titulo, preco, cupom, sinais, conferencia, link. "
            "O link é obrigatório."
        ),
    )
    enviar_foto = models.BooleanField(
        "enviar foto do produto quando disponível",
        default=True,
        help_text="No Telegram/WhatsApp envia foto com legenda; se a imagem falhar ou faltar, faz fallback automático para texto.",
    )
    carimbar_marca_foto = models.BooleanField(
        "carimbar selo @canal na foto",
        default=False,
        editable=False,
    )
    texto_marca_foto = models.CharField(
        "texto do selo na foto",
        max_length=60,
        blank=True,
        editable=False,
    )
    nicho_editorial = models.CharField("Público ou nicho", max_length=80, blank=True)
    tom_editorial = models.CharField(
        "Tom da abertura", max_length=12, default="natural",
        choices=[("natural", "Conversa natural"), ("direto", "Direto"), ("animado", "Animado")],
    )
    tamanho_abertura = models.PositiveSmallIntegerField(
        "Tamanho da abertura", default=85, choices=[(55, "Curta · até 55 caracteres"),
        (85, "Média · até 85 caracteres"), (110, "Longa · até 110 caracteres")],
    )
    emojis_editoriais = models.CharField(
        "Emojis na mensagem", max_length=12, default="padrao",
        choices=[("padrao", "Conforme o estilo"), ("discreto", "Só na abertura"), ("sem", "Sem emojis")],
    )
    evitar_na_abertura = models.CharField("Termos a evitar na abertura", max_length=300, blank=True)
    limite_ia_diario = models.PositiveSmallIntegerField(
        "Máximo de consultas à IA por dia", default=20, validators=[MaxValueValidator(1000)],
    )
    modelo_ia = models.CharField(
        "Modelo do Gemini", max_length=60, blank=True,
        choices=[("", "Padrão da instalação"), ("gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite"),
                 ("gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite")],
    )
    usar_gancho_ia = models.BooleanField(
        "gerar gancho criativo com IA (com fallback automático)",
        default=False,
        help_text="Usa ACHADINHOS_GEMINI_API_KEY (gemini-flash) para frase magnética; preços, cupons e links permanecem travados pelo Python.",
    )
    limpar_titulo_ia = models.BooleanField(
        "enxugar título poluído com IA",
        default=True,
        help_text="Remove excesso de palavras-chave repetidas preservando medidas, kit, voltagem e modelo.",
    )
    vinculo_whatsapp = models.CharField(max_length=64, blank=True, editable=False, default="")
    envio_automatico_whatsapp = models.BooleanField(
        "disparo automático pelo provedor de WhatsApp",
        default=False,
        help_text="Quando ativo em canais de WhatsApp com grupo/canal vinculado, o motor publica automaticamente com foto e reserva durável.",
    )

    @property
    def requer_confirmacao_whatsapp(self):
        if self.tipo != TipoCanal.WHATSAPP or not self.envio_automatico_whatsapp:
            return False
        from .whatsapp import identidade_provedor

        return self.vinculo_whatsapp != identidade_provedor()

    class Meta:
        verbose_name = "canal de destino"
        verbose_name_plural = "canais de destino"
        ordering = ["nome"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(excluido_em__isnull=True) | models.Q(ativo=False, pausado=True),
                name="canal_excluido_sem_envios",
            ),
            models.CheckConstraint(
                condition=models.Q(aceita_mercado_livre=False) | models.Q(publico=True),
                name="canal_ml_exige_publico",
            ),
            models.CheckConstraint(
                condition=models.Q(limite_diario__gte=1) & models.Q(limite_diario__lte=500),
                name="canal_limite_diario_valido",
            ),
            models.CheckConstraint(
                condition=models.Q(intervalo_minimo_segundos__gte=60)
                & models.Q(intervalo_minimo_segundos__lte=86400),
                name="canal_intervalo_minimo_valido",
            ),
            models.CheckConstraint(
                condition=models.Q(variacao_maxima_segundos__lte=3600),
                name="canal_variacao_maxima_valida",
            ),
            models.CheckConstraint(
                condition=models.Q(quarentena_horas__gte=1) & models.Q(quarentena_horas__lte=168),
                name="canal_quarentena_horas_valida",
            ),
            models.CheckConstraint(
                condition=models.Q(operar_24h=True) | ~models.Q(janela_inicio=models.F("janela_fim")),
                name="canal_janela_distinta_salvo_24h",
            ),
        ]

    def aceita_plataforma(self, plataforma):
        if plataforma == Plataforma.MERCADO_LIVRE:
            return self.aceita_mercado_livre
        if plataforma == Plataforma.SHOPEE:
            return self.aceita_shopee
        if plataforma == Plataforma.AMAZON:
            return self.aceita_amazon
        return False

    def dias_ativos_conjunto(self) -> set[int]:
        bruto = (self.dias_ativos or "").strip()
        if not bruto:
            return set()
        dias = set()
        for parte in bruto.split(","):
            item = parte.strip()
            if item in {"0", "1", "2", "3", "4", "5", "6"}:
                dias.add(int(item))
        return dias

    def remetente_efetivo(self) -> str:
        informado = (self.identidade_remetente or "").strip()
        if informado:
            return informado.lower()
        if self.tipo == TipoCanal.TELEGRAM:
            return "telegram:padrao"
        if self.tipo == TipoCanal.WHATSAPP and self.envio_automatico_whatsapp:
            return "whatsapp:padrao"
        return f"canal:{self.pk or self.nome}"

    def sub_id_shopee(self) -> str:
        import re as _re

        base = (self.sub_id_padrao or self.identificador_externo or self.nome or "canal").strip()
        limpo = _re.sub(r"[^a-zA-Z0-9]", "", base)[:50]
        return limpo or f"canal{self.pk or 1}"

    def blocos_layout_efetivos(self) -> tuple[str, ...]:
        bruto = (self.ordem_blocos or ORDEM_BLOCOS_PADRAO).strip()
        vistos: list[str] = []
        for item in bruto.split(","):
            chave = item.strip().lower()
            if chave == "publicidade":
                chave = "categoria"
            if chave in BLOCOS_LAYOUT_VALIDOS and chave not in vistos:
                vistos.append(chave)
        if not vistos:
            vistos = list(ORDEM_BLOCOS_PADRAO.split(","))
        if "link" not in vistos:
            vistos.append("link")
        return tuple(vistos)

    def clean(self):
        super().clean()
        for campo in (
            "nome",
            "identificador_externo",
            "identidade_remetente",
            "fuso_horario",
            "sub_id_padrao",
            "ordem_blocos",
        ):
            valor = getattr(self, campo, None)
            if isinstance(valor, str):
                setattr(self, campo, valor.strip())

        erros = {}
        from .preferencias import termos

        if self.preco_minimo_grupo and self.preco_maximo_grupo and self.preco_maximo_grupo < self.preco_minimo_grupo:
            erros["preco_maximo_grupo"] = "O máximo deve ser igual ou superior ao mínimo."
        if set(termos(self.termos_preferidos)) & set(termos(self.termos_excluidos)):
            erros["termos_excluidos"] = "Retire os termos que também estão na lista de prioridades."
        for campo in ("termos_preferidos", "termos_excluidos"):
            if getattr(self, campo) and not termos(getattr(self, campo)):
                erros[campo] = "Informe palavras ou expressões separadas por vírgula."
        if not self.nome:
            erros["nome"] = "Informe um nome válido para o canal."
        if self.excluido_em is not None and (self.ativo or not self.pausado):
            erros["__all__"] = "Restaure o grupo pelo Hub antes de ativá-lo."
        if self.aceita_mercado_livre and not self.publico:
            erros["publico"] = "O Mercado Livre exige que canais de divulgação sejam públicos e abertos."

        if not self.fuso_horario:
            erros["fuso_horario"] = "Informe um fuso horário válido, como America/Sao_Paulo."
        else:
            try:
                ZoneInfo(self.fuso_horario)
            except (ZoneInfoNotFoundError, ValueError):
                erros["fuso_horario"] = "Fuso horário desconhecido. Use um identificador IANA como America/Sao_Paulo."

        partes_dias = [
            p.strip() for p in (self.dias_ativos or "").split(",") if p.strip() != ""
        ]
        codigos_validos = {"0", "1", "2", "3", "4", "5", "6"}
        if not partes_dias or any(p not in codigos_validos for p in partes_dias):
            erros["dias_ativos"] = "Selecione ao menos um dia válido da semana (0=Segunda a 6=Domingo)."
        else:
            self.dias_ativos = ",".join(sorted(set(partes_dias), key=int))

        if (
            not self.operar_24h
            and self.janela_inicio is not None
            and self.janela_fim is not None
            and self.janela_inicio == self.janela_fim
        ):
            erros["janela_fim"] = (
                "Defina horários de abertura e fechamento distintos ou marque Operar 24 horas."
            )

        bruto_blocos = (self.ordem_blocos or "").strip()
        if bruto_blocos:
            partes_b = [b.strip().lower() for b in bruto_blocos.split(",") if b.strip()]
            partes_b = [
                "categoria" if bloco == "publicidade" else bloco
                for bloco in partes_b
                if bloco != "aviso_comissao"
            ]
            desconhecidos = [b for b in partes_b if b not in BLOCOS_LAYOUT_VALIDOS]
            if desconhecidos:
                erros["ordem_blocos"] = (
                    f"Blocos inválidos: {', '.join(desconhecidos)}. "
                    f"Use apenas: {', '.join(BLOCOS_LAYOUT_VALIDOS)}."
                )
            elif "link" not in partes_b:
                erros["ordem_blocos"] = "O bloco 'link' é obrigatório na ordem de layout."
            else:
                unicos_b: list[str] = []
                for b in partes_b:
                    if b not in unicos_b:
                        unicos_b.append(b)
                self.ordem_blocos = ",".join(unicos_b)
        else:
            self.ordem_blocos = ORDEM_BLOCOS_PADRAO

        if erros:
            raise ValidationError(erros)

    def __str__(self):
        return f"{self.nome} ({self.get_tipo_display()})"


class LinkAfiliado(models.Model):
    oferta = models.ForeignKey(Oferta, on_delete=models.CASCADE, related_name="links_afiliado")
    conta = models.ForeignKey(
        ContaAfiliado,
        on_delete=models.PROTECT,
        related_name="links_afiliado",
        verbose_name="conta de afiliado",
    )
    canal = models.ForeignKey(
        CanalDestino,
        on_delete=models.PROTECT,
        related_name="links_afiliado",
        verbose_name="canal de destino",
    )
    url_original = models.URLField("URL original consultada", max_length=2048)
    url_afiliado = models.URLField("link oficial de afiliado", max_length=2048)
    etiqueta = models.CharField(
        "etiqueta ou Sub_id",
        max_length=120,
        blank=True,
        help_text="Etiqueta do Mercado Livre ou Sub_id da Shopee usada para rastrear este canal.",
    )
    origem = models.CharField(
        "origem do link",
        max_length=20,
        choices=OrigemLink.choices,
        default=OrigemLink.PORTAL_MANUAL,
    )
    gerado_em = models.DateTimeField("gerado em", default=timezone.now)
    ativo = models.BooleanField(default=True)

    class Meta:
        verbose_name = "link de afiliado"
        verbose_name_plural = "links de afiliado"
        ordering = ["-ativo", "-gerado_em", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["oferta", "canal"],
                condition=models.Q(ativo=True),
                name="link_ativo_unico_por_oferta_canal",
            ),
        ]

    def clean(self):
        super().clean()
        for campo in ("url_original", "url_afiliado", "etiqueta"):
            valor = getattr(self, campo, None)
            if isinstance(valor, str):
                setattr(self, campo, valor.strip())
        if self.gerado_em is None or not is_aware(self.gerado_em):
            raise ValidationError({"gerado_em": "A data de geração deve incluir o fuso horário."})
        if not self.oferta_id or not self.conta_id or not self.canal_id:
            return

        erros = {}
        if self.conta.plataforma != self.oferta.plataforma:
            erros["conta"] = "A conta de afiliado deve ser da mesma plataforma da oferta."
        elif self.ativo and not self.conta.ativa:
            erros["conta"] = "Selecione uma conta de afiliado ativa."

        if not self.canal.aceita_plataforma(self.oferta.plataforma):
            erros["canal"] = "Este canal de destino não está habilitado para a plataforma da oferta."
        elif self.ativo and not self.canal.ativo:
            erros["canal"] = "Selecione um canal de destino ativo."

        try:
            validar_url_produto(self.oferta.plataforma, self.url_original)
        except ValidationError as exc:
            erros["url_original"] = exc.message_dict.get("url", exc.messages)

        try:
            validar_url_afiliado(self.oferta.plataforma, self.url_afiliado)
        except ValidationError as exc:
            erros["url_afiliado"] = exc.message_dict.get("url_afiliado", exc.messages)
        else:
            if self.url_afiliado in {self.url_original, self.oferta.url}:
                erros["url_afiliado"] = (
                    "Informe o link gerado pelo programa de afiliados, não a URL direta do anúncio."
                )
            else:
                outro_anuncio = (
                    LinkAfiliado.objects.exclude(pk=self.pk)
                    .filter(url_afiliado=self.url_afiliado)
                    .exclude(
                        oferta__plataforma=self.oferta.plataforma,
                        oferta__anuncio_id=self.oferta.anuncio_id,
                    )
                    .exists()
                )
                if outro_anuncio:
                    erros["url_afiliado"] = "Este link de afiliado já está vinculado a outro anúncio."

        if erros:
            raise ValidationError(erros)

    def __str__(self):
        return f"{self.oferta.titulo} → {self.canal.nome}"


class Cupom(models.Model):
    nome = models.CharField(
        "identificação do cupom",
        max_length=160,
        help_text="Ex.: Esquenta 20% Casa ou Cupom R$ 15 Shopee.",
    )
    codigo = models.CharField(
        "código do cupom",
        max_length=60,
        blank=True,
        help_text="Código digitável no checkout (ex.: CASA20). Deixe em branco apenas se for cupom resgatável sem código.",
    )
    plataforma = models.CharField(max_length=20, choices=Plataforma.choices)
    tipo_desconto = models.CharField(
        "tipo de desconto",
        max_length=16,
        choices=TipoDescontoCupom.choices,
        default=TipoDescontoCupom.PERCENTUAL,
    )
    valor_desconto = models.DecimalField(
        "valor do desconto (% ou R$)",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Informe a porcentagem (ex.: 20 para 20%) ou o abatimento em reais (ex.: 15.00).",
    )
    teto_desconto = models.DecimalField(
        "teto máximo de desconto (R$)",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Opcional para cupons percentuais (ex.: 20% limitado a R$ 10,00).",
    )
    pedido_minimo = models.DecimalField(
        "pedido mínimo (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text="Valor mínimo do produto para liberar o cupom (0,00 = sem mínimo).",
    )
    escopo = models.CharField(
        "abrangência",
        max_length=20,
        choices=EscopoCupom.choices,
        default=EscopoCupom.PLATAFORMA,
    )
    categoria = models.CharField(
        "categoria elegível",
        max_length=160,
        blank=True,
        help_text="Obrigatória quando a abrangência for 'Categoria específica'.",
    )
    anuncios_ids = models.TextField(
        "lista de IDs de anúncios elegíveis",
        blank=True,
        help_text="Separados por vírgula ou quebra de linha (ex.: MLB7891075750, SH-123).",
    )
    somente_pix = models.BooleanField("exclusivo para pagamento no Pix", default=False)
    somente_primeira_compra = models.BooleanField(
        "exclusivo para 1ª compra (não abatido automaticamente do preço principal)",
        default=False,
        help_text="Cupons restritos à 1ª compra não reduzem o preço principal anunciado a todo o grupo.",
    )
    observacao_condicao = models.CharField(
        "condição adicional curta",
        max_length=160,
        blank=True,
        help_text="Opcional (ex.: no App, resgate no anúncio).",
    )
    valido_de = models.DateTimeField("válido a partir de", null=True, blank=True)
    valido_ate = models.DateTimeField(
        "válido até",
        null=True,
        blank=True,
        help_text="Ao passar deste horário, o motor omite o código e recalcula o preço cheio antes do envio.",
    )
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField("criado em", default=timezone.now)

    class Meta:
        verbose_name = "cupom"
        verbose_name_plural = "cupons"
        ordering = ["-ativo", "-criado_em", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(valor_desconto__gt=0),
                name="cupom_valor_desconto_positivo",
            ),
            models.CheckConstraint(
                condition=models.Q(pedido_minimo__gte=0),
                name="cupom_pedido_minimo_nao_negativo",
            ),
            models.CheckConstraint(
                condition=models.Q(teto_desconto__isnull=True) | models.Q(teto_desconto__gt=0),
                name="cupom_teto_positivo_quando_informado",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(tipo_desconto="percentual")
                    | models.Q(valor_desconto__lt=Decimal("100.00"))
                ),
                name="cupom_percentual_menor_que_cem",
            ),
        ]

    def anuncios_conjunto(self) -> set[str]:
        bruto = (self.anuncios_ids or "").strip()
        if not bruto:
            return set()
        itens = set()
        for linha in bruto.replace(";", ",").splitlines():
            for parte in linha.split(","):
                limpo = parte.strip().upper()
                if limpo:
                    itens.add(limpo)
        return itens

    def vigente_em(self, instante) -> bool:
        if not self.ativo:
            return False
        if self.valido_de is not None and instante < self.valido_de:
            return False
        if self.valido_ate is not None and instante > self.valido_ate:
            return False
        return True

    def clean(self):
        super().clean()
        for campo in ("nome", "categoria", "observacao_condicao", "anuncios_ids"):
            valor = getattr(self, campo, None)
            if isinstance(valor, str):
                setattr(self, campo, valor.strip())
        if isinstance(self.codigo, str):
            self.codigo = self.codigo.strip().upper()

        erros = {}
        if not self.nome:
            erros["nome"] = "Informe uma identificação para o cupom."
        if not self.codigo and not self.observacao_condicao:
            erros["codigo"] = (
                "Informe o código do cupom ou descreva na condição adicional como ativá-lo (ex.: resgate no anúncio)."
            )
        if (
            self.tipo_desconto == TipoDescontoCupom.PERCENTUAL
            and self.valor_desconto is not None
            and self.valor_desconto >= Decimal("100.00")
        ):
            erros["valor_desconto"] = "O desconto percentual deve ser menor que 100%."
        if self.escopo == EscopoCupom.CATEGORIA and not self.categoria:
            erros["categoria"] = "Informe o nome da categoria elegível para este cupom."
        if self.escopo == EscopoCupom.LISTA_ANUNCIOS and not self.anuncios_conjunto():
            erros["anuncios_ids"] = "Informe ao menos um ID de anúncio elegível."
        for campo_data in ("valido_de", "valido_ate", "criado_em"):
            dt = getattr(self, campo_data, None)
            if dt is not None and not is_aware(dt):
                erros[campo_data] = "Informe data e hora com fuso horário."
        if (
            self.valido_de is not None
            and self.valido_ate is not None
            and is_aware(self.valido_de)
            and is_aware(self.valido_ate)
            and self.valido_ate <= self.valido_de
        ):
            erros["valido_ate"] = "O horário final de validade deve ser posterior ao início."
        if erros:
            raise ValidationError(erros)

    def save(self, *args, **kwargs):
        if isinstance(self.codigo, str):
            self.codigo = self.codigo.strip().upper()
        for campo in ("nome", "categoria", "observacao_condicao", "anuncios_ids"):
            valor = getattr(self, campo, None)
            if isinstance(valor, str):
                setattr(self, campo, valor.strip())
        super().save(*args, **kwargs)

    def __str__(self):
        ident = self.codigo or "Sem código"
        return f"{self.nome} [{ident}] ({self.get_plataforma_display()})"


class BuscaSalva(models.Model):
    nome = models.CharField(max_length=160, unique=True)
    plataforma = models.CharField(max_length=20, choices=Plataforma.choices, blank=True)
    categoria = models.CharField(max_length=160, blank=True)
    categoria_shopee_id = models.PositiveIntegerField(
        "ID da categoria Shopee", null=True, blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(2147483647)],
        help_text="Opcional. Use o número da categoria oficial, inclusive para buscar sem palavra-chave.",
    )
    avaliacao_minima = models.DecimalField(
        "Avaliação mínima (até 5)", max_digits=3, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(5)],
    )
    vendas_minimas = models.PositiveIntegerField("Vendas mínimas", null=True, blank=True, validators=[MinValueValidator(1)])
    desconto_minimo_percentual = models.PositiveSmallIntegerField(
        "Desconto mínimo na loja (%)", null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(99)],
    )
    categoria_radar = models.CharField(max_length=24, blank=True)
    modo_revisao = models.BooleanField(default=True, help_text="Preserva a preferência ao pausar a busca.")
    excluida_em = models.DateTimeField(null=True, blank=True, editable=False)
    termo = models.CharField("termo no título", max_length=160, blank=True)
    preco_maximo = models.DecimalField(
        "preço máximo (R$)", max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    considerar_cupom_no_preco_maximo = models.BooleanField(
        "aceitar oferta que atinge o preço máximo com cupom vigente",
        default=True,
        help_text="Quando marcado, uma oferta acima do teto nominal entra na busca se um cupom válido reduzir o preço final até o limite (e será bloqueada no envio caso o cupom vença antes).",
    )
    posicao_maxima = models.PositiveIntegerField(
        "posição máxima", null=True, blank=True, validators=[MinValueValidator(1)],
    )
    subida_minima = models.PositiveIntegerField(
        "subida mínima em posições", null=True, blank=True, validators=[MinValueValidator(1)],
    )
    apenas_disponiveis = models.BooleanField("apenas disponíveis", default=True)
    apenas_elegiveis = models.BooleanField("apenas elegíveis para comissão", default=False)
    canal_destino = models.ForeignKey(
        CanalDestino,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="buscas_salvas",
        verbose_name="canal de destino padrão",
    )
    canais_extras = models.ManyToManyField(
        CanalDestino,
        blank=True,
        related_name="buscas_extras",
        verbose_name="outros canais/grupos de destino",
        help_text="Opcional. Alimenta múltiplos grupos/canais a partir desta mesma busca salva.",
    )
    abastecer_fila = models.BooleanField(
        "abastecer fila automaticamente no motor",
        default=False,
        help_text="Enfileira sozinho candidatos elegíveis desta busca nos canais vinculados.",
    )
    auto_aprovar = models.BooleanField(
        "autoaprovar candidatos sem pendências",
        default=False,
        help_text="Aprova automaticamente para envio quando preço estiver recente, com link ativo do canal e sem bloqueios.",
    )
    coletar_shopee_automaticamente = models.BooleanField(
        "garimpar automaticamente na Shopee Open API antes do motor",
        default=False,
        help_text="Quando marcado (e com ACHADINHOS_SHOPEE_APP_ID/SECRET definidos), consulta a API oficial da Shopee periodicamente e gera links curtos s.shopee.com.br por canal.",
    )
    ordenacao_shopee = models.PositiveSmallIntegerField(
        "critério de garimpo na Shopee",
        choices=OrdenacaoColetaShopee.choices,
        default=OrdenacaoColetaShopee.PONTUACAO,
    )
    comissao_minima_percentual = models.DecimalField(
        "comissão mínima (%)",
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(Decimal("100.00"))],
        help_text="Opcional (ex.: 8.00 para exigir pelo menos 8% de comissão na Shopee).",
    )
    intervalo_coleta_minutos = models.PositiveIntegerField(
        "intervalo entre coletas automáticas (minutos)",
        default=60,
        validators=[MinValueValidator(5), MaxValueValidator(1440)],
    )
    falhas_coleta = models.PositiveIntegerField(default=0, editable=False)
    retomar_coleta_em = models.DateTimeField(null=True, blank=True, editable=False)
    ultima_coleta_remota_em = models.DateTimeField(
        "última coleta automática em",
        null=True,
        blank=True,
    )
    coleta_solicitada_em = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "busca salva"
        verbose_name_plural = "buscas salvas"

    def canais_alvo_ativos(self) -> list[CanalDestino]:
        mapa: dict[int, CanalDestino] = {}
        if self.canal_destino_id and self.canal_destino and self.canal_destino.ativo:
            mapa[self.canal_destino.pk] = self.canal_destino
        if self.pk:
            for extra in self.canais_extras.all():
                if extra.ativo:
                    mapa[extra.pk] = extra
        return [mapa[k] for k in sorted(mapa)]

    def clean(self):
        super().clean()
        erros = {}
        if (
            self.plataforma
            and self.canal_destino_id
            and not self.canal_destino.aceita_plataforma(self.plataforma)
        ):
            erros["canal_destino"] = "O canal escolhido não está habilitado para a plataforma desta busca."
        if self.auto_aprovar and not self.abastecer_fila:
            erros["auto_aprovar"] = (
                "Marque também 'Abastecer fila automaticamente no motor' para usar a autoaprovação."
            )
        if self.coletar_shopee_automaticamente and self.plataforma not in {"", Plataforma.SHOPEE}:
            erros["coletar_shopee_automaticamente"] = (
                "O garimpo automático da Shopee só pode ser ativado em buscas da Shopee ou multi-loja."
            )
        if erros:
            raise ValidationError(erros)

    def identificador_coleta_automatica(self, instante):
        return f"auto-{self.plataforma or Plataforma.SHOPEE}-b{self.pk}-{int(instante.timestamp())}"

    @property
    def tem_coleta_remota(self):
        return self.coletar_shopee_automaticamente or (
            self.plataforma == Plataforma.MERCADO_LIVRE and bool(self.categoria_radar)
        )

    @property
    def consulta_shopee(self):
        consulta = [self.termo, self.categoria]
        if self.categoria_shopee_id:
            consulta.append(self.categoria_shopee_id)
        return consulta

    def filtros_shopee(self):
        return dict(
            categoria_shopee_id=self.categoria_shopee_id, vendas_minimas=self.vendas_minimas,
            avaliacao_minima=self.avaliacao_minima, desconto_minimo_percentual=self.desconto_minimo_percentual,
            comissao_minima_pct=self.comissao_minima_percentual,
        )

    def preserva_descoberta(self, publicacao):
        # Uma nova página não invalida a consulta que encontrou o item.
        return (
            publicacao is not None and self.coletar_shopee_automaticamente
            and publicacao.oferta.plataforma == Plataforma.SHOPEE
            and publicacao.busca_origem_id == self.pk
            and publicacao.consulta_shopee == self.consulta_shopee
        )

    def filtrar_catalogo(self, instante, *, descoberta_valida, ordenar=False):
        """Filtros comuns à seleção e à conferência. O preço com cupom depende de cada publicação."""
        if self.excluida_em is not None:
            return Oferta.objects.none()
        criterios = {"ultima_coleta__isnull": False}
        for consulta, valor in (
            ("plataforma", self.plataforma),
            ("posicao_atual__lte", self.posicao_maxima),
            ("subida__gte", self.subida_minima),
            ("taxa_comissao_atual__gte", self.comissao_minima_percentual),
            ("avaliacao_atual__gte", self.avaliacao_minima),
            ("vendas_atuais__gte", self.vendas_minimas),
            ("desconto_loja_atual__gte", self.desconto_minimo_percentual),
        ):
            if valor is not None and valor != "":
                criterios[consulta] = valor
        if self.apenas_disponiveis:
            criterios["disponivel_atual"] = True
        if self.apenas_elegiveis:
            criterios["elegivel_atual"] = True

        qs = Oferta.objects.com_ultima_observacao().filter(**criterios)
        if ordenar:
            qs = qs.com_status_link(self.canal_destino).order_by("preco_atual", "pk")
        qs = qs.filter(models.Q(oferta_ate_atual__isnull=True) | models.Q(oferta_ate_atual__gt=instante))
        filtros_locais = models.Q()
        categoria = self.categoria or self.categoria_radar
        if categoria:
            filtros_locais &= models.Q(categoria__iexact=categoria)
        if self.termo:
            filtros_locais &= models.Q(titulo__icontains=self.termo)
        if not descoberta_valida and self.coletar_shopee_automaticamente and not self.ultima_coleta_remota_em:
            qs = qs.exclude(plataforma=Plataforma.SHOPEE)
        if not descoberta_valida and self.coletar_shopee_automaticamente and self.ultima_coleta_remota_em:
            instante_coleta = self.ultima_coleta_remota_em
            coletas = ExecucaoColeta.objects.filter(
                pk__in=(
                    self.identificador_coleta_automatica(instante_coleta),
                    f"auto-sh-b{self.pk}-{int(instante_coleta.timestamp())}",
                ),
                plataforma=Plataforma.SHOPEE,
                estado=ExecucaoColeta.Estado.CONCLUIDA,
                categoria_id=(self.categoria or self.termo or "Geral Shopee").strip(),
            )
            encontrados = models.Q(Exists(coletas.filter(ofertas_encontradas=OuterRef("pk")))) | models.Q(
                Exists(Observacao.objects.filter(coleta__in=coletas, oferta_id=OuterRef("pk")))
            )
            # A pesquisa da Shopee também usa categoria e relevância, além do título.
            qs = qs.filter(encontrados | (~models.Q(plataforma=Plataforma.SHOPEE) & filtros_locais))
            ordem = coletas.values_list("ordem_shopee", flat=True).first() if ordenar else []
            if ordem:
                qs = qs.order_by(Case(*[When(pk=pk, then=idx) for idx, pk in enumerate(ordem)],
                                      default=len(ordem), output_field=IntegerField()), "pk")
        elif not descoberta_valida:
            qs = qs.filter(filtros_locais)
        if self.preco_maximo is not None and not self.considerar_cupom_no_preco_maximo:
            qs = qs.filter(preco_atual__lte=self.preco_maximo)
        return qs

    def resultados(self, *, agora=None, revalidar=None, preco_final=None):
        """Na reserva, avalie somente o item da fila e seu cupom efetivo."""
        instante = agora or timezone.now()
        qs = self.filtrar_catalogo(
            instante, descoberta_valida=self.preserva_descoberta(revalidar), ordenar=revalidar is None,
        )
        if revalidar is not None:
            qs = qs.filter(pk=revalidar.oferta_id)
        if self.preco_maximo is None or not self.considerar_cupom_no_preco_maximo:
            return qs

        if revalidar is not None and preco_final is not None:
            return qs if preco_final <= self.preco_maximo else qs.none()

        cupons = list(Cupom.objects.filter(ativo=True, somente_primeira_compra=False))
        if not cupons:
            return qs.filter(preco_atual__lte=self.preco_maximo)

        from .cupons import selecionar_melhor_cupom

        ids_aprovados: list[int] = []
        for candidata in qs:
            if candidata.preco_atual is None:
                continue
            if candidata.preco_atual <= self.preco_maximo:
                ids_aprovados.append(candidata.pk)
                continue
            calculo = selecionar_melhor_cupom(
                candidata,
                preco_bruto=candidata.preco_atual,
                categoria_atual=candidata.categoria,
                agora=instante, candidatos=cupons,
            )
            if calculo.aplicavel and calculo.preco_final <= self.preco_maximo:
                ids_aprovados.append(candidata.pk)

        if not ids_aprovados:
            return qs.none()
        return qs.filter(pk__in=ids_aprovados)

    def __str__(self):
        return self.nome


class ConsumoIA(models.Model):
    canal = models.ForeignKey(CanalDestino, on_delete=models.CASCADE, related_name="consumo_ia")
    dia = models.DateField()
    chamadas = models.PositiveIntegerField(default=0)
    aceitas = models.PositiveIntegerField(default=0)
    tokens = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["canal", "dia"], name="consumo_ia_grupo_dia")]


class ModoEntregaPublicacao(models.TextChoices):
    CARTAO = "cartao", "Cartão clicável"
    FOTO = "foto", "Foto com legenda"
    TEXTO = "texto", "Texto"
    MANUAL = "manual", "Manual"


class Publicacao(models.Model):
    produto_revisado = models.JSONField(default=list, blank=True, editable=False)
    consulta_shopee = models.JSONField(default=list, blank=True, editable=False)
    busca_apenas_referencia = models.BooleanField(default=False, editable=False)
    modo_cupom = models.CharField(
        max_length=12, default="automatico", editable=False,
        choices=[("automatico", "Automático"), ("nenhum", "Sem cupom"), ("especifico", "Específico")],
    )
    estilo_publicacao = models.CharField(max_length=24, blank=True, editable=False, choices=EstiloMensagemCanal.choices)
    texto_padrao = models.TextField(blank=True, editable=False)
    tentativa_id = models.UUIDField(null=True, blank=True, editable=False)
    destino_aprovado = models.CharField(max_length=530, blank=True, editable=False)

    oferta = models.ForeignKey(Oferta, on_delete=models.CASCADE, related_name="publicacoes")
    canal = models.ForeignKey(
        CanalDestino,
        on_delete=models.PROTECT,
        related_name="publicacoes",
        verbose_name="canal de destino",
    )
    busca_origem = models.ForeignKey(
        BuscaSalva,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="publicacoes",
        verbose_name="busca de origem",
    )
    link_afiliado = models.ForeignKey(
        LinkAfiliado,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="publicacoes",
        verbose_name="link de afiliado",
    )
    cupom = models.ForeignKey(
        Cupom,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="publicacoes",
        verbose_name="cupom aplicado",
    )
    estado = models.CharField(
        max_length=20,
        choices=EstadoPublicacao.choices,
        default=EstadoPublicacao.EM_REVISAO,
    )
    preco_referencia = models.DecimalField(
        "preço na curadoria (R$)",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    preco_final = models.DecimalField(
        "preço final com cupom (R$)",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    desconto_cupom = models.DecimalField(
        "abatimento do cupom (R$)",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    codigo_cupom_aplicado = models.CharField(
        "código de cupom anunciado",
        max_length=60,
        blank=True,
    )
    motivo_selecao = models.CharField("motivo verificável", max_length=500, blank=True)
    motivo_republicacao = models.CharField(
        "motivo da republicação",
        max_length=300,
        blank=True,
        help_text="Registrado automaticamente quando republicada em menos de 72h por nova queda relevante.",
    )
    motivo_decisao = models.CharField(
        "observação editorial ou motivo de descarte",
        max_length=500,
        blank=True,
        help_text="Registre por que descartou ou encerrou a oferta para refinar os filtros.",
    )
    texto_mensagem = models.TextField("mensagem preparada", blank=True)
    editorial = models.JSONField("origem da abertura", default=dict, blank=True, editable=False)
    gancho_criativo = models.CharField("gancho de abertura", max_length=180, blank=True)
    titulo_exibicao = models.CharField("título limpo exibido", max_length=300, blank=True)
    enviada_com_foto = models.BooleanField("enviada com foto (sendPhoto)", default=False)
    modo_entrega = models.CharField(
        "modo efetivo de entrega",
        max_length=16,
        choices=ModoEntregaPublicacao.choices,
        blank=True,
        default="",
        editable=False,
    )
    id_mensagem_externa = models.CharField(
        "ID da mensagem no canal",
        max_length=160,
        blank=True,
        help_text="No Telegram, guarda o message_id retornado pela API para evitar duplicidade.",
    )
    agendada_para = models.DateTimeField(
        "não enviar antes de",
        null=True,
        blank=True,
        help_text="Opcional. Se preenchido, o motor aguarda este horário antes de despachar a oferta aprovada.",
    )
    envio_reservado_em = models.DateTimeField("envio reservado em", null=True, blank=True)
    tentativa_envio_em = models.DateTimeField("última tentativa de envio", null=True, blank=True)
    detalhe_incerteza = models.CharField(
        "detalhe de tentativa incerta",
        max_length=500,
        blank=True,
        help_text="Preenchido quando o envio perde conexão ou sofre falha incerta; exige conferência no canal.",
    )
    criada_em = models.DateTimeField("criada em", default=timezone.now)
    publicada_em = models.DateTimeField("publicada em", null=True, blank=True)
    encerrada_em = models.DateTimeField("encerrada em", null=True, blank=True)

    class Meta:
        verbose_name = "publicação"
        verbose_name_plural = "publicações"
        ordering = ["-criada_em", "-pk"]
        indexes = [
            models.Index(fields=["estado", "-publicada_em", "-id"], name="fila_estado_publicada_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["oferta", "canal"],
                condition=models.Q(estado__in=["em_revisao", "aprovada", "envio_incerto"]),
                name="publicacao_aberta_unica_por_oferta_canal",
            ),
            models.UniqueConstraint(
                fields=["canal", "id_mensagem_externa"],
                condition=~models.Q(id_mensagem_externa=""),
                name="mensagem_externa_unica_por_canal",
            ),
            models.CheckConstraint(
                condition=models.Q(preco_referencia__gt=0),
                name="publicacao_preco_positivo",
            ),
            models.CheckConstraint(
                condition=models.Q(preco_final__isnull=True) | models.Q(preco_final__gt=0),
                name="publicacao_preco_final_positivo",
            ),
            models.CheckConstraint(
                condition=models.Q(desconto_cupom__gte=0),
                name="publicacao_desconto_cupom_nao_negativo",
            ),
        ]

    def reserva_corresponde(self, tentativa_id, instante):
        return (
            self.estado == EstadoPublicacao.ENVIO_INCERTO and not self.id_mensagem_externa
            and self.envio_reservado_em == instante and self.tentativa_id == tentativa_id
        )

    @property
    def destino_atual(self):
        if self.canal.tipo == TipoCanal.WHATSAPP and self.canal.envio_automatico_whatsapp:
            from .whatsapp import identidade_provedor

            provedor = identidade_provedor()
            if provedor:
                chave = f"{provedor}:{self.canal.identificador_externo}"
                return f"whatsapp:{sha256(chave.encode()).hexdigest()}"
        return f"{self.canal.tipo}:{self.canal.identificador_externo}"

    @property
    def resumo_editorial(self):
        from .editorial import resumo_editorial
        return resumo_editorial(self.editorial)

    def dados_produto(self, observacao):
        oferta = self.oferta
        return [
            oferta.plataforma, oferta.vendedor_id, oferta.anuncio_id, oferta.variante,
            oferta.titulo, observacao.titulo, str(observacao.preco_original or ""),
            *(["priceMin", str(observacao.preco_maximo_shopee or "")] if observacao.preco_minimo_shopee else []),
        ]

    def texto_protegido(self):
        """Somente uma abertura editorial pode ser acrescentada ao corpo do servidor."""
        from .curadoria import AVISO_ANTERIOR, prefixo_mensagem

        aviso = prefixo_mensagem(self.oferta.plataforma)
        padrao = self.texto_padrao.replace("\r\n", "\n")
        texto = self.texto_mensagem.replace("\r\n", "\n")
        if not padrao.strip() or AVISO_ANTERIOR in texto or (not aviso and padrao.startswith("Publicidade\n\n")):
            return False
        if not padrao.startswith(aviso) or not texto.startswith(aviso):
            return False
        if self.link_afiliado_id:
            links = re.findall(r"https?://[^\s]+", texto, flags=re.I)
            if links != [self.link_afiliado.url_afiliado]:
                return False
        if texto == padrao:
            return True
        abertura, separador, corpo = texto[len(aviso):].partition("\n\n")
        return bool(
            separador and corpo == padrao[len(aviso):] and 0 < len(abertura) <= 120
            and not re.search(r"[\r\n\d%$@:/]|https?|www\.|\w\.\w|cupom|desconto|preço|reais|grátis", abertura, re.I)
        )

    @property
    def preco_efetivo(self) -> Decimal:
        return self.preco_final if self.preco_final is not None else self.preco_referencia

    def clean(self):
        super().clean()
        for campo in (
            "codigo_cupom_aplicado",
            "motivo_selecao",
            "motivo_republicacao",
            "motivo_decisao",
            "texto_mensagem",
            "gancho_criativo",
            "titulo_exibicao",
            "id_mensagem_externa",
            "detalhe_incerteza",
        ):
            valor = getattr(self, campo, None)
            if isinstance(valor, str):
                setattr(self, campo, valor.strip())
        if isinstance(self.codigo_cupom_aplicado, str):
            self.codigo_cupom_aplicado = self.codigo_cupom_aplicado.upper()

        erros = {}
        if self.criada_em is None or not is_aware(self.criada_em):
            erros["criada_em"] = "A data de criação deve incluir o fuso horário."
        for campo_data in (
            "agendada_para",
            "envio_reservado_em",
            "tentativa_envio_em",
            "publicada_em",
            "encerrada_em",
        ):
            instante = getattr(self, campo_data)
            if instante is not None and not is_aware(instante):
                erros[campo_data] = "Informe data e hora com fuso horário."

        if self.oferta_id and self.canal_id:
            if not self.canal.aceita_plataforma(self.oferta.plataforma):
                erros["canal"] = "Este canal não está habilitado para a plataforma da oferta."

        if self.cupom_id and self.oferta_id:
            if self.cupom.plataforma != self.oferta.plataforma:
                erros["cupom"] = "O cupom selecionado pertence a outra plataforma."

        if self.link_afiliado_id:
            if self.oferta_id and self.link_afiliado.oferta_id != self.oferta_id:
                erros["link_afiliado"] = "O link de afiliado pertence a outra oferta."
            elif self.canal_id and self.link_afiliado.canal_id != self.canal_id:
                erros["link_afiliado"] = "O link de afiliado foi emitido para outro canal."

        if self.estado in {
            EstadoPublicacao.APROVADA,
            EstadoPublicacao.ENVIO_INCERTO,
            EstadoPublicacao.PUBLICADA,
        }:
            if not self.link_afiliado_id:
                erros["link_afiliado"] = (
                    "Vincule um link oficial de afiliado para este canal antes de aprovar ou publicar."
                )
            if not self.texto_mensagem:
                erros["texto_mensagem"] = "Prepare a mensagem antes de aprovar ou publicar."
            elif self.link_afiliado_id and self.link_afiliado.url_afiliado not in self.texto_mensagem:
                erros["texto_mensagem"] = (
                    "A mensagem deve incluir o link oficial de afiliado vinculado a este canal."
                )

        if self.estado == EstadoPublicacao.APROVADA and not self.texto_protegido():
            erros["texto_mensagem"] = "Preserve os dados da oferta. Edite somente a abertura ou gere uma nova prévia."

        if self.estado == EstadoPublicacao.PUBLICADA and self.publicada_em is None:
            erros["publicada_em"] = "Registre o horário efetivo da publicação."

        if erros:
            raise ValidationError(erros)

    def __str__(self):
        return f"{self.oferta.titulo} → {self.canal.nome} ({self.get_estado_display()})"


class ConfiguracaoMotor(models.Model):
    """Controle global único (pk=1) para pausar ou retomar todos os disparos do motor."""

    pausa_global = models.BooleanField(
        "pausar todos os envios do motor",
        default=False,
        help_text="Quando marcado, nenhum canal dispara mensagens automáticas até ser desmarcado.",
    )
    motivo_pausa = models.CharField("motivo da pausa global", max_length=240, blank=True)
    atualizado_em = models.DateTimeField("atualizado em", auto_now=True)
    falhas_motor = models.PositiveIntegerField(default=0, editable=False)
    retomar_motor_em = models.DateTimeField(null=True, blank=True, editable=False)
    servico_visto_em = models.DateTimeField(null=True, blank=True, editable=False)
    servico_id = models.CharField(max_length=32, blank=True, editable=False)

    class Meta:
        verbose_name = "configuração global do motor"
        verbose_name_plural = "configuração global do motor"
        permissions = [("operar_hub", "Pode operar o Achadinhos Hub")]

    def clean(self):
        super().clean()
        if isinstance(self.motivo_pausa, str):
            self.motivo_pausa = self.motivo_pausa.strip()

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def obter(cls) -> "ConfiguracaoMotor":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        situacao = "Pausado" if self.pausa_global else "Liberado"
        return f"Motor global ({situacao})"


class ExecucaoMotor(models.Model):
    """Registro auditável de cada ciclo do motor de fila e horários (simulação ou execução)."""

    class Modo(models.TextChoices):
        SIMULACAO = "simulacao", "Simulação"
        EXECUCAO = "execucao", "Execução real"

    class Estado(models.TextChoices):
        EM_ANDAMENTO = "em_andamento", "Em andamento"
        CONCLUIDA = "concluida", "Concluída"
        FALHA = "falha", "Falha"

    modo = models.CharField(max_length=16, choices=Modo.choices, default=Modo.SIMULACAO)
    estado = models.CharField(max_length=16, choices=Estado.choices, default=Estado.EM_ANDAMENTO)
    instante_referencia = models.DateTimeField("horário avaliado", default=timezone.now)
    iniciada_em = models.DateTimeField("iniciada em", default=timezone.now)
    concluida_em = models.DateTimeField("concluída em", null=True, blank=True)
    abastecidas = models.PositiveIntegerField("auto-enfileiradas pelas buscas", default=0)
    avaliadas = models.PositiveIntegerField("publicações aprovadas avaliadas", default=0)
    prontas_agora = models.PositiveIntegerField("liberadas neste ciclo", default=0)
    enviadas = models.PositiveIntegerField("enviadas com sucesso", default=0)
    retidas = models.PositiveIntegerField("retidas na fila", default=0)
    devolvidas_revisao = models.PositiveIntegerField("bloqueadas / devolvidas à revisão", default=0)
    erros = models.PositiveIntegerField("falhas no envio", default=0)
    coletas = models.PositiveIntegerField(default=0, editable=False)
    falhas_coleta = models.PositiveIntegerField(default=0, editable=False)
    ciclos = models.PositiveIntegerField(default=1, editable=False)
    continuo = models.BooleanField(default=False, editable=False)
    decisoes = models.JSONField("detalhamento por publicação", default=list, blank=True)
    resumo_erro = models.TextField("detalhe de falha", blank=True)

    class Meta:
        verbose_name = "execução do motor"
        verbose_name_plural = "execuções do motor"
        ordering = ["-iniciada_em", "-pk"]

    def __str__(self):
        return (
            f"{self.get_modo_display()} em {timezone.localtime(self.instante_referencia):%d/%m/%Y %H:%M} "
            f"({self.get_estado_display()})"
        )


class Instalacao(models.Model):
    """Um único cliente por banco em produção."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    cliente = models.CharField(max_length=31)
    dominio = models.CharField(max_length=253)
    criada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="instalacao_unica")]


class JanelaLogin(models.Model):
    chave = models.CharField(max_length=64, primary_key=True)
    expira_em = models.DateTimeField(db_index=True)
    tentativas = models.PositiveIntegerField(default=0)


class StatusConversaoShopee(models.TextChoices):
    PENDENTE = "pendente", "Pendente"
    APROVADA = "aprovada", "Aprovada"
    CANCELADA = "cancelada", "Cancelada"
    OUTRO = "outro", "Outro"


class ConversaoShopee(models.Model):
    """Registro idempotente de conversões da Shopee Affiliate Open API conciliadas por Sub_id."""

    conversion_id = models.CharField("ID da conversão Shopee", max_length=64, unique=True)
    status_bruto = models.CharField("status na Shopee", max_length=40, blank=True)
    status = models.CharField(
        "status normalizado",
        max_length=16,
        choices=StatusConversaoShopee.choices,
        default=StatusConversaoShopee.PENDENTE,
    )
    canal = models.ForeignKey(
        CanalDestino,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="conversoes_shopee",
        verbose_name="grupo atribuído",
    )
    sub_id_principal = models.CharField("Sub_id principal", max_length=60, blank=True)
    sub_ids = models.JSONField("Sub_ids recebidos", default=list, blank=True)
    utm_content = models.CharField("utmContent bruto", max_length=300, blank=True)
    comissao_total = models.DecimalField(
        "comissão total (R$)",
        max_digits=12,
        decimal_places=4,
        default=Decimal("0.0000"),
    )
    comissao_liquida = models.DecimalField(
        "comissão líquida (R$)",
        max_digits=12,
        decimal_places=4,
        null=True,
        blank=True,
    )
    valor_pedido = models.DecimalField(
        "valor do pedido (R$)",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    quantidade_itens = models.PositiveIntegerField("itens no pedido", default=0)
    resumo_item = models.CharField("primeiro item do pedido", max_length=300, blank=True)
    clicado_em = models.DateTimeField("clique em", null=True, blank=True)
    comprado_em = models.DateTimeField("compra em", null=True, blank=True)
    sincronizado_em = models.DateTimeField("sincronizado em", default=timezone.now)

    class Meta:
        verbose_name = "conversão Shopee"
        verbose_name_plural = "conversões Shopee"
        ordering = ["-comprado_em", "-pk"]
        indexes = [
            models.Index(fields=["-comprado_em", "status"], name="conv_shopee_compra_status_idx"),
            models.Index(fields=["canal", "-comprado_em"], name="conv_shopee_canal_compra_idx"),
        ]

    def __str__(self):
        destino = self.canal.nome if self.canal_id else "Sem atribuição"
        return f"{self.conversion_id} · {destino} · R$ {self.comissao_total:.2f}"
