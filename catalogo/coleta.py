"""Importação transacional de coletas oficiais (Mercado Livre e Shopee Open API)."""

from dataclasses import dataclass
from decimal import Decimal
import os
import re

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .conectores.mercado_livre import ErroColeta, coletar_categoria, obter_token_ml_automatico
from .conectores.shopee import (
    ErroShopee,
    buscar_ofertas_shopee,
    gerar_link_curto_shopee,
    obter_credenciais_shopee,
)
from .cupons import selecionar_melhor_cupom
from .models import CanalDestino, ContaAfiliado, Cupom, ExecucaoColeta, Oferta, OrdenacaoColetaShopee, OrigemLink, Plataforma
from .pontuacao import classificar_shopee
from .preferencias import restricao_grupo
from .servicos import registrar_link_afiliado, registrar_observacao


MAX_PAGINAS_COLETA_SHOPEE = 3


@dataclass(frozen=True)
class ResultadoExecucao:
    novas: int
    existentes: int
    ignorados: list[str]
    reutilizada: bool = False
    links_gerados: int = 0


def _validar_coleta_id(coleta_id: str):
    if not isinstance(coleta_id, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", coleta_id):
        raise ValidationError(
            "O ID da coleta deve começar com letra ou número e usar até 80 letras, números, pontos, hífens ou sublinhados."
        )


def _validar_parametros(categoria_id, coleta_id, limite):
    if not isinstance(categoria_id, str) or not re.fullmatch(r"MLB[0-9]{1,37}", categoria_id):
        raise ValidationError("Informe uma categoria brasileira no formato MLB seguido de dígitos.")
    _validar_coleta_id(coleta_id)
    if type(limite) is not int or not 1 <= limite <= 20:
        raise ValidationError("O limite deve ser um número inteiro de 1 a 20 candidatos.")


def _resultado_anterior(execucao):
    return ResultadoExecucao(execucao.novas, execucao.existentes, execucao.ignorados, reutilizada=True)


def executar_coleta(*, categoria_id, coleta_id, limite=5, simular=False, token=None):
    """Retoma um ID incompleto e reaproveita o resumo, sem rede, de um ID concluído."""
    _validar_parametros(categoria_id, coleta_id, limite)
    with transaction.atomic():
        if simular:
            execucao = ExecucaoColeta.objects.filter(pk=coleta_id).first()
        else:
            execucao, _ = ExecucaoColeta.objects.get_or_create(
                pk=coleta_id,
                defaults={
                    "plataforma": Plataforma.MERCADO_LIVRE,
                    "categoria_id": categoria_id,
                    "limite": limite,
                },
            )
        if execucao and (execucao.categoria_id != categoria_id or execucao.limite != limite):
            raise ValidationError("Este ID já pertence a uma coleta com outra categoria ou limite.")
        if execucao and execucao.estado == ExecucaoColeta.Estado.CONCLUIDA:
            return _resultado_anterior(execucao)
        if execucao and not simular:
            ExecucaoColeta.objects.filter(pk=coleta_id).exclude(
                estado=ExecucaoColeta.Estado.CONCLUIDA,
            ).update(estado=ExecucaoColeta.Estado.PENDENTE, erro="")

    try:
        credencial = (
            obter_token_ml_automatico()
            if token is None
            else (token.strip() if isinstance(token, str) else "")
        )
        if not credencial:
            raise ErroColeta("Informe o token de acesso à API do Mercado Livre.")
        observado_em = timezone.now()
        lote = coletar_categoria(categoria_id, token=credencial, observado_em=observado_em, limite=limite)
        with transaction.atomic():
            if not simular:
                execucao = ExecucaoColeta.objects.select_for_update().get(pk=coleta_id)
                if execucao.estado == ExecucaoColeta.Estado.CONCLUIDA:
                    return _resultado_anterior(execucao)
            novas = 0
            for indice, dados in enumerate(lote.registros, 1):
                if dados["plataforma"] != Plataforma.MERCADO_LIVRE or dados["categoria"] != categoria_id:
                    raise ValidationError(f"A observação {indice} não pertence à plataforma e categoria consultadas.")
                try:
                    observacao, criada = registrar_observacao(
                        **{**dados, "observado_em": observado_em, "elegivel": None},
                    )
                except ValidationError as erro:
                    campos = ", ".join(erro.message_dict) if hasattr(erro, "message_dict") else "observação"
                    raise ValidationError(
                        f"Registro {indice} incompatível com o catálogo ({campos}). Lote revertido."
                    ) from erro
                if criada:
                    novas += 1
                    if not simular:
                        observacao.coleta = execucao
                        observacao.save(update_fields=["coleta"])
            resultado = ResultadoExecucao(novas, len(lote.registros) - novas, list(lote.ignorados))
            if simular:
                transaction.set_rollback(True)
            else:
                execucao.estado = ExecucaoColeta.Estado.CONCLUIDA
                execucao.concluida_em = timezone.now()
                execucao.novas = resultado.novas
                execucao.existentes = resultado.existentes
                execucao.ignorados = resultado.ignorados
                execucao.erro = ""
                execucao.save(
                    update_fields=["estado", "concluida_em", "novas", "existentes", "ignorados", "erro"]
                )
        return resultado
    except (ErroColeta, ValidationError) as erro:
        if not simular:
            motivo = " ".join(erro.messages) if isinstance(erro, ValidationError) else str(erro)
            ExecucaoColeta.objects.filter(pk=coleta_id).exclude(
                estado=ExecucaoColeta.Estado.CONCLUIDA,
            ).update(estado=ExecucaoColeta.Estado.FALHA, erro=motivo)
        raise


def garantir_conta_shopee_ativa() -> ContaAfiliado:
    conta = ContaAfiliado.objects.filter(plataforma=Plataforma.SHOPEE, ativa=True).order_by("pk").first()
    if conta is not None:
        return conta
    app_id, _ = obter_credenciais_shopee()
    conta, _ = ContaAfiliado.objects.get_or_create(
        nome="Shopee Oficial (Open API)",
        defaults={
            "plataforma": Plataforma.SHOPEE,
            "identificador_externo": app_id,
            "ativa": True,
        },
    )
    if not conta.ativa:
        conta.ativa = True
        conta.save(update_fields=["ativa"])
    return conta


def emitir_link_shopee_para_canal(
    oferta: Oferta,
    canal: CanalDestino,
    *,
    etiqueta_extra: str = "",
    agora=None,
    app_id: str | None = None,
    secret: str | None = None,
    transporte=None,
):
    """Retorna o LinkAfiliado ativo da oferta para o canal, emitindo via Shopee Open API se faltar."""
    existente = oferta.links_afiliado.filter(canal=canal, ativo=True).first()
    if existente is not None:
        return existente, False

    instante = agora or timezone.now()
    sub_canal = canal.sub_id_shopee()
    sub_ids = [sub_canal]
    if etiqueta_extra:
        limpa = re.sub(r"[^a-zA-Z0-9]", "", etiqueta_extra)[:50]
        if limpa and limpa != sub_canal:
            sub_ids.append(limpa)

    curto = gerar_link_curto_shopee(
        oferta.url,
        sub_ids=sub_ids,
        app_id=app_id,
        secret=secret,
        transporte=transporte,
    )
    conta = garantir_conta_shopee_ativa()
    link, criado = registrar_link_afiliado(
        oferta=oferta,
        conta=conta,
        canal=canal,
        url_original=oferta.url,
        url_afiliado=curto,
        etiqueta=sub_canal,
        origem=OrigemLink.API_OFICIAL,
        gerado_em=instante,
        substituir_ativo=False,
        confirmar_elegibilidade=True,
    )
    return link, criado


def filtrar_precos_shopee(lote, teto, instante, considerar_cupom=True):
    """Aplica o mesmo teto ao garimpo e à prévia sem gravar ofertas provisórias."""
    cupons = list(Cupom.objects.filter(
        plataforma=Plataforma.SHOPEE, ativo=True, somente_primeira_compra=False,
    )) if lote.registros else []
    aprovados = []
    for item in lote.registros:
        oferta = Oferta(plataforma=Plataforma.SHOPEE, anuncio_id=item["anuncio_id"],
                        vendedor_id=item["vendedor_id"], categoria=item["categoria"], variante=item["variante"])
        calculo = selecionar_melhor_cupom(oferta, preco_bruto=item["preco"], agora=instante, candidatos=cupons)
        referencia = calculo.preco_final if considerar_cupom else item["preco"]
        if teto is not None and referencia > teto:
            lote.ignorados.append(
                f"ITEM {oferta.vendedor_id}/{oferta.anuncio_id}: preço considerado R$ {referencia} "
                f"acima do teto R$ {teto}."
            )
            continue
        aprovados.append((item, calculo))
    return aprovados


def executar_coleta_shopee(
    *,
    coleta_id: str,
    keyword: str = "",
    categoria_destino: str = "",
    sort_type: int = 2,
    limite: int = 10,
    primeira_pagina: int = 1,
    max_paginas: int = 1,
    preco_maximo: Decimal | None = None,
    comissao_minima_pct: Decimal | None = None,
    categoria_shopee_id=None, avaliacao_minima=None, vendas_minimas=None,
    desconto_minimo_percentual=None, considerar_cupom_no_preco_maximo=False,
    canais_para_link: list[CanalDestino] | None = None,
    etiqueta_busca: str = "",
    simular: bool = False,
    agora=None,
    app_id: str | None = None,
    secret: str | None = None,
    transporte=None,
) -> ResultadoExecucao:
    """Consulta a Shopee Open API, registra observações e gera links curtos por canal."""
    _validar_coleta_id(coleta_id)
    if type(limite) is not int or not 1 <= limite <= 50:
        raise ValidationError("O limite da coleta na Shopee deve ser um inteiro entre 1 e 50.")
    if type(primeira_pagina) is not int or primeira_pagina < 1:
        raise ValidationError("A primeira página da coleta deve ser um inteiro positivo.")
    if type(max_paginas) is not int or not 1 <= max_paginas <= MAX_PAGINAS_COLETA_SHOPEE:
        raise ValidationError("A coleta pode percorrer de uma a três páginas por rodada.")

    cat_rotulo = (categoria_destino or keyword or "Geral Shopee").strip()[:160] or "Geral Shopee"

    with transaction.atomic():
        if simular:
            execucao = ExecucaoColeta.objects.filter(pk=coleta_id).first()
        else:
            execucao, _ = ExecucaoColeta.objects.get_or_create(
                pk=coleta_id,
                defaults={
                    "plataforma": Plataforma.SHOPEE,
                    "categoria_id": cat_rotulo,
                    "limite": limite,
                },
            )
        if execucao and (execucao.categoria_id != cat_rotulo or execucao.limite != limite):
            raise ValidationError("Este ID já pertence a uma coleta com outra categoria ou limite.")
        if execucao and execucao.estado == ExecucaoColeta.Estado.CONCLUIDA:
            return _resultado_anterior(execucao)
        if execucao and not simular:
            ExecucaoColeta.objects.filter(pk=coleta_id).exclude(
                estado=ExecucaoColeta.Estado.CONCLUIDA,
            ).update(estado=ExecucaoColeta.Estado.PENDENTE, erro="")

    try:
        observado_em = agora or timezone.now()
        registros = {}
        itens_ignorados = []
        proxima_pagina = primeira_pagina
        for pagina in range(primeira_pagina, primeira_pagina + max_paginas):
            try:
                lote = buscar_ofertas_shopee(
                    observado_em=observado_em, keyword=keyword, categoria_destino=cat_rotulo,
                    sort_type=OrdenacaoColetaShopee.para_api(sort_type), limite=limite, pagina=pagina,
                    categoria_shopee_id=categoria_shopee_id,
                    avaliacao_minima=avaliacao_minima, vendas_minimas=vendas_minimas,
                    desconto_minimo_percentual=desconto_minimo_percentual,
                    comissao_minima_pct=comissao_minima_pct, app_id=app_id, secret=secret, transporte=transporte,
                )
            except ErroShopee as erro:
                if pagina == primeira_pagina:
                    raise
                itens_ignorados.append(f"A página {pagina} será consultada na próxima rodada: {erro}")
                break
            aprovados = filtrar_precos_shopee(lote, preco_maximo, observado_em, considerar_cupom_no_preco_maximo)
            itens_ignorados.extend(lote.ignorados)
            for dados, calculo in aprovados:
                chave = (dados["anuncio_id"], dados["vendedor_id"], dados["variante"])
                if chave in registros:
                    itens_ignorados.append(f"ITEM {chave[1]}/{chave[0]}: repetido na página {pagina}.")
                    continue
                registros[chave] = (dados, calculo)
            proxima_pagina = pagina + 1 if lote.tem_proxima_pagina else 1
            if not lote.tem_proxima_pagina:
                break

        if sort_type == OrdenacaoColetaShopee.PONTUACAO:
            lote_ordenado = classificar_shopee(list(registros.values()), observado_em, sort_type)
            itens = [dados for dados, _, _ in lote_ordenado]
        else:
            itens = [dados for dados, _ in registros.values()]

        canais_validos = [
            c for c in (canais_para_link or []) if c.ativo and c.aceita_plataforma(Plataforma.SHOPEE)
        ]

        # Se não estiver simulando e houver canais pedindo link automático, pré-gera os shortLinks fora do lock do SQLite
        links_pre_gerados: dict[tuple[str, str, int], tuple[str, str]] = {}
        if not simular and canais_validos:
            for dados in itens:
                chave_of = (dados["anuncio_id"], dados["vendedor_id"])
                oferta_exist = Oferta.objects.filter(
                    plataforma=Plataforma.SHOPEE,
                    anuncio_id=dados["anuncio_id"],
                    vendedor_id=dados["vendedor_id"],
                    variante=dados["variante"],
                ).first()
                calculo = registros[(*chave_of, dados["variante"])][1]
                for canal in canais_validos:
                    if restricao_grupo(canal, Plataforma.SHOPEE, dados["titulo"],
                                       calculo.preco_final, dados["taxa_comissao"]):
                        continue
                    if oferta_exist and oferta_exist.links_afiliado.filter(canal=canal, ativo=True).exists():
                        continue
                    sub_canal = canal.sub_id_shopee()
                    subs = [sub_canal]
                    if etiqueta_busca:
                        limpa = re.sub(r"[^a-zA-Z0-9]", "", etiqueta_busca)[:50]
                        if limpa and limpa != sub_canal:
                            subs.append(limpa)
                    try:
                        curto = gerar_link_curto_shopee(
                            dados["url"], sub_ids=subs, app_id=app_id, secret=secret, transporte=transporte,
                        )
                    except ErroShopee:
                        itens_ignorados.append(f"Sem link de afiliado para o anúncio {dados['anuncio_id']} no canal {canal.pk}.")
                        continue
                    links_pre_gerados[(*chave_of, canal.pk)] = (curto, sub_canal)

        with transaction.atomic():
            if not simular:
                execucao = ExecucaoColeta.objects.select_for_update().get(pk=coleta_id)
                if execucao.estado == ExecucaoColeta.Estado.CONCLUIDA:
                    return _resultado_anterior(execucao)

            novas = 0
            links_criados = 0
            conta_sh = garantir_conta_shopee_ativa() if links_pre_gerados else None
            ofertas_encontradas = []

            for dados in itens:
                try:
                    observacao, criada = registrar_observacao(**dados, preservar_categoria_em_duplicata=True)
                except ValidationError as exc:
                    itens_ignorados.append(
                        f"ITEM {dados['vendedor_id']}/{dados['anuncio_id']}: {' '.join(exc.messages)}"
                    )
                    continue
                if not criada:
                    itens_ignorados.append(
                        f"ITEM {dados['vendedor_id']}/{dados['anuncio_id']}: observação já registrada por outra busca."
                    )
                ofertas_encontradas.append(observacao.oferta_id)
                if criada:
                    novas += 1
                    if not simular:
                        observacao.coleta = execucao
                        observacao.save(update_fields=["coleta"])

                if not simular and canais_validos and conta_sh is not None:
                    for canal in canais_validos:
                        par = links_pre_gerados.get((dados["anuncio_id"], dados["vendedor_id"], canal.pk))
                        if not par:
                            continue
                        curto_url, etiqueta_sub = par
                        if not observacao.oferta.links_afiliado.filter(canal=canal, ativo=True).exists():
                            try:
                                _, l_criado = registrar_link_afiliado(
                                    oferta=observacao.oferta, conta=conta_sh, canal=canal,
                                    url_original=observacao.oferta.url, url_afiliado=curto_url,
                                    etiqueta=etiqueta_sub, origem=OrigemLink.API_OFICIAL, gerado_em=observado_em,
                                )
                            except ValidationError as exc:
                                itens_ignorados.append(
                                    f"ITEM {dados['vendedor_id']}/{dados['anuncio_id']} "
                                    f"sem link no canal {canal.pk}: {' '.join(exc.messages)}"
                                )
                                continue
                            if l_criado:
                                links_criados += 1

            resultado = ResultadoExecucao(
                novas=novas,
                existentes=len(ofertas_encontradas) - novas,
                ignorados=itens_ignorados,
                links_gerados=links_criados,
            )
            if simular:
                transaction.set_rollback(True)
            else:
                execucao.ofertas_encontradas.set(ofertas_encontradas)
                execucao.ordem_shopee = ofertas_encontradas
                execucao.estado = ExecucaoColeta.Estado.CONCLUIDA
                execucao.concluida_em = timezone.now()
                execucao.novas = resultado.novas
                execucao.existentes = resultado.existentes
                execucao.ignorados = resultado.ignorados
                execucao.erro = ""
                execucao.proxima_pagina_shopee = proxima_pagina
                execucao.save(
                    update_fields=[
                        "estado", "concluida_em", "novas", "existentes", "ignorados", "erro",
                        "proxima_pagina_shopee", "ordem_shopee",
                    ]
                )
        return resultado
    except (ErroShopee, ValidationError) as erro:
        if not simular:
            motivo = " ".join(erro.messages) if isinstance(erro, ValidationError) else str(erro)
            ExecucaoColeta.objects.filter(pk=coleta_id).exclude(
                estado=ExecucaoColeta.Estado.CONCLUIDA,
            ).update(estado=ExecucaoColeta.Estado.FALHA, erro=motivo)
        if isinstance(erro, ErroShopee):
            raise ErroColeta(str(erro)) from None
        raise
