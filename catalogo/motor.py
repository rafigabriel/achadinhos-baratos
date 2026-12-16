"""Motor de fila, janelas de horário, cadência por canal/remetente e simulação auditável."""

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import hashlib
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Count, F, Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.timezone import is_aware

from .apresentacao import sem_ia_externa
from .coleta import (
    MAX_PAGINAS_COLETA_SHOPEE,
    emitir_link_shopee_para_canal,
    executar_coleta,
    executar_coleta_shopee,
)
from .conectores.mercado_livre import ErroColeta
from .conectores.shopee import ErroShopee, obter_credenciais_shopee
from .curadoria import diagnosticar_publicacao, obter_minutos_validade_observacao
from .models import (
    ESTADOS_PUBLICACAO_ABERTA,
    BuscaSalva,
    CanalDestino,
    ConfiguracaoMotor,
    EstadoPublicacao,
    ExecucaoColeta,
    ExecucaoMotor,
    Plataforma,
    Publicacao,
    TipoCanal,
)
from .servicos import (
    _sincronizar_e_validar_prontidao,
    aprovar_publicacao,
    despachar_reserva,
    despachar_midia_ou_texto_telegram,
    despachar_midia_ou_texto_whatsapp,
    enfileirar_para_curadoria,
)
from .telegram import (
    ErroTelegram,
    ErroTelegramIncerto,
    enviar_mensagem_telegram,
    obter_token_telegram,
)
from .whatsapp import ErroWhatsApp, ErroWhatsAppIncerto


PISO_CADENCIA_SEGUNDOS = 60
RESERVA_BUSCA_SHOPEE = 5


@dataclass(frozen=True)
class EstadoJanela:
    aberta: bool
    proxima_abertura: datetime | None
    fechamento_atual: datetime | None
    motivo: str = ""


@dataclass(frozen=True)
class DecisaoPublicacaoMotor:
    publicacao_id: int
    oferta_id: int
    oferta_titulo: str
    canal_id: int
    canal_nome: str
    acao: str
    codigo_motivo: str
    detalhe: str
    horario_previsto: datetime | None = None
    alerta_validade: str = ""

    def para_json(self, fuso: ZoneInfo | None = None) -> dict:
        previsto_iso = None
        if self.horario_previsto is not None:
            alvo = self.horario_previsto.astimezone(fuso) if fuso else timezone.localtime(self.horario_previsto)
            previsto_iso = alvo.isoformat()
        return {
            "publicacao_id": self.publicacao_id,
            "oferta_id": self.oferta_id,
            "oferta_titulo": self.oferta_titulo,
            "canal_id": self.canal_id,
            "canal_nome": self.canal_nome,
            "acao": self.acao,
            "codigo_motivo": self.codigo_motivo,
            "detalhe": self.detalhe,
            "horario_previsto": previsto_iso,
            "alerta_validade": self.alerta_validade,
        }


def obter_fuso_canal(canal: CanalDestino) -> ZoneInfo:
    nome = (canal.fuso_horario or "America/Sao_Paulo").strip()
    try:
        return ZoneInfo(nome)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("America/Sao_Paulo")


def calcular_atraso_variacao(escopo: str, ultimo_disparo: datetime, variacao_maxima: int) -> int:
    """Retorna variação adicional determinística em [0, variacao_maxima] para evitar oscilação."""
    teto = max(0, int(variacao_maxima or 0))
    if teto == 0:
        return 0
    semente = f"{escopo}:{int(ultimo_disparo.timestamp())}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(semente).digest()[:4], "big") % (teto + 1)


def _proxima_data_ativa(
    data_base: date,
    hora_abertura: time,
    dias_ativos: set[int],
    tz: ZoneInfo,
    *,
    permitir_hoje: bool,
) -> datetime | None:
    inicio_delta = 0 if permitir_hoje else 1
    for delta in range(inicio_delta, 8):
        candidata = data_base + timedelta(days=delta)
        if candidata.weekday() in dias_ativos:
            return datetime.combine(candidata, hora_abertura, tzinfo=tz)
    return None


def avaliar_janela_canal(canal: CanalDestino, instante: datetime) -> EstadoJanela:
    tz = obter_fuso_canal(canal)
    local = instante.astimezone(tz)
    dias = canal.dias_ativos_conjunto()
    if not dias:
        return EstadoJanela(
            aberta=False,
            proxima_abertura=None,
            fechamento_atual=None,
            motivo="Nenhum dia ativo configurado para este canal.",
        )

    if canal.operar_24h:
        if local.weekday() in dias:
            fechamento = None
            for delta in range(1, 8):
                futuro = local.date() + timedelta(days=delta)
                if futuro.weekday() not in dias:
                    fechamento = datetime.combine(futuro, time(0, 0), tzinfo=tz)
                    break
            return EstadoJanela(aberta=True, proxima_abertura=None, fechamento_atual=fechamento)
        prox = _proxima_data_ativa(local.date(), time(0, 0), dias, tz, permitir_hoje=False)
        texto_prox = f" (abre em {prox:%d/%m/%Y às %H:%M})" if prox else ""
        return EstadoJanela(
            aberta=False,
            proxima_abertura=prox,
            fechamento_atual=None,
            motivo=f"Dia da semana fora da agenda do canal{texto_prox}.",
        )

    inicio = canal.janela_inicio
    fim = canal.janela_fim

    if inicio < fim:
        if local.weekday() in dias and inicio <= local.time() < fim:
            fechamento = datetime.combine(local.date(), fim, tzinfo=tz)
            return EstadoJanela(aberta=True, proxima_abertura=None, fechamento_atual=fechamento)
        permitir_hoje = local.weekday() in dias and local.time() < inicio
        prox = _proxima_data_ativa(local.date(), inicio, dias, tz, permitir_hoje=permitir_hoje)
        texto_prox = f"; abre em {prox:%d/%m/%Y às %H:%M}" if prox else ""
        return EstadoJanela(
            aberta=False,
            proxima_abertura=prox,
            fechamento_atual=None,
            motivo=f"Fora da janela do canal ({inicio:%H:%M}–{fim:%H:%M}{texto_prox}).",
        )

    # Janela cruzando meia-noite (inicio > fim, ex.: 20:00–02:00).
    if local.time() >= inicio:
        dia_turno = local.date()
        if dia_turno.weekday() in dias:
            fechamento = datetime.combine(local.date() + timedelta(days=1), fim, tzinfo=tz)
            return EstadoJanela(aberta=True, proxima_abertura=None, fechamento_atual=fechamento)
    elif local.time() < fim:
        dia_turno = local.date() - timedelta(days=1)
        if dia_turno.weekday() in dias:
            fechamento = datetime.combine(local.date(), fim, tzinfo=tz)
            return EstadoJanela(aberta=True, proxima_abertura=None, fechamento_atual=fechamento)

    permitir_hoje = local.time() < inicio and local.weekday() in dias
    prox = _proxima_data_ativa(local.date(), inicio, dias, tz, permitir_hoje=permitir_hoje)
    texto_prox = f"; abre em {prox:%d/%m/%Y às %H:%M}" if prox else ""
    return EstadoJanela(
        aberta=False,
        proxima_abertura=prox,
        fechamento_atual=None,
        motivo=f"Fora da janela noturna do canal ({inicio:%H:%M}–{fim:%H:%M}{texto_prox}).",
    )


