"""Cálculo determinístico e seleção de cupons elegíveis em Decimal (Etapa 5)."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from django.utils import timezone
from django.utils.formats import number_format

from .models import Cupom, EscopoCupom, Oferta, TipoDescontoCupom


CENTAVO = Decimal("0.01")


def _quantizar(valor: Decimal) -> Decimal:
    return valor.quantize(CENTAVO, rounding=ROUND_HALF_UP)


def _formatar_moeda(valor: Decimal) -> str:
    return number_format(valor, decimal_pos=2, use_l10n=True, force_grouping=True)


@dataclass(frozen=True)
class CalculoCupom:
    cupom: Cupom | None
    preco_bruto: Decimal
    preco_final: Decimal
    desconto_reais: Decimal
    aplicavel: bool
    motivo_inelegibilidade: str = ""
    aviso_condicao: str = ""
    instrucao_mensagem: str = ""

    @property
    def codigo_efetivo(self) -> str:
        if not self.aplicavel or self.cupom is None:
            return ""
        return (self.cupom.codigo or "").strip().upper()


def _montar_instrucao_cupom(cupom: Cupom) -> tuple[str, str]:
    partes_condicao: list[str] = []
    if cupom.somente_pix:
        partes_condicao.append("no Pix")
    if cupom.observacao_condicao:
        partes_condicao.append(cupom.observacao_condicao.strip())
    condicao = " · ".join(partes_condicao)
    sufixo = f" ({condicao})" if condicao else ""

    if cupom.codigo:
        return f"Use o cupom: {cupom.codigo}{sufixo}", condicao
    return f"Ative o cupom{sufixo}", condicao


def avaliar_cupom_em_oferta(
    cupom: Cupom,
    oferta: Oferta,
    *,
    preco_bruto: Decimal,
    categoria_atual: str | None = None,
    agora: datetime | None = None,
    permitir_primeira_compra: bool = False,
) -> CalculoCupom:
    """Avalia se um cupom específico se aplica à oferta no instante informado."""
    instante = agora or timezone.now()
    bruto = _quantizar(Decimal(str(preco_bruto)))

    def _recusar(motivo: str) -> CalculoCupom:
        return CalculoCupom(
            cupom=cupom,
            preco_bruto=bruto,
            preco_final=bruto,
            desconto_reais=Decimal("0.00"),
            aplicavel=False,
            motivo_inelegibilidade=motivo,
        )

    if not cupom.ativo:
        return _recusar("Cupom desativado.")
    if cupom.valido_de is not None and instante < cupom.valido_de:
        local_ini = timezone.localtime(cupom.valido_de)
        return _recusar(f"Cupom só entra em vigor em {local_ini:%d/%m/%Y às %H:%M}.")
    if cupom.valido_ate is not None and instante > cupom.valido_ate:
        local_fim = timezone.localtime(cupom.valido_ate)
        return _recusar(f"Cupom vencido em {local_fim:%d/%m/%Y às %H:%M}.")

    if cupom.plataforma != oferta.plataforma:
        return _recusar("Cupom pertence a outra loja/plataforma.")

    if cupom.somente_primeira_compra and not permitir_primeira_compra:
        return _recusar("Cupom exclusivo de 1ª compra não reduz o preço principal anunciado ao grupo.")

    cat_ref = (categoria_atual if categoria_atual is not None else oferta.categoria or "").strip()
    if cupom.escopo == EscopoCupom.CATEGORIA:
        if cat_ref.lower() != (cupom.categoria or "").strip().lower():
            return _recusar(f"Cupom restrito à categoria '{cupom.categoria}'.")
    elif cupom.escopo == EscopoCupom.LISTA_ANUNCIOS:
        anuncio_alvo = (oferta.anuncio_id or "").strip().upper()
        if anuncio_alvo not in cupom.anuncios_conjunto():
            return _recusar("Anúncio fora da lista elegível deste cupom.")

    minimo = _quantizar(cupom.pedido_minimo or Decimal("0.00"))
    if bruto < minimo:
        return _recusar(
            f"Valor do produto (R$ {_formatar_moeda(bruto)}) abaixo do pedido mínimo do cupom (R$ {_formatar_moeda(minimo)})."
        )

    if cupom.tipo_desconto == TipoDescontoCupom.PERCENTUAL:
        desconto = _quantizar((bruto * cupom.valor_desconto) / Decimal("100"))
        if cupom.teto_desconto is not None:
            teto = _quantizar(cupom.teto_desconto)
            if desconto > teto:
                desconto = teto
    else:
        desconto = _quantizar(cupom.valor_desconto)

    if desconto <= Decimal("0.00"):
        return _recusar("Desconto calculado igual a zero.")

    # Nunca reduz o preço final abaixo de R$ 0,01.
    if bruto - desconto < CENTAVO:
        return _recusar("Desconto iguala ou supera o preço do produto.")

    preco_final = _quantizar(bruto - desconto)
    instrucao, condicao = _montar_instrucao_cupom(cupom)
    return CalculoCupom(
        cupom=cupom,
        preco_bruto=bruto,
        preco_final=preco_final,
        desconto_reais=desconto,
        aplicavel=True,
        aviso_condicao=condicao,
        instrucao_mensagem=instrucao,
    )


def calcular_cupom_publicacao(publicacao, observacao, agora, *, candidatos=None):
    """A escolha editorial acompanha a publicação até a reserva."""
    bruto = observacao.preco
    if publicacao.modo_cupom == "nenhum":
        return CalculoCupom(None, bruto, bruto, Decimal("0.00"), False)
    parametros = dict(preco_bruto=bruto, categoria_atual=observacao.categoria, agora=agora)
    if publicacao.modo_cupom == "especifico":
        if not publicacao.cupom_id:
            return CalculoCupom(None, bruto, bruto, Decimal("0.00"), False, "Cupom selecionado removido.")
        return avaliar_cupom_em_oferta(publicacao.cupom, publicacao.oferta, **parametros)
    return selecionar_melhor_cupom(publicacao.oferta, cupom_preferido=publicacao.cupom, candidatos=candidatos, **parametros)


def selecionar_melhor_cupom(
    oferta: Oferta,
    *,
    preco_bruto: Decimal,
    categoria_atual: str | None = None,
    cupom_preferido: Cupom | None = None,
    candidatos=None,
    agora: datetime | None = None,
) -> CalculoCupom:
    """Seleciona o cupom vigente elegível que entrega o menor preço final (ou avalia o preferido primeiro)."""
    instante = agora or timezone.now()
    bruto = _quantizar(Decimal(str(preco_bruto)))

    if candidatos is None:
        candidatos = Cupom.objects.filter(
            plataforma=oferta.plataforma, ativo=True, somente_primeira_compra=False,
        ).order_by("pk")

    melhor: CalculoCupom | None = None
    for cupom in candidatos:
        avaliacao = avaliar_cupom_em_oferta(
            cupom,
            oferta,
            preco_bruto=bruto,
            categoria_atual=categoria_atual,
            agora=instante,
        )
        if not avaliacao.aplicavel:
            continue
        if melhor is None:
            melhor = avaliacao
            continue
        # Critério: maior desconto em R$; empate prefere sem restrição Pix, depois preferido, depois menor pk.
        chave_atual = (
            avaliacao.desconto_reais,
            0 if avaliacao.cupom.somente_pix else 1,
            1 if (cupom_preferido and avaliacao.cupom.pk == cupom_preferido.pk) else 0,
            -avaliacao.cupom.pk,
        )
        chave_melhor = (
            melhor.desconto_reais,
            0 if melhor.cupom.somente_pix else 1,
            1 if (cupom_preferido and melhor.cupom.pk == cupom_preferido.pk) else 0,
            -melhor.cupom.pk,
        )
        if chave_atual > chave_melhor:
            melhor = avaliacao

    if melhor is not None:
        return melhor

    motivo_preferido = ""
    if cupom_preferido is not None:
        av_pref = avaliar_cupom_em_oferta(
            cupom_preferido,
            oferta,
            preco_bruto=bruto,
            categoria_atual=categoria_atual,
            agora=instante,
        )
        motivo_preferido = av_pref.motivo_inelegibilidade

    return CalculoCupom(
        cupom=None,
        preco_bruto=bruto,
        preco_final=bruto,
        desconto_reais=Decimal("0.00"),
        aplicavel=False,
        motivo_inelegibilidade=motivo_preferido,
    )
