import re
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from .cupons import selecionar_melhor_cupom
from .curadoria import analisar_sinais_oferta, montar_mensagem_oferta
from .models import (
    ORDEM_BLOCOS_PADRAO,
    DIAS_SEMANA_OPCOES,
    BuscaSalva,
    CanalDestino,
    Cupom,
    EstadoPublicacao,
    LinkAfiliado,
    Oferta,
    Plataforma,
    Publicacao,
)
from .servicos import (
    PLACEHOLDER_LINK,
    _aplicar_calculo_cupom_em_publicacao,
    _resolver_copy_canal,
    registrar_observacao,
)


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


def _extrair_identidade_da_url(plataforma: str, url: str) -> tuple[str, str, str]:
    """Devolve (url_sem_fragmento, anuncio_sugerido, vendedor_sugerido)."""
    try:
        partes = urlsplit(url)
    except ValueError:
        return url, "", ""

    url_limpa = partes._replace(fragment="").geturl() if partes.fragment else url
    anuncio = ""
    vendedor = ""
    caminho = partes.path or ""
    params = parse_qs(partes.query or "")

    if plataforma == Plataforma.MERCADO_LIVRE:
        for texto_busca in (
            *(params.get("item_id", [])),
            *(params.get("wid", [])),
            *(params.get("pdp_filters", [])),
        ):
            achado = re.search(r"MLB-?(\d{5,20})", texto_busca, flags=re.IGNORECASE)
            if achado:
                anuncio = f"MLB{achado.group(1)}"
                break
        if not anuncio:
            achado_caminho = re.search(r"/(?:p/)?MLB-?(\d{5,20})\b", caminho, flags=re.IGNORECASE)
            if achado_caminho:
                anuncio = f"MLB{achado_caminho.group(1)}"

        achado_up = re.search(r"/up/(MLBU\d{5,24})\b", caminho, flags=re.IGNORECASE)
        if achado_up:
            vendedor = achado_up.group(1).upper()
        elif params.get("seller_id"):
            vendedor = params["seller_id"][0].strip()

    elif plataforma == Plataforma.SHOPEE:
        achado_prod = re.search(r"/product/(\d+)/(\d+)", caminho)
        if achado_prod:
            vendedor, anuncio = achado_prod.group(1), achado_prod.group(2)
        else:
            achado_slug = re.search(r"-i\.(\d+)\.(\d+)\b", caminho)
            if achado_slug:
                vendedor, anuncio = achado_slug.group(1), achado_slug.group(2)

    return url_limpa, anuncio, vendedor