def _limites_dia_local(tz: ZoneInfo, data_local: date) -> tuple[datetime, datetime]:
    inicio = datetime.combine(data_local, time(0, 0), tzinfo=tz)
    fim = datetime.combine(data_local + timedelta(days=1), time(0, 0), tzinfo=tz)
    return inicio, fim


def contar_envios_dia_canal(canal: CanalDestino, data_local: date) -> int:
    tz = obter_fuso_canal(canal)
    inicio_dia, fim_dia = _limites_dia_local(tz, data_local)
    return (
        Publicacao.objects.annotate(
            instante_efetivo=Coalesce("publicada_em", "envio_reservado_em", "tentativa_envio_em", "criada_em")
        )
        .filter(
            canal=canal,
            estado__in=[
                EstadoPublicacao.PUBLICADA,
                EstadoPublicacao.EXPIRADA,
                EstadoPublicacao.ENVIO_INCERTO,
            ],
            instante_efetivo__gte=inicio_dia,
            instante_efetivo__lt=fim_dia,
        )
        .count()
    )


def ultimo_disparo_canais(canais_ids: list[int]) -> datetime | None:
    if not canais_ids:
        return None
    registro = (
        Publicacao.objects.annotate(
            instante_disparo=Coalesce("publicada_em", "envio_reservado_em", "tentativa_envio_em")
        )
        .filter(
            canal_id__in=canais_ids,
            estado__in=[
                EstadoPublicacao.PUBLICADA,
                EstadoPublicacao.EXPIRADA,
                EstadoPublicacao.ENVIO_INCERTO,
            ],
            instante_disparo__isnull=False,
        )
        .order_by("-instante_disparo")
        .values_list("instante_disparo", flat=True)
        .first()
    )
    return registro


def canais_mesmo_remetente(canal: CanalDestino) -> list[CanalDestino]:
    alvo = canal.remetente_efetivo()
    ativos = list(CanalDestino.objects.all().order_by("pk"))
    return [c for c in ativos if c.remetente_efetivo() == alvo]


def _avaliar_transporte_canal(canal: CanalDestino, token_telegram: str | None = None) -> tuple[bool, str, str]:
    if canal.tipo == TipoCanal.WHATSAPP:
        if not getattr(canal, "envio_automatico_whatsapp", False):
            return (
                False,
                "canal_manual",
                f"Canal {canal.get_tipo_display().lower()} opera com envio manual assistido nesta etapa.",
            )
        if not canal.identificador_externo:
            return (
                False,
                "whatsapp_incompleto",
                "Selecione o grupo ou canal de WhatsApp nas configurações antes do disparo automático.",
            )
        return True, "", ""

    if canal.tipo != TipoCanal.TELEGRAM:
        return (
            False,
            "canal_manual",
            f"Canal {canal.get_tipo_display().lower()} opera com envio manual assistido nesta etapa.",
        )
    chave = obter_token_telegram() if token_telegram is None else token_telegram.strip()
    if not canal.identificador_externo:
        return (
            False,
            "telegram_incompleto",
            "Preencha o endereço ou ID do canal (@seu_canal) antes do disparo automático.",
        )
    if not chave:
        return (
            False,
            "telegram_incompleto",
            "Defina ACHADINHOS_TELEGRAM_TOKEN para habilitar envios automáticos no Telegram.",
        )
    return True, "", ""


def _proximo_instante_cadencia(
    canal: CanalDestino,
    ultimo_canal: datetime | None,
    ultimo_remetente: datetime | None,
    *,
    piso_remetente_segundos: int = PISO_CADENCIA_SEGUNDOS,
) -> tuple[datetime | None, str, str]:
    remetente = canal.remetente_efetivo()
    base_canal = max(PISO_CADENCIA_SEGUNDOS, int(canal.intervalo_minimo_segundos or PISO_CADENCIA_SEGUNDOS))
    base_remetente = max(base_canal, int(piso_remetente_segundos or PISO_CADENCIA_SEGUNDOS))
    liberado_canal = None
    liberado_remetente = None

    if ultimo_canal is not None:
        extra_c = calcular_atraso_variacao(
            f"canal:{canal.pk}", ultimo_canal, canal.variacao_maxima_segundos
        )
        liberado_canal = ultimo_canal + timedelta(seconds=base_canal + extra_c)

    if ultimo_remetente is not None:
        extra_r = calcular_atraso_variacao(
            f"remetente:{remetente}", ultimo_remetente, canal.variacao_maxima_segundos
        )
        liberado_remetente = ultimo_remetente + timedelta(
            seconds=base_remetente + extra_r
        )

    if liberado_canal and liberado_remetente:
        if liberado_remetente > liberado_canal:
            return liberado_remetente, "cadencia_remetente", "Aguardando espaçamento do remetente compartilhado"
        return liberado_canal, "cadencia_canal", "Aguardando intervalo mínimo do canal"
    if liberado_remetente:
        return liberado_remetente, "cadencia_remetente", "Aguardando espaçamento do remetente compartilhado"
    if liberado_canal:
        return liberado_canal, "cadencia_canal", "Aguardando intervalo mínimo do canal"
    return None, "", ""


def _resolver_slot_fila(
    *,
    canal: CanalDestino,
    agora: datetime,
    agendada_para: datetime | None,
    ultimo_canal: datetime | None,
    ultimo_remetente: datetime | None,
    piso_remetente_segundos: int,
    contagem_dias: dict[tuple[int, date], int],
) -> tuple[datetime | None, str, str]:
    tz = obter_fuso_canal(canal)
    t = agora
    codigo_inicial = "liberada"
    motivo_inicial = "Pronta para despacho imediato."

    if agendada_para is not None and agendada_para > t:
        t = agendada_para
        local_ag = agendada_para.astimezone(tz)
        codigo_inicial = "agendada_futuro"
        motivo_inicial = f"Agendada para não sair antes de {local_ag:%d/%m/%Y às %H:%M}."

    barreira_cadencia, cod_cad, txt_cad = _proximo_instante_cadencia(
        canal,
        ultimo_canal,
        ultimo_remetente,
        piso_remetente_segundos=piso_remetente_segundos,
    )
    if barreira_cadencia is not None and barreira_cadencia > t:
        t = barreira_cadencia
        local_cad = barreira_cadencia.astimezone(tz)
        codigo_inicial = cod_cad
        motivo_inicial = f"{txt_cad} (liberada a partir de {local_cad:%H:%M:%S})."

    for _ in range(16):
        janela = avaliar_janela_canal(canal, t)
        if not janela.aberta:
            if janela.proxima_abertura is None:
                return None, "janela_fechada", janela.motivo
            if codigo_inicial == "liberada":
                codigo_inicial = "janela_fechada"
                motivo_inicial = janela.motivo
            t = janela.proxima_abertura
            continue

        data_local = t.astimezone(tz).date()
        chave_dia = (canal.pk, data_local)
        if chave_dia not in contagem_dias:
            contagem_dias[chave_dia] = contar_envios_dia_canal(canal, data_local)
        usados = contagem_dias[chave_dia]
        if usados >= canal.limite_diario:
            amanha_zero = datetime.combine(data_local + timedelta(days=1), time(0, 0), tzinfo=tz)
            if codigo_inicial == "liberada":
                codigo_inicial = "limite_diario"
                motivo_inicial = (
                    f"Limite diário do canal atingido ({usados}/{canal.limite_diario} envios em {data_local:%d/%m/%Y})."
                )
            t = amanha_zero
            continue

        return t, codigo_inicial, motivo_inicial

    return None, "janela_fechada", "Não foi encontrado horário disponível nos próximos 14 dias."


