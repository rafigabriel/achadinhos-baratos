from datetime import datetime

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.timezone import is_aware

from .curadoria import (
    analisar_sinais_oferta,
    diagnosticar_publicacao,
    montar_mensagem_oferta,
)
from .models import (
    ESTADOS_PUBLICACAO_ABERTA,
    BuscaSalva,
    CanalDestino,
    ContaAfiliado,
    EstadoPublicacao,
    LinkAfiliado,
    Observacao,
    Oferta,
    OrigemLink,
    Publicacao,
    TipoCanal,
)
from .telegram import (
    ErroTelegram,
    ErroTelegramIncerto,
    editar_mensagem_telegram,
    enviar_mensagem_telegram,
    obter_token_telegram,
)


PLACEHOLDER_LINK = "[vincule o link oficial de afiliado]"


def _validar_instante_opcional(instante, campo):
    efetivo = timezone.now() if instante is None else instante
    if not isinstance(efetivo, datetime) or not is_aware(efetivo):
        raise ValidationError({campo: "Informe data e hora com fuso horário."})
    return efetivo


@transaction.atomic
def registrar_observacao(*, plataforma, anuncio_id, vendedor_id, variante, titulo, categoria,
                         url, observado_em, preco, disponivel, posicao=None, elegivel=None):
    """Registra uma amostra e devolve (observação, criada). O instante identifica repetições."""
    if not isinstance(observado_em, datetime) or not is_aware(observado_em):
        raise ValidationError("A data da observação deve incluir o fuso horário.")
    if not isinstance(disponivel, bool) or (elegivel is not None and not isinstance(elegivel, bool)):
        raise ValidationError("Informe disponibilidade e elegibilidade como valores booleanos.")
    if posicao is not None and type(posicao) is not int:
        raise ValidationError("Informe a posição como número inteiro positivo.")
    identidade = dict(plataforma=plataforma, anuncio_id=anuncio_id, vendedor_id=vendedor_id,
                      variante=variante)
    metadados = dict(titulo=titulo, categoria=categoria, url=url)
    for campos in (identidade, metadados):
        for chave, valor in campos.items():
            if not isinstance(valor, str) or not valor.strip():
                raise ValidationError({chave: "Informe um texto válido."})
            campos[chave] = valor.strip()
    candidata = Oferta(**identidade, **metadados)
    candidata.full_clean(validate_unique=False, validate_constraints=False)
    oferta, nova = Oferta.objects.select_for_update().get_or_create(**identidade, defaults=metadados)
    amostra = Observacao(oferta=oferta, observado_em=observado_em, preco=preco,
                         disponivel=disponivel, posicao=posicao, elegivel=elegivel, **metadados)
    amostra.full_clean(validate_unique=False, validate_constraints=False)
    anterior = oferta.observacoes.filter(observado_em=observado_em).first()
    if anterior:
        for campo in (*metadados, "preco", "disponivel", "posicao", "elegivel"):
            if getattr(anterior, campo) != getattr(amostra, campo):
                raise ValidationError("Já existe uma observação diferente para a oferta neste instante.")
        return anterior, False
    if not nova and not oferta.observacoes.filter(observado_em__gt=observado_em).exists():
        for campo, valor in metadados.items():
            setattr(oferta, campo, valor)
        oferta.save(update_fields=list(metadados))
    amostra.save()
    return amostra, True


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
):
    """Registra ou substitui o link oficial de uma oferta para um canal e devolve (link, criado)."""
    if not isinstance(oferta, Oferta) or not oferta.pk:
        raise ValidationError({"oferta": "Informe uma oferta já cadastrada."})
    if not isinstance(conta, ContaAfiliado) or not conta.pk:
        raise ValidationError({"conta": "Informe uma conta de afiliado válida."})
    if not isinstance(canal, CanalDestino) or not canal.pk:
        raise ValidationError({"canal": "Informe um canal de destino válido."})
    if not isinstance(ativo, bool) or not isinstance(substituir_ativo, bool):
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
                return atual, False
            if not substituir_ativo:
                raise ValidationError(
                    {"canal": "Já existe um link de afiliado ativo para esta oferta neste canal."}
                )
            atual.ativo = False
            atual.save(update_fields=["ativo"])

    candidato.save()
    return candidato, True