class ObservacaoAssistidaForm(forms.Form):
    plataforma = forms.ChoiceField(label="Plataforma", choices=Plataforma.choices)
    anuncio_id = forms.CharField(
        label="ID do anúncio",
        max_length=120,
        required=False,
        help_text="Se ficar em branco, tenta extrair MLB... ou item_id automaticamente da URL.",
    )
    vendedor_id = forms.CharField(
        label="ID do vendedor",
        max_length=120,
        required=False,
        help_text="Se ficar em branco, extrai MLBU.../shop_id da URL quando disponível; caso contrário informe o apelido da loja.",
    )
    variante = forms.CharField(
        label="Variante",
        max_length=160,
        initial="padrao",
        help_text="Use padrao para anúncio sem variação ou identifique voltagem, cor ou tamanho.",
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
    imagem_url = forms.URLField(
        label="URL da foto do produto (opcional)",
        max_length=2048,
        required=False,
        widget=forms.URLInput(attrs={"size": 80}),
        help_text="Opcional (HTTPS de mlstatic.com ou shopee.com.br para envio da foto).",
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

    def clean(self):
        dados = super().clean()
        plataforma = dados.get("plataforma") or ""
        url = (dados.get("url") or "").strip()
        anuncio = (dados.get("anuncio_id") or "").strip()
        vendedor = (dados.get("vendedor_id") or "").strip()

        if url:
            url_limpa, anuncio_url, vendedor_url = _extrair_identidade_da_url(plataforma, url)
            dados["url"] = url_limpa
            if not anuncio and anuncio_url:
                anuncio = anuncio_url
            if not vendedor and vendedor_url:
                vendedor = vendedor_url

        dados["anuncio_id"] = anuncio
        dados["vendedor_id"] = vendedor
        if not anuncio:
            self.add_error(
                "anuncio_id",
                "Não foi possível extrair o ID do anúncio da URL; preencha-o manualmente.",
            )
        if not vendedor:
            self.add_error(
                "vendedor_id",
                "Informe o identificador ou apelido do vendedor (não encontrado na URL).",
            )
        return dados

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
            "imagem_url": oferta.imagem_url,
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
                obs_atual = analise.ultima_observacao
                link_ativo = oferta.links_afiliado.filter(canal=canal, ativo=True).first()
                calculo = selecionar_melhor_cupom(
                    oferta,
                    preco_bruto=obs_atual.preco,
                    categoria_atual=obs_atual.categoria,
                )
                abertura = _resolver_copy_canal(oferta, obs_atual, canal, permitir_ia=False)
                gancho, self.instance.titulo_exibicao = abertura
                self.instance.editorial = abertura.registro
                self.instance.estado = EstadoPublicacao.EM_REVISAO
                self.instance.preco_referencia = obs_atual.preco
                _aplicar_calculo_cupom_em_publicacao(self.instance, calculo)
                self.instance.motivo_selecao = analise.motivo_selecao
                self.instance.gancho_criativo = gancho
                self.instance.link_afiliado = link_ativo
                self.instance.texto_mensagem = montar_mensagem_oferta(
                    oferta,
                    link_ativo,
                    canal=canal,
                    analise=analise,
                    calculo_cupom=calculo,
                    gancho_criativo=gancho, titulo_exibicao=self.instance.titulo_exibicao,
                    placeholder_link=PLACEHOLDER_LINK,
                )
                self.instance.texto_padrao = self.instance.texto_mensagem
                self.instance.produto_revisado = self.instance.dados_produto(obs_atual)
                self.instance.estilo_publicacao = canal.estilo_mensagem
                self.instance.busca_apenas_referencia = bool(busca and not busca.abastecer_fila and not busca.tem_coleta_remota)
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


class CanalDestinoForm(forms.ModelForm):
    dias_ativos_opcoes = forms.MultipleChoiceField(
        label="Dias ativos da semana",
        choices=DIAS_SEMANA_OPCOES,
        widget=forms.CheckboxSelectMultiple,
        required=True,
        initial=["0", "1", "2", "3", "4", "5", "6"],
        help_text="Selecione em quais dias o motor está autorizado a iniciar turnos de envio neste canal.",
    )

    class Meta:
        model = CanalDestino
        fields = (
            "nome",
            "tipo",
            "identificador_externo",
            "publico",
            "aceita_mercado_livre",
            "aceita_shopee",
            "sub_id_padrao",
            "ativo",
            "pausado",
            "identidade_remetente",
            "fuso_horario",
            "dias_ativos_opcoes",
            "operar_24h",
            "janela_inicio",
            "janela_fim",
            "limite_diario",
            "intervalo_minimo_segundos",
            "variacao_maxima_segundos",
            "termos_preferidos", "termos_excluidos", "preco_minimo_grupo", "preco_maximo_grupo",
            "ganho_minimo_shopee", "diversidade_posts",
            "quarentena_horas",
            "escopo_quarentena",
            "permitir_republicacao_queda",
            "estilo_mensagem",
            "ordem_blocos",
            "enviar_foto",
            "usar_gancho_ia", "limpar_titulo_ia", "nicho_editorial", "tom_editorial",
            "tamanho_abertura", "emojis_editoriais", "evitar_na_abertura", "limite_ia_diario", "modelo_ia",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for campo_opc in ("estilo_mensagem", "ordem_blocos", "tom_editorial", "tamanho_abertura",
                          "emojis_editoriais", "limite_ia_diario"):
            if campo_opc in self.fields:
                self.fields[campo_opc].required = False
        if self.instance and self.instance.dias_ativos:
            atuais = [
                parte.strip()
                for parte in self.instance.dias_ativos.split(",")
                if parte.strip() != ""
            ]
            if atuais:
                self.fields["dias_ativos_opcoes"].initial = atuais

    def clean_estilo_mensagem(self):
        val = self.cleaned_data.get("estilo_mensagem")
        return val or "classico"

    def clean_ordem_blocos(self):
        val = (self.cleaned_data.get("ordem_blocos") or "").strip()
        return val or ORDEM_BLOCOS_PADRAO

    def clean(self):
        dados = super().clean()
        for campo in ("tom_editorial", "tamanho_abertura", "emojis_editoriais", "limite_ia_diario"):
            if dados.get(campo) in ("", None):
                dados[campo] = getattr(self.instance, campo)
        selecionados = dados.get("dias_ativos_opcoes") or []
        if selecionados:
            normalizado = ",".join(sorted(set(selecionados), key=int))
            dados["dias_ativos"] = normalizado
            self.instance.dias_ativos = normalizado
        else:
            self.instance.dias_ativos = ""
        return dados


class BuscaSalvaForm(forms.ModelForm):
    class Meta:
        model = BuscaSalva
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for campo_com_padrao in ("ordenacao_shopee", "intervalo_coleta_minutos"):
            if campo_com_padrao in self.fields:
                self.fields[campo_com_padrao].required = False

    def clean_ordenacao_shopee(self):
        val = self.cleaned_data.get("ordenacao_shopee")
        return val if val not in (None, "") else 2

    def clean_intervalo_coleta_minutos(self):
        val = self.cleaned_data.get("intervalo_coleta_minutos")
        return val if val not in (None, "") else 60

    def clean(self):
        dados = super().clean()
        plataforma = dados.get("plataforma") or ""
        extras = dados.get("canais_extras") or []
        if plataforma and extras:
            incompativeis = [c.nome for c in extras if not c.aceita_plataforma(plataforma)]
            if incompativeis:
                self.add_error(
                    "canais_extras",
                    f"Os seguintes canais não estão habilitados para a plataforma desta busca: {', '.join(incompativeis)}.",
                )
        return dados


class PublicacaoEdicaoForm(forms.ModelForm):
    class Meta:
        model = Publicacao
        fields = (
            "busca_origem",
            "agendada_para",
            "texto_mensagem",
            "id_mensagem_externa",
            "motivo_decisao",
        )
        widgets = {
            "texto_mensagem": forms.Textarea(attrs={"rows": 8, "cols": 80}),
            "motivo_decisao": forms.TextInput(attrs={"size": 80}),
        }


class CupomForm(forms.ModelForm):
    class Meta:
        model = Cupom
        fields = "__all__"
        widgets = {
            "anuncios_ids": forms.Textarea(attrs={"rows": 4, "cols": 70}),
            "observacao_condicao": forms.TextInput(attrs={"size": 60}),
        }
