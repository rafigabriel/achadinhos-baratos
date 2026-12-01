from decimal import Decimal
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Case, Exists, F, IntegerField, OuterRef, Subquery, When
from django.utils import timezone
from django.utils.timezone import is_aware


class Plataforma(models.TextChoices):
    MERCADO_LIVRE = "mercado_livre", "Mercado Livre"
    SHOPEE = "shopee", "Shopee"


class TipoCanal(models.TextChoices):
    TELEGRAM = "telegram", "Canal de Telegram"
    WHATSAPP = "whatsapp", "Canal ou grupo de WhatsApp"
    VITRINE = "vitrine", "Vitrine própria"


class OrigemLink(models.TextChoices):
    PORTAL_MANUAL = "portal_manual", "Portal oficial (entrada assistida)"
    API_OFICIAL = "api_oficial", "API oficial"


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
    dominios = {"mercado_livre": "mercadolivre.com.br", "shopee": "shopee.com.br"}
    dominio = dominios.get(plataforma)
    if not dominio:
        return  # O campo plataforma tem validação independente.
    partes = _validar_estrutura_https(url)
    host = (partes.hostname or "") if partes else ""
    permitido = bool(partes and (host == dominio or host.endswith("." + dominio)))
    if not permitido:
        raise ValidationError({"url": "Use uma URL HTTPS do domínio brasileiro da plataforma."})


def validar_url_afiliado(plataforma, url):
    if plataforma not in {Plataforma.MERCADO_LIVRE, Plataforma.SHOPEE}:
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
    if not permitido:
        raise ValidationError({"url_afiliado": "Use um link HTTPS oficial de afiliado da plataforma."})


class OfertasQuerySet(models.QuerySet):
    def com_ultima_observacao(self):
        historico = Observacao.objects.filter(oferta_id=OuterRef("pk")).order_by("-observado_em")
        atuais = {
            nome: Subquery(historico.values(campo)[:1])
            for nome, campo in (
                ("preco_atual", "preco"),
                ("disponivel_atual", "disponivel"),
                ("posicao_atual", "posicao"),
                ("elegivel_atual", "elegivel"),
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

    def __str__(self):
        return f"{self.titulo} · {self.variante} ({self.get_plataforma_display()})"


class ExecucaoColeta(models.Model):
    """Uma consulta ao ranking oficial do Mercado Livre Brasil, identificada pelo operador."""

    class Estado(models.TextChoices):
        PENDENTE = "pendente", "Pendente"
        FALHA = "falha", "Falha"
        CONCLUIDA = "concluida", "Concluída"

    identificador = models.CharField("ID da coleta", max_length=80, primary_key=True)
    categoria_id = models.CharField("categoria do ranking MLB", max_length=40)
    limite = models.PositiveSmallIntegerField("limite de candidatos")
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.PENDENTE)
    iniciada_em = models.DateTimeField("primeira tentativa", default=timezone.now)
    concluida_em = models.DateTimeField("concluída em", null=True, blank=True)
    novas = models.PositiveIntegerField("observações novas", default=0)
    existentes = models.PositiveIntegerField("observações já existentes", default=0)
    ignorados = models.JSONField("motivos de descarte", default=list, blank=True)
    erro = models.TextField("última falha", blank=True)

    class Meta:
        verbose_name = "execução de coleta"
        verbose_name_plural = "execuções de coleta"
        ordering = ["-iniciada_em"]

    def __str__(self):
        return f"{self.identificador} · {self.categoria_id} ({self.get_estado_display()})"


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
    disponivel = models.BooleanField("disponível")
    titulo = models.CharField("título observado", max_length=300)
    categoria = models.CharField("categoria observada", max_length=160)
    url = models.URLField("URL observada", max_length=2048)
    posicao = models.PositiveIntegerField(
        "posição no ranking", null=True, blank=True, validators=[MinValueValidator(1)],
    )
    elegivel = models.BooleanField("elegível para comissão", null=True, blank=True)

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
    ativo = models.BooleanField(default=True)

    class Meta:
        verbose_name = "canal de destino"
        verbose_name_plural = "canais de destino"
        ordering = ["nome"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(aceita_mercado_livre=False) | models.Q(publico=True),
                name="canal_ml_exige_publico",
            ),
        ]

    def aceita_plataforma(self, plataforma):
        if plataforma == Plataforma.MERCADO_LIVRE:
            return self.aceita_mercado_livre
        if plataforma == Plataforma.SHOPEE:
            return self.aceita_shopee
        return False

    def clean(self):
        super().clean()
        if isinstance(self.nome, str):
            self.nome = self.nome.strip()
        if isinstance(self.identificador_externo, str):
            self.identificador_externo = self.identificador_externo.strip()
        if not self.nome:
            raise ValidationError({"nome": "Informe um nome válido para o canal."})
        if self.aceita_mercado_livre and not self.publico:
            raise ValidationError(
                {"publico": "O Mercado Livre exige que canais de divulgação sejam públicos e abertos."}
            )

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


