from contextlib import contextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import gettempdir
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files import locks
from django.db import DatabaseError, connection, transaction

from .travas import trava_postgres
from django.utils import timezone
from django.utils.timezone import is_aware

from .editorial import gerar_abertura, perfil
from .conectores.shopee import ErroShopee, buscar_ofertas_shopee
from .preferencias import restricao_grupo
from .cupons import CalculoCupom, calcular_cupom_publicacao, selecionar_melhor_cupom
from .curadoria import (
    AVISO_ANTERIOR,
    analisar_sinais_oferta,
    aviso_publicitario,
    diagnosticar_publicacao,
    montar_mensagem_oferta,
)
from .entregas import (
    despachar_midia_ou_texto_telegram,
    despachar_midia_ou_texto_whatsapp,
    resolver_modo_entrega,
)
from .models import (
    ESTADOS_PUBLICACAO_ABERTA,
    BuscaSalva,
    CanalDestino,
    ContaAfiliado,
    EstadoPublicacao,
    EstiloMensagemCanal,
    ModoEntregaPublicacao,
    LinkAfiliado,
    Observacao,
    Oferta,
    Plataforma,
    OrigemLink,
    Publicacao,
    TipoCanal,
)
from .telegram import (
    ErroTelegram,
    ErroTelegramIncerto,
    editar_legenda_telegram,
    editar_mensagem_telegram,
    obter_token_telegram,
)
from .whatsapp import (
    ErroWhatsApp,
    ErroWhatsAppIncerto,
    editar_mensagem_whatsapp,
)


PLACEHOLDER_LINK = "[vincule o link oficial de afiliado]"


def _verificar_sem_reserva(pub: Publicacao):
    if pub.estado == EstadoPublicacao.ENVIO_INCERTO or pub.envio_reservado_em is not None:
        raise ValidationError(
            "Há uma tentativa de envio com resultado incerto (pendente de conferência) para este canal. "
            f"Confira no Telegram se a mensagem saiu antes de confirmar, liberar nova tentativa ou usar conciliar_telegram {pub.pk}."
        )


def _validar_instante_opcional(instante, campo):
    efetivo = timezone.now() if instante is None else instante
    if not isinstance(efetivo, datetime) or not is_aware(efetivo):
        raise ValidationError({campo: "Informe data e hora com fuso horário."})
    return efetivo


@transaction.atomic
def registrar_observacao(*, plataforma, anuncio_id, vendedor_id, variante, titulo, categoria,
                         url, observado_em, preco, disponivel, posicao=None, elegivel=None,
                         imagem_url="", taxa_comissao=None, vendas=None,
                         preco_original=None, desconto_loja_percentual=None,
                         preservar_categoria_em_duplicata=False, preco_minimo_shopee=False,
                         preco_maximo_shopee=None, estoque_confirmado=None, avaliacao=None, oferta_ate=None):
    """Registra uma amostra e devolve (observação, criada). O instante identifica repetições."""
    if not isinstance(observado_em, datetime) or not is_aware(observado_em):
        raise ValidationError("A data da observação deve incluir o fuso horário.")
    if not isinstance(disponivel, bool) or (elegivel is not None and not isinstance(elegivel, bool)):
        raise ValidationError("Informe disponibilidade e elegibilidade como valores booleanos.")
    if posicao is not None and type(posicao) is not int:
        raise ValidationError("Informe a posição como número inteiro positivo.")
    if vendas is not None and (type(vendas) is not int or vendas < 0):
        raise ValidationError("Informe as vendas acumuladas como número inteiro não negativo.")
    if preco_original is not None and preco_original <= preco:
        preco_original = None
    if desconto_loja_percentual is not None:
        if type(desconto_loja_percentual) is not int or not (1 <= desconto_loja_percentual <= 99):
            desconto_loja_percentual = None
    identidade = dict(plataforma=plataforma, anuncio_id=anuncio_id, vendedor_id=vendedor_id,
                      variante=variante)
    metadados = dict(titulo=titulo, categoria=categoria, url=url)
    for campos in (identidade, metadados):
        for chave, valor in campos.items():
            if not isinstance(valor, str) or not valor.strip():
                raise ValidationError({chave: "Informe um texto válido."})
            campos[chave] = valor.strip()
    img_limpa = imagem_url.strip() if isinstance(imagem_url, str) else ""
    defaults_oferta = {**metadados, "imagem_url": img_limpa}
    candidata = Oferta(**identidade, **defaults_oferta)
    candidata.full_clean(validate_unique=False, validate_constraints=False)
    oferta, nova = Oferta.objects.select_for_update().get_or_create(**identidade, defaults=defaults_oferta)
    amostra = Observacao(
        oferta=oferta,
        observado_em=observado_em,
        preco=preco,
        preco_original=preco_original,
        desconto_loja_percentual=desconto_loja_percentual,
        preco_minimo_shopee=preco_minimo_shopee, preco_maximo_shopee=preco_maximo_shopee,
        estoque_confirmado=estoque_confirmado, avaliacao=avaliacao, oferta_ate=oferta_ate,
        disponivel=disponivel,
        posicao=posicao,
        elegivel=elegivel,
        imagem_url=img_limpa,
        taxa_comissao=taxa_comissao,
        vendas=vendas,
        **metadados,
    )
    amostra.full_clean(validate_unique=False, validate_constraints=False)
    anterior = oferta.observacoes.filter(observado_em=observado_em).first()
    if anterior:
        if preservar_categoria_em_duplicata:
            amostra.categoria = anterior.categoria
            # A posição depende da consulta, não da identidade do anúncio.
            amostra.posicao = anterior.posicao
            if any(getattr(anterior, campo) != getattr(amostra, campo) for campo in (
                "taxa_comissao", "desconto_loja_percentual", "preco_maximo_shopee", "preco_minimo_shopee",
                "oferta_ate", "estoque_confirmado", "avaliacao", "vendas",
            )):
                raise ValidationError("Dados comerciais divergentes no mesmo instante.")
        if any(getattr(anterior, campo) != getattr(amostra, campo)
               for campo in ("preco", "disponivel", "titulo", "categoria", "url", "posicao", "elegivel")):
            raise ValidationError("Já existe uma observação diferente para esta oferta neste instante.")
        return anterior, False
    amostra.save()
    if not nova and not oferta.observacoes.filter(observado_em__gt=observado_em).exists():
        campos_att = list(metadados)
        for chave, valor in metadados.items():
            setattr(oferta, chave, valor)
        if img_limpa:
            oferta.imagem_url = img_limpa
            campos_att.append("imagem_url")
        oferta.save(update_fields=campos_att)
    return amostra, True


def _confirmar_elegibilidade_pendente(oferta_travada: Oferta):
    ultima = (
        oferta_travada.observacoes.select_for_update()
        .order_by("-observado_em")
        .first()
    )
    if ultima is not None and ultima.elegivel is None:
        ultima.elegivel = True
        ultima.save(update_fields=["elegivel"])


