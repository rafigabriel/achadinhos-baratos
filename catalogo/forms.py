from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from .curadoria import analisar_sinais_oferta, montar_mensagem_oferta
from .models import EstadoPublicacao, LinkAfiliado, Oferta, Plataforma, Publicacao
from .servicos import PLACEHOLDER_LINK, registrar_observacao


FORMATOS_DATA_HORA = [
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
]


def _instante_padrao():
    return timezone.localtime().replace(second=0, microsecond=0)


class ObservacaoAssistidaForm(forms.Form):
    plataforma = forms.ChoiceField(label="Plataforma", choices=Plataforma.choices)
    anuncio_id = forms.CharField(label="ID do anúncio", max_length=120)
    vendedor_id = forms.CharField(label="ID do vendedor", max_length=120)
    variante = forms.CharField(
        label="Variante",
        max_length=160,
        initial="padrao",
        help_text="Use padrao para anúncio sem variação ou identifique voltagem, cor ou kit.",
    )
    titulo = forms.CharField(
        label="Título do produto",
        max_length=300,
        widget=forms.TextInput(attrs={"size": 70}),
    )
    categoria = forms.CharField(
        label="Categoria",
        max_length=160,
        help_text="Use o mesmo nome adotado nas buscas salvas, como Casa e cozinha.",
    )
    url = forms.URLField(
        label="URL original do produto",
        max_length=2048,
        widget=forms.URLInput(attrs={"size": 80}),
        help_text="Endereço HTTPS direto do produto em mercadolivre.com.br ou shopee.com.br.",
    )
    observado_em = forms.DateTimeField(
        label="Observado em",
        initial=_instante_padrao,
        input_formats=FORMATOS_DATA_HORA,
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M",
            attrs={"type": "datetime-local"},
        ),
        help_text="Horário da conferência no fuso de São Paulo (ou informe data completa).",
    )
    preco = forms.DecimalField(
        label="Preço observado (R$)",
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.01"),
        localize=True,
    )
    disponivel = forms.BooleanField(
        label="Variante disponível em estoque",
        required=False,
        initial=True,
    )
    posicao = forms.IntegerField(
        label="Posição no ranking",
        min_value=1,
        required=False,
        help_text="Opcional. Informe apenas quando comparado no mesmo ranking da categoria.",
    )
    elegivel = forms.NullBooleanField(
        label="Elegível para comissão",
        required=False,
        help_text="Deixe como Desconhecido se ainda não conferiu na sua conta de afiliado.",
    )

    @classmethod
    def inicial_para_oferta(cls, oferta: Oferta) -> dict:
        ultima = oferta.observacoes.order_by("-observado_em").first()
        dados = {
            "plataforma": oferta.plataforma,
            "anuncio_id": oferta.anuncio_id,
            "vendedor_id": oferta.vendedor_id,
            "variante": oferta.variante,
            "titulo": oferta.titulo,
            "categoria": oferta.categoria,
            "url": oferta.url,
            "observado_em": _instante_padrao(),
            "disponivel": ultima.disponivel if ultima else True,
            "posicao": ultima.posicao if ultima else None,
            "elegivel": ultima.elegivel if ultima else None,
        }
        if ultima:
            dados["preco"] = ultima.preco
        return dados

    def registrar(self):
        try:
            return registrar_observacao(**self.cleaned_data)
        except ValidationError as exc:
            if hasattr(exc, "error_dict"):
                for campo, erros in exc.error_dict.items():
                    destino = campo if campo in self.fields else None
                    for erro in erros:
                        self.add_error(destino, erro)
            else:
                for mensagem in exc.messages:
                    self.add_error(None, mensagem)
            return None