def _alerta_vencimento_previsto(pub: Publicacao, horario_previsto: datetime | None) -> str:
    if horario_previsto is None:
        return ""
    avisos: list[str] = []
    ultima = pub.oferta.observacoes.order_by("-observado_em").first()
    if ultima is not None:
        vence_em = ultima.observado_em + timedelta(minutes=obter_minutos_validade_observacao())
        if horario_previsto > vence_em:
            local_vence = timezone.localtime(vence_em)
            avisos.append(
                f"Atenção: a conferência de preço vencerá em {local_vence:%d/%m/%Y às %H:%M}, "
                "antes do horário previsto de envio."
            )
    if pub.cupom_id and pub.cupom and pub.cupom.valido_ate is not None:
        if horario_previsto > pub.cupom.valido_ate:
            local_cupom = timezone.localtime(pub.cupom.valido_ate)
            avisos.append(
                f"Atenção: o cupom {pub.cupom.codigo or pub.cupom.nome} vencerá em "
                f"{local_cupom:%d/%m/%Y às %H:%M} (antes do envio previsto; será recalculado sem cupom)."
            )
    return " ".join(avisos)


def _validar_instante_motor(agora: datetime | None) -> datetime:
    efetivo = timezone.now() if agora is None else agora
    if not isinstance(efetivo, datetime) or not is_aware(efetivo):
        raise ValidationError("O horário de referência do motor deve incluir fuso horário.")
    return efetivo


def _paginas_da_busca_shopee(busca, canais, instante):
    primeira = 1
    if busca.ultima_coleta_remota_em:
        coleta_anterior = busca.identificador_coleta_automatica(busca.ultima_coleta_remota_em)
        primeira = ExecucaoColeta.objects.filter(
            pk=coleta_anterior, estado=ExecucaoColeta.Estado.CONCLUIDA,
        ).values_list("proxima_pagina_shopee", flat=True).first() or 1

    if busca.coleta_solicitada_em is not None:
        return primeira, MAX_PAGINAS_COLETA_SHOPEE

    estados = (EstadoPublicacao.APROVADA,) if busca.auto_aprovar else (
        EstadoPublicacao.APROVADA, EstadoPublicacao.EM_REVISAO,
    )
    validade = instante - timedelta(minutes=obter_minutos_validade_observacao())
    fila = dict(
        Publicacao.objects.filter(
            busca_origem=busca, canal__in=canais, estado__in=estados,
            oferta__observacoes__observado_em__range=(validade, instante),
        ).values("canal_id").annotate(total=Count("pk", distinct=True)).values_list("canal_id", "total")
    )
    precisa_repor = any(fila.get(c.pk, 0) < min(RESERVA_BUSCA_SHOPEE, c.limite_diario) for c in canais)
    return primeira, MAX_PAGINAS_COLETA_SHOPEE if precisa_repor else 1


def coletar_fontes_automaticas_do_motor(
    *,
    agora: datetime | None = None,
    canal_id: int | None = None,
    busca_id: int | None = None,
    transporte_shopee=None,
    solicitacao: datetime | None = None,
) -> int:
    """Executa coletas remotas periódicas ou atende uma solicitação do Hub para uma busca."""
    instante = _validar_instante_motor(agora)
    if solicitacao is not None and busca_id is None:
        raise ValidationError("Indique qual busca deve ser executada agora.")
    if solicitacao is None and ConfiguracaoMotor.obter().pausa_global:
        return 0

    app_id_sh, secret_sh = obter_credenciais_shopee()
    tem_credenciais_shopee = bool(transporte_shopee is not None or (app_id_sh and secret_sh))
    buscas = BuscaSalva.objects.filter(excluida_em__isnull=True).filter(
        Q(coletar_shopee_automaticamente=True)
        | (Q(plataforma=Plataforma.MERCADO_LIVRE) & ~Q(categoria_radar=""))
    )
    if busca_id is not None:
        buscas = buscas.filter(pk=busca_id)
    if solicitacao is not None:
        buscas = buscas.filter(coleta_solicitada_em=solicitacao)
    else:
        buscas = buscas.filter(abastecer_fila=True)
    buscas = list(
        buscas
        .select_related("canal_destino")
        .prefetch_related("canais_extras")
        .order_by("pk")
    )
    if not buscas:
        return 0

    novas_observacoes = 0
    for busca in buscas:
        loja = busca.plataforma or Plataforma.SHOPEE
        if loja == Plataforma.SHOPEE and not tem_credenciais_shopee:
            if solicitacao is not None:
                raise ValidationError("Configure a conexão com a Shopee para buscar ofertas.")
            continue
        canais = [
            c
            for c in busca.canais_alvo_ativos()
            if not c.pausado
            and c.aceita_plataforma(loja)
            and (canal_id is None or c.pk == canal_id)
        ]
        if not canais and busca.coleta_solicitada_em is None:
            continue

        intervalo_min = max(5, int(busca.intervalo_coleta_minutos or 60))
        if (
            busca.coleta_solicitada_em is None
            and busca.ultima_coleta_remota_em is not None
            and instante < busca.ultima_coleta_remota_em + timedelta(minutes=intervalo_min)
        ):
            continue

        termo_busca = (busca.termo or busca.categoria or "").strip()
        cat_destino = (busca.categoria or busca.termo or "Geral Shopee").strip()
        coleta_id = busca.identificador_coleta_automatica(instante)
        try:
            if loja == Plataforma.MERCADO_LIVRE:
                res = executar_coleta(categoria_id=busca.categoria_radar, coleta_id=coleta_id, limite=15)
            else:
                primeira_pagina, max_paginas = _paginas_da_busca_shopee(busca, canais, instante)
                res = executar_coleta_shopee(
                    coleta_id=coleta_id,
                    keyword=termo_busca,
                    categoria_destino=cat_destino,
                    sort_type=int(busca.ordenacao_shopee or 2),
                    limite=15,
                    primeira_pagina=primeira_pagina,
                    max_paginas=max_paginas,
                    preco_maximo=None if busca.considerar_cupom_no_preco_maximo else busca.preco_maximo,
                    comissao_minima_pct=busca.comissao_minima_percentual,
                    canais_para_link=canais if solicitacao is None else [],
                    etiqueta_busca=f"busca{busca.pk}",
                    simular=False,
                    agora=instante,
                    transporte=transporte_shopee,
                )
            novas_observacoes += res.novas
            BuscaSalva.objects.filter(
                pk=busca.pk, abastecer_fila=busca.abastecer_fila, excluida_em__isnull=True,
                coleta_solicitada_em=busca.coleta_solicitada_em,
                ultima_coleta_remota_em=busca.ultima_coleta_remota_em,
            ).update(
                ultima_coleta_remota_em=instante, coleta_solicitada_em=None,
            )
        except (ErroColeta, ErroShopee, ValidationError):
            if solicitacao is not None:
                raise
            # Falha remota isolada não derruba o ciclo de despacho do motor.
            continue

    return novas_observacoes