@transaction.atomic
def registrar_link_afiliado(
    *,
    oferta,
    conta,
    canal,
    url_afiliado,
    url_original=None,
    etiqueta="",
    origem=OrigemLink.PORTAL_MANUAL,
    gerado_em=None,
    ativo=True,
    substituir_ativo=False,
    confirmar_elegibilidade=False,
):
    """Registra ou substitui o link oficial de uma oferta para um canal e devolve (link, criado)."""
    if not isinstance(oferta, Oferta) or not oferta.pk:
        raise ValidationError({"oferta": "Informe uma oferta já cadastrada."})
    if not isinstance(conta, ContaAfiliado) or not conta.pk:
        raise ValidationError({"conta": "Informe uma conta de afiliado válida."})
    if not isinstance(canal, CanalDestino) or not canal.pk:
        raise ValidationError({"canal": "Informe um canal de destino válido."})
    if (
        not isinstance(ativo, bool)
        or not isinstance(substituir_ativo, bool)
        or not isinstance(confirmar_elegibilidade, bool)
    ):
        raise ValidationError("Informe os indicadores booleanos como valores lógicos.")

    instante = _validar_instante_opcional(gerado_em, "gerado_em")

    oferta_travada = Oferta.objects.select_for_update().get(pk=oferta.pk)
    original = oferta_travada.url if not url_original or not str(url_original).strip() else url_original
    candidato = LinkAfiliado(
        oferta=oferta_travada,
        conta=conta,
        canal=canal,
        url_original=original,
        url_afiliado=url_afiliado,
        etiqueta=etiqueta or "",
        origem=origem,
        gerado_em=instante,
        ativo=ativo,
    )
    candidato.full_clean(validate_unique=False, validate_constraints=False)

    if ativo:
        atual = oferta_travada.links_afiliado.filter(canal=canal, ativo=True).first()
        if atual:
            mesmo_link = (
                atual.conta_id == conta.pk
                and atual.url_afiliado == candidato.url_afiliado
                and atual.url_original == candidato.url_original
                and atual.etiqueta == candidato.etiqueta
                and atual.origem == candidato.origem
            )
            if mesmo_link:
                if confirmar_elegibilidade:
                    _confirmar_elegibilidade_pendente(oferta_travada)
                return atual, False
            if not substituir_ativo:
                raise ValidationError(
                    {"canal": "Já existe um link de afiliado ativo para esta oferta neste canal."}
                )
            atual.ativo = False
            atual.save(update_fields=["ativo"])

    candidato.save()
    if confirmar_elegibilidade and ativo:
        _confirmar_elegibilidade_pendente(oferta_travada)
    return candidato, True


def _resolver_copy_canal(oferta, obs_atual, canal, *, permitir_ia=True):
    return gerar_abertura(oferta, obs_atual, canal, permitir_ia=permitir_ia)


def _aplicar_calculo_cupom_em_publicacao(pub: Publicacao, calculo: CalculoCupom | None):
    if calculo is not None and calculo.aplicavel and calculo.cupom is not None:
        pub.cupom = calculo.cupom
        pub.preco_final = calculo.preco_final
        pub.desconto_cupom = calculo.desconto_reais
        pub.codigo_cupom_aplicado = calculo.codigo_efetivo
    else:
        if pub.modo_cupom != "especifico":
            pub.cupom = None
        pub.preco_final = pub.preco_referencia
        pub.desconto_cupom = calculo.desconto_reais if calculo is not None else pub.desconto_cupom
        pub.codigo_cupom_aplicado = ""


class PreparacaoDesatualizada(ValidationError):
    """Interrompe a seleção daquele grupo até o motor ler a configuração atual."""


def chave_texto_automatico(oferta, obs, canal):
    """Identifica os dados usados na geração fora da transação do motor."""
    return (
        oferta.pk, obs.pk, obs.titulo, obs.categoria, oferta.anuncio_id,
        canal.estilo_mensagem, perfil(canal),
    )


def enfileirar_para_curadoria(*, oferta, canal, busca_origem=None, criada_em=None, automatica=False,
                             texto_preparado=None):
    # Na captura manual a chamada externa também precede a transação de escrita.
    if (not automatica and isinstance(canal, CanalDestino) and canal.pk and canal.usar_gancho_ia
            and isinstance(oferta, Oferta) and oferta.pk and canal.ativo and canal.aceita_plataforma(oferta.plataforma)
            and oferta.links_afiliado.filter(canal=canal, ativo=True, conta__ativa=True).exists()
            and not oferta.publicacoes.filter(canal=canal, estado__in=ESTADOS_PUBLICACAO_ABERTA).exists()):
        obs = oferta.observacoes.order_by("-observado_em").first()
        if obs and obs.elegivel and obs.disponivel:
            texto_preparado = (chave_texto_automatico(oferta, obs, canal), _resolver_copy_canal(oferta, obs, canal))
    return _gravar_na_fila(oferta=oferta, canal=canal, busca_origem=busca_origem, criada_em=criada_em,
                           automatica=automatica, texto_preparado=texto_preparado)


