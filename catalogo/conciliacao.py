"""Conciliação idempotente de conversões e comissões da Shopee por Sub_id/grupo."""

from dataclasses import dataclass
from datetime import timedelta
import re

from django.db import transaction
from django.utils import timezone

from .conectores.shopee import buscar_conversoes_shopee
from .models import CanalDestino, ConversaoShopee, LinkAfiliado, Plataforma


@dataclass(frozen=True)
class ResumoSincronizacaoShopee:
    criadas: int = 0
    atualizadas: int = 0
    atribuidas: int = 0
    sem_atribuicao: int = 0
    ignoradas: int = 0
    paginas_consultadas: int = 0
    truncado: bool = False

    @property
    def total_processadas(self) -> int:
        return self.criadas + self.atualizadas


def _chave_sub_id(valor: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "", (valor or "").strip()).casefold()


def _mapa_canais_por_sub_id() -> dict[str, CanalDestino]:
    mapa: dict[str, CanalDestino] = {}
    # Canais ativos têm precedência sobre excluídos.
    canais = list(CanalDestino.objects.order_by("excluido_em", "pk"))
    for canal in canais:
        for candidato in (canal.sub_id_padrao, canal.sub_id_shopee()):
            chave = _chave_sub_id(candidato)
            if chave and chave not in mapa:
                mapa[chave] = canal
    links = (
        LinkAfiliado.objects.filter(oferta__plataforma=Plataforma.SHOPEE)
        .exclude(etiqueta="")
        .select_related("canal")
        .order_by("-ativo", "-pk")
    )
    for link in links:
        chave = _chave_sub_id(link.etiqueta)
        if chave and chave not in mapa and link.canal_id:
            mapa[chave] = link.canal
    return mapa


def _atribuir_canal(sub_ids: list[str], mapa: dict[str, CanalDestino]) -> CanalDestino | None:
    for sub in sub_ids:
        canal = mapa.get(_chave_sub_id(sub))
        if canal is not None:
            return canal
    return None


def sincronizar_conversoes_shopee(
    *,
    dias: int = 30,
    inicio=None,
    fim=None,
    limite: int = 50,
    max_paginas: int = 20,
    app_id: str | None = None,
    secret: str | None = None,
    transporte=None,
    agora=None,
) -> ResumoSincronizacaoShopee:
    """Busca conversões no período e atualiza ConversaoShopee sem duplicar registros."""
    instante = agora or timezone.now()
    fim_efetivo = fim or instante
    inicio_efetivo = inicio or (fim_efetivo - timedelta(days=max(1, min(90, int(dias)))))

    resultado = buscar_conversoes_shopee(
        inicio=inicio_efetivo,
        fim=fim_efetivo,
        limite=limite,
        max_paginas=max_paginas,
        app_id=app_id,
        secret=secret,
        transporte=transporte,
    )
    mapa = _mapa_canais_por_sub_id()

    criadas = 0
    atualizadas = 0
    atribuidas = 0
    sem_atribuicao = 0

    with transaction.atomic():
        for reg in resultado.registros:
            canal = _atribuir_canal(reg["sub_ids"], mapa)
            if canal is not None:
                atribuidas += 1
            else:
                sem_atribuicao += 1
            _, criada = ConversaoShopee.objects.update_or_create(
                conversion_id=reg["conversion_id"],
                defaults={
                    "status_bruto": reg["status_bruto"],
                    "status": reg["status"],
                    "canal": canal,
                    "sub_id_principal": reg["sub_id_principal"],
                    "sub_ids": reg["sub_ids"],
                    "utm_content": reg["utm_content"],
                    "comissao_total": reg["comissao_total"],
                    "comissao_liquida": reg["comissao_liquida"],
                    "valor_pedido": reg["valor_pedido"],
                    "quantidade_itens": reg["quantidade_itens"],
                    "resumo_item": reg["resumo_item"],
                    "clicado_em": reg["clicado_em"],
                    "comprado_em": reg["comprado_em"],
                    "sincronizado_em": instante,
                },
            )
            if criada:
                criadas += 1
            else:
                atualizadas += 1

    return ResumoSincronizacaoShopee(
        criadas=criadas,
        atualizadas=atualizadas,
        atribuidas=atribuidas,
        sem_atribuicao=sem_atribuicao,
        ignoradas=len(resultado.ignorados),
        paginas_consultadas=resultado.paginas_consultadas,
        truncado=resultado.truncado,
    )