def abastecer_fila_pelas_buscas(
    *,
    agora: datetime | None = None,
    canal_id: int | None = None,
    busca_id: int | None = None,
    emitir_links_shopee: bool = False,
    transporte_shopee=None,
) -> int:
    """Enfileira (e autoaprova quando habilitado) candidatos elegíveis das buscas salvas ativas."""
    instante = _validar_instante_motor(agora)
    if ConfiguracaoMotor.obter().pausa_global:
        return 0

    buscas = BuscaSalva.objects.filter(abastecer_fila=True, excluida_em__isnull=True)
    if busca_id is not None:
        buscas = buscas.filter(pk=busca_id)
    buscas = list(
        buscas
        .select_related("canal_destino")
        .prefetch_related("canais_extras")
        .order_by("pk")
    )
    if not buscas:
        return 0

    app_id_sh, secret_sh = obter_credenciais_shopee()
    pode_gerar_link_shopee = bool(
        emitir_links_shopee and (transporte_shopee is not None or (app_id_sh and secret_sh))
    )

    abastecidas = 0
    for busca in buscas:
        canais = [
            c
            for c in busca.canais_alvo_ativos()
            if not c.pausado and (canal_id is None or c.pk == canal_id)
        ]
        if not canais:
            continue
        candidatos = list(busca.resultados(agora=instante)[:50])
        if not candidatos:
            continue

        for canal in canais:
            for oferta in candidatos:
                if not canal.aceita_plataforma(oferta.plataforma):
                    continue
                if (
                    pode_gerar_link_shopee
                    and oferta.plataforma == Plataforma.SHOPEE
                    and not oferta.links_afiliado.filter(canal=canal, ativo=True).exists()
                ):
                    try:
                        emitir_link_shopee_para_canal(
                            oferta,
                            canal,
                            etiqueta_extra=f"busca{busca.pk}",
                            agora=instante,
                            transporte=transporte_shopee,
                        )
                    except (ErroShopee, ValidationError):
                        pass

                # Rascunhos existentes e decisões humanas nunca são autoaprovados.
                ultima = oferta.publicacoes.filter(canal=canal).first()
                if ultima and ultima.estado in (*ESTADOS_PUBLICACAO_ABERTA, EstadoPublicacao.DESCARTADA):
                    continue

                sonda = Publicacao(
                    oferta=oferta,
                    canal=canal,
                    busca_origem=busca,
                    preco_referencia=oferta.preco_atual,
                    criada_em=instante,
                )
                diag = diagnosticar_publicacao(sonda, agora=instante)
                if busca.auto_aprovar:
                    if diag.bloqueios or diag.deve_voltar_revisao:
                        continue
                    try:
                        with transaction.atomic():
                            pub, criada = enfileirar_para_curadoria(
                                oferta=oferta, canal=canal, busca_origem=busca,
                                criada_em=instante, automatica=True,
                            )
                            if criada:
                                aprovar_publicacao(pub, agora=instante)
                                abastecidas += 1
                    except ValidationError:
                        pass
                else:
                    bloqueio_repeticao_ou_idade = any(
                        trecho in texto
                        for texto in diag.bloqueios
                        for trecho in ("há menos de", "envio incerto", "Observação vencida", "data futura")
                    )
                    if bloqueio_repeticao_ou_idade:
                        continue
                    try:
                        _, criada = enfileirar_para_curadoria(
                            oferta=oferta,
                            canal=canal,
                            busca_origem=busca,
                            criada_em=instante, automatica=True,
                        )
                        if criada:
                            abastecidas += 1
                    except ValidationError:
                        pass
    return abastecidas


def _alternar_publicacoes_por_grupo(aprovadas, instante):
    ordem_lojas = (Plataforma.SHOPEE, Plataforma.MERCADO_LIVRE, Plataforma.AMAZON)
    filas = defaultdict(lambda: defaultdict(deque))
    diagnosticos = {}
    for pub in aprovadas:
        if pub.agendada_para is None and pub.canal.alternar_lojas:
            filas[pub.canal_id][pub.oferta.plataforma].append(pub)

    substituicoes = {}
    for canal_id, por_loja in filas.items():
        if len(por_loja) < 2:
            continue
        for fila in por_loja.values():
            for pub in tuple(fila):
                diag = diagnosticar_publicacao(pub, agora=instante)
                diagnosticos[pub.pk] = diag
                if diag.bloqueios or diag.deve_voltar_revisao:
                    fila.remove(pub)
        ultima = (
            Publicacao.objects.filter(canal_id=canal_id, publicada_em__isnull=False)
            .order_by("-publicada_em", "-pk").values_list("oferta__plataforma", flat=True).first()
        )
        proxima = (ordem_lojas.index(ultima) + 1) % len(ordem_lojas) if ultima in ordem_lojas else 0
        prontas = deque()
        while any(por_loja.values()):
            loja = ordem_lojas[proxima]
            proxima = (proxima + 1) % len(ordem_lojas)
            if por_loja[loja]:
                prontas.append(por_loja[loja].popleft())
        substituicoes[canal_id] = prontas

    ordenadas = []
    for pub in aprovadas:
        diag = diagnosticos.get(pub.pk)
        if diag is not None and not diag.bloqueios and not diag.deve_voltar_revisao:
            pub = substituicoes[pub.canal_id].popleft()
        ordenadas.append(pub)
    return ordenadas, diagnosticos