@transaction.atomic
def enfileirar_para_curadoria(*, oferta, canal, busca_origem=None, criada_em=None):
    """Coloca uma oferta em revisão para um canal (ou devolve o item aberto existente)."""
    if not isinstance(oferta, Oferta) or not oferta.pk:
        raise ValidationError({"oferta": "Informe uma oferta válida."})
    if not isinstance(canal, CanalDestino) or not canal.pk:
        raise ValidationError({"canal": "Informe um canal de destino válido."})
    if busca_origem is not None and (not isinstance(busca_origem, BuscaSalva) or not busca_origem.pk):
        raise ValidationError({"busca_origem": "Informe uma busca salva válida."})

    instante = _validar_instante_opcional(criada_em, "criada_em")
    oferta_travada = Oferta.objects.select_for_update().get(pk=oferta.pk)

    if not canal.ativo:
        raise ValidationError({"canal": "Selecione um canal de destino ativo."})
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
    if aberta is not None:
        campos_atualizados = []
        if aberta.link_afiliado_id is None and link_ativo is not None:
            aberta.link_afiliado = link_ativo
            campos_atualizados.append("link_afiliado")
            if PLACEHOLDER_LINK in aberta.texto_mensagem:
                aberta.texto_mensagem = aberta.texto_mensagem.replace(
                    PLACEHOLDER_LINK, link_ativo.url_afiliado
                )
                campos_atualizados.append("texto_mensagem")
        if campos_atualizados:
            aberta.save(update_fields=campos_atualizados)
        return aberta, False

    analise = analisar_sinais_oferta(oferta_travada)
    if analise.ultima_observacao is None:
        raise ValidationError("A oferta precisa ter ao menos uma observação antes da curadoria.")

    texto = montar_mensagem_oferta(
        oferta_travada,
        link_ativo,
        analise=analise,
        placeholder_link=PLACEHOLDER_LINK,
    )
    publicacao = Publicacao(
        oferta=oferta_travada,
        canal=canal,
        busca_origem=busca_origem,
        link_afiliado=link_ativo,
        estado=EstadoPublicacao.EM_REVISAO,
        preco_referencia=analise.ultima_observacao.preco,
        motivo_selecao=analise.motivo_selecao,
        texto_mensagem=texto,
        criada_em=instante,
    )
    publicacao.full_clean(validate_unique=False, validate_constraints=False)
    publicacao.save()
    return publicacao, True


@transaction.atomic
def atualizar_rascunho_publicacao(publicacao: Publicacao) -> Publicacao:
    """Recalcula preço de referência, motivo verificável e mensagem padrão para item não enviado."""
    pub = (
        Publicacao.objects.select_for_update()
        .select_related("oferta", "canal")
        .get(pk=publicacao.pk)
    )
    if pub.estado not in {EstadoPublicacao.EM_REVISAO, EstadoPublicacao.APROVADA}:
        raise ValidationError("Só é possível regerar a mensagem de ofertas em revisão ou aprovadas.")

    analise = analisar_sinais_oferta(pub.oferta)
    if analise.ultima_observacao is None:
        raise ValidationError("A oferta não possui observações registradas.")

    link_ativo = pub.oferta.links_afiliado.filter(canal=pub.canal, ativo=True).first()
    pub.link_afiliado = link_ativo
    pub.preco_referencia = analise.ultima_observacao.preco
    pub.motivo_selecao = analise.motivo_selecao
    pub.texto_mensagem = montar_mensagem_oferta(
        pub.oferta,
        link_ativo,
        analise=analise,
        placeholder_link=PLACEHOLDER_LINK,
    )
    if link_ativo is None and pub.estado == EstadoPublicacao.APROVADA:
        pub.estado = EstadoPublicacao.EM_REVISAO
    pub.full_clean()
    pub.save()
    return pub


def _sincronizar_e_validar_prontidao(pub: Publicacao, *, texto_mensagem=None, agora=None):
    """Retorna (diagnostico, devolvida_mensagem). Não abre transação própria."""
    diag = diagnosticar_publicacao(pub, agora=agora)
    if diag.link_ativo is not None and pub.link_afiliado_id != diag.link_ativo.pk:
        antigo_url = pub.link_afiliado.url_afiliado if pub.link_afiliado_id else PLACEHOLDER_LINK
        pub.link_afiliado = diag.link_ativo
        if pub.texto_mensagem and antigo_url in pub.texto_mensagem:
            pub.texto_mensagem = pub.texto_mensagem.replace(antigo_url, diag.link_ativo.url_afiliado)

    if texto_mensagem is not None:
        pub.texto_mensagem = texto_mensagem
    elif not pub.texto_mensagem and diag.ultima_observacao is not None:
        pub.texto_mensagem = montar_mensagem_oferta(pub.oferta, pub.link_afiliado)
    elif pub.link_afiliado_id and PLACEHOLDER_LINK in pub.texto_mensagem:
        pub.texto_mensagem = pub.texto_mensagem.replace(
            PLACEHOLDER_LINK, pub.link_afiliado.url_afiliado
        )

    if diag.deve_voltar_revisao and diag.ultima_observacao is not None:
        analise = analisar_sinais_oferta(pub.oferta)
        pub.estado = EstadoPublicacao.EM_REVISAO
        pub.preco_referencia = diag.ultima_observacao.preco
        pub.motivo_selecao = analise.motivo_selecao
        pub.texto_mensagem = montar_mensagem_oferta(
            pub.oferta,
            pub.link_afiliado,
            analise=analise,
            placeholder_link=PLACEHOLDER_LINK,
        )
        pub.save(
            update_fields=[
                "estado",
                "preco_referencia",
                "motivo_selecao",
                "link_afiliado",
                "texto_mensagem",
            ]
        )
        return diag, f"{diag.motivo_retorno_revisao} A prévia foi atualizada e devolvida para revisão."

    return diag, ""