@transaction.atomic
def _gravar_na_fila(*, oferta, canal, busca_origem=None, criada_em=None, automatica=False,
                             texto_preparado=None):
    """Coloca uma oferta em revisão para um canal (ou devolve o item aberto existente)."""
    if not isinstance(oferta, Oferta) or not oferta.pk:
        raise ValidationError({"oferta": "Informe uma oferta válida."})
    if not isinstance(canal, CanalDestino) or not canal.pk:
        raise ValidationError({"canal": "Informe um canal de destino válido."})
    if busca_origem is not None and (not isinstance(busca_origem, BuscaSalva) or not busca_origem.pk):
        raise ValidationError({"busca_origem": "Informe uma busca salva válida."})
    if automatica and busca_origem is None:
        raise ValidationError("Informe a busca responsável pelo abastecimento automático.")
    if busca_origem is not None:
        regra = BuscaSalva.objects.select_for_update().filter(pk=busca_origem.pk, excluida_em__isnull=True).first()
        if regra is None:
            raise ValidationError({"busca_origem": "Esta busca automática foi excluída."})
        if automatica and (
            not regra.abastecer_fila or regra.auto_aprovar != busca_origem.auto_aprovar
            or regra.consulta_shopee != busca_origem.consulta_shopee
            or regra.filtros_shopee() != busca_origem.filtros_shopee()
            or regra.preco_maximo != busca_origem.preco_maximo
            or canal.pk not in {c.pk for c in regra.canais_alvo_ativos()}
        ):
            raise PreparacaoDesatualizada("A busca mudou durante a coleta. Aguarde o próximo ciclo.")
        busca_origem = regra
    canal = CanalDestino.objects.select_for_update().filter(pk=canal.pk, ativo=True).first()
    if canal is None:
        raise ValidationError({"canal": "Selecione um canal de destino ativo."})
    instante = _validar_instante_opcional(criada_em, "criada_em")
    oferta_travada = Oferta.objects.select_for_update().get(pk=oferta.pk)
    if not canal.aceita_plataforma(oferta_travada.plataforma):
        raise ValidationError(
            {"canal": "Este canal de destino não está habilitado para a plataforma da oferta."}
        )
    if busca_origem and busca_origem.plataforma and busca_origem.plataforma != oferta_travada.plataforma:
        raise ValidationError({"busca_origem": "A busca informada pertence a outra plataforma."})

    link_ativo = oferta_travada.links_afiliado.filter(canal=canal, ativo=True).first()
    aberta = (
        oferta_travada.publicacoes.select_for_update()
        .filter(
            canal=canal,
            estado__in=ESTADOS_PUBLICACAO_ABERTA,
        )
        .first()
    )
    if automatica:
        ultima = oferta_travada.publicacoes.filter(canal=canal).first()
        if canal.pausado or canal.requer_confirmacao_whatsapp:
            raise PreparacaoDesatualizada("Grupo pausado ou aguardando confirmação da conexão.")
        if ultima and ultima.estado == EstadoPublicacao.DESCARTADA:
            raise ValidationError("Oferta descartada neste grupo.")
        if aberta is not None:
            return aberta, False
        if canal.escopo_quarentena == "anuncio" and Publicacao.objects.filter(
            canal=canal, oferta__plataforma=oferta_travada.plataforma,
            oferta__anuncio_id=oferta_travada.anuncio_id, estado__in=ESTADOS_PUBLICACAO_ABERTA,
        ).exists():
            raise ValidationError("Outra variante deste anúncio já está na fila do grupo.")
    if aberta is not None:
        campos_atualizados = []
        if aberta.link_afiliado_id is None and link_ativo is not None:
            aberta.link_afiliado = link_ativo
            campos_atualizados.append("link_afiliado")
            if PLACEHOLDER_LINK in aberta.texto_mensagem:
                aberta.texto_mensagem = aberta.texto_mensagem.replace(
                    PLACEHOLDER_LINK, link_ativo.url_afiliado
                )
                aberta.texto_padrao = aberta.texto_padrao.replace(PLACEHOLDER_LINK, link_ativo.url_afiliado)
                campos_atualizados.extend(["texto_mensagem", "texto_padrao"])
        if campos_atualizados:
            aberta.save(update_fields=campos_atualizados)
        return aberta, False

    analise = analisar_sinais_oferta(oferta_travada)
    if analise.ultima_observacao is None:
        raise ValidationError("A oferta precisa ter ao menos uma observação antes da curadoria.")

    obs_atual = analise.ultima_observacao
    calculo = selecionar_melhor_cupom(
        oferta_travada,
        preco_bruto=obs_atual.preco,
        categoria_atual=obs_atual.categoria,
        agora=instante,
    )
    restricao = restricao_grupo(
        canal, oferta_travada.plataforma, obs_atual.titulo, calculo.preco_final, obs_atual.taxa_comissao,
    )
    if restricao:
        raise ValidationError(restricao)
    if texto_preparado is not None:
        chave, abertura = texto_preparado
        if chave != chave_texto_automatico(oferta_travada, obs_atual, canal):
            raise PreparacaoDesatualizada("O produto ou o estilo do grupo mudou durante a preparação.")
    else:
        abertura = _resolver_copy_canal(oferta_travada, obs_atual, canal, permitir_ia=False)
    gancho, titulo_exib = abertura
    texto = montar_mensagem_oferta(
        oferta_travada,
        link_ativo,
        canal=canal,
        analise=analise,
        calculo_cupom=calculo,
        gancho_criativo=gancho,
        titulo_exibicao=titulo_exib,
        agora=instante,
        placeholder_link=PLACEHOLDER_LINK,
    )
    publicacao = Publicacao(
        oferta=oferta_travada,
        canal=canal,
        busca_origem=busca_origem,
        busca_apenas_referencia=bool(
            busca_origem and not busca_origem.abastecer_fila and not busca_origem.tem_coleta_remota and not automatica
        ),
        consulta_shopee=(
            busca_origem.consulta_shopee
            if automatica and busca_origem.coletar_shopee_automaticamente and busca_origem.ultima_coleta_remota_em
            else []
        ),
        link_afiliado=link_ativo,
        estado=EstadoPublicacao.EM_REVISAO,
        preco_referencia=obs_atual.preco,
        motivo_selecao=analise.motivo_selecao,
        editorial=getattr(abertura, "registro", {}),
        gancho_criativo=gancho,
        titulo_exibicao=titulo_exib,
        texto_mensagem=texto,
        texto_padrao=texto,
        estilo_publicacao=canal.estilo_mensagem,
        criada_em=instante,
    )
    publicacao.produto_revisado = publicacao.dados_produto(obs_atual)
    _aplicar_calculo_cupom_em_publicacao(publicacao, calculo)
    publicacao.full_clean(validate_unique=False, validate_constraints=False)
    publicacao.save()
    return publicacao, True


@transaction.atomic
def atualizar_rascunho_publicacao(
    publicacao: Publicacao,
    *,
    agora=None,
    forcar_ia: bool | None = None,
    estilo_override: str | None = None,
) -> Publicacao:
    """Recalcula preço de referência, cupom elegível, motivo verificável e mensagem padrão."""
    instante = _validar_instante_opcional(agora, "criada_em")
    pub = (
        Publicacao.objects.select_for_update(of=("self",))
        .select_related("oferta", "canal", "cupom")
        .get(pk=publicacao.pk)
    )
    preparar_rascunho(pub, instante, estilo_override=estilo_override, forcar_ia=forcar_ia)
    pub.save()
    return pub


def preparar_rascunho(pub, instante, *, estilo_override=None, forcar_ia=None, copy_previa=None):
    """Monta uma prévia em memória. O chamador decide se deve persistir."""
    _verificar_sem_reserva(pub)
    if pub.estado not in {EstadoPublicacao.EM_REVISAO, EstadoPublicacao.APROVADA}:
        raise ValidationError("Só é possível regerar a mensagem de ofertas em revisão ou aprovadas.")

    pub.estilo_publicacao = estilo_override or pub.estilo_publicacao or pub.canal.estilo_mensagem
    if pub.estilo_publicacao not in EstiloMensagemCanal.values:
        raise ValidationError("Estilo de mensagem inválido.")
    pub.canal.estilo_mensagem = pub.estilo_publicacao

    analise = analisar_sinais_oferta(pub.oferta)
    if analise.ultima_observacao is None:
        raise ValidationError("A oferta não possui observações registradas.")

    obs_atual = analise.ultima_observacao
    link_ativo = pub.oferta.links_afiliado.filter(canal=pub.canal, ativo=True).first()
    calculo = calcular_cupom_publicacao(pub, obs_atual, instante)
    if pub.modo_cupom == "especifico" and not calculo.aplicavel:
        raise ValidationError(calculo.motivo_inelegibilidade)
    abertura = copy_previa or _resolver_copy_canal(
        pub.oferta, obs_atual, pub.canal, permitir_ia=forcar_ia is True,
    )
    gancho, titulo_exib = abertura
    pub.editorial = abertura.registro
    pub.link_afiliado = link_ativo
    pub.preco_referencia = obs_atual.preco
    _aplicar_calculo_cupom_em_publicacao(pub, calculo)
    pub.motivo_selecao = analise.motivo_selecao
    pub.gancho_criativo = gancho
    pub.titulo_exibicao = titulo_exib
    pub.texto_mensagem = montar_mensagem_oferta(
        pub.oferta,
        link_ativo,
        canal=pub.canal,
        analise=analise,
        calculo_cupom=calculo,
        gancho_criativo=gancho,
        titulo_exibicao=titulo_exib,
        agora=instante,
        placeholder_link=PLACEHOLDER_LINK,
    )
    pub.texto_padrao = pub.texto_mensagem
    pub.produto_revisado = pub.dados_produto(obs_atual)
    pub.estado = EstadoPublicacao.EM_REVISAO
    pub.destino_aprovado = ""
    pub.full_clean()
    return obs_atual