def planejar_fila_motor(
    *,
    agora: datetime | None = None,
    canal_id: int | None = None,
    busca_id: int | None = None,
    token_telegram: str | None = None,
) -> list[DecisaoPublicacaoMotor]:
    """Projeta a fila de ofertas APROVADAS sem alterar estados nem acionar rede."""
    instante = _validar_instante_motor(agora)
    config = ConfiguracaoMotor.obter()

    filtro = Q(estado=EstadoPublicacao.APROVADA)
    if canal_id is not None:
        filtro &= Q(canal_id=canal_id)
    if busca_id is not None:
        filtro &= Q(busca_origem_id=busca_id)

    aprovadas = list(
        Publicacao.objects.select_related("oferta", "canal", "busca_origem", "link_afiliado", "cupom")
        .annotate(ordem_fila=Coalesce("agendada_para", "criada_em"))
        .filter(filtro)
        .order_by("ordem_fila", "pk")
    )
    if not aprovadas:
        return []
    diagnosticos = {}
    if not config.pausa_global:
        aprovadas, diagnosticos = _alternar_publicacoes_por_grupo(aprovadas, instante)

    todos_canais = list(CanalDestino.objects.all().order_by("pk"))
    mapa_remetente_ids: dict[str, list[int]] = {}
    mapa_remetente_piso: dict[str, int] = {}
    for c in todos_canais:
        rem = c.remetente_efetivo()
        mapa_remetente_ids.setdefault(rem, []).append(c.pk)
        mapa_remetente_piso[rem] = max(
            mapa_remetente_piso.get(rem, PISO_CADENCIA_SEGUNDOS),
            int(c.intervalo_minimo_segundos or PISO_CADENCIA_SEGUNDOS),
        )

    ultimo_por_canal: dict[int, datetime | None] = {}
    ultimo_por_remetente: dict[str, datetime | None] = {}
    contagem_dias: dict[tuple[int, date], int] = {}
    decisoes: list[DecisaoPublicacaoMotor] = []

    for pub in aprovadas:
        canal = pub.canal
        remetente = canal.remetente_efetivo()

        if config.pausa_global:
            complemento = f" ({config.motivo_pausa})" if config.motivo_pausa else ""
            decisoes.append(
                DecisaoPublicacaoMotor(
                    publicacao_id=pub.pk,
                    oferta_id=pub.oferta_id,
                    oferta_titulo=pub.oferta.titulo,
                    canal_id=canal.pk,
                    canal_nome=canal.nome,
                    acao="retida",
                    codigo_motivo="pausa_global",
                    detalhe=f"Pausa global do motor ativa{complemento}.",
                )
            )
            continue

        if (pub.busca_origem_id and not pub.busca_apenas_referencia
                and not pub.busca_origem.abastecer_fila and not pub.busca_origem.excluida_em):
            decisoes.append(DecisaoPublicacaoMotor(
                publicacao_id=pub.pk, oferta_id=pub.oferta_id, oferta_titulo=pub.oferta.titulo,
                canal_id=canal.pk, canal_nome=canal.nome, acao="retida",
                codigo_motivo="busca_pausada", detalhe="A busca automática está pausada.",
            ))
            continue
        diag = diagnosticos.get(pub.pk) or diagnosticar_publicacao(pub, agora=instante)
        if diag.deve_voltar_revisao:
            decisoes.append(
                DecisaoPublicacaoMotor(
                    publicacao_id=pub.pk,
                    oferta_id=pub.oferta_id,
                    oferta_titulo=pub.oferta.titulo,
                    canal_id=canal.pk,
                    canal_nome=canal.nome,
                    acao="bloqueada_revisao",
                    codigo_motivo="observacao_vencida_ou_alterada",
                    detalhe=diag.motivo_retorno_revisao,
                )
            )
            continue

        if diag.bloqueios:
            decisoes.append(
                DecisaoPublicacaoMotor(
                    publicacao_id=pub.pk,
                    oferta_id=pub.oferta_id,
                    oferta_titulo=pub.oferta.titulo,
                    canal_id=canal.pk,
                    canal_nome=canal.nome,
                    acao="bloqueada_revisao",
                    codigo_motivo="bloqueio_curadoria",
                    detalhe=" ".join(diag.bloqueios),
                )
            )
            continue

        if canal.pausado:
            decisoes.append(
                DecisaoPublicacaoMotor(
                    publicacao_id=pub.pk,
                    oferta_id=pub.oferta_id,
                    oferta_titulo=pub.oferta.titulo,
                    canal_id=canal.pk,
                    canal_nome=canal.nome,
                    acao="retida",
                    codigo_motivo="canal_pausado",
                    detalhe="Envio automático pausado neste canal pelo operador.",
                )
            )
            continue

        transporte_ok, cod_transp, txt_transp = _avaliar_transporte_canal(canal, token_telegram)
        if not transporte_ok and cod_transp == "canal_manual":
            decisoes.append(
                DecisaoPublicacaoMotor(
                    publicacao_id=pub.pk,
                    oferta_id=pub.oferta_id,
                    oferta_titulo=pub.oferta.titulo,
                    canal_id=canal.pk,
                    canal_nome=canal.nome,
                    acao="retida",
                    codigo_motivo=cod_transp,
                    detalhe=txt_transp,
                )
            )
            continue

        if canal.pk not in ultimo_por_canal:
            ultimo_por_canal[canal.pk] = ultimo_disparo_canais([canal.pk])
        if remetente not in ultimo_por_remetente:
            ultimo_por_remetente[remetente] = ultimo_disparo_canais(mapa_remetente_ids.get(remetente, [canal.pk]))

        slot, cod_slot, motivo_slot = _resolver_slot_fila(
            canal=canal,
            agora=instante,
            agendada_para=pub.agendada_para,
            ultimo_canal=ultimo_por_canal[canal.pk],
            ultimo_remetente=ultimo_por_remetente[remetente],
            piso_remetente_segundos=mapa_remetente_piso.get(remetente, PISO_CADENCIA_SEGUNDOS),
            contagem_dias=contagem_dias,
        )
        alerta = _alerta_vencimento_previsto(pub, slot)

        if slot is None:
            decisoes.append(
                DecisaoPublicacaoMotor(
                    publicacao_id=pub.pk,
                    oferta_id=pub.oferta_id,
                    oferta_titulo=pub.oferta.titulo,
                    canal_id=canal.pk,
                    canal_nome=canal.nome,
                    acao="retida",
                    codigo_motivo=cod_slot,
                    detalhe=motivo_slot,
                )
            )
            continue

        tz = obter_fuso_canal(canal)
        data_slot = slot.astimezone(tz).date()
        contagem_dias[(canal.pk, data_slot)] = contagem_dias.get((canal.pk, data_slot), 0) + 1
        ultimo_por_canal[canal.pk] = slot
        ultimo_por_remetente[remetente] = slot

        if not transporte_ok:
            decisoes.append(
                DecisaoPublicacaoMotor(
                    publicacao_id=pub.pk,
                    oferta_id=pub.oferta_id,
                    oferta_titulo=pub.oferta.titulo,
                    canal_id=canal.pk,
                    canal_nome=canal.nome,
                    acao="retida",
                    codigo_motivo=cod_transp,
                    detalhe=txt_transp,
                    horario_previsto=slot,
                    alerta_validade=alerta,
                )
            )
            continue

        if slot <= instante:
            decisoes.append(
                DecisaoPublicacaoMotor(
                    publicacao_id=pub.pk,
                    oferta_id=pub.oferta_id,
                    oferta_titulo=pub.oferta.titulo,
                    canal_id=canal.pk,
                    canal_nome=canal.nome,
                    acao="pronta_agora",
                    codigo_motivo="liberada",
                    detalhe="Pronta para despacho neste ciclo.",
                    horario_previsto=instante,
                    alerta_validade=alerta,
                )
            )
        else:
            local_slot = slot.astimezone(tz)
            detalhe_retencao = (
                f"{motivo_slot} Horário previsto na fila: {local_slot:%d/%m/%Y às %H:%M:%S}."
            )
            decisoes.append(
                DecisaoPublicacaoMotor(
                    publicacao_id=pub.pk,
                    oferta_id=pub.oferta_id,
                    oferta_titulo=pub.oferta.titulo,
                    canal_id=canal.pk,
                    canal_nome=canal.nome,
                    acao="retida",
                    codigo_motivo=cod_slot if cod_slot != "liberada" else "cadencia_canal",
                    detalhe=detalhe_retencao,
                    horario_previsto=slot,
                    alerta_validade=alerta,
                )
            )

    return decisoes