def aprovar_publicacao(publicacao: Publicacao, *, texto_mensagem=None, agora=None) -> Publicacao:
    instante = _validar_instante_opcional(agora, "criada_em")
    motivo_devolucao = ""
    with transaction.atomic():
        pub = (
            Publicacao.objects.select_for_update()
            .select_related("oferta", "canal", "busca_origem", "link_afiliado")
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
            pub.motivo_republicacao = diag.motivo_republicacao
            pub.estado = EstadoPublicacao.APROVADA
            pub.full_clean()
            pub.save()
    if motivo_devolucao:
        raise ValidationError(motivo_devolucao)
    return pub


def publicar_manualmente(
    publicacao: Publicacao,
    *,
    id_mensagem_externa: str = "",
    agora=None,
) -> tuple[Publicacao, bool]:
    """Confirma envio assistido (como cópia para WhatsApp) após revalidar regras."""
    instante = _validar_instante_opcional(agora, "publicada_em")
    motivo_devolucao = ""
    with transaction.atomic():
        pub = (
            Publicacao.objects.select_for_update()
            .select_related("oferta", "canal", "busca_origem", "link_afiliado")
            .get(pk=publicacao.pk)
        )
        if pub.estado == EstadoPublicacao.PUBLICADA:
            return pub, False
        diag, motivo_devolucao = _sincronizar_e_validar_prontidao(pub, agora=instante)
        if not motivo_devolucao:
            if diag.bloqueios:
                raise ValidationError(list(diag.bloqueios))
            pub.estado = EstadoPublicacao.PUBLICADA
            pub.publicada_em = instante
            pub.tentativa_envio_em = instante
            pub.detalhe_incerteza = ""
            pub.motivo_republicacao = diag.motivo_republicacao
            if id_mensagem_externa and id_mensagem_externa.strip():
                pub.id_mensagem_externa = id_mensagem_externa.strip()
            pub.full_clean()
            pub.save()
    if motivo_devolucao:
        raise ValidationError(motivo_devolucao)
    return pub, True


def publicar_no_telegram(
    publicacao: Publicacao,
    *,
    token: str | None = None,
    cliente_http=None,
    agora=None,
) -> tuple[Publicacao, bool]:
    """Revalida e publica no Telegram; sinaliza ENVIO_INCERTO se a confirmação de rede se perder."""
    instante = _validar_instante_opcional(agora, "publicada_em")
    motivo_devolucao = ""
    with transaction.atomic():
        pub = (
            Publicacao.objects.select_for_update()
            .select_related("oferta", "canal", "busca_origem", "link_afiliado")
            .get(pk=publicacao.pk)
        )
        if pub.estado == EstadoPublicacao.PUBLICADA or pub.id_mensagem_externa:
            if pub.estado != EstadoPublicacao.PUBLICADA:
                pub.estado = EstadoPublicacao.PUBLICADA
                pub.publicada_em = pub.publicada_em or instante
                pub.detalhe_incerteza = ""
                pub.save(update_fields=["estado", "publicada_em", "detalhe_incerteza"])
            return pub, False
        if pub.estado == EstadoPublicacao.ENVIO_INCERTO:
            raise ValidationError(
                "Há uma tentativa de envio com resultado incerto para este canal. "
                "Confira no Telegram se a mensagem saiu antes de confirmar o envio ou liberar nova tentativa."
            )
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
            pub.estado = EstadoPublicacao.APROVADA
            pub.tentativa_envio_em = instante
            pub.motivo_republicacao = diag.motivo_republicacao
            pub.full_clean()
            pub.save()
            chat_id = pub.canal.identificador_externo
            texto_envio = pub.texto_mensagem
            motivo_repub = diag.motivo_republicacao

    if motivo_devolucao:
        raise ValidationError(motivo_devolucao)

    try:
        message_id = enviar_mensagem_telegram(
            chat_id=chat_id,
            texto=texto_envio,
            token=token,
            cliente_http=cliente_http,
        )
    except ErroTelegramIncerto as exc:
        detalhe = str(exc)[:500]
        with transaction.atomic():
            pub_incerta = Publicacao.objects.select_for_update().get(pk=publicacao.pk)
            pub_incerta.estado = EstadoPublicacao.ENVIO_INCERTO
            pub_incerta.tentativa_envio_em = instante
            pub_incerta.detalhe_incerteza = detalhe
            pub_incerta.save(
                update_fields=["estado", "tentativa_envio_em", "detalhe_incerteza"]
            )
        raise ValidationError(
            f"{detalhe} A publicação ficou retida como envio incerto para impedir duplicidade no canal."
        ) from None
    except ErroTelegram as exc:
        raise ValidationError(str(exc)) from None

    with transaction.atomic():
        pub_final = Publicacao.objects.select_for_update().get(pk=publicacao.pk)
        pub_final.id_mensagem_externa = message_id
        pub_final.estado = EstadoPublicacao.PUBLICADA
        pub_final.publicada_em = instante
        pub_final.detalhe_incerteza = ""
        pub_final.motivo_republicacao = motivo_repub
        pub_final.save(
            update_fields=[
                "id_mensagem_externa",
                "estado",
                "publicada_em",
                "detalhe_incerteza",
                "motivo_republicacao",
            ]
        )
    return pub_final, True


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
        Publicacao.objects.select_for_update()
        .select_related("oferta", "canal", "link_afiliado")
        .get(pk=publicacao.pk)
    )
    if pub.estado != EstadoPublicacao.ENVIO_INCERTO:
        raise ValidationError("Apenas publicações com envio incerto podem usar esta confirmação.")

    pub.estado = EstadoPublicacao.PUBLICADA
    pub.publicada_em = pub.tentativa_envio_em or instante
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
            Publicacao.objects.select_for_update()
            .select_related("oferta", "canal", "busca_origem", "link_afiliado")
            .get(pk=publicacao.pk)
        )
        if pub.estado != EstadoPublicacao.ENVIO_INCERTO:
            raise ValidationError("Apenas publicações com envio incerto podem ser liberadas por esta ação.")

        pub.estado = EstadoPublicacao.APROVADA
        pub.detalhe_incerteza = ""
        diag, motivo_devolucao = _sincronizar_e_validar_prontidao(pub, agora=instante)
        if not motivo_devolucao:
            if diag.bloqueios:
                pub.estado = EstadoPublicacao.EM_REVISAO
                pub.save(update_fields=["estado", "detalhe_incerteza"])
            else:
                pub.motivo_republicacao = diag.motivo_republicacao
                pub.full_clean()
                pub.save()
    if motivo_devolucao:
        raise ValidationError(motivo_devolucao)
    return pub