def _sincronizar_e_validar_prontidao(pub: Publicacao, *, texto_mensagem=None, agora=None):
    """Retorna (diagnostico, devolvida_mensagem). Não abre transação própria."""
    _verificar_sem_reserva(pub)
    if pub.estado not in {EstadoPublicacao.EM_REVISAO, EstadoPublicacao.APROVADA}:
        raise ValidationError("A publicação não está aberta para curadoria.")
    instante = agora or timezone.now()
    if pub.estilo_publicacao:
        pub.canal.estilo_mensagem = pub.estilo_publicacao
    diag = diagnosticar_publicacao(pub, agora=instante)
    if diag.link_ativo is not None and pub.link_afiliado_id != diag.link_ativo.pk:
        antigo_url = pub.link_afiliado.url_afiliado if pub.link_afiliado_id else PLACEHOLDER_LINK
        pub.link_afiliado = diag.link_ativo
        if pub.texto_mensagem and antigo_url in pub.texto_mensagem:
            pub.texto_mensagem = pub.texto_mensagem.replace(antigo_url, diag.link_ativo.url_afiliado)
            pub.texto_padrao = pub.texto_padrao.replace(antigo_url, diag.link_ativo.url_afiliado)

    precisa_regerar_por_queda_em_revisao = (
        not diag.deve_voltar_revisao
        and diag.ultima_observacao is not None
        and diag.ultima_observacao.preco < pub.preco_referencia
        and pub.estado == EstadoPublicacao.EM_REVISAO
    )
    precisa_regerar_por_cupom = (
        not diag.deve_voltar_revisao
        and diag.ultima_observacao is not None
        and diag.cupom_alterado
    )

    if precisa_regerar_por_queda_em_revisao or precisa_regerar_por_cupom:
        analise_sync = analisar_sinais_oferta(pub.oferta)
        pub.preco_referencia = diag.ultima_observacao.preco
        _aplicar_calculo_cupom_em_publicacao(pub, diag.calculo_cupom)
        pub.motivo_selecao = analise_sync.motivo_selecao
        pub.texto_mensagem = montar_mensagem_oferta(
            pub.oferta,
            pub.link_afiliado,
            canal=pub.canal,
            analise=analise_sync,
            calculo_cupom=diag.calculo_cupom,
            gancho_criativo=pub.gancho_criativo,
            titulo_exibicao=pub.titulo_exibicao,
            agora=instante,
            placeholder_link=PLACEHOLDER_LINK,
        )
        pub.texto_padrao = pub.texto_mensagem
    elif diag.calculo_cupom is not None and pub.preco_final is None:
        _aplicar_calculo_cupom_em_publicacao(pub, diag.calculo_cupom)

    if texto_mensagem is not None:
        pub.texto_mensagem = texto_mensagem
    elif not pub.texto_mensagem and diag.ultima_observacao is not None:
        pub.texto_mensagem = montar_mensagem_oferta(
            pub.oferta,
            pub.link_afiliado,
            canal=pub.canal,
            calculo_cupom=diag.calculo_cupom,
            gancho_criativo=pub.gancho_criativo,
            titulo_exibicao=pub.titulo_exibicao,
            agora=instante,
        )
        pub.texto_padrao = pub.texto_mensagem
    elif pub.link_afiliado_id and PLACEHOLDER_LINK in pub.texto_mensagem:
        pub.texto_mensagem = pub.texto_mensagem.replace(PLACEHOLDER_LINK, pub.link_afiliado.url_afiliado)
        pub.texto_padrao = pub.texto_padrao.replace(PLACEHOLDER_LINK, pub.link_afiliado.url_afiliado)

    if diag.deve_voltar_revisao and diag.ultima_observacao is not None:
        analise = analisar_sinais_oferta(pub.oferta)
        pub.estado = EstadoPublicacao.EM_REVISAO
        pub.preco_referencia = diag.ultima_observacao.preco
        _aplicar_calculo_cupom_em_publicacao(pub, diag.calculo_cupom)
        pub.motivo_selecao = analise.motivo_selecao
        pub.texto_mensagem = montar_mensagem_oferta(
            pub.oferta,
            pub.link_afiliado,
            canal=pub.canal,
            analise=analise,
            calculo_cupom=diag.calculo_cupom,
            gancho_criativo=pub.gancho_criativo,
            titulo_exibicao=pub.titulo_exibicao,
            agora=instante,
            placeholder_link=PLACEHOLDER_LINK,
        )
        pub.texto_padrao = pub.texto_mensagem
        pub.destino_aprovado = ""
        pub.save(
            update_fields=[
                "estado", "texto_padrao", "destino_aprovado",
                "preco_referencia",
                "cupom",
                "preco_final",
                "desconto_cupom",
                "codigo_cupom_aplicado",
                "motivo_selecao",
                "gancho_criativo",
                "titulo_exibicao",
                "link_afiliado",
                "texto_mensagem",
            ]
        )
        return diag, f"{diag.motivo_retorno_revisao} A prévia foi atualizada e devolvida para revisão."

    if not diag.bloqueios and not pub.texto_protegido():
        raise ValidationError("A mensagem diverge dos dados da oferta. Gere uma nova prévia no editor.")
    return diag, ""


def aprovar_publicacao(publicacao: Publicacao, *, texto_mensagem=None, agora=None) -> Publicacao:
    instante = _validar_instante_opcional(agora, "criada_em")
    motivo_devolucao = ""
    with transaction.atomic():
        pub = (
            Publicacao.objects.select_for_update(of=("self",))
            .select_related("oferta", "canal", "busca_origem", "link_afiliado", "cupom")
            .get(pk=publicacao.pk)
        )
        if pub.estado == EstadoPublicacao.PUBLICADA:
            raise ValidationError("Esta publicação já foi enviada ao canal.")
        diag, motivo_devolucao = _sincronizar_e_validar_prontidao(
            pub, texto_mensagem=texto_mensagem, agora=instante
        )
        if not motivo_devolucao:
            if diag.bloqueios:
                raise ValidationError(list(diag.bloqueios))
            if diag.ultima_observacao is not None:
                pub.preco_referencia = diag.ultima_observacao.preco
                _aplicar_calculo_cupom_em_publicacao(pub, diag.calculo_cupom)
            pub.motivo_republicacao = diag.motivo_republicacao
            pub.estado = EstadoPublicacao.APROVADA
            pub.destino_aprovado = pub.destino_atual
            pub.full_clean()
            pub.save()
    if motivo_devolucao:
        raise ValidationError(motivo_devolucao)
    return pub


def _validar_assistida(pub):
    _verificar_sem_reserva(pub)
    if (pub.estado != EstadoPublicacao.APROVADA or pub.canal.tipo == TipoCanal.TELEGRAM
            or pub.canal.envio_automatico_whatsapp or pub.canal.excluido_em):
        raise ValidationError("Confira se a publicação está aprovada para envio manual.")