def prever_publicacao_no_motor(
    publicacao: Publicacao,
    *,
    agora: datetime | None = None,
) -> DecisaoPublicacaoMotor | None:
    if publicacao.estado != EstadoPublicacao.APROVADA:
        return None
    for decisao in planejar_fila_motor(agora=agora, canal_id=publicacao.canal_id):
        if decisao.publicacao_id == publicacao.pk:
            return decisao
    return None


def _reservar_publicacao(publicacao_id, instante, token_telegram):
    """Sob a transação do chamador, retorna uma recusa ou a publicação reservada e seu diagnóstico."""
    config = ConfiguracaoMotor.objects.select_for_update().filter(pk=1).first()
    if config and config.pausa_global:
        pub_atual = Publicacao.objects.select_related("oferta", "canal").get(pk=publicacao_id)
        return DecisaoPublicacaoMotor(
            publicacao_id=pub_atual.pk,
            oferta_id=pub_atual.oferta_id,
            oferta_titulo=pub_atual.oferta.titulo,
            canal_id=pub_atual.canal_id,
            canal_nome=pub_atual.canal.nome,
            acao="retida",
            codigo_motivo="pausa_global",
            detalhe="Pausa global do motor ativada antes da reserva.",
        )
    pub_ref = Publicacao.objects.select_related("canal", "oferta").get(pk=publicacao_id)
    ids_grupo = [c.pk for c in canais_mesmo_remetente(pub_ref.canal)]
    canais_travados = {
        c.pk: c
        for c in CanalDestino.objects.select_for_update().filter(pk__in=ids_grupo).order_by("pk")
    }
    pub = (
        Publicacao.objects.select_for_update()
        .select_related("oferta", "canal", "busca_origem", "link_afiliado", "cupom")
        .get(pk=publicacao_id)
    )
    canal = canais_travados.get(pub.canal_id, pub.canal)
    if pub.estado != EstadoPublicacao.APROVADA or pub.envio_reservado_em is not None:
        return DecisaoPublicacaoMotor(
            publicacao_id=pub.pk,
            oferta_id=pub.oferta_id,
            oferta_titulo=pub.oferta.titulo,
            canal_id=canal.pk,
            canal_nome=canal.nome,
            acao="retida",
            codigo_motivo="concorrencia_ou_reserva",
            detalhe="Publicação já reservada ou alterada por outro processo.",
        )
    if canal.pausado:
        return DecisaoPublicacaoMotor(
            publicacao_id=pub.pk,
            oferta_id=pub.oferta_id,
            oferta_titulo=pub.oferta.titulo,
            canal_id=canal.pk,
            canal_nome=canal.nome,
            acao="retida",
            codigo_motivo="canal_pausado",
            detalhe="Envio automático pausado neste canal.",
        )
    diag, motivo_devolucao = _sincronizar_e_validar_prontidao(pub, agora=instante)
    if motivo_devolucao:
        return DecisaoPublicacaoMotor(
            publicacao_id=pub.pk,
            oferta_id=pub.oferta_id,
            oferta_titulo=pub.oferta.titulo,
            canal_id=canal.pk,
            canal_nome=canal.nome,
            acao="bloqueada_revisao",
            codigo_motivo="observacao_vencida_ou_alterada",
            detalhe=motivo_devolucao,
        )
    if diag.bloqueios:
        pub.estado = EstadoPublicacao.EM_REVISAO
        pub.save(update_fields=["estado"])
        return DecisaoPublicacaoMotor(
            publicacao_id=pub.pk,
            oferta_id=pub.oferta_id,
            oferta_titulo=pub.oferta.titulo,
            canal_id=canal.pk,
            canal_nome=canal.nome,
            acao="bloqueada_revisao",
            codigo_motivo="bloqueio_curadoria",
            detalhe=" ".join(diag.bloqueios) + " Devolvida para revisão.",
        )
    transporte_ok, cod_transp, txt_transp = _avaliar_transporte_canal(canal, token_telegram)
    if not transporte_ok:
        return DecisaoPublicacaoMotor(
            publicacao_id=pub.pk,
            oferta_id=pub.oferta_id,
            oferta_titulo=pub.oferta.titulo,
            canal_id=canal.pk,
            canal_nome=canal.nome,
            acao="retida",
            codigo_motivo=cod_transp,
            detalhe=txt_transp,
        )
    if pub.agendada_para is not None and pub.agendada_para > instante:
        tz = obter_fuso_canal(canal)
        return DecisaoPublicacaoMotor(
            publicacao_id=pub.pk,
            oferta_id=pub.oferta_id,
            oferta_titulo=pub.oferta.titulo,
            canal_id=canal.pk,
            canal_nome=canal.nome,
            acao="retida",
            codigo_motivo="agendada_futuro",
            detalhe="Aguardando horário agendado na publicação.",
            horario_previsto=pub.agendada_para,
        )
    janela = avaliar_janela_canal(canal, instante)
    if not janela.aberta:
        return DecisaoPublicacaoMotor(
            publicacao_id=pub.pk,
            oferta_id=pub.oferta_id,
            oferta_titulo=pub.oferta.titulo,
            canal_id=canal.pk,
            canal_nome=canal.nome,
            acao="retida",
            codigo_motivo="janela_fechada",
            detalhe=janela.motivo,
            horario_previsto=janela.proxima_abertura,
        )
    tz = obter_fuso_canal(canal)
    data_hoje = instante.astimezone(tz).date()
    usados_hoje = contar_envios_dia_canal(canal, data_hoje)
    if usados_hoje >= canal.limite_diario:
        return DecisaoPublicacaoMotor(
            publicacao_id=pub.pk,
            oferta_id=pub.oferta_id,
            oferta_titulo=pub.oferta.titulo,
            canal_id=canal.pk,
            canal_nome=canal.nome,
            acao="retida",
            codigo_motivo="limite_diario",
            detalhe=f"Limite diário do canal atingido ({usados_hoje}/{canal.limite_diario}).",
        )
    ult_c = ultimo_disparo_canais([canal.pk])
    ult_r = ultimo_disparo_canais(list(canais_travados.keys()))
    piso_rem = max(
        PISO_CADENCIA_SEGUNDOS,
        *(int(c.intervalo_minimo_segundos or PISO_CADENCIA_SEGUNDOS) for c in canais_travados.values()),
    )
    barreira_cad, cod_cad, txt_cad = _proximo_instante_cadencia(
        canal, ult_c, ult_r, piso_remetente_segundos=piso_rem
    )
    if barreira_cad is not None and barreira_cad > instante:
        return DecisaoPublicacaoMotor(
            publicacao_id=pub.pk,
            oferta_id=pub.oferta_id,
            oferta_titulo=pub.oferta.titulo,
            canal_id=canal.pk,
            canal_nome=canal.nome,
            acao="retida",
            codigo_motivo=cod_cad,
            detalhe=txt_cad,
            horario_previsto=barreira_cad,
        )
    eh_whatsapp = canal.tipo == TipoCanal.WHATSAPP
    chave = "" if eh_whatsapp else (obter_token_telegram() if token_telegram is None else token_telegram.strip())
    pub.estado = EstadoPublicacao.ENVIO_INCERTO
    pub.tentativa_id = uuid4()
    pub.envio_reservado_em = instante
    pub.tentativa_envio_em = instante
    pub.detalhe_incerteza = (
        "Envio reservado pelo motor e em andamento; se houve interrupção, confira o canal antes de conciliar."
    )
    pub.motivo_republicacao = diag.motivo_republicacao
    pub.full_clean()
    pub.save()
    return pub, diag, chave