@transaction.atomic
def descartar_publicacao(publicacao: Publicacao, *, motivo: str = "", agora=None) -> Publicacao:
    instante = _validar_instante_opcional(agora, "encerrada_em")
    pub = Publicacao.objects.select_for_update().get(pk=publicacao.pk)
    if pub.estado == EstadoPublicacao.PUBLICADA:
        raise ValidationError(
            "Oferta já publicada não pode ser descartada; marque-a como expirada/encerrada."
        )
    if pub.estado == EstadoPublicacao.ENVIO_INCERTO:
        raise ValidationError(
            "Confira antes no canal se o envio incerto saiu (confirmando ou liberando reenvio) antes de descartar."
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
            Publicacao.objects.select_for_update()
            .select_related("canal")
            .get(pk=publicacao.pk)
        )
        texto_atualizado = pub.texto_mensagem
        if texto_atualizado and not texto_atualizado.startswith(prefixo):
            texto_atualizado = f"{prefixo}\n{texto_atualizado}"
        chat_id = pub.canal.identificador_externo
        msg_id = pub.id_mensagem_externa
        eh_telegram = pub.canal.tipo == TipoCanal.TELEGRAM

    if atualizar_telegram and eh_telegram and msg_id:
        try:
            editar_mensagem_telegram(
                chat_id=chat_id,
                message_id=msg_id,
                texto=texto_atualizado,
                token=token,
                cliente_http=cliente_http,
            )
        except ErroTelegram as exc:
            raise ValidationError(str(exc)) from None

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