@transaction.atomic
def indicar_duvida_manual(publicacao, *, agora):
    pub = Publicacao.objects.select_for_update().select_related("canal").get(pk=publicacao.pk)
    _validar_assistida(pub)
    pub.estado = EstadoPublicacao.ENVIO_INCERTO
    pub.tentativa_id = None
    pub.tentativa_envio_em = agora
    pub.detalhe_incerteza = "Compartilhamento manual sem confirmação. Confira a mensagem no grupo."
    pub.save(update_fields=["estado", "tentativa_id", "tentativa_envio_em", "detalhe_incerteza"])
    return pub


def publicar_manualmente(
    publicacao: Publicacao,
    *,
    id_mensagem_externa: str = "",
    agora=None,
    exigir_assistida=False,
) -> tuple[Publicacao, bool]:
    """Confirma envio assistido (como cópia para WhatsApp) após revalidar regras."""
    instante = _validar_instante_opcional(agora, "publicada_em")
    motivo_devolucao = ""
    with transaction.atomic():
        pub = (
            Publicacao.objects.select_for_update(of=("self",))
            .select_related("oferta", "canal", "busca_origem", "link_afiliado", "cupom")
            .get(pk=publicacao.pk)
        )
        if pub.estado == EstadoPublicacao.PUBLICADA:
            return pub, False
        if exigir_assistida:
            _validar_assistida(pub)
        diag, motivo_devolucao = _sincronizar_e_validar_prontidao(pub, agora=instante)
        if not motivo_devolucao:
            if diag.bloqueios:
                raise ValidationError(list(diag.bloqueios))
            pub.estado = EstadoPublicacao.PUBLICADA
            pub.modo_entrega = ModoEntregaPublicacao.MANUAL
            pub.publicada_em = instante
            pub.tentativa_envio_em = instante
            pub.envio_reservado_em = None
            pub.detalhe_incerteza = ""
            pub.motivo_republicacao = diag.motivo_republicacao
            if id_mensagem_externa and id_mensagem_externa.strip():
                pub.id_mensagem_externa = id_mensagem_externa.strip()
            pub.full_clean()
            pub.save()
    if motivo_devolucao:
        raise ValidationError(motivo_devolucao)
    return pub, True


@contextmanager
def _travar_tentativa(tentativa_id):
    """Protege a chamada externa sem manter uma transação aberta."""
    if connection.vendor == "postgresql":
        with trava_postgres(f"envio:{tentativa_id}", "O envio ainda está em andamento. Aguarde a conclusão."):
            yield
        return
    caminho = Path(gettempdir()) / f"achadinhos-envio-{tentativa_id.hex}.lock"
    try:
        arquivo = caminho.open("a+b")
    except OSError as exc:
        raise ValidationError("Não foi possível verificar a tentativa de envio local.") from exc
    adquiriu = False
    try:
        with arquivo:
            adquiriu = locks.lock(arquivo, locks.LOCK_EX | locks.LOCK_NB)
            if not adquiriu:
                raise ValidationError("O envio ainda está em andamento. Aguarde a conclusão.")
            yield
    finally:
        if adquiriu:
            with suppress(OSError):
                caminho.unlink()


def despachar_reserva(pub, transporte, **parametros):
    # A reserva pode ter sido conciliada se o processo ficou suspenso após o commit.
    with _travar_tentativa(pub.tentativa_id):
        if not Publicacao.objects.filter(
            pk=pub.pk, estado=EstadoPublicacao.ENVIO_INCERTO, tentativa_id=pub.tentativa_id,
            envio_reservado_em=pub.envio_reservado_em, id_mensagem_externa="",
        ).exists():
            raise ValidationError("Reserva alterada antes do envio. Confira o histórico.")
        return transporte(**parametros)


def conferir_anuncio_shopee(pub, instante, transporte=None):
    """Consulta a identidade exata fora da transação. Falha remota é temporária."""
    if pub.oferta.plataforma != Plataforma.SHOPEE or pub.estado not in (
        EstadoPublicacao.APROVADA, EstadoPublicacao.EM_REVISAO,
    ):
        return
    oferta = pub.oferta
    atual = oferta.observacoes.first()
    if not atual:
        return
    if not atual.preco_minimo_shopee:
        if pub.consulta_shopee or atual.coleta_id:
            raise ValidationError("Confira o preço e a variante em uma nova coleta Shopee.")
        return
    filtros = pub.busca_origem.filtros_shopee() if pub.busca_origem_id else {}
    lote = buscar_ofertas_shopee(
        observado_em=instante, produto=(oferta.vendedor_id, oferta.anuncio_id),
        categoria_destino=atual.categoria, limite=1, transporte=transporte, **filtros,
    )
    if not lote.registros:
        raise ValidationError(lote.ignorados[0] if lote.ignorados else "Anúncio indisponível na consulta individual da Shopee.")
    novo = lote.registros[0]
    if novo["preco"] != atual.preco:
        raise ValidationError(f"O preço na Shopee mudou para R$ {novo['preco']}. Faça uma nova coleta.")
    if any(novo[k] != getattr(atual, k) for k in ("titulo", "preco_maximo_shopee", "imagem_url")):
        raise ValidationError("Título, foto ou faixa de preços mudou na Shopee. Confira o anúncio.")
    if pub.canal.ganho_minimo_shopee is not None:
        calculo = calcular_cupom_publicacao(pub, atual, instante)
        motivo = restricao_grupo(
            pub.canal, oferta.plataforma, novo["titulo"], calculo.preco_final, novo["taxa_comissao"],
        )
        if motivo:
            raise ValidationError(motivo)
    if novo["oferta_ate"] and novo["oferta_ate"] != atual.oferta_ate:
        raise ValidationError("A validade da promoção mudou. Confira a oferta na Shopee.")


def _conferir_envio_direto(publicacao, instante):
    try:
        conferir_anuncio_shopee(Publicacao.objects.select_related("oferta", "busca_origem").get(pk=publicacao.pk), instante)
    except ErroShopee as exc:
        raise ValidationError("Não foi possível revalidar a oferta na Shopee.") from exc


