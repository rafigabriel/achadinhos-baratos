"""Regras do grupo. A afinidade e a diversidade só alteram a ordem de itens aptos."""

from collections import defaultdict, deque
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from datetime import timedelta
from types import SimpleNamespace
import re

from django.db.models import F, Q, Window
from django.db.models.functions import RowNumber

from .models import EstadoPublicacao, Plataforma, Publicacao
from .relevancia import normalizar


def termos(texto):
    return tuple(dict.fromkeys(filter(None, map(normalizar, re.split(r"[,;\n]", texto or "")))))


def _correspondencia(titulo, expressoes):
    if not expressoes:
        return ""
    alvo = f" {normalizar(titulo)} "
    return next((t for t in expressoes if f" {t} " in alvo), "")


def ganho_estimado(preco, taxa):
    if taxa is None:
        return None
    return (preco * taxa / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _reais(valor):
    return f"R$ {valor:.2f}".replace(".", ",")


def restricao_grupo(canal, plataforma, titulo, preco_final, taxa):
    excluido = _correspondencia(titulo, termos(canal.termos_excluidos))
    if excluido:
        return f"O título contém o termo excluído pelo grupo “{excluido}”."
    if canal.preco_minimo_grupo is not None and preco_final < canal.preco_minimo_grupo:
        return f"Preço final abaixo do mínimo de {_reais(canal.preco_minimo_grupo)} do grupo."
    if canal.preco_maximo_grupo is not None and preco_final > canal.preco_maximo_grupo:
        return f"Preço final acima do máximo de {_reais(canal.preco_maximo_grupo)} do grupo."
    if plataforma == Plataforma.SHOPEE and canal.ganho_minimo_shopee is not None:
        ganho = ganho_estimado(preco_final, taxa)
        if ganho is None:
            return "Comissão desconhecida. O grupo exige um ganho mínimo na Shopee."
        if ganho < canal.ganho_minimo_shopee:
            return f"Ganho estimado abaixo do mínimo de {_reais(canal.ganho_minimo_shopee)} do grupo."
    return ""


_IGNORAR = frozenset(
    "a ao as com da das de do dos e em na no o os para por um uma kit unidades pecas "
    "promocao oferta original novo nova frete gratis envio imediato pronta entrega "
    "preto preta branco branca azul vermelho vermelha rosa cinza verde amarelo amarela "
    "pequeno pequena medio media grande ml kg cm mm litros".split()
)


@dataclass(frozen=True)
class Produto:
    plataforma: str
    anuncio: str
    palavras: frozenset

    @classmethod
    def de_oferta(cls, oferta):
        palavras = frozenset(
            p for p in normalizar(oferta.titulo).split()
            if p not in _IGNORAR and not re.fullmatch(r"\d+(?:ml|l|kg|g|cm|mm|v|w|un)?", p)
        )
        return cls(oferta.plataforma, oferta.anuncio_id, palavras)

    def semelhante(self, outro):
        if (self.plataforma, self.anuncio) == (outro.plataforma, outro.anuncio):
            return True
        if not self.palavras or not outro.palavras:
            return False
        comuns = len(self.palavras & outro.palavras)
        return self.palavras == outro.palavras or (
            comuns >= 2 and 5 * comuns >= 3 * len(self.palavras | outro.palavras)
        )


def historicos_grupos(canais, instante):
    """Até dez envios por grupo, em uma consulta, em ordem do mais antigo ao recente."""
    limites = {c.pk: c.diversidade_posts for c in canais if c.diversidade_posts}
    historicos = {pk: deque(maxlen=n) for pk, n in limites.items()}
    if limites:
        recentes = Publicacao.objects.filter(
            canal_id__in=limites, publicada_em__lte=instante,
            estado__in=(EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA),
        ).annotate(ordem=Window(
            expression=RowNumber(), partition_by=F("canal_id"),
            order_by=[F("publicada_em").desc(), F("pk").desc()],
        )).filter(ordem__lte=max(limites.values())).select_related("oferta").order_by("canal_id", "-ordem")
        for pub in recentes:
            historicos[pub.canal_id].append(Produto.de_oferta(pub.oferta))
    return historicos


def ordenar_grupo(canal, entradas, historico):
    """Cada entrada contém chave, oferta e permissão de trocar de posição."""
    recentes = deque(historico, maxlen=canal.diversidade_posts)
    preferidos = termos(canal.termos_preferidos)
    por_loja = defaultdict(list)
    produtos = {}
    afinidades = {}
    for chave, oferta, movel in entradas:
        produtos[chave] = Produto.de_oferta(oferta)
        if movel:
            por_loja[oferta.plataforma].append(chave)
            afinidades[chave] = _correspondencia(oferta.titulo, preferidos)

    for opcoes in por_loja.values():
        opcoes.sort(key=lambda k: not afinidades[k])

    def distancia_recente(chave):
        # Distância maior vence. Empates usam afinidade e depois a ordem original.
        distancia = next((i for i, p in enumerate(reversed(recentes))
                          if produtos[chave].semelhante(p)), len(recentes))
        return distancia

    for chave, oferta, movel in entradas:
        motivos = []
        if movel:
            opcoes = por_loja[oferta.plataforma]
            # Primeiro item não parecido, preferindo os termos escolhidos.
            chave = opcoes[0]
            distancia = -1
            for candidato in opcoes:
                atual = distancia_recente(candidato)
                if atual > distancia:
                    distancia = atual
                    chave = candidato
                if distancia == len(recentes):
                    break
            if afinidades[chave]:
                motivos.append(f"Prioridade do grupo para “{afinidades[chave]}”.")
            if distancia < len(recentes):
                motivos.append("Produto semelhante a um recente. Sem alternativa mais diversa nesta loja.")
            elif chave != opcoes[0]:
                motivos.append("Intercalado para evitar produtos semelhantes em sequência.")
            opcoes.remove(chave)
        recentes.append(produtos[chave])
        yield chave, " ".join(motivos)


def prever_grupos_shopee(canais, itens, instante):
    """Confronta a amostra com cada perfil sem criar ofertas, mensagens ou links."""
    from .curadoria import avaliar_repeticao

    if not canais:
        return []
    historicos = historicos_grupos(canais, instante)
    anteriores = defaultdict(list)
    limite = instante - timedelta(hours=max(c.quarentena_horas for c in canais))
    publicacoes = Publicacao.objects.filter(
        canal__in=canais, oferta__plataforma=Plataforma.SHOPEE,
        oferta__anuncio_id__in={item["anuncio_id"] for item in itens},
    ).filter(
        Q(estado=EstadoPublicacao.ENVIO_INCERTO)
        | Q(estado__in=(EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA),
            publicada_em__gt=limite, publicada_em__lte=instante)
    ).select_related("oferta").order_by("-publicada_em", "-pk")
    for pub in publicacoes:
        anteriores[pub.canal_id, pub.oferta.anuncio_id].append(pub)

    resumos = []
    for canal in canais:
        entradas, exclusoes = [], []
        for i, item in enumerate(itens):
            preco = Decimal(item["preco_final"])
            motivo = restricao_grupo(
                canal, Plataforma.SHOPEE, item["titulo"], preco, Decimal(item["taxa_comissao"]),
            )
            recentes = []
            for pub in anteriores[canal.pk, item["anuncio_id"]]:
                mesma = (pub.oferta.vendedor_id == item["vendedor_id"] and pub.oferta.variante == item["variante"])
                if not mesma and canal.escopo_quarentena != "anuncio":
                    continue
                if pub.estado == EstadoPublicacao.ENVIO_INCERTO:
                    motivo = "Envio incerto aguardando conferência."
                    break
                if pub.publicada_em > instante - timedelta(hours=canal.quarentena_horas):
                    recentes.append((pub, mesma))
            if not motivo and recentes:
                motivo, _ = avaliar_repeticao(canal, *recentes[0], preco)
            if motivo:
                exclusoes.append(f"{item['titulo']} · {motivo}")
            else:
                oferta = SimpleNamespace(plataforma=Plataforma.SHOPEE, anuncio_id=item["anuncio_id"], titulo=item["titulo"])
                entradas.append((i, oferta, True))
        ordem = ordenar_grupo(canal, entradas, historicos.get(canal.pk, ()))
        resumos.append({
            "grupo": canal.nome, "ignorados": exclusoes,
            "ordem": [{"indice": i, "motivo": motivo} for i, motivo in ordem],
        })
    return resumos
