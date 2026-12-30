from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from statistics import median

from django.conf import settings
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone
from django.utils.formats import number_format

from .apresentacao import (
    formatar_gancho_publicacao,
    EMOJIS_GANCHO,
    limpar_titulo_seo_deterministico,
)
from .cupons import calcular_cupom_publicacao, CalculoCupom, avaliar_cupom_em_oferta, selecionar_melhor_cupom
from .preferencias import restricao_grupo
from .relevancia import incompatibilidade_busca
from .models import (
    ESTADOS_PUBLICACAO_ABERTA,
    Observacao,
    CanalDestino,
    Cupom,
    EstadoPublicacao,
    EstiloMensagemCanal,
    LinkAfiliado,
    Oferta,
    Plataforma,
    Publicacao,
    TipoCanal,
)


JANELA_HISTORICO_DIAS = 30
MINIMO_DIAS_DISTINTOS_MEDIANA = 7
JANELA_QUARENTENA_HORAS = 72
JANELA_VALIDADE_OBSERVACAO_HORAS = 6
FATOR_QUEDA_REPUBLICACAO = Decimal("0.90")


def formatar_reais(valor: Decimal) -> str:
    return number_format(valor, decimal_pos=2, use_l10n=True, force_grouping=True)


@dataclass(frozen=True)
class ResumoHistoricoPreco:
    mediana_30d: Decimal | None
    dias_distintos: int
    queda_comprovada: bool
    economia_reais: Decimal | None
    queda_percentual: int | None


@dataclass(frozen=True)
class AnaliseOferta:
    ultima_observacao: object | None
    historico: ResumoHistoricoPreco
    frases_verificaveis: tuple[str, ...]
    motivo_selecao: str


@dataclass(frozen=True)
class DiagnosticoPublicacao:
    ultima_observacao: object | None
    link_ativo: LinkAfiliado | None
    calculo_cupom: CalculoCupom | None
    cupom_alterado: bool
    bloqueios: tuple[str, ...]
    deve_voltar_revisao: bool
    motivo_retorno_revisao: str
    motivo_republicacao: str
    restricao_grupo: str = ""

    @property
    def pronta(self) -> bool:
        return not self.bloqueios and not self.deve_voltar_revisao