class BuscaSalva(models.Model):
    nome = models.CharField(max_length=160, unique=True)
    plataforma = models.CharField(max_length=20, choices=Plataforma.choices, blank=True)
    categoria = models.CharField(max_length=160, blank=True)
    termo = models.CharField("termo no título", max_length=160, blank=True)
    preco_maximo = models.DecimalField(
        "preço máximo (R$)", max_digits=12, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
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

    class Meta:
        verbose_name = "busca salva"
        verbose_name_plural = "buscas salvas"

    def clean(self):
        super().clean()
        if (
            self.plataforma
            and self.canal_destino_id
            and not self.canal_destino.aceita_plataforma(self.plataforma)
        ):
            raise ValidationError(
                {"canal_destino": "O canal escolhido não está habilitado para a plataforma desta busca."}
            )

    def resultados(self):
        criterios = {"ultima_coleta__isnull": False}
        for consulta, valor in (
            ("plataforma", self.plataforma),
            ("categoria__iexact", self.categoria),
            ("titulo__icontains", self.termo),
            ("preco_atual__lte", self.preco_maximo),
            ("posicao_atual__lte", self.posicao_maxima),
            ("subida__gte", self.subida_minima),
        ):
            if valor is not None and valor != "":
                criterios[consulta] = valor
        if self.apenas_disponiveis:
            criterios["disponivel_atual"] = True
        if self.apenas_elegiveis:
            criterios["elegivel_atual"] = True
        return (
            Oferta.objects.com_ultima_observacao()
            .com_status_link(self.canal_destino)
            .filter(**criterios)
            .order_by("preco_atual", "pk")
        )

    def __str__(self):
        return self.nome


class Publicacao(models.Model):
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
    id_mensagem_externa = models.CharField(
        "ID da mensagem no canal",
        max_length=160,
        blank=True,
        help_text="No Telegram, guarda o message_id retornado pela API para evitar duplicidade.",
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
        ]

    def clean(self):
        super().clean()
        for campo in (
            "motivo_selecao",
            "motivo_republicacao",
            "motivo_decisao",
            "texto_mensagem",
            "id_mensagem_externa",
            "detalhe_incerteza",
        ):
            valor = getattr(self, campo, None)
            if isinstance(valor, str):
                setattr(self, campo, valor.strip())

        erros = {}
        if self.criada_em is None or not is_aware(self.criada_em):
            erros["criada_em"] = "A data de criação deve incluir o fuso horário."
        for campo_data in ("envio_reservado_em", "tentativa_envio_em", "publicada_em", "encerrada_em"):
            instante = getattr(self, campo_data)
            if instante is not None and not is_aware(instante):
                erros[campo_data] = "Informe data e hora com fuso horário."

        if self.oferta_id and self.canal_id:
            if not self.canal.aceita_plataforma(self.oferta.plataforma):
                erros["canal"] = "Este canal não está habilitado para a plataforma da oferta."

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
            else:
                if "publicidade" not in self.texto_mensagem.lower():
                    erros["texto_mensagem"] = (
                        "A mensagem deve conter a identificação explícita de publicidade."
                    )
                elif self.link_afiliado_id and self.link_afiliado.url_afiliado not in self.texto_mensagem:
                    erros["texto_mensagem"] = (
                        "A mensagem deve incluir o link oficial de afiliado vinculado a este canal."
                    )

        if self.estado == EstadoPublicacao.PUBLICADA and self.publicada_em is None:
            erros["publicada_em"] = "Registre o horário efetivo da publicação."

        if erros:
            raise ValidationError(erros)

    def __str__(self):
        return f"{self.oferta.titulo} → {self.canal.nome} ({self.get_estado_display()})"