class LinkAfiliadoForm(forms.ModelForm):
    url_original = forms.URLField(
        label="URL original consultada",
        max_length=2048,
        required=False,
        widget=forms.URLInput(attrs={"size": 80}),
        help_text="Opcional. Se ficar em branco, preenche automaticamente com a URL da oferta.",
    )
    substituir_ativo = forms.BooleanField(
        label="Substituir link ativo anterior deste canal",
        required=False,
        initial=False,
        help_text="Se marcado, desativa o link ativo anterior desta oferta no mesmo canal.",
    )
    confirmar_elegibilidade = forms.BooleanField(
        label="Confirmar elegibilidade para comissão na última observação",
        required=False,
        initial=False,
        help_text="Use após validar no portal oficial que o anúncio gerou link comissionado (atualiza apenas quando a elegibilidade estava em aberto).",
    )

    class Meta:
        model = LinkAfiliado
        fields = (
            "oferta",
            "conta",
            "canal",
            "url_original",
            "url_afiliado",
            "etiqueta",
            "origem",
            "gerado_em",
            "ativo",
            "substituir_ativo",
            "confirmar_elegibilidade",
        )
        widgets = {
            "url_afiliado": forms.URLInput(attrs={"size": 80}),
        }

    def _post_clean(self):
        if not self.cleaned_data.get("url_original") and self.cleaned_data.get("oferta"):
            oferta = self.cleaned_data["oferta"]
            self.cleaned_data["url_original"] = oferta.url

        excluir = self._get_validation_exclusions()
        for nome, campo in self.fields.items():
            if isinstance(campo, forms.models.InlineForeignKeyField):
                excluir.add(nome)

        try:
            self.instance = forms.models.construct_instance(
                self, self.instance, self._meta.fields, self._meta.exclude
            )
        except ValidationError as exc:
            self._update_errors(exc)

        try:
            self.instance.full_clean(
                exclude=excluir, validate_unique=False, validate_constraints=False
            )
        except ValidationError as exc:
            self._update_errors(exc)

        if not (self.cleaned_data.get("substituir_ativo") and self.cleaned_data.get("ativo")):
            try:
                self.instance.validate_constraints(exclude=excluir)
            except ValidationError as exc:
                mensagens = exc.message_dict if hasattr(exc, "message_dict") else {"__all__": exc.messages}
                texto = " ".join(
                    msg
                    for lista in mensagens.values()
                    for msg in (lista if isinstance(lista, list) else [lista])
                )
                if "link_ativo_unico_por_oferta_canal" in texto or "Link de afiliado com este" in texto or "Link afiliado com este" in texto:
                    self.add_error(
                        "canal",
                        "Já existe um link ativo para esta oferta neste canal. Marque a opção de substituir ou edite o link existente.",
                    )
                else:
                    self._update_errors(exc)

        if self._validate_unique:
            self.validate_unique()


class PublicacaoCriacaoForm(forms.ModelForm):
    class Meta:
        model = Publicacao
        fields = ("oferta", "canal", "busca_origem")

    def _post_clean(self):
        oferta = self.cleaned_data.get("oferta")
        canal = self.cleaned_data.get("canal")
        busca = self.cleaned_data.get("busca_origem")
        if oferta and canal:
            if not canal.ativo:
                self.add_error("canal", "Selecione um canal de destino ativo.")
            if busca and busca.plataforma and busca.plataforma != oferta.plataforma:
                self.add_error("busca_origem", "A busca informada pertence a outra plataforma.")
            analise = analisar_sinais_oferta(oferta)
            if analise.ultima_observacao is None:
                self.add_error(
                    "oferta",
                    "A oferta precisa ter ao menos uma observação antes de entrar na curadoria.",
                )
            else:
                link_ativo = oferta.links_afiliado.filter(canal=canal, ativo=True).first()
                self.instance.estado = EstadoPublicacao.EM_REVISAO
                self.instance.preco_referencia = analise.ultima_observacao.preco
                self.instance.motivo_selecao = analise.motivo_selecao
                self.instance.link_afiliado = link_ativo
                self.instance.texto_mensagem = montar_mensagem_oferta(
                    oferta,
                    link_ativo,
                    analise=analise,
                    placeholder_link=PLACEHOLDER_LINK,
                )
        if not self.errors:
            try:
                super()._post_clean()
            except ValidationError as exc:
                self._update_errors(exc)
        if any(
            "publicacao_aberta_unica_por_oferta_canal" in str(msg) or "Publicação com este" in str(msg)
            for lista in self.errors.values()
            for msg in lista
        ):
            self.errors.pop("__all__", None)
            self.add_error(
                "canal",
                "Esta oferta já possui uma publicação em revisão ou aprovada para este canal.",
            )


class PublicacaoEdicaoForm(forms.ModelForm):
    class Meta:
        model = Publicacao
        fields = ("busca_origem", "texto_mensagem", "id_mensagem_externa", "motivo_decisao")
        widgets = {
            "texto_mensagem": forms.Textarea(attrs={"rows": 8, "cols": 80}),
            "motivo_decisao": forms.TextInput(attrs={"size": 80}),
        }