def _quantizar_centavos(valor) -> Decimal:
    return Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def calcular_historico_30_dias(oferta: Oferta, referencia_obs=None) -> ResumoHistoricoPreco:
    obs_ref = referencia_obs or oferta.observacoes.order_by("-observado_em").first()
    if obs_ref is None or obs_ref.preco_minimo_shopee:
        return ResumoHistoricoPreco(None, 0, False, None, None)

    inicio = obs_ref.observado_em - timedelta(days=JANELA_HISTORICO_DIAS)
    amostras = oferta.observacoes.filter(
        preco_minimo_shopee=False, observado_em__gte=inicio,
        observado_em__lte=obs_ref.observado_em,
    ).values_list("observado_em", "preco")

    por_dia: dict = {}
    for instante, preco in amostras:
        dia = timezone.localtime(instante).date()
        por_dia.setdefault(dia, []).append(preco)

    dias_distintos = len(por_dia)
    if not por_dia:
        return ResumoHistoricoPreco(None, 0, False, None, None)

    medianas_diarias = [_quantizar_centavos(median(valores)) for valores in por_dia.values()]
    mediana_30d = _quantizar_centavos(median(medianas_diarias))
    queda_comprovada = (
        dias_distintos >= MINIMO_DIAS_DISTINTOS_MEDIANA and obs_ref.preco < mediana_30d
    )
    if not queda_comprovada:
        return ResumoHistoricoPreco(mediana_30d, dias_distintos, False, None, None)

    economia = mediana_30d - obs_ref.preco
    percentual = int(
        ((economia / mediana_30d) * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )
    return ResumoHistoricoPreco(mediana_30d, dias_distintos, True, economia, percentual)


def analisar_sinais_oferta(oferta: Oferta) -> AnaliseOferta:
    ultimas = list(oferta.observacoes.order_by("-observado_em")[:2])
    if not ultimas:
        vazio = ResumoHistoricoPreco(None, 0, False, None, None)
        return AnaliseOferta(None, vazio, (), "Oferta sem observações registradas.")

    atual = ultimas[0]
    anterior = ultimas[1] if len(ultimas) > 1 else None
    historico = calcular_historico_30_dias(oferta, referencia_obs=atual)

    frases: list[str] = []
    if historico.queda_comprovada and historico.mediana_30d is not None:
        frases.append(
            f"A mediana que observamos para esta versão nos últimos 30 dias foi de "
            f"R$ {formatar_reais(historico.mediana_30d)} (queda de {historico.queda_percentual}%)."
        )

    if atual.preco_minimo_shopee:
        return AnaliseOferta(atual, historico, (), "Preço mínimo do anúncio na Shopee. Confira a opção e o estoque.")
    if (
        anterior is not None and not anterior.preco_minimo_shopee
        and anterior.categoria == atual.categoria
        and anterior.posicao is not None
        and atual.posicao is not None
        and anterior.posicao > atual.posicao
    ):
        frases.append(
            f"Subiu da {anterior.posicao}ª para a {atual.posicao}ª posição entre os mais vendidos de {atual.categoria}."
        )
    elif atual.posicao is not None:
        frases.append(f"Está na {atual.posicao}ª posição no ranking de {atual.categoria}.")

    if frases:
        motivo = " ".join(frases)
    else:
        motivo = f"Preço conferido em R$ {formatar_reais(atual.preco)} na categoria {atual.categoria}."

    return AnaliseOferta(atual, historico, tuple(frases), motivo)


def resolver_cupom_oferta(
    oferta: Oferta,
    *,
    observacao_atual=None,
    cupom_forcado: Cupom | None = None,
    cupom_preferido: Cupom | None = None,
    agora=None,
) -> CalculoCupom | None:
    obs = observacao_atual or oferta.observacoes.order_by("-observado_em").first()
    if obs is None:
        return None
    instante = agora or timezone.now()
    if cupom_forcado is not None:
        return avaliar_cupom_em_oferta(
            cupom_forcado,
            oferta,
            preco_bruto=obs.preco,
            categoria_atual=obs.categoria,
            agora=instante,
        )
    return selecionar_melhor_cupom(
        oferta,
        preco_bruto=obs.preco,
        categoria_atual=obs.categoria,
        cupom_preferido=cupom_preferido,
        agora=instante,
    )


def _percentual_desconto(preco_cortado: Decimal | None, preco_final: Decimal) -> int | None:
    if preco_cortado is None or preco_cortado <= preco_final:
        return None
    pct = ((preco_cortado - preco_final) / preco_cortado) * Decimal("100")
    return int(pct.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _resolver_preco_cortado_e_pct(
    *,
    atual,
    sinais: AnaliseOferta,
    preco_final: Decimal,
    tem_cupom: bool,
) -> tuple[Decimal | None, int | None]:
    preco_cortado: Decimal | None = None
    if atual.preco_minimo_shopee:
        return None, None
    preco_orig_obs = getattr(atual, "preco_original", None)
    if (
        sinais.historico.queda_comprovada
        and sinais.historico.mediana_30d is not None
        and sinais.historico.mediana_30d > preco_final
    ):
        preco_cortado = sinais.historico.mediana_30d
    if preco_orig_obs is not None and preco_orig_obs > preco_final:
        if preco_cortado is None or preco_orig_obs > preco_cortado:
            preco_cortado = preco_orig_obs
    if preco_cortado is None and tem_cupom and atual.preco > preco_final:
        preco_cortado = atual.preco

    pct = _percentual_desconto(preco_cortado, preco_final)
    return preco_cortado, (pct if pct is not None and pct >= 3 else None)


def _linha_cupom_conversao(cupom_calc: CalculoCupom | None, *, eh_whatsapp: bool) -> str:
    if cupom_calc is None or not cupom_calc.aplicavel or cupom_calc.cupom is None:
        return ""
    sufixo = f" ({cupom_calc.aviso_condicao})" if cupom_calc.aviso_condicao else ""
    codigo = cupom_calc.codigo_efetivo
    if codigo:
        destaque_cod = f"*{codigo}*" if eh_whatsapp else codigo
        return f"🎟️ Cupom: {destaque_cod}{sufixo}"
    texto_resgate = "_resgate no anúncio_" if eh_whatsapp else "resgate no anúncio"
    return f"🎟️ Cupom: {texto_resgate}{sufixo}"


AVISO_ANTERIOR = "Publicidade · Link de afiliado. Posso receber comissão pela compra."


def aviso_publicitario(plataforma):
    if plataforma == Plataforma.AMAZON:
        return "Publicidade · Como associado da Amazon, eu ganho com compras qualificadas."
    return ""


def prefixo_mensagem(plataforma):
    aviso = aviso_publicitario(plataforma)
    return aviso + "\n\n" if aviso else ""


def _gancho_vitrine(gancho):
    frase = EMOJIS_GANCHO.sub("", gancho).strip()
    if not frase:
        return ""
    emojis = "".join(EMOJIS_GANCHO.findall(gancho))
    return f"*{frase.upper()}* {emojis}".rstrip()


def montar_mensagem_oferta(oferta, link_afiliado=None, *, canal=None, **opcoes):
    texto = _montar_mensagem(oferta, link_afiliado, canal=canal, **opcoes)
    modo = getattr(canal, "emojis_editoriais", "padrao")
    if modo == "padrao" or oferta.plataforma == Plataforma.AMAZON:
        return texto
    linhas = []
    gancho = EMOJIS_GANCHO.sub("", opcoes.get("gancho_criativo") or "").strip().casefold()
    for linha in texto.split("\n"):
        prefixo, protocolo, destino = linha.partition("https://")
        limpa = (EMOJIS_GANCHO.sub("", prefixo) + protocolo + destino).strip()
        if modo == "discreto" and gancho and limpa.strip("*").casefold() == gancho:
            emoji = EMOJIS_GANCHO.search(linha)
            limpa = limpa + " " + (emoji[0] if emoji else "✨")
        linhas.append(limpa)
    return "\n".join(linhas)


def _montar_mensagem(
    oferta: Oferta,
    link_afiliado: LinkAfiliado | None = None,
    *,
    canal: CanalDestino | None = None,
    analise: AnaliseOferta | None = None,
    calculo_cupom: CalculoCupom | None = None,
    gancho_criativo: str | None = None,
    titulo_exibicao: str | None = None,
    agora=None,
    placeholder_link: str = "[vincule o link oficial de afiliado]",
) -> str:
    sinais = analise or analisar_sinais_oferta(oferta)
    atual = sinais.ultima_observacao
    if atual is None:
        return ""

    cupom_calc = calculo_cupom
    if cupom_calc is None:
        cupom_calc = resolver_cupom_oferta(oferta, observacao_atual=atual, agora=agora)

    aviso = prefixo_mensagem(oferta.plataforma)
    vitrine_wa = (getattr(canal, "tipo", "") == TipoCanal.WHATSAPP
                  and canal.estilo_mensagem == EstiloMensagemCanal.VITRINE_DESCONTO)
    rotulo_preco = "A partir de" if atual.preco_minimo_shopee else "Por"
    if atual.preco_minimo_shopee and not vitrine_wa:
        aviso += "Confira a opção, o conteúdo e o estoque no anúncio. A foto pode mostrar outra opção.\n\n"
    variante = oferta.variante.strip()
    sufixo_variante = f" ({variante})" if variante and variante.lower() != "padrao" else ""
    destino_loja = (
        "no Mercado Livre" if oferta.plataforma == Plataforma.MERCADO_LIVRE else "na Shopee"
    )
    instante_local = timezone.localtime(atual.observado_em)
    url_saida = link_afiliado.url_afiliado if link_afiliado is not None else placeholder_link
    if oferta.plataforma == Plataforma.AMAZON:
        return aviso + "\n\n".join((
            f"{atual.titulo}{sufixo_variante}",
            f"Ver na Amazon: {url_saida}",
        ))

    estilo = getattr(canal, "estilo_mensagem", EstiloMensagemCanal.CLASSICO)
    eh_whatsapp = getattr(canal, "tipo", "") == TipoCanal.WHATSAPP
    identidade_gancho = f"{oferta.plataforma}:{oferta.vendedor_id}:{oferta.anuncio_id}:{oferta.variante}"
    if (
        estilo in {EstiloMensagemCanal.DIRETO_RAPIDO, EstiloMensagemCanal.VITRINE_DESCONTO}
        and canal is not None
    ):
        gancho = (gancho_criativo or "").strip()
        tit_base = (titulo_exibicao or "").strip()
        if gancho_criativo is None:
            from .editorial import gerar_abertura
            gancho, tit_base = gerar_abertura(oferta, atual, canal, permitir_ia=False)
        if not tit_base:
            tit_base = limpar_titulo_seo_deterministico(atual.titulo) if canal.limpar_titulo_ia else atual.titulo

        titulo_final = f"{tit_base}{sufixo_variante}"
        tem_cupom = bool(cupom_calc is not None and cupom_calc.aplicavel)
        preco_final = cupom_calc.preco_final if tem_cupom else atual.preco
        preco_cortado, pct_off = _resolver_preco_cortado_e_pct(
            atual=atual,
            sinais=sinais,
            preco_final=preco_final,
            tem_cupom=tem_cupom,
        )
        linha_cupom = _linha_cupom_conversao(cupom_calc, eh_whatsapp=eh_whatsapp)
        if vitrine_wa:
            gancho = _gancho_vitrine(gancho)
        else:
            gancho = formatar_gancho_publicacao(
                gancho, identidade=identidade_gancho, desconto_pct=pct_off, negrito=eh_whatsapp,
            )

        if estilo == EstiloMensagemCanal.DIRETO_RAPIDO:
            sufixo_pct = f" (-{pct_off}%)" if pct_off else ""
            if preco_cortado is not None:
                if eh_whatsapp:
                    linha_preco = (
                        f"💵 De ~R$ {formatar_reais(preco_cortado)}~ por "
                        f"*R$ {formatar_reais(preco_final)}*{sufixo_pct}"
                    )
                else:
                    linha_preco = (
                        f"💵 De R$ {formatar_reais(preco_cortado)} por "
                        f"R$ {formatar_reais(preco_final)}{sufixo_pct}"
                    )
            else:
                linha_preco = (
                    f"💵 *{rotulo_preco} R$ {formatar_reais(preco_final)}*"
                    if eh_whatsapp
                    else f"💵 {rotulo_preco} R$ {formatar_reais(preco_final)}"
                )

            bloco_preco = f"{linha_preco}\n{linha_cupom}" if linha_cupom else linha_preco
            rodape = (
                "⚠️ _Sujeito a alteração de preço e estoque_"
                if eh_whatsapp
                else "⚠️ Sujeito a alteração de preço e estoque"
            )
            return aviso + "\n\n".join(
                [
                    *([gancho] if gancho else []),
                    titulo_final,
                    bloco_preco,
                    f"👉 {url_saida}",
                    rodape,
                ]
            )

        # Estilo VITRINE_DESCONTO
        linhas_preco_vitrine: list[str] = []
        if preco_cortado is not None:
            if pct_off and not eh_whatsapp:
                linhas_preco_vitrine.append(f"😱🔻 {pct_off}% DE DESCONTO")
            linhas_preco_vitrine.append(
                f"De: ~R$ {formatar_reais(preco_cortado)}~"
                if eh_whatsapp
                else f"De: R$ {formatar_reais(preco_cortado)}"
            )
        rotulo_vitrine = rotulo_preco if atual.preco_minimo_shopee else "Por:"
        linhas_preco_vitrine.append(
            f"💥 *{rotulo_vitrine} R$ {formatar_reais(preco_final)}*"
            if eh_whatsapp
            else f"💥 {rotulo_vitrine} R$ {formatar_reais(preco_final)}"
        )
        if linha_cupom:
            linhas_preco_vitrine.append(linha_cupom)

        if eh_whatsapp and atual.preco_minimo_shopee:
            linhas_preco_vitrine.append("Confira a opção no anúncio. A foto pode mostrar outra opção.")

        cta_vitrine = (
            f"🛒 *Compre aqui:* {url_saida}"
            if eh_whatsapp
            else f"🛒 Compre aqui:\n{url_saida}"
        )
        rodape_vitrine = (
            "⚠️ *Promoção sujeita à alteração de preço e estoque do site*"
            if eh_whatsapp
            else "⚠️ Promoção sujeita à alteração de preço e estoque do site"
        )
        return aviso + "\n\n".join(
            [
                *([gancho] if gancho else []),
                f"🛍️ {titulo_final}",
                "\n".join(linhas_preco_vitrine),
                cta_vitrine,
                rodape_vitrine,
            ]
        )
    if estilo == EstiloMensagemCanal.DESTAQUE and canal is not None:
        blocos = canal.blocos_layout_efetivos()
        gancho = (gancho_criativo or "").strip()
        if gancho_criativo is None and "gancho" in blocos:
            from .editorial import gerar_abertura
            gancho, titulo_exibicao = gerar_abertura(oferta, atual, canal, permitir_ia=False)

        tem_cupom = bool(cupom_calc is not None and cupom_calc.aplicavel)
        preco_final = cupom_calc.preco_final if tem_cupom else atual.preco
        preco_cortado: Decimal | None = None
        if (
            sinais.historico.queda_comprovada
            and sinais.historico.mediana_30d is not None
            and sinais.historico.mediana_30d > preco_final
        ):
            preco_cortado = sinais.historico.mediana_30d
        elif tem_cupom and not atual.preco_minimo_shopee and atual.preco > preco_final:
            preco_cortado = atual.preco
        gancho = formatar_gancho_publicacao(
            gancho, identidade=identidade_gancho,
            desconto_pct=_percentual_desconto(preco_cortado, preco_final), negrito=eh_whatsapp,
        )

        mapa_blocos: dict[str, str] = {
            "categoria": atual.categoria,
            "gancho": gancho,
            "titulo": f"{titulo_exibicao or atual.titulo}{sufixo_variante}",
            "preco": (
                f"De R$ {formatar_reais(preco_cortado)}\nPor R$ {formatar_reais(preco_final)}"
                if preco_cortado is not None
                else f"{rotulo_preco} R$ {formatar_reais(preco_final)}"
            ),
            "cupom": cupom_calc.instrucao_mensagem if tem_cupom else "",
            "sinais": " ".join(sinais.frases_verificaveis) if sinais.frases_verificaveis else "",
            "conferencia": f"Conferido em {instante_local:%d/%m/%Y} às {instante_local:%H}h{instante_local:%M}.",
            "link": f"Compre aqui: {url_saida}",
        }

        paragrafos: list[str] = []
        agrupados_topo: list[str] = []
        for idx, chave in enumerate(blocos):
            conteudo = (mapa_blocos.get(chave) or "").strip()
            if not conteudo:
                continue
            # Mantém categoria e gancho juntos no cabeçalho quando consecutivos no topo
            if chave in {"categoria", "gancho"} and idx <= 1 and len(agrupados_topo) < 2:
                agrupados_topo.append(conteudo)
                continue
            if agrupados_topo:
                paragrafos.append("\n".join(agrupados_topo))
                agrupados_topo = []
            # Junta cupom logo abaixo do bloco de preço quando vierem em sequência
            if chave == "cupom" and paragrafos and idx > 0 and blocos[idx - 1] == "preco":
                paragrafos[-1] = f"{paragrafos[-1]}\n{conteudo}"
            else:
                paragrafos.append(conteudo)
        if agrupados_topo:
            paragrafos.append("\n".join(agrupados_topo))
        return aviso + "\n\n".join(paragrafos)

    if atual.preco_minimo_shopee:
        linhas = [atual.categoria, f"{atual.titulo}{sufixo_variante} — A partir de R$ {formatar_reais(cupom_calc.preco_final if cupom_calc and cupom_calc.aplicavel else atual.preco)}."]
        if cupom_calc and cupom_calc.aplicavel:
            linhas.append(cupom_calc.instrucao_mensagem)
    elif cupom_calc is not None and cupom_calc.aplicavel:
        preco_base_cortado = (
            sinais.historico.mediana_30d
            if (
                sinais.historico.queda_comprovada
                and sinais.historico.mediana_30d is not None
                and sinais.historico.mediana_30d > atual.preco
            )
            else atual.preco
        )
        linhas = [
            atual.categoria,
            (
                f"{atual.titulo}{sufixo_variante} — "
                f"De R$ {formatar_reais(preco_base_cortado)} por R$ {formatar_reais(cupom_calc.preco_final)}."
            ),
            cupom_calc.instrucao_mensagem,
        ]
    else:
        linhas = [
            atual.categoria,
            f"{atual.titulo}{sufixo_variante} — R$ {formatar_reais(atual.preco)}.",
        ]

    if sinais.frases_verificaveis:
        linhas.append(" ".join(sinais.frases_verificaveis))
    linhas.extend(
        [
            f"Conferido em {instante_local:%d/%m/%Y} às {instante_local:%H}h{instante_local:%M}.",
            f"Ver {destino_loja} → {url_saida}",
        ]
    )
    return aviso + "\n".join(linhas)


def obter_minutos_validade_observacao() -> int:
    minutos = getattr(settings, "ACHADINHOS_VALIDADE_OBSERVACAO_MINUTOS", None)
    if minutos is not None:
        return max(1, int(minutos))
    horas = max(
        1,
        int(getattr(settings, "ACHADINHOS_VALIDADE_OBSERVACAO_HORAS", JANELA_VALIDADE_OBSERVACAO_HORAS)),
    )
    return horas * 60


def obter_horas_validade_observacao() -> int:
    return max(1, obter_minutos_validade_observacao() // 60)


def avaliar_repeticao(canal, anterior, mesma_oferta, preco_final):
    """Devolve o bloqueio ou a justificativa para a exceção de preço."""
    horas = canal.quarentena_horas
    preco = anterior.preco_efetivo
    rotulo = "Oferta já publicada" if mesma_oferta else "Anúncio já publicado"
    base = f"{rotulo} neste canal há menos de {horas}h (R$ {formatar_reais(preco)})"
    if not canal.permitir_republicacao_queda:
        return f"{base}. Repetição antecipada desativada no canal.", ""
    if not mesma_oferta:
        return f"{base}. Outra variante não comprova queda de preço.", ""
    if preco_final > preco * FATOR_QUEDA_REPUBLICACAO:
        return f"{base} sem nova queda mínima de 10%.", ""
    queda = ((preco - preco_final) * 100 / preco).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return "", (
        f"Nova queda de {queda}% em relação à publicação anterior de "
        f"R$ {formatar_reais(preco)} dentro da janela de {horas}h."
    )


def ultimas_observacoes(ofertas):
    ultima = Observacao.objects.filter(oferta_id=OuterRef("oferta_id")).order_by("-observado_em", "-pk")
    return {
        obs.oferta_id: obs for obs in Observacao.objects.filter(
            oferta_id__in=ofertas, pk=Subquery(ultima.values("pk")[:1]),
        )
    }


class LeituraFila:
    """Dados transitórios para uma seleção ou projeção. Nunca usados na reserva."""

    def __init__(self, publicacoes, instante, *, selecao=False):
        canais = {p.canal_id: p.canal for p in publicacoes}
        ofertas = {p.oferta_id: p.oferta for p in publicacoes}
        self.observacoes = ultimas_observacoes(ofertas)
        self.links = {
            (link.canal_id, link.oferta_id): link for link in LinkAfiliado.objects.filter(
                canal_id__in=canais, oferta_id__in=ofertas, ativo=True,
            ).select_related("conta")
        }
        self.cupons = list(Cupom.objects.filter(ativo=True, somente_primeira_compra=False))
        self.anteriores = {}
        self.abertas = {}
        self.descartadas = set()
        self.incertas = set()
        if not canais:
            return
        limite = instante - timedelta(hours=max(c.quarentena_horas for c in canais.values()))
        filtro = Q(estado__in=[EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA],
                   publicada_em__gt=limite, publicada_em__lte=instante) | Q(estado=EstadoPublicacao.ENVIO_INCERTO)
        if selecao:
            final = Publicacao.objects.filter(canal_id=OuterRef("canal_id"), oferta_id=OuterRef("oferta_id"))
            filtro |= Q(estado__in=ESTADOS_PUBLICACAO_ABERTA) | Q(
                estado=EstadoPublicacao.DESCARTADA, pk=Subquery(final.values("pk")[:1]),
            )
        anteriores = Publicacao.objects.filter(
            filtro, canal_id__in=canais, oferta__anuncio_id__in={o.anuncio_id for o in ofertas.values()},
        ).select_related("oferta").only(
            "canal_id", "oferta_id", "oferta__plataforma", "oferta__anuncio_id", "estado",
            "publicada_em", "preco_final", "preco_referencia", "busca_origem_id",
        ).order_by("-publicada_em", "-pk")
        for pub in anteriores:
            canal = canais[pub.canal_id]
            chave = self.chave(canal, pub.oferta)
            if pub.estado == EstadoPublicacao.DESCARTADA:
                self.descartadas.add((canal.pk, pub.oferta_id))
            elif pub.estado in ESTADOS_PUBLICACAO_ABERTA:
                self.abertas[chave] = pub
                if pub.estado == EstadoPublicacao.ENVIO_INCERTO:
                    self.incertas.add(chave)
            elif pub.publicada_em > instante - timedelta(hours=canal.quarentena_horas):
                self.anteriores.setdefault(chave, pub)

    def conferir_buscas(self, publicacoes, instante):
        self.aceitas = set()
        self.destinos = {}
        grupos = defaultdict(list)
        for pub in publicacoes:
            busca = pub.busca_origem
            if busca and not busca.excluida_em:
                grupos[busca, busca.preserva_descoberta(pub)].append(pub)
                if busca.canal_destino_id != pub.canal_id and busca.pk not in self.destinos:
                    self.destinos[busca.pk] = set(busca.canais_extras.values_list("pk", flat=True))
        for (busca, descoberta), itens in grupos.items():
            qs = busca.filtrar_catalogo(instante, descoberta_valida=descoberta)
            ids = set(qs.filter(pk__in=[p.oferta_id for p in itens]).values_list("pk", flat=True))
            self.aceitas.update(p.pk for p in itens if p.oferta_id in ids)

    def atende_busca(self, pub, preco_final):
        busca = pub.busca_origem
        return pub.pk in self.aceitas and (
            busca.preco_maximo is None or not busca.considerar_cupom_no_preco_maximo
            or preco_final <= busca.preco_maximo
        )

    @staticmethod
    def chave(canal, oferta):
        if canal.escopo_quarentena == "anuncio":
            return canal.pk, oferta.plataforma, oferta.anuncio_id
        return canal.pk, oferta.pk


def diagnosticar_lote(publicacoes, instante):
    if not publicacoes:
        return {}
    leitura = LeituraFila(publicacoes, instante)
    leitura.conferir_buscas(publicacoes, instante)
    return {p.pk: diagnosticar_publicacao(p, agora=instante, leitura=leitura) for p in publicacoes}


def diagnosticar_publicacao(
    publicacao: Publicacao, *, agora=None, leitura=None, candidata=False, pode_emitir_link=False,
) -> DiagnosticoPublicacao:
    instante = agora or timezone.now()
    oferta = publicacao.oferta
    canal = publicacao.canal
    revisao_assistida = candidata and not publicacao.busca_origem.auto_aprovar
    bloqueios: list[str] = []
    deve_voltar = False
    motivo_retorno = ""
    motivo_republicacao = ""

    if publicacao.estado in {EstadoPublicacao.DESCARTADA, EstadoPublicacao.EXPIRADA}:
        bloqueios.append(f"A publicação já está {publicacao.get_estado_display().lower()}.")
    elif publicacao.estado == EstadoPublicacao.ENVIO_INCERTO or publicacao.envio_reservado_em is not None:
        bloqueios.append(
            "Há uma tentativa de envio com resultado incerto neste canal. Confira se a mensagem saiu antes de confirmar ou liberar nova tentativa."
        )

    if not canal.ativo:
        bloqueios.append("O canal de destino está inativo.")
    if canal.requer_confirmacao_whatsapp:
        bloqueios.append("A conexão do WhatsApp mudou. Confirme o grupo no Hub antes de enviar.")
    if not canal.aceita_plataforma(oferta.plataforma):
        bloqueios.append("O canal de destino não está habilitado para a plataforma desta oferta.")
    busca_excluida = bool(publicacao.busca_origem_id and publicacao.busca_origem.excluida_em)
    if busca_excluida:
        bloqueios.append("A busca automática que preparou esta oferta foi excluída.")

    elif publicacao.busca_origem_id:
        busca = publicacao.busca_origem
        motivo = incompatibilidade_busca(busca.termo or busca.categoria, oferta.titulo)
        if motivo and not publicacao.busca_apenas_referencia:
            bloqueios.append(motivo)
        if not publicacao.busca_apenas_referencia and not busca.abastecer_fila:
            bloqueios.append("A busca automática de origem está pausada.")
        if not candidata and busca.canal_destino_id != publicacao.canal_id:
            vinculado = (canal.pk in leitura.destinos[busca.pk] if leitura else
                         busca.canais_extras.filter(pk=canal.pk).exists())
            if not vinculado:
                bloqueios.append("O grupo foi removido dos destinos desta busca.")
    if publicacao.destino_aprovado and publicacao.destino_aprovado != publicacao.destino_atual:
        bloqueios.append("O endereço do grupo mudou. Revise o destino antes de aprovar novamente.")

    minutos_validade = obter_minutos_validade_observacao()
    rotulo_validade = (
        f"{minutos_validade // 60}h"
        if minutos_validade % 60 == 0
        else f"{minutos_validade} minutos"
    )
    limite_validade = instante - timedelta(minutes=minutos_validade)

    ultima = (leitura.observacoes.get(oferta.pk) if leitura else oferta.observacoes.order_by("-observado_em").first())
    calculo_cupom: CalculoCupom | None = None
    cupom_alterado = False
    restricao = ""
    if ultima is None:
        bloqueios.append("A oferta não possui observações registradas.")
    else:
        if publicacao.produto_revisado and publicacao.produto_revisado != publicacao.dados_produto(ultima):
            bloqueios.append("Os dados do produto mudaram. Confira a variante e gere uma nova prévia.")
        calculo_cupom = calcular_cupom_publicacao(
            publicacao, ultima, instante, candidatos=leitura.cupons if leitura else None,
        )
        restricao = restricao_grupo(
            canal, oferta.plataforma, ultima.titulo, calculo_cupom.preco_final, ultima.taxa_comissao,
        )
        if restricao:
            bloqueios.append(restricao)
        if publicacao.modo_cupom == "especifico" and not calculo_cupom.aplicavel:
            bloqueios.append(calculo_cupom.motivo_inelegibilidade or "Cupom selecionado indisponível.")
        novo_cupom_id = calculo_cupom.cupom.pk if calculo_cupom.aplicavel and calculo_cupom.cupom else None
        preco_final_gravado = (
            publicacao.preco_final if publicacao.preco_final is not None else publicacao.preco_referencia
        )
        cupom_alterado = (
            publicacao.cupom_id != novo_cupom_id
            or preco_final_gravado != calculo_cupom.preco_final
            or (publicacao.codigo_cupom_aplicado or "") != calculo_cupom.codigo_efetivo
        )

        if ultima.observado_em > instante:
            bloqueios.append("A última observação possui data futura. Confira a data e o fuso na fonte.")
        if ultima.oferta_ate and ultima.oferta_ate <= instante:
            bloqueios.append("A oferta expirou na Shopee.")
        if not ultima.disponivel or ultima.estoque_confirmado is False:
            bloqueios.append("A variante está indisponível na última observação.")
        if ultima.elegivel is not True and not (revisao_assistida and ultima.elegivel is None):
            bloqueios.append(
                "Confirme a elegibilidade para comissão na última observação antes de aprovar ou publicar."
            )
        if ultima.preco > publicacao.preco_referencia:
            deve_voltar = True
            motivo_retorno = (
                f"O preço subiu de R$ {formatar_reais(publicacao.preco_referencia)} "
                f"para R$ {formatar_reais(ultima.preco)} na coleta mais recente."
            )
        elif (
            ultima.preco < publicacao.preco_referencia
            and publicacao.estado == EstadoPublicacao.APROVADA
        ):
            deve_voltar = True
            motivo_retorno = (
                f"O preço caiu de R$ {formatar_reais(publicacao.preco_referencia)} "
                f"para R$ {formatar_reais(ultima.preco)} na coleta mais recente."
            )
        elif (
            publicacao.busca_origem_id
            and not candidata  # A seleção já veio de busca.resultados() neste lote.
            and not busca_excluida
            and not (
                leitura.atende_busca(publicacao, calculo_cupom.preco_final) if leitura else
                publicacao.busca_origem.resultados(
                    agora=instante, revalidar=publicacao, preco_final=calculo_cupom.preco_final,
                ).exists()
            )
        ):
            deve_voltar = True
            if publicacao.cupom_id and not calculo_cupom.aplicavel and publicacao.busca_origem.preco_maximo:
                motivo_retorno = (
                    f"O cupom anterior perdeu validade e o preço cheio (R$ {formatar_reais(ultima.preco)}) "
                    f"excede o limite de R$ {formatar_reais(publicacao.busca_origem.preco_maximo)} da busca "
                    f"'{publicacao.busca_origem.nome}'."
                )
            else:
                motivo_retorno = (
                    f"A oferta deixou de atender aos filtros da busca '{publicacao.busca_origem.nome}'."
                )
        elif ultima.observado_em < limite_validade:
            coleta_local = timezone.localtime(ultima.observado_em)
            aviso_idade = (
                f"Observação vencida: a última conferência desta oferta foi em "
                f"{coleta_local:%d/%m/%Y} às {coleta_local:%H}h{coleta_local:%M} "
                f"(validade máxima de {rotulo_validade})."
            )
            if publicacao.estado == EstadoPublicacao.APROVADA:
                deve_voltar = True
                motivo_retorno = aviso_idade
            else:
                bloqueios.append(f"{aviso_idade} Registre uma nova observação antes de aprovar ou publicar.")

    link_ativo = leitura.links.get((canal.pk, oferta.pk)) if leitura else (
        oferta.links_afiliado.select_related("conta")
        .filter(canal=canal, ativo=True)
        .first()
    )
    if link_ativo is None:
        if not (revisao_assistida or (candidata and pode_emitir_link)):
            bloqueios.append("Não há link oficial de afiliado ativo para esta oferta neste canal.")
    elif not link_ativo.conta.ativa:
        bloqueios.append("A conta de afiliado associada ao link está inativa.")
    elif publicacao.link_afiliado_id and publicacao.link_afiliado_id != link_ativo.pk:
        bloqueios.append("O link da oferta mudou. Gere uma nova prévia para revisar o destino.")

    if publicacao.estado == EstadoPublicacao.APROVADA and not publicacao.texto_protegido():
        bloqueios.append("A mensagem diverge da prévia comercial. Gere outra prévia antes de aprovar.")

    if ultima is not None:
        horas_quarentena = int(getattr(canal, "quarentena_horas", None) or JANELA_QUARENTENA_HORAS)
        escopo_anuncio = getattr(canal, "escopo_quarentena", "variante") == "anuncio"
        limite_quarentena = instante - timedelta(hours=horas_quarentena)
        filtro_escopo = (
            {"oferta__plataforma": oferta.plataforma, "oferta__anuncio_id": oferta.anuncio_id}
            if escopo_anuncio
            else {"oferta": oferta}
        )
        if leitura:
            chave = leitura.chave(canal, oferta)
            incerta_mesmo_anuncio = escopo_anuncio and chave in leitura.incertas
            anterior_recente = leitura.anteriores.get(chave)
        else:
            anteriores = Publicacao.objects.exclude(pk=publicacao.pk).filter(**filtro_escopo, canal=canal)
            incerta_mesmo_anuncio = escopo_anuncio and anteriores.filter(
                estado=EstadoPublicacao.ENVIO_INCERTO,
            ).exists()
            anterior_recente = anteriores.filter(
                estado__in=[EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA],
                publicada_em__lte=instante, publicada_em__gt=limite_quarentena,
            ).order_by("-publicada_em", "-pk").first()
        if incerta_mesmo_anuncio:
            bloqueios.append(
                "Outra variante deste anúncio está com envio incerto pendente de conferência neste canal."
            )
        if anterior_recente is not None:
            impedimento, motivo_republicacao = avaliar_repeticao(
                canal, anterior_recente, anterior_recente.oferta_id == oferta.pk, calculo_cupom.preco_final,
            )
            if impedimento:
                bloqueios.append(impedimento)

    return DiagnosticoPublicacao(
        ultima_observacao=ultima,
        link_ativo=link_ativo,
        calculo_cupom=calculo_cupom,
        cupom_alterado=cupom_alterado,
        bloqueios=tuple(bloqueios),
        deve_voltar_revisao=deve_voltar,
        motivo_retorno_revisao=motivo_retorno,
        motivo_republicacao=motivo_republicacao,
        restricao_grupo=restricao,
    )
