from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError

from .conectores.mercado_livre import CATEGORIAS_RADAR_ML
from .models import BuscaSalva, CanalDestino, DIAS_SEMANA_OPCOES, Plataforma, TipoCanal


class GrupoHubForm(forms.ModelForm):
    dias = forms.MultipleChoiceField(
        label="Dias de publicação", choices=DIAS_SEMANA_OPCOES,
        widget=forms.CheckboxSelectMultiple,
    )
    intervalo = forms.DecimalField(
        label="Intervalo mínimo em minutos", min_value=1, max_value=1440,
        decimal_places=4, localize=True, widget=forms.TextInput(attrs={"inputmode": "decimal"}),
    )

    class Meta:
        model = CanalDestino
        fields = (
            "tipo", "nome", "identificador_externo", "janela_inicio", "janela_fim",
            "limite_diario", "operar_24h", "publico", "aceita_shopee",
            "aceita_mercado_livre", "aceita_amazon", "alternar_lojas", "enviar_foto",
            "termos_preferidos", "termos_excluidos", "preco_minimo_grupo", "preco_maximo_grupo",
            "ganho_minimo_shopee", "diversidade_posts", "quarentena_horas", "escopo_quarentena",
            "permitir_republicacao_queda",
            "estilo_mensagem", "usar_gancho_ia", "limpar_titulo_ia", "nicho_editorial", "tom_editorial",
            "tamanho_abertura", "emojis_editoriais", "evitar_na_abertura", "limite_ia_diario", "modelo_ia",
        )
        localized_fields = ("preco_minimo_grupo", "preco_maximo_grupo", "ganho_minimo_shopee")
        labels = {
            "tipo": "Aplicativo", "nome": "Nome do grupo", "identificador_externo": "Endereço do grupo",
            "janela_inicio": "Das", "janela_fim": "Até", "limite_diario": "Máximo de posts por dia",
            "operar_24h": "Publicar a qualquer horário", "publico": "Este é um grupo ou canal público",
            "aceita_shopee": "Shopee", "aceita_mercado_livre": "Mercado Livre",
            "aceita_amazon": "Amazon", "alternar_lojas": "Alternar lojas nas publicações",
            "enviar_foto": "Incluir foto do produto",
            "quarentena_horas": "Horas sem repetir",
            "escopo_quarentena": "Aplicar a janela",
            "permitir_republicacao_queda": "Permitir a mesma oferta antes do prazo se o preço cair pelo menos 10%",
        }
        widgets = {
            "janela_inicio": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
            "janela_fim": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
        }
        help_texts = {"identificador_externo": "", "publico": "", "enviar_foto": ""}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for campo in ("diversidade_posts", "quarentena_horas", "escopo_quarentena"):
            self.fields[campo].required = False
        for campo in ("estilo_mensagem", "tom_editorial", "tamanho_abertura", "emojis_editoriais", "limite_ia_diario"):
            self.fields[campo].required = False
        self.fields["estilo_mensagem"].choices = (
            ("classico", "Oferta detalhada · sem abertura"), ("destaque", "Oferta em blocos"),
            ("direto_rapido", "Oferta curta"), ("vitrine_desconto", "Oferta com destaque"),
        )
        self.fields["tipo"].choices = [(TipoCanal.WHATSAPP, "WhatsApp"), (TipoCanal.TELEGRAM, "Telegram")]
        self.initial["dias"] = self.instance.dias_ativos.split(",")
        self.initial["intervalo"] = (Decimal(self.instance.intervalo_minimo_segundos) / 60).quantize(Decimal(".0001")).normalize()
        if not self.instance.pk:
            self.initial.update(tipo=TipoCanal.WHATSAPP, publico=False, aceita_shopee=True, limite_diario=10,
                                intervalo=30, diversidade_posts=2, escopo_quarentena="anuncio",
                                estilo_mensagem="vitrine_desconto")

    def clean(self):
        dados = super().clean()
        for campo in ("diversidade_posts", "quarentena_horas", "escopo_quarentena"):
            if dados.get(campo) in (None, ""):
                dados[campo] = getattr(self.instance, campo)
        if "quarentena_horas" not in self.data and "permitir_republicacao_queda" not in self.data:
            dados["permitir_republicacao_queda"] = self.instance.permitir_republicacao_queda
        for campo in ("estilo_mensagem", "tom_editorial", "tamanho_abertura", "emojis_editoriais", "limite_ia_diario"):
            if dados.get(campo) in (None, ""):
                dados[campo] = getattr(self.instance, campo)
        if "estilo_mensagem" not in self.data:
            for campo in ("usar_gancho_ia", "limpar_titulo_ia", "modelo_ia", "nicho_editorial", "evitar_na_abertura"):
                if campo not in self.data:
                    dados[campo] = getattr(self.instance, campo)
        dias = dados.get("dias")
        intervalo = dados.get("intervalo")
        if dias:
            self.instance.dias_ativos = ",".join(dias)
        if intervalo is not None:
            self.instance.intervalo_minimo_segundos = round(intervalo * 60)
        if not dados.get("identificador_externo"):
            self.add_error("identificador_externo", "Escolha ou confirme o grupo antes de salvar.")
        if (
            dados.get("aceita_mercado_livre") and dados.get("publico") is False
        ):
            self.add_error("aceita_mercado_livre", "Use um destino público confirmado para o Mercado Livre.")
        return dados