def _despachar_publicacao_telegram_com_lock(
    publicacao_id: int,
    *,
    instante: datetime,
    token_telegram: str | None = None,
    cliente_http=None,
    cliente_imagem=None,
    imediato=False,
    preparar=None,
    relogio_real=False,
) -> DecisaoPublicacaoMotor:
    """Aprovação imediata e reserva são inseparáveis. A chamada externa ocorre após o commit."""
    estado_anterior = EstadoPublicacao.APROVADA
    with transaction.atomic(durable=True):
        if imediato:
            atual = Publicacao.objects.select_for_update().get(pk=publicacao_id)
            estado_anterior = atual.estado
            if preparar:
                preparar(atual)
            if atual.estado == EstadoPublicacao.EM_REVISAO:
                atual = aprovar_publicacao(atual, agora=instante)
            plano = prever_publicacao_no_motor(atual, agora=instante)
            if plano is None or plano.acao != "pronta_agora":
                raise ValidationError(plano.detalhe if plano else "A publicação não está pronta para envio.")
        if relogio_real:
            instante = timezone.now()
        reserva = _reservar_publicacao(publicacao_id, instante, token_telegram)
        if isinstance(reserva, DecisaoPublicacaoMotor):
            if imediato:
                raise ValidationError(reserva.detalhe)
            return reserva
        pub, diag, chave = reserva

    canal = pub.canal
    eh_whatsapp = canal.tipo == TipoCanal.WHATSAPP
    chat_id = canal.identificador_externo
    texto_envio = pub.texto_mensagem
    motivo_repub = diag.motivo_republicacao
    oferta_id = pub.oferta_id
    oferta_titulo = pub.oferta.titulo
    canal_nome = canal.nome
    url_foto = (diag.ultima_observacao.imagem_url if diag.ultima_observacao else "") or pub.oferta.imagem_url
    deve_enviar_foto = bool(canal.enviar_foto)
    nome_transporte = "WhatsApp" if eh_whatsapp else "Telegram"
    try:
        if eh_whatsapp:
            message_id, saiu_com_foto = despachar_reserva(
                pub, despachar_midia_ou_texto_whatsapp,
                jid=chat_id,
                texto=texto_envio,
                imagem_url=url_foto,
                enviar_foto=deve_enviar_foto,
                cliente_http=cliente_http,
                cliente_imagem=cliente_imagem,
            )
        else:
            message_id, saiu_com_foto = despachar_reserva(
                pub, despachar_midia_ou_texto_telegram,
                chat_id=chat_id,
                texto=texto_envio,
                imagem_url=url_foto,
                enviar_foto=deve_enviar_foto,
                token=chave,
                cliente_http=cliente_http,
                cliente_imagem=cliente_imagem,
            )
    except ValidationError as exc:
        return DecisaoPublicacaoMotor(
            publicacao_id=publicacao_id, oferta_id=oferta_id, oferta_titulo=oferta_titulo,
            canal_id=canal.pk, canal_nome=canal_nome, acao="erro_envio",
            codigo_motivo="conflito_reserva", detalhe=" ".join(exc.messages),
        )
    except (ErroTelegramIncerto, ErroWhatsAppIncerto) as exc:
        detalhe = str(exc)[:500]
        try:
            with transaction.atomic():
                pub_incerta = Publicacao.objects.select_for_update().get(pk=publicacao_id)
                if pub_incerta.reserva_corresponde(pub.tentativa_id, instante):
                    pub_incerta.estado = EstadoPublicacao.ENVIO_INCERTO
                    pub_incerta.detalhe_incerteza = detalhe
                    pub_incerta.save(update_fields=["estado", "detalhe_incerteza"])
        except DatabaseError:
            pass
        return DecisaoPublicacaoMotor(
            publicacao_id=publicacao_id,
            oferta_id=oferta_id,
            oferta_titulo=oferta_titulo,
            canal_id=canal.pk,
            canal_nome=canal_nome,
            acao="erro_envio",
            codigo_motivo="erro_transporte",
            detalhe=f"{detalhe} Retida como envio incerto para conciliação.",
        )
    except (ErroTelegram, ErroWhatsApp) as exc:
        with transaction.atomic():
            pub_recusada = Publicacao.objects.select_for_update().get(pk=publicacao_id)
            if pub_recusada.reserva_corresponde(pub.tentativa_id, instante):
                pub_recusada.estado = estado_anterior
                pub_recusada.envio_reservado_em = None
                pub_recusada.detalhe_incerteza = ""
                pub_recusada.save(update_fields=["estado", "envio_reservado_em", "detalhe_incerteza"])
        return DecisaoPublicacaoMotor(
            publicacao_id=publicacao_id,
            oferta_id=oferta_id,
            oferta_titulo=oferta_titulo,
            canal_id=canal.pk,
            canal_nome=canal_nome,
            acao="erro_envio",
            codigo_motivo="erro_transporte",
            detalhe=str(exc),
        )

    with transaction.atomic():
        pub_final = Publicacao.objects.select_for_update().get(pk=publicacao_id)
        if not pub_final.reserva_corresponde(pub.tentativa_id, instante):
            if (pub_final.estado == EstadoPublicacao.APROVADA and not pub_final.id_mensagem_externa
                    and pub_final.tentativa_id == pub.tentativa_id):
                pub_final.estado = EstadoPublicacao.ENVIO_INCERTO
                pub_final.detalhe_incerteza = f"Resposta tardia. Confira a mensagem {message_id} no grupo."
                pub_final.save(update_fields=["estado", "detalhe_incerteza"])
            return DecisaoPublicacaoMotor(
                publicacao_id=publicacao_id, oferta_id=oferta_id, oferta_titulo=oferta_titulo,
                canal_id=canal.pk, canal_nome=canal_nome, acao="erro_envio",
                codigo_motivo="conflito_reserva",
                detalhe=f"Reserva alterada. Confira a mensagem {message_id} no grupo antes de conciliar.",
            )
        else:
            pub_final.id_mensagem_externa = str(message_id)
            pub_final.enviada_com_foto = saiu_com_foto
            pub_final.estado = EstadoPublicacao.PUBLICADA
            pub_final.publicada_em = timezone.now() if relogio_real else instante
            pub_final.envio_reservado_em = None
            pub_final.detalhe_incerteza = ""
            pub_final.motivo_republicacao = motivo_repub
            pub_final.save(
                update_fields=[
                    "id_mensagem_externa",
                    "enviada_com_foto",
                    "estado",
                    "publicada_em",
                    "envio_reservado_em",
                    "detalhe_incerteza",
                    "motivo_republicacao",
                ]
            )
    modo_saida = "com foto" if saiu_com_foto else "em texto"
    return DecisaoPublicacaoMotor(
        publicacao_id=publicacao_id,
        oferta_id=oferta_id,
        oferta_titulo=oferta_titulo,
        canal_id=canal.pk,
        canal_nome=canal_nome,
        acao="enviada",
        codigo_motivo="liberada",
        detalhe=f"Enviada ao {nome_transporte} {modo_saida} (message_id {message_id}).",
        horario_previsto=instante,
    )