def publicar_no_telegram(
    publicacao: Publicacao,
    *,
    token: str | None = None,
    cliente_http=None,
    cliente_imagem=None,
    agora=None,
) -> tuple[Publicacao, bool]:
    """Reserva duravelmente antes do HTTP e sinaliza ENVIO_INCERTO se a confirmação se perder."""
    _conferir_envio_direto(publicacao, _validar_instante_opcional(agora, "publicada_em"))
    instante = _validar_instante_opcional(agora, "publicada_em")
    motivo_devolucao = ""
    with transaction.atomic(durable=True):
        pub = (
            Publicacao.objects.select_for_update(of=("self",))
            .select_related("oferta", "canal", "busca_origem", "link_afiliado", "cupom")
            .get(pk=publicacao.pk)
        )
        if pub.estado in {EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA} or pub.id_mensagem_externa:
            if pub.estado not in {EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA}:
                pub.estado = EstadoPublicacao.PUBLICADA
                pub.publicada_em = pub.publicada_em or instante
                pub.envio_reservado_em = None
                pub.detalhe_incerteza = ""
                pub.save(update_fields=["estado", "publicada_em", "envio_reservado_em", "detalhe_incerteza"])
            return pub, False
        _verificar_sem_reserva(pub)
        if pub.canal.tipo != TipoCanal.TELEGRAM:
            raise ValidationError(
                "Este canal não é do tipo Telegram. Use a confirmação de publicação manual."
            )
        diag, motivo_devolucao = _sincronizar_e_validar_prontidao(pub, agora=instante)
        if not motivo_devolucao:
            if diag.bloqueios:
                raise ValidationError(list(diag.bloqueios))
            chave = obter_token_telegram() if token is None else token.strip()
            if not chave:
                raise ValidationError(
                    "Defina a variável de ambiente ACHADINHOS_TELEGRAM_TOKEN antes do envio automático ao Telegram."
                )
            if not pub.canal.identificador_externo:
                raise ValidationError(
                    "Preencha o endereço ou ID do canal (@seu_canal) no cadastro do canal de destino."
                )
            pub.estado = EstadoPublicacao.ENVIO_INCERTO
            pub.tentativa_id = uuid4()
            pub.envio_reservado_em = instante
            pub.tentativa_envio_em = instante
            pub.detalhe_incerteza = (
                "Envio reservado e em andamento; se houve interrupção, confira o canal antes de conciliar."
            )
            pub.motivo_republicacao = diag.motivo_republicacao
            pub.full_clean()
            pub.save()
            chat_id = pub.canal.identificador_externo
            texto_envio = pub.texto_mensagem
            motivo_repub = diag.motivo_republicacao
            url_foto = (
                (diag.ultima_observacao.imagem_url if diag.ultima_observacao else "")
                or pub.oferta.imagem_url
            )
            deve_enviar_foto = bool(pub.canal.enviar_foto)

    if motivo_devolucao:
        raise ValidationError(motivo_devolucao)

    try:
        resultado_envio = despachar_reserva(
            pub, despachar_midia_ou_texto_telegram,
            chat_id=chat_id,
            texto=texto_envio,
            imagem_url=url_foto,
            enviar_foto=deve_enviar_foto,
            token=chave,
            cliente_http=cliente_http,
            cliente_imagem=cliente_imagem,
        )
        message_id, saiu_com_foto = resultado_envio
        modo_entrega = resolver_modo_entrega(resultado_envio, saiu_com_foto=saiu_com_foto)
    except ErroTelegramIncerto as exc:
        detalhe = str(exc)[:500]
        try:
            with transaction.atomic():
                pub_incerta = Publicacao.objects.select_for_update().get(pk=publicacao.pk)
                if pub_incerta.reserva_corresponde(pub.tentativa_id, instante):
                    pub_incerta.estado = EstadoPublicacao.ENVIO_INCERTO
                    pub_incerta.detalhe_incerteza = detalhe
                    pub_incerta.save(update_fields=["estado", "detalhe_incerteza"])
        except DatabaseError:
            pass
        raise ValidationError(
            f"{detalhe} A publicação ficou retida como envio incerto para impedir duplicidade no canal."
        ) from None
    except ErroTelegram as exc:
        with transaction.atomic():
            pub_recusada = Publicacao.objects.select_for_update().get(pk=publicacao.pk)
            if pub_recusada.reserva_corresponde(pub.tentativa_id, instante):
                pub_recusada.estado = EstadoPublicacao.APROVADA
                pub_recusada.envio_reservado_em = None
                pub_recusada.detalhe_incerteza = ""
                pub_recusada.save(update_fields=["estado", "envio_reservado_em", "detalhe_incerteza"])
        raise ValidationError(str(exc)) from None

    try:
        with transaction.atomic():
            pub_final = Publicacao.objects.select_for_update().get(pk=publicacao.pk)
            if not pub_final.reserva_corresponde(pub.tentativa_id, instante):
                raise ValidationError(
                    f"A reserva mudou durante o envio. Confira a mensagem {message_id} no canal antes de conciliar."
                )
            pub_final.id_mensagem_externa = str(message_id)
            pub_final.enviada_com_foto = saiu_com_foto
            pub_final.modo_entrega = modo_entrega
            pub_final.estado = EstadoPublicacao.PUBLICADA
            pub_final.publicada_em = instante
            pub_final.envio_reservado_em = None
            pub_final.detalhe_incerteza = ""
            pub_final.motivo_republicacao = motivo_repub
            pub_final.save(
                update_fields=[
                    "id_mensagem_externa",
                    "enviada_com_foto",
                    "modo_entrega",
                    "estado",
                    "publicada_em",
                    "envio_reservado_em",
                    "detalhe_incerteza",
                    "motivo_republicacao",
                ]
            )
    except DatabaseError:
        raise ValidationError(
            f"Confirmação local falhou após o envio. Confira a mensagem {message_id} no canal e concilie a publicação."
        ) from None
    return pub_final, True


