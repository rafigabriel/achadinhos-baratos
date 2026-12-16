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
        )
        labels = {
            "tipo": "Aplicativo", "nome": "Nome do grupo", "identificador_externo": "Endereço do grupo",
            "janela_inicio": "Das", "janela_fim": "Até", "limite_diario": "Máximo de posts por dia",
            "operar_24h": "Publicar a qualquer horário", "publico": "Este é um grupo ou canal público",
            "aceita_shopee": "Shopee", "aceita_mercado_livre": "Mercado Livre",
            "aceita_amazon": "Amazon", "alternar_lojas": "Alternar lojas nas publicações",
            "enviar_foto": "Incluir foto do produto",
        }
        widgets = {
            "janela_inicio": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
            "janela_fim": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
        }
        help_texts = {"identificador_externo": "", "publico": "", "enviar_foto": ""}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tipo"].choices = [(TipoCanal.WHATSAPP, "WhatsApp"), (TipoCanal.TELEGRAM, "Telegram")]
        self.initial["dias"] = self.instance.dias_ativos.split(",")
        self.initial["intervalo"] = (Decimal(self.instance.intervalo_minimo_segundos) / 60).quantize(Decimal(".0001")).normalize()
        if not self.instance.pk:
            self.initial.update(tipo=TipoCanal.WHATSAPP, publico=False, aceita_shopee=True, limite_diario=10, intervalo=30)

    def clean(self):
        dados = super().clean()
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
        fields = ("nome", "plataforma", "termo", "preco_maximo", "comissao_minima_percentual", "ordenacao_shopee", "categoria_radar", "intervalo_coleta_minutos")
        labels = {
            "nome": "Nome da busca", "plataforma": "Loja", "preco_maximo": "Preço máximo (R$)",
            "comissao_minima_percentual": "Comissão mínima (%)", "ordenacao_shopee": "Ordenar por",
            "categoria_radar": "Categoria no Mercado Livre", "intervalo_coleta_minutos": "Buscar a cada (minutos)",
        }
        localized_fields = ("preco_maximo", "comissao_minima_percentual")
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
        if loja == Plataforma.SHOPEE and not dados.get("termo"):
            self.add_error("termo", "Informe um produto ou categoria para procurar.")
        if loja == Plataforma.MERCADO_LIVRE and dados.get("categoria_radar") not in dict(CATEGORIAS_RADAR_ML):
            self.add_error("categoria_radar", "Escolha uma categoria para o radar.")
        self.instance.canal_destino = destinos[0] if destinos else None
        self.instance.modo_revisao = dados.get("modo") != "auto"
        self.instance.abastecer_fila = self.instance.abastecer_fila if self.instance.pk else True
        self.instance.auto_aprovar = self.instance.abastecer_fila and not self.instance.modo_revisao
        self.instance.coletar_shopee_automaticamente = loja == Plataforma.SHOPEE
        self.instance.apenas_elegiveis = True
        self.instance.apenas_disponiveis = True
        if {"plataforma", "termo", "preco_maximo", "comissao_minima_percentual", "ordenacao_shopee", "categoria_radar"}.intersection(self.changed_data):
            self.instance.ultima_coleta_remota_em = None
        return dados