def enviar_publicacao_planejada(publicacao, *, agora=None, preparar=None):
    resultado = _despachar_publicacao_telegram_com_lock(
        publicacao.pk, instante=_validar_instante_motor(agora), imediato=True,
        preparar=preparar, relogio_real=agora is None,
    )
    if resultado.acao != "enviada":
        raise ValidationError(resultado.detalhe)
    return resultado


def executar_ciclo_motor(
    *,
    simular: bool = True,
    agora: datetime | None = None,
    canal_id: int | None = None,
    busca_id: int | None = None,
    max_por_ciclo: int = 5,
    token_telegram: str | None = None,
    cliente_http=None,
    cliente_imagem=None,
    transporte_shopee=None,
) -> ExecucaoMotor:
    """Executa um ciclo completo do motor (simulação ou execução) e persiste ExecucaoMotor."""
    if not isinstance(simular, bool):
        raise ValidationError("Informe simular como valor booleano.")
    if type(max_por_ciclo) is not int or not 1 <= max_por_ciclo <= 100:
        raise ValidationError("O limite por ciclo deve ser um inteiro entre 1 e 100.")
    instante = _validar_instante_motor(agora)

    execucao = ExecucaoMotor.objects.create(
        modo=ExecucaoMotor.Modo.SIMULACAO if simular else ExecucaoMotor.Modo.EXECUCAO,
        estado=ExecucaoMotor.Estado.EM_ANDAMENTO,
        instante_referencia=instante,
    )
    try:
        if simular:
            with sem_ia_externa(), transaction.atomic():
                abastecidas = abastecer_fila_pelas_buscas(agora=instante, canal_id=canal_id, busca_id=busca_id)
                plano = planejar_fila_motor(
                    agora=instante, canal_id=canal_id, busca_id=busca_id, token_telegram=token_telegram
                )
                transaction.set_rollback(True)
            decisoes_finais = plano
        else:
            coletar_fontes_automaticas_do_motor(
                agora=instante,
                canal_id=canal_id,
                busca_id=busca_id,
                transporte_shopee=transporte_shopee,
            )
            abastecidas = abastecer_fila_pelas_buscas(
                agora=instante,
                canal_id=canal_id,
                busca_id=busca_id,
                emitir_links_shopee=True,
                transporte_shopee=transporte_shopee,
            )
            plano = planejar_fila_motor(
                agora=instante, canal_id=canal_id, busca_id=busca_id, token_telegram=token_telegram
            )
            decisoes_finais = []
            despachos_realizados = 0
            # Processa no banco apenas itens prontos ou que precisam voltar à revisão; itens já retidos permanecem na fila.
            for item_plano in plano:
                if item_plano.acao == "retida":
                    decisoes_finais.append(item_plano)
                    continue
                pub_id = item_plano.publicacao_id
                pub_obj = Publicacao.objects.select_related("oferta", "canal").filter(pk=pub_id).first()
                if pub_obj is None:
                    continue
                if item_plano.acao == "pronta_agora" and despachos_realizados >= max_por_ciclo:
                    decisoes_finais.append(
                        DecisaoPublicacaoMotor(
                            publicacao_id=pub_obj.pk,
                            oferta_id=pub_obj.oferta_id,
                            oferta_titulo=pub_obj.oferta.titulo,
                            canal_id=pub_obj.canal_id,
                            canal_nome=pub_obj.canal.nome,
                            acao="retida",
                            codigo_motivo="limite_ciclo",
                            detalhe=f"Aguardando próximo ciclo (limite de {max_por_ciclo} envio(s) por ciclo atingido).",
                        )
                    )
                    continue
                decisao_exec = _despachar_publicacao_telegram_com_lock(
                    pub_id,
                    instante=instante, relogio_real=agora is None,
                    token_telegram=token_telegram,
                    cliente_http=cliente_http,
                    cliente_imagem=cliente_imagem,
                )
                decisoes_finais.append(decisao_exec)
                if decisao_exec.acao in {"enviada", "erro_envio"}:
                    despachos_realizados += 1

        prontas = sum(1 for d in decisoes_finais if d.acao in {"pronta_agora", "enviada"})
        enviadas = sum(1 for d in decisoes_finais if d.acao == "enviada")
        retidas = sum(1 for d in decisoes_finais if d.acao == "retida")
        devolvidas = sum(1 for d in decisoes_finais if d.acao == "bloqueada_revisao")
        erros = sum(1 for d in decisoes_finais if d.acao == "erro_envio")

        execucao.estado = ExecucaoMotor.Estado.CONCLUIDA
        execucao.concluida_em = timezone.now()
        execucao.abastecidas = abastecidas
        execucao.avaliadas = len(decisoes_finais)
        execucao.prontas_agora = prontas
        execucao.enviadas = enviadas
        execucao.retidas = retidas
        execucao.devolvidas_revisao = devolvidas
        execucao.erros = erros
        execucao.decisoes = [d.para_json() for d in decisoes_finais]
        execucao.save(
            update_fields=[
                "estado",
                "concluida_em",
                "abastecidas",
                "avaliadas",
                "prontas_agora",
                "enviadas",
                "retidas",
                "devolvidas_revisao",
                "erros",
                "decisoes",
            ]
        )
        return execucao
    except Exception as exc:
        execucao.estado = ExecucaoMotor.Estado.FALHA
        execucao.concluida_em = timezone.now()
        execucao.resumo_erro = str(exc)[:1000]
        execucao.save(update_fields=["estado", "concluida_em", "resumo_erro"])
        raise