CAMPOS_SHOPEE = ("categoria_shopee_id", "desconto_minimo_percentual", "avaliacao_minima", "vendas_minimas")


class FiltrosShopeeForm(forms.ModelForm):
    class Meta:
        model = BuscaSalva
        fields = (*CAMPOS_SHOPEE, "preco_maximo", "comissao_minima_percentual")
        localized_fields = ("preco_maximo", "comissao_minima_percentual", "avaliacao_minima")


class BuscaHubForm(forms.ModelForm):
    destinos = forms.ModelMultipleChoiceField(
        label="Grupos que recebem as ofertas", queryset=CanalDestino.objects.none(),
        widget=forms.CheckboxSelectMultiple,
    )
    termo = forms.CharField(label="O que procurar", max_length=160, required=False)
    modo = forms.ChoiceField(
        label="Publicação", choices=[("revisar", "Quero revisar antes de publicar"), ("auto", "Publicar automaticamente")],
        widget=forms.RadioSelect,
    )

    class Meta:
        model = BuscaSalva
        fields = ("nome", "plataforma", "termo", *FiltrosShopeeForm.Meta.fields,
                  "ordenacao_shopee", "categoria_radar", "intervalo_coleta_minutos")
        labels = {
            "nome": "Nome da busca", "plataforma": "Loja", "preco_maximo": "Preço máximo (R$)",
            "comissao_minima_percentual": "Comissão mínima (%)", "ordenacao_shopee": "Ordenar por",
            "categoria_radar": "Categoria no Mercado Livre", "intervalo_coleta_minutos": "Buscar a cada (minutos)",
        }
        localized_fields = FiltrosShopeeForm.Meta.localized_fields
        widgets = {"categoria_radar": forms.Select()}
        help_texts = {"comissao_minima_percentual": "", "preco_maximo": ""}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plataforma"].required = True
        self.fields["plataforma"].choices = Plataforma.choices
        self.fields["categoria_radar"].widget.choices = [("", "Escolha uma categoria"), *CATEGORIAS_RADAR_ML]
        self.fields["destinos"].queryset = CanalDestino.objects.filter(ativo=True).order_by("nome")
        if self.instance.pk:
            self.initial.update(destinos=[c.pk for c in self.instance.canais_alvo_ativos()], modo="revisar" if self.instance.modo_revisao else "auto")
        else:
            self.initial.update(plataforma=Plataforma.SHOPEE, modo="revisar")

    def clean(self):
        dados = super().clean()
        loja = dados.get("plataforma")
        destinos = list(dados.get("destinos") or [])
        if loja and any(not canal.aceita_plataforma(loja) for canal in destinos):
            self.add_error("destinos", "Escolha grupos habilitados para esta loja.")
        if loja != Plataforma.SHOPEE:
            for campo in CAMPOS_SHOPEE:
                dados[campo] = None
        elif not dados.get("termo") and not dados.get("categoria_shopee_id"):
            self.add_error("termo", "Informe um produto ou o ID da categoria na Shopee.")
        if loja == Plataforma.MERCADO_LIVRE and dados.get("categoria_radar") not in dict(CATEGORIAS_RADAR_ML):
            self.add_error("categoria_radar", "Escolha uma categoria para o radar.")
        self.instance.canal_destino = destinos[0] if destinos else None
        self.instance.modo_revisao = dados.get("modo") != "auto"
        self.instance.abastecer_fila = self.instance.abastecer_fila if self.instance.pk else True
        self.instance.auto_aprovar = self.instance.abastecer_fila and not self.instance.modo_revisao
        self.instance.coletar_shopee_automaticamente = loja == Plataforma.SHOPEE
        self.instance.apenas_elegiveis = True
        self.instance.apenas_disponiveis = True
        if {"plataforma", "termo", *FiltrosShopeeForm.Meta.fields, "ordenacao_shopee", "categoria_radar"}.intersection(self.changed_data):
            self.instance.ultima_coleta_remota_em = None
        return dados
