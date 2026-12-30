"""Prioridade editorial da Shopee. Os pontos nunca autorizam o envio."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from statistics import median
from types import SimpleNamespace

from django.utils import timezone

from .curadoria import JANELA_HISTORICO_DIAS, MINIMO_DIAS_DISTINTOS_MEDIANA, formatar_reais
from .models import Observacao, OrdenacaoColetaShopee, Plataforma
from .preferencias import ganho_estimado, historicos_grupos, ordenar_grupo


@dataclass(frozen=True)
class Pontuacao:
    total: int
    motivos: tuple[str, ...]
    ganho_estimado: Decimal | None


def _proporcional(valor, teto, peso):
    limitado = max(0, min(teto, valor or 0))
    return int((Decimal(limitado) * peso / teto).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _numero(valor):
    return format(Decimal(valor).normalize(), "f").replace(".", ",")


def pontuar_oferta(obs, calculo, mediana=None):
    """Usa apenas o preço observado, o cupom já validado e a série comparável."""
    motivos = []
    total = 0

    def somar(nome, pontos, peso, evidencia):
        nonlocal total
        total += pontos
        motivos.append(f"{nome} · {pontos}/{peso} · {evidencia}")

    desconto = obs.desconto_loja_percentual
    origem = "informado pela loja"
    if not obs.preco_minimo_shopee and obs.preco_original and obs.preco_original > obs.preco:
        desconto = (100 * (obs.preco_original - obs.preco) / obs.preco_original).quantize(Decimal("0.01"))
        origem = "sobre o preço anterior informado"
    somar("Desconto", _proporcional(desconto, 40, 20), 20,
          f"{_numero(desconto)}% {origem}" if desconto is not None else "sem desconto informado")

    pontos_historico = 0
    evidencia = f"menos de {MINIMO_DIAS_DISTINTOS_MEDIANA} dias comparáveis"
    if mediana:
        economia = (mediana - obs.preco) * 100 / mediana
        # O mínimo do anúncio pode vir de outra opção. É apenas um sinal interno.
        pontos_historico = _proporcional(economia, 25, 10 if obs.preco_minimo_shopee else 20)
        serie = "dos mínimos do anúncio" if obs.preco_minimo_shopee else "da variante"
        evidencia = f"mediana {serie} de R$ {formatar_reais(mediana)} em 30 dias"
    somar("Histórico", pontos_historico, 20, evidencia)

    nota = obs.avaliacao
    somar("Avaliação", _proporcional((nota or 0) - 3, 2, 15), 15,
          f"{_numero(nota)} de 5" if nota is not None else "sem avaliação")
    vendas = obs.vendas
    pontos_vendas = 2 * sum((vendas or 0) >= faixa for faixa in (1, 10, 50, 100, 500, 1000))
    somar("Vendas", pontos_vendas, 12, str(vendas) if vendas is not None else "sem dados")

    economia_cupom = calculo.desconto_reais if calculo.aplicavel else Decimal("0")
    somar("Cupom", _proporcional(100 * economia_cupom / obs.preco, 20, 10), 10,
          f"economia de R$ {formatar_reais(economia_cupom)}" if economia_cupom else "sem cupom aplicável")

    taxa = obs.taxa_comissao
    ganho = ganho_estimado(calculo.preco_final, taxa)
    somar("Comissão", _proporcional(taxa, 15, 8), 8, f"{_numero(taxa)}%" if taxa is not None else "sem taxa")
    somar("Ganho estimado", _proporcional(ganho, 15, 5), 5,
          f"R$ {formatar_reais(ganho)} por venda" if ganho is not None else "sem estimativa")

    foto = bool(obs.imagem_url)
    estoque = obs.estoque_confirmado is True
    preco_unico = not obs.preco_minimo_shopee or obs.preco_maximo_shopee == obs.preco
    qualidade = 3 * foto + 4 * estoque + 3 * preco_unico
    somar("Dados", qualidade, 10, ", ".join((
        "com foto" if foto else "sem foto",
        "estoque confirmado" if estoque else "estoque não confirmado",
        "preço único" if preco_unico else "preço mínimo",
    )))
    return Pontuacao(total, tuple(motivos), ganho)


def identidade_pontuacao(oferta, minimo):
    return oferta.vendedor_id, oferta.anuncio_id, oferta.variante, minimo


def pontuar_lote(candidatas, instante):
    """Uma consulta para a série de preços de todo o lote, inclusive na prévia sem gravação."""
    if not candidatas:
        return {}
    chaves = {identidade for identidade, _, _ in candidatas.values()}
    fim = timezone.localtime(instante).replace(hour=0, minute=0, second=0, microsecond=0)
    amostras = Observacao.objects.filter(
        oferta__plataforma=Plataforma.SHOPEE, oferta__anuncio_id__in={k[1] for k in chaves},
        disponivel=True, observado_em__gte=fim - timedelta(days=JANELA_HISTORICO_DIAS),
        observado_em__lt=fim,
    ).order_by().values_list(
        "oferta__vendedor_id", "oferta__anuncio_id", "oferta__variante", "preco_minimo_shopee",
        "observado_em", "preco",
    )
    por_dia = defaultdict(lambda: defaultdict(list))
    for vendedor, anuncio, variante, minimo, quando, preco in amostras.iterator():
        chave = (vendedor, anuncio, variante, minimo)
        if chave in chaves:
            por_dia[chave][timezone.localdate(quando)].append(preco)
    medianas = {
        chave: median(median(valores) for valores in dias.values())
        for chave, dias in por_dia.items() if len(dias) >= MINIMO_DIAS_DISTINTOS_MEDIANA
    }
    return {
        chave: pontuar_oferta(obs, calculo, medianas.get(identidade))
        for chave, (identidade, obs, calculo) in candidatas.items()
    }


def classificar_shopee(aprovados, instante, ordenacao):
    """Mantém a posição de descoberta nos empates e nas ordenações explícitas."""
    candidatas = {}
    for indice, (item, calculo) in enumerate(aprovados):
        dados = SimpleNamespace(**item)
        candidatas[indice] = (identidade_pontuacao(dados, dados.preco_minimo_shopee), dados, calculo)
    notas = pontuar_lote(candidatas, instante)
    resultados = [(item, calculo, notas[i]) for i, (item, calculo) in enumerate(aprovados)]
    if ordenacao == OrdenacaoColetaShopee.PONTUACAO:
        resultados.sort(key=lambda tripla: -tripla[2].total)
    return resultados


def usa_pontuacao(pub):
    return (
        pub.oferta.plataforma == Plataforma.SHOPEE and pub.agendada_para is None
        and bool(pub.consulta_shopee) and pub.busca_origem_id is not None
        and pub.busca_origem.ordenacao_shopee == OrdenacaoColetaShopee.PONTUACAO
    )


def classificar_publicacoes(publicacoes, diagnosticos, instante):
    """Troca só posições elegíveis de um mesmo grupo. Preserva os empates."""
    candidatas = {}
    posicoes = defaultdict(list)
    for i, pub in enumerate(publicacoes):
        diag = diagnosticos.get(pub.pk)
        if pub.oferta.plataforma != Plataforma.SHOPEE or not diag or not diag.ultima_observacao:
            continue
        obs = diag.ultima_observacao
        candidatas[pub.pk] = (identidade_pontuacao(pub.oferta, obs.preco_minimo_shopee), obs, diag.calculo_cupom)
        if usa_pontuacao(pub) and diag.pronta:
            posicoes[pub.canal_id].append(i)
    notas = pontuar_lote(candidatas, instante)
    resultado = list(publicacoes)
    for indices in posicoes.values():
        ordenadas = sorted((publicacoes[i] for i in indices), key=lambda pub: -notas[pub.pk].total)
        for i, pub in zip(indices, ordenadas):
            resultado[i] = pub
    grupos = {}
    entradas = defaultdict(list)
    indices_grupo = defaultdict(list)
    for i, pub in enumerate(resultado):
        canal = pub.canal
        if not (canal.termos_preferidos or canal.diversidade_posts):
            continue
        diag = diagnosticos.get(pub.pk)
        if not diag or not diag.pronta:
            continue
        grupos[canal.pk] = canal
        movel = bool(pub.busca_origem_id and not pub.busca_apenas_referencia and pub.agendada_para is None)
        entradas[canal.pk].append((i, pub.oferta, movel))
        indices_grupo[canal.pk].append(i)

    motivos = {}
    historicos = historicos_grupos(grupos.values(), instante)
    base = list(resultado)
    for pk, canal in grupos.items():
        ordem = ordenar_grupo(canal, entradas[pk], historicos.get(pk, ()))
        for destino, (origem, motivo) in zip(indices_grupo[pk], ordem):
            resultado[destino] = base[origem]
            if motivo:
                motivos[base[origem].pk] = motivo
    return resultado, notas, motivos