def publicar_no_whatsapp(
    publicacao: Publicacao,
    *,
    base_url: str | None = None,
    token: str | None = None,
    cliente_http=None,
    cliente_imagem=None,
    agora=None,
) -> tuple[Publicacao, bool]:
    """Reserva a publicação antes de enviar ao provedor de WhatsApp configurado."""
    _conferir_envio_direto(publicacao, _validar_instante_opcional(agora, "publicada_em"))
    instante = _validar_instante_opcional(agora, "publicada_em")
    motivo_devolucao = ""
    with transaction.atomic(durable=True):
        pub = (
            Publicacao.objects.select_for_update(of=("self",))
            .select_related("oferta", "canal", "busca_origem", "link_afiliado", "cupom")
            .get(pk=publicacao.pk)
        )
        if pub.estado in {EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA} or pub.id_mensagem_externa:
            if pub.estado not in {EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA}:
                pub.estado = EstadoPublicacao.PUBLICADA
                pub.publicada_em = pub.publicada_em or instante
                pub.envio_reservado_em = None
                pub.detalhe_incerteza = ""
                pub.save(update_fields=["estado", "publicada_em", "envio_reservado_em", "detalhe_incerteza"])
            return pub, False
        _verificar_sem_reserva(pub)
        if pub.canal.tipo != TipoCanal.WHATSAPP:
            raise ValidationError("Este canal não é do tipo WhatsApp.")
        if not pub.canal.envio_automatico_whatsapp or pub.canal.pausado:
            raise ValidationError("O envio automático de WhatsApp está desativado ou pausado neste grupo.")
        diag, motivo_devolucao = _sincronizar_e_validar_prontidao(pub, agora=instante)
        if not motivo_devolucao:
            if diag.bloqueios:
                raise ValidationError(list(diag.bloqueios))
            if not pub.canal.identificador_externo:
                raise ValidationError(
                    "Selecione o grupo ou canal de WhatsApp (JID @g.us ou @newsletter) nas configurações do canal antes de disparar."
                )
            pub.estado = EstadoPublicacao.ENVIO_INCERTO
            pub.tentativa_id = uuid4()
            pub.envio_reservado_em = instante
            pub.tentativa_envio_em = instante
            pub.detalhe_incerteza = (
                "Envio WhatsApp reservado e em andamento; se houve interrupção, confira o grupo antes de conciliar."
            )
            pub.motivo_republicacao = diag.motivo_republicacao
            pub.full_clean()
            pub.save()
            jid = pub.canal.identificador_externo
            texto_envio = pub.texto_mensagem
            motivo_repub = diag.motivo_republicacao
            url_foto = (
                (diag.ultima_observacao.imagem_url if diag.ultima_observacao else "")
                or pub.oferta.imagem_url
            )
            deve_enviar_foto = bool(pub.canal.enviar_foto)

    if motivo_devolucao:
        raise ValidationError(motivo_devolucao)

    try:
        resultado_envio = despachar_reserva(
            pub, despachar_midia_ou_texto_whatsapp,
            jid=jid,
            texto=texto_envio,
            imagem_url=url_foto,
            enviar_foto=deve_enviar_foto,
            base_url=base_url,
            token=token,
            cliente_http=cliente_http,
            cliente_imagem=cliente_imagem,
        )
        message_id, saiu_com_foto = resultado_envio
        modo_entrega = resolver_modo_entrega(resultado_envio, saiu_com_foto=saiu_com_foto)
    except ErroWhatsAppIncerto as exc:
        detalhe = str(exc)[:500]
        try:
            with transaction.atomic():
                pub_incerta = Publicacao.objects.select_for_update().get(pk=publicacao.pk)
                if pub_incerta.reserva_corresponde(pub.tentativa_id, instante):
                    pub_incerta.estado = EstadoPublicacao.ENVIO_INCERTO
                    pub_incerta.detalhe_incerteza = detalhe
                    pub_incerta.save(update_fields=["estado", "detalhe_incerteza"])
        except DatabaseError:
            pass
        raise ValidationError(
            f"{detalhe} A publicação ficou retida como envio incerto para impedir duplicidade no grupo."
        ) from None
    except ErroWhatsApp as exc:
        with transaction.atomic():
            pub_recusada = Publicacao.objects.select_for_update().get(pk=publicacao.pk)
            if pub_recusada.reserva_corresponde(pub.tentativa_id, instante):
                pub_recusada.estado = EstadoPublicacao.APROVADA
                pub_recusada.envio_reservado_em = None
                pub_recusada.detalhe_incerteza = ""
                pub_recusada.save(update_fields=["estado", "envio_reservado_em", "detalhe_incerteza"])
        raise ValidationError(str(exc)) from None

    try:
        with transaction.atomic():
            pub_final = Publicacao.objects.select_for_update().get(pk=publicacao.pk)
            if not pub_final.reserva_corresponde(pub.tentativa_id, instante):
                raise ValidationError(
                    f"A reserva mudou durante o envio. Confira a mensagem {message_id} no WhatsApp antes de conciliar."
                )
            pub_final.id_mensagem_externa = str(message_id)
            pub_final.enviada_com_foto = saiu_com_foto
            pub_final.modo_entrega = modo_entrega
            pub_final.estado = EstadoPublicacao.PUBLICADA
            pub_final.publicada_em = instante
            pub_final.envio_reservado_em = None
            pub_final.detalhe_incerteza = ""
            pub_final.motivo_republicacao = motivo_repub
            pub_final.save(
                update_fields=[
                    "id_mensagem_externa",
                    "enviada_com_foto",
                    "modo_entrega",
                    "estado",
                    "publicada_em",
                    "envio_reservado_em",
                    "detalhe_incerteza",
                    "motivo_republicacao",
                ]
            )
    except DatabaseError:
        raise ValidationError(
            f"Confirmação local falhou após o envio. Confira a mensagem {message_id} no grupo e concilie a publicação."
        ) from None
    return pub_final, True


def publicar_automatico_canal(
    publicacao: Publicacao,
    *,
    agora=None,
    cliente_http=None,
    cliente_imagem=None,
) -> tuple[Publicacao, bool]:
    """Despacha automaticamente pelo transporte do canal (Telegram ou WhatsApp Bridge)."""
    if publicacao.canal.tipo == TipoCanal.TELEGRAM:
        return publicar_no_telegram(
            publicacao,
            cliente_http=cliente_http,
            cliente_imagem=cliente_imagem,
            agora=agora,
        )
    if publicacao.canal.tipo == TipoCanal.WHATSAPP:
        return publicar_no_whatsapp(
            publicacao,
            cliente_http=cliente_http,
            cliente_imagem=cliente_imagem,
            agora=agora,
        )
    raise ValidationError("Este tipo de canal não possui transporte automático.")


def _validar_conciliacao(pub, instante):
    if pub.estado != EstadoPublicacao.ENVIO_INCERTO:
        raise ValidationError("Esta publicação não tem envio incerto para conferir.")
    referencia = pub.envio_reservado_em or pub.tentativa_envio_em
    if referencia and instante < referencia + timedelta(minutes=2):
        raise ValidationError("Aguarde pelo menos dois minutos e confirme que a tentativa de envio terminou.")
    if pub.tentativa_id:
        with _travar_tentativa(pub.tentativa_id):
            return referencia
    return referencia


@transaction.atomic
def confirmar_envio_incerto(
    publicacao: Publicacao,
    *,
    id_mensagem_externa: str = "",
    agora=None,
) -> Publicacao:
    """Confirma que uma tentativa incerta efetivamente chegou ao canal, sem reenviar."""
    instante = _validar_instante_opcional(agora, "publicada_em")
    pub = (
        Publicacao.objects.select_for_update(of=("self",))
        .select_related("oferta", "canal", "link_afiliado")
        .get(pk=publicacao.pk)
    )
    _validar_conciliacao(pub, instante)
    pub.estado = EstadoPublicacao.PUBLICADA
    pub.publicada_em = pub.envio_reservado_em or pub.tentativa_envio_em or instante
    pub.envio_reservado_em = None
    pub.detalhe_incerteza = ""
    if id_mensagem_externa and id_mensagem_externa.strip():
        pub.id_mensagem_externa = id_mensagem_externa.strip()
    pub.full_clean()
    pub.save()
    return pub


def liberar_reenvio_apos_incerteza(publicacao: Publicacao, *, agora=None) -> Publicacao:
    """Registra que a mensagem incerta não chegou ao canal e revalida a oferta."""
    instante = _validar_instante_opcional(agora, "tentativa_envio_em")
    motivo_devolucao = ""
    with transaction.atomic():
        pub = (
            Publicacao.objects.select_for_update(of=("self",))
            .select_related("oferta", "canal", "busca_origem", "link_afiliado", "cupom")
            .get(pk=publicacao.pk)
        )
        _validar_conciliacao(pub, instante)
        if pub.canal.excluido_em is not None:
            raise ValidationError("Restaure o grupo antes de liberar um novo envio.")

        pub.estado = EstadoPublicacao.APROVADA
        pub.envio_reservado_em = None
        pub.detalhe_incerteza = ""
        diag, motivo_devolucao = _sincronizar_e_validar_prontidao(pub, agora=instante)
        if motivo_devolucao:
            pub.save(update_fields=["envio_reservado_em", "detalhe_incerteza"])
        else:
            if diag.bloqueios:
                pub.estado = EstadoPublicacao.EM_REVISAO
                pub.save(update_fields=["estado", "envio_reservado_em", "detalhe_incerteza"])
            else:
                pub.motivo_republicacao = diag.motivo_republicacao
                pub.full_clean()
                pub.save()
    if motivo_devolucao:
        raise ValidationError(motivo_devolucao)
    return pub


@transaction.atomic
def conciliar_envio_telegram(
    publicacao_id: int,
    *,
    mensagem_id: int | None = None,
    confirmar_ausencia: bool = False,
    agora=None,
) -> Publicacao:
    """Registra a conferência humana via CLI de um envio incerto/reservado, sem acessar o Telegram."""
    instante = _validar_instante_opcional(agora, "envio_reservado_em")
    pub = Publicacao.objects.select_for_update().get(pk=publicacao_id)
    referencia = _validar_conciliacao(pub, instante)
    if confirmar_ausencia == (mensagem_id is not None):
        raise ValidationError("Informe o ID da mensagem ou confirme expressamente a ausência.")
    if confirmar_ausencia:
        pub.envio_reservado_em = None
        pub.detalhe_incerteza = ""
        pub.estado = EstadoPublicacao.EM_REVISAO
        pub.save(update_fields=["envio_reservado_em", "detalhe_incerteza", "estado"])
    else:
        if type(mensagem_id) is not int or mensagem_id < 1:
            raise ValidationError("Informe o ID numérico positivo da mensagem no canal.")
        if Publicacao.objects.filter(canal_id=pub.canal_id, id_mensagem_externa=str(mensagem_id)).exists():
            raise ValidationError("Este ID de mensagem já consta em outra publicação do canal.")
        pub.id_mensagem_externa = str(mensagem_id)
        pub.publicada_em = referencia or instante
        pub.envio_reservado_em = None
        pub.detalhe_incerteza = ""
        pub.estado = EstadoPublicacao.PUBLICADA
        pub.save(
            update_fields=[
                "id_mensagem_externa",
                "publicada_em",
                "envio_reservado_em",
                "detalhe_incerteza",
                "estado",
            ]
        )
    return pub


@transaction.atomic
def excluir_busca_automatica(busca: BuscaSalva, *, agora=None) -> None:
    instante = _validar_instante_opcional(agora, "excluida_em")
    alterada = BuscaSalva.objects.filter(pk=busca.pk, excluida_em__isnull=True).update(
        excluida_em=instante, abastecer_fila=False, auto_aprovar=False, coleta_solicitada_em=None,
    )
    if alterada:
        _descartar_pendentes_sem_reserva(
            Publicacao.objects.filter(busca_origem=busca),
            instante=instante, motivo="A busca automática de origem foi excluída.",
        )


def _descartar_pendentes_sem_reserva(publicacoes, *, instante, motivo):
    publicacoes.filter(
        estado__in=(EstadoPublicacao.EM_REVISAO, EstadoPublicacao.APROVADA),
        envio_reservado_em__isnull=True,
        publicada_em__isnull=True,
    ).update(estado=EstadoPublicacao.DESCARTADA, encerrada_em=instante, motivo_decisao=motivo)


@transaction.atomic
def excluir_grupo(canal: CanalDestino, *, agora=None) -> None:
    instante = _validar_instante_opcional(agora, "excluido_em")
    alterado = CanalDestino.objects.filter(pk=canal.pk, excluido_em__isnull=True).update(
        excluido_em=instante, ativo=False, pausado=True,
    )
    if alterado:
        _descartar_pendentes_sem_reserva(
            Publicacao.objects.filter(canal=canal), instante=instante,
            motivo="O grupo de destino foi excluído.",
        )


@transaction.atomic
def descartar_publicacao(publicacao: Publicacao, *, motivo: str = "", agora=None) -> Publicacao:
    instante = _validar_instante_opcional(agora, "encerrada_em")
    pub = Publicacao.objects.select_for_update().get(pk=publicacao.pk)
    _verificar_sem_reserva(pub)
    if pub.estado == EstadoPublicacao.PUBLICADA or pub.publicada_em:
        raise ValidationError(
            "Oferta já publicada não pode ser descartada; marque-a como expirada/encerrada."
        )
    pub.estado = EstadoPublicacao.DESCARTADA
    pub.encerrada_em = instante
    if motivo and motivo.strip():
        pub.motivo_decisao = motivo.strip()
    pub.full_clean()
    pub.save()
    return pub


def encerrar_publicacao(
    publicacao: Publicacao,
    *,
    motivo: str = "",
    atualizar_telegram: bool = False,
    token: str | None = None,
    cliente_http=None,
    agora=None,
) -> Publicacao:
    instante = _validar_instante_opcional(agora, "encerrada_em")
    prefixo = "[OFERTA ENCERRADA]"
    with transaction.atomic():
        pub = (
            Publicacao.objects.select_for_update(of=("self",))
            .select_related("canal")
            .get(pk=publicacao.pk)
        )
        _verificar_sem_reserva(pub)
        if pub.publicada_em is None:
            raise ValidationError("Somente publicações já enviadas podem ser encerradas.")
        texto_atualizado = pub.texto_mensagem
        for antigo in (AVISO_ANTERIOR, "Publicidade"):
            if texto_atualizado.startswith(antigo + "\n\n"):
                aviso = aviso_publicitario(pub.oferta.plataforma)
                texto_atualizado = texto_atualizado.replace(antigo, aviso, 1).lstrip()
                break
        if texto_atualizado and not texto_atualizado.startswith(prefixo):
            texto_atualizado = f"{prefixo}\n{texto_atualizado}"
        chat_id = pub.canal.identificador_externo
        msg_id = pub.id_mensagem_externa
        eh_telegram = pub.canal.tipo == TipoCanal.TELEGRAM
        eh_whatsapp_auto = (
            pub.canal.tipo == TipoCanal.WHATSAPP and bool(pub.canal.envio_automatico_whatsapp)
        )
        eh_foto = bool(pub.enviada_com_foto)

    if atualizar_telegram and eh_telegram and msg_id:
        try:
            if eh_foto:
                editar_legenda_telegram(
                    chat_id=chat_id,
                    message_id=msg_id,
                    legenda=texto_atualizado,
                    token=token,
                    cliente_http=cliente_http,
                )
            else:
                editar_mensagem_telegram(
                    chat_id=chat_id,
                    message_id=msg_id,
                    texto=texto_atualizado,
                    token=token,
                    cliente_http=cliente_http,
                )
        except ErroTelegram as exc:
            raise ValidationError(str(exc)) from None
    elif (atualizar_telegram and eh_whatsapp_auto and msg_id and not eh_foto
          and pub.destino_aprovado == pub.destino_atual):
        try:
            editar_mensagem_whatsapp(
                jid=chat_id,
                message_id=msg_id,
                texto=texto_atualizado,
                cliente_http=cliente_http,
            )
        except ErroWhatsApp:
            # No WhatsApp a janela de edição é de ~15 min; encerra no banco sem falhar caso tenha expirado.
            pass

    with transaction.atomic():
        pub_final = Publicacao.objects.select_for_update().get(pk=publicacao.pk)
        pub_final.estado = EstadoPublicacao.EXPIRADA
        pub_final.encerrada_em = instante
        pub_final.texto_mensagem = texto_atualizado
        if motivo and motivo.strip():
            pub_final.motivo_decisao = motivo.strip()
        pub_final.save(
            update_fields=["estado", "encerrada_em", "texto_mensagem", "motivo_decisao"]
        )
    return pub_final
