"""Motor de fila, janelas de horário, cadência por canal/remetente e simulação auditável."""

from collections import defaultdict, deque
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
import hashlib
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Max, OuterRef, Q, Subquery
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
from .curadoria import (
    LeituraFila, diagnosticar_lote, diagnosticar_publicacao, obter_minutos_validade_observacao,
)
from .preferencias import Produto, historicos_grupos, ordenar_grupo
from .models import (
    Observacao,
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
from .travas import verificar_trava_motor
from .operacao import compactar_ocioso, espera_falhas, proxima_coleta
from .editorial import TextoEditorial, recentes
from .entregas import despachar_oferta, resolver_modo_entrega
from .pontuacao import Pontuacao, classificar_publicacoes, identidade_pontuacao, pontuar_lote, usa_pontuacao
from .servicos import (
    PreparacaoDesatualizada,
    _resolver_copy_canal,
    _sincronizar_e_validar_prontidao,
    chave_texto_automatico,
    aprovar_publicacao,
    conferir_anuncio_shopee,
    despachar_reserva,
    enfileirar_para_curadoria,
)
from .telegram import (
    ErroTelegram,
    ErroTelegramIncerto,
    obter_token_telegram,
)
from .whatsapp import ErroWhatsApp, ErroWhatsAppIncerto, verificar_configuracao


PISO_CADENCIA_SEGUNDOS = 60
ANTECIPACAO_FILA_MINUTOS = 15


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
    nota: Pontuacao | None = None
    motivo_grupo: str = ""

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
            "motivo_grupo": self.motivo_grupo,
            **({"pontuacao": self.nota.total, "motivos_pontuacao": list(self.nota.motivos)} if self.nota else {}),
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
        try:
            verificar_configuracao()
        except ErroWhatsApp as exc:
            return False, "whatsapp_incompleto", str(exc)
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


class _AgendaFila:
    """Projeção local de consumo das cotas por grupo e da cadência compartilhada."""

    def __init__(self, agora):
        self.agora = agora
        self.contagem = {}
        self.pisos = defaultdict(lambda: PISO_CADENCIA_SEGUNDOS)
        self.por_remetente = {}
        self.por_canal = dict(
            Publicacao.objects.filter(estado__in=[
                EstadoPublicacao.PUBLICADA, EstadoPublicacao.EXPIRADA, EstadoPublicacao.ENVIO_INCERTO,
            ]).values("canal_id").annotate(
                ultimo=Max(Coalesce("publicada_em", "envio_reservado_em", "tentativa_envio_em")),
            ).values_list("canal_id", "ultimo")
        )
        for canal in CanalDestino.objects.all():
            remetente = canal.remetente_efetivo()
            self.pisos[remetente] = max(self.pisos[remetente], canal.intervalo_minimo_segundos)
            ultimo = self.por_canal.get(canal.pk)
            if ultimo and ultimo >= self.por_remetente.get(remetente, ultimo):
                self.por_remetente[remetente] = ultimo

    def proximo(self, canal, agendada_para=None):
        remetente = canal.remetente_efetivo()
        return _resolver_slot_fila(
            canal=canal, agora=self.agora, agendada_para=agendada_para,
            ultimo_canal=self.por_canal.get(canal.pk),
            ultimo_remetente=self.por_remetente.get(remetente),
            piso_remetente_segundos=self.pisos[remetente], contagem_dias=self.contagem,
        )

    def ocupar(self, canal, slot):
        data = slot.astimezone(obter_fuso_canal(canal)).date()
        self.contagem[canal.pk, data] += 1
        self.por_canal[canal.pk] = slot
        self.por_remetente[canal.remetente_efetivo()] = slot


class _CapacidadeFila(_AgendaFila):
    """Reserva o trabalho em aberto antes de admitir novas ofertas automáticas."""

    def __init__(self, agora):
        super().__init__(agora)
        self.validade = timedelta(minutes=obter_minutos_validade_observacao())
        self.limite = agora + min(self.validade, timedelta(minutes=ANTECIPACAO_FILA_MINUTOS))
        self.cotas_agendadas = defaultdict(int)
        self.agendadas = {}
        self.pendentes = defaultdict(list)
        ultima = Observacao.objects.filter(oferta_id=OuterRef("oferta_id")).order_by("-observado_em")
        fila = Publicacao.objects.filter(
            estado__in=[EstadoPublicacao.APROVADA, EstadoPublicacao.EM_REVISAO],
            canal__ativo=True, canal__pausado=False,
        ).exclude(busca_origem__abastecer_fila=False, busca_apenas_referencia=False).annotate(
            ordem=Coalesce("agendada_para", "criada_em"),
            conferencia=Subquery(ultima.values("observado_em")[:1]),
            fim_oferta=Subquery(ultima.values("oferta_ate")[:1]),
        ).select_related("canal", "oferta").order_by("ordem", "pk")
        for pub in fila:
            canal = pub.canal
            if canal.requer_confirmacao_whatsapp:
                continue
            if pub.agendada_para and pub.agendada_para > agora:
                # O planejador insere novas publicações antes das agendadas no futuro.
                self.agendadas.setdefault(canal.remetente_efetivo(), pub)
                dia = pub.agendada_para.astimezone(obter_fuso_canal(canal)).date()
                self.cotas_agendadas[canal.pk, dia] += 1
                continue
            if not pub.conferencia or pub.conferencia + self.validade < agora:
                continue
            slot, _, _ = self.proximo(canal)
            if (slot is None or slot >= self.limite or slot > pub.conferencia + self.validade
                    or (pub.fim_oferta and pub.fim_oferta <= slot)):
                continue
            self.ocupar(canal, slot)
            self.pendentes[canal.pk].append(pub.oferta)

    def vaga(self, canal):
        slot, _, _ = self.proximo(canal)
        if slot is None or slot >= self.limite:
            return None
        chave = canal.pk, slot.astimezone(obter_fuso_canal(canal)).date()
        if self.contagem[chave] + self.cotas_agendadas[chave] >= canal.limite_diario:
            return None
        remetente = canal.remetente_efetivo()
        marcada = self.agendadas.get(remetente)
        if marcada:
            depois, _, _ = _proximo_instante_cadencia(
                marcada.canal, slot if marcada.canal_id == canal.pk else None, slot,
                piso_remetente_segundos=self.pisos[remetente],
            )
            if depois > marcada.agendada_para:
                return None
        return slot


def _alerta_vencimento_previsto(pub: Publicacao, horario_previsto: datetime | None, ultima) -> str:
    if horario_previsto is None:
        return ""
    avisos: list[str] = []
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


def _paginas_da_busca_shopee(busca, canais, capacidade):
    primeira = 1
    if busca.ultima_coleta_remota_em:
        coleta_anterior = busca.identificador_coleta_automatica(busca.ultima_coleta_remota_em)
        primeira = ExecucaoColeta.objects.filter(
            pk=coleta_anterior, estado=ExecucaoColeta.Estado.CONCLUIDA,
        ).values_list("proxima_pagina_shopee", flat=True).first() or 1

    if busca.coleta_solicitada_em is not None:
        return primeira, MAX_PAGINAS_COLETA_SHOPEE

    precisa_repor = any(capacidade.vaga(c) is not None for c in canais)
    return primeira, MAX_PAGINAS_COLETA_SHOPEE if precisa_repor else 1


def coletar_fontes_automaticas_do_motor(
    *,
    agora: datetime | None = None,
    canal_id: int | None = None,
    busca_id: int | None = None,
    transporte_shopee=None,
    solicitacao: datetime | None = None,
    registro_ciclo: ExecucaoMotor | None = None,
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
    capacidade = None
    for busca in buscas:
        loja = busca.plataforma or Plataforma.SHOPEE
        canais = [
            c
            for c in busca.canais_alvo_ativos()
            if not c.pausado and not c.requer_confirmacao_whatsapp
            and c.aceita_plataforma(loja)
            and (canal_id is None or c.pk == canal_id)
        ]
        if not canais and busca.coleta_solicitada_em is None:
            continue

        proxima = proxima_coleta(busca)
        if not busca.coleta_solicitada_em and proxima and instante < proxima:
            continue
        registro = BuscaSalva.objects.filter(
            pk=busca.pk, abastecer_fila=busca.abastecer_fila, excluida_em__isnull=True,
            coleta_solicitada_em=busca.coleta_solicitada_em,
            ultima_coleta_remota_em=busca.ultima_coleta_remota_em,
            falhas_coleta=busca.falhas_coleta,
        )

        termo_busca = (busca.termo or ("" if busca.categoria_shopee_id else busca.categoria)).strip()
        cat_destino = (busca.categoria or busca.termo or "Geral Shopee").strip()
        coleta_id = busca.identificador_coleta_automatica(instante)
        if registro_ciclo is not None:
            registro_ciclo.coletas += 1
        try:
            if loja == Plataforma.SHOPEE and not tem_credenciais_shopee:
                raise ValidationError("Configure a conexão com a Shopee para buscar ofertas.")
            if loja == Plataforma.MERCADO_LIVRE:
                res = executar_coleta(categoria_id=busca.categoria_radar, coleta_id=coleta_id, limite=15)
            else:
                if capacidade is None and busca.coleta_solicitada_em is None:
                    capacidade = _CapacidadeFila(instante)
                primeira_pagina, max_paginas = _paginas_da_busca_shopee(busca, canais, capacidade)
                res = executar_coleta_shopee(
                    coleta_id=coleta_id,
                    keyword=termo_busca,
                    categoria_destino=cat_destino,
                    sort_type=int(busca.ordenacao_shopee or 2),
                    limite=15,
                    primeira_pagina=primeira_pagina,
                    max_paginas=max_paginas,
                    preco_maximo=busca.preco_maximo,
                    considerar_cupom_no_preco_maximo=busca.considerar_cupom_no_preco_maximo,
                    **busca.filtros_shopee(),
                    canais_para_link=[],  # Links somente após a seleção por grupo.
                    simular=False,
                    agora=instante,
                    transporte=transporte_shopee,
                )
            novas_observacoes += res.novas
            registro.update(
                ultima_coleta_remota_em=instante, coleta_solicitada_em=None,
                falhas_coleta=0, retomar_coleta_em=None,
            )
        except (ErroColeta, ErroShopee, ValidationError):
            if registro_ciclo is not None:
                registro_ciclo.falhas_coleta += 1
            falhas = busca.falhas_coleta + 1
            registro.update(
                falhas_coleta=falhas, coleta_solicitada_em=None,
                retomar_coleta_em=(timezone.now() if agora is None else instante) + espera_falhas(falhas),
            )
            if solicitacao is not None:
                raise
            # Falha remota isolada não derruba o ciclo de despacho do motor.
            continue

    return novas_observacoes


def _ordenar_candidatas(canal, fila, historico, pendentes, instante):
    # Pontuar em conjunto inclusive quando várias buscas concorrem pela mesma vaga.
    pontuaveis = {}
    for i, (pub, diag) in enumerate(fila):
        if usa_pontuacao(pub):
            obs = diag.ultima_observacao
            pontuaveis[i] = (identidade_pontuacao(pub.oferta, obs.preco_minimo_shopee), obs, diag.calculo_cupom)
    notas = pontuar_lote(pontuaveis, instante)
    ordenadas = [fila[i] for i in sorted(notas, key=lambda i: -notas[i].total)]
    for i, candidata in zip(pontuaveis, ordenadas):
        fila[i] = candidata
    if canal.alternar_lojas:
        por_loja = defaultdict(deque)
        for candidata in fila:
            por_loja[candidata[0].oferta.plataforma].append(candidata)
        if len(por_loja) > 1:
            ultima = pendentes[-1].plataforma if pendentes else None
            fila = list(_intercalar_lojas(canal.pk, por_loja, ultima))
    entradas = [(i, pub.oferta, True) for i, (pub, _) in enumerate(fila)]
    recentes = [*historico, *(Produto.de_oferta(oferta) for oferta in pendentes)]
    return deque(fila[i] for i, _ in ordenar_grupo(canal, entradas, recentes))


def _motivo_vencimento(diag, slot, validade):
    obs = diag.ultima_observacao
    if slot > obs.observado_em + validade:
        return "A conferência do preço vence antes do envio previsto."
    if obs.oferta_ate and obs.oferta_ate <= slot:
        return "A promoção termina antes do envio previsto."
    cupom = diag.calculo_cupom.cupom
    if cupom and cupom.valido_ate and cupom.valido_ate < slot:
        return "O cupom vence antes do envio previsto."
    return ""


def _preparar_selecionada(pub, diag, instante, textos, transporte, emitir_shopee):
    oferta, canal, busca = pub.oferta, pub.canal, pub.busca_origem
    link = diag.link_ativo
    if not link and emitir_shopee and oferta.plataforma == Plataforma.SHOPEE:
        link, _ = emitir_link_shopee_para_canal(
            oferta, canal, etiqueta_extra=f"busca{busca.pk}", agora=instante, transporte=transporte,
        )
    # Nenhuma chamada ao provedor de texto dentro das transações de escrita do motor.
    obs = diag.ultima_observacao
    chave = chave_texto_automatico(oferta, obs, canal)
    texto = TextoEditorial("", obs.titulo, {"origem": "sem", "motivo": "Aguardando vínculo ou elegibilidade"})
    if link and obs.elegivel is True:
        # Só reutilizar com o mesmo perfil e as mesmas restrições de repetição.
        historico = recentes(canal) if canal.estilo_mensagem != "classico" else ()
        cache = (chave, historico)
        if cache in textos:
            texto = textos[cache]
            if isinstance(texto, TextoEditorial):
                texto = replace(texto, registro={**texto.registro, "reuso": True})
        else:
            texto = _resolver_copy_canal(oferta, obs, canal)
            if not canal.usar_gancho_ia or getattr(texto, "registro", {}).get("origem") == "ia":
                textos[cache] = texto
    with sem_ia_externa(), transaction.atomic():
        nova, criada = enfileirar_para_curadoria(
            oferta=oferta, canal=canal, busca_origem=busca, criada_em=instante, automatica=True,
            texto_preparado=(chave, texto),
        )
        if criada and busca.auto_aprovar:
            aprovar_publicacao(nova, agora=instante)
    return criada


def _registrar_recusas(buscas, recusas):
    for busca in buscas:
        if not (busca.coletar_shopee_automaticamente and busca.ultima_coleta_remota_em and busca.pk in recusas):
            continue
        coleta_id = busca.identificador_coleta_automatica(busca.ultima_coleta_remota_em)
        with transaction.atomic():
            coleta = ExecucaoColeta.objects.select_for_update().filter(pk=coleta_id).only("recusas_fila").first()
            if coleta and any(coleta.recusas_fila.get(k, []) != v for k, v in recusas[busca.pk].items()):
                coleta.recusas_fila.update(recusas[busca.pk])
                coleta.save(update_fields=["recusas_fila"])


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

    capacidade = _CapacidadeFila(instante)
    grupos = {}
    recusas = defaultdict(dict)
    sondas = []
    for busca in buscas:
        canais = []
        for canal in busca.canais_alvo_ativos():
            if canal.pausado or canal.requer_confirmacao_whatsapp or (canal_id is not None and canal.pk != canal_id):
                continue
            motivos = recusas[busca.pk][str(canal.pk)] = []
            if capacidade.vaga(canal) is None:
                motivos.append(
                    f"{canal.nome} · Sem vaga nos próximos {ANTECIPACAO_FILA_MINUTOS} minutos dentro da validade do preço."
                )
                continue
            canais.append(canal)
            grupos[canal.pk] = canal
        if canais:
            for oferta in busca.resultados(agora=instante)[:50]:
                for canal in canais:
                    sondas.append(Publicacao(
                        oferta=oferta, canal=canal, busca_origem=busca,
                        preco_referencia=oferta.preco_atual, criada_em=instante,
                        consulta_shopee=busca.consulta_shopee if busca.coletar_shopee_automaticamente else [],
                    ))
    if not sondas:
        _registrar_recusas(buscas, recusas)
        return 0

    def recusar(pub, motivo):
        ref = f"ITEM {pub.oferta.vendedor_id}/{pub.oferta.anuncio_id} · {pub.canal.nome}"
        recusas[pub.busca_origem_id][str(pub.canal_id)].append(f"{ref}: {motivo}")

    leitura = LeituraFila(sondas, instante, selecao=True)
    filas = defaultdict(list)
    for pub in sondas:
        canal, oferta, busca = pub.canal, pub.oferta, pub.busca_origem
        aberta = leitura.abertas.get(leitura.chave(canal, oferta))
        if aberta:
            if aberta.busca_origem_id != busca.pk or aberta.oferta_id != oferta.pk:
                recusar(pub, f"já existe publicação {aberta.get_estado_display().lower()}.")
            continue
        if (canal.pk, oferta.pk) in leitura.descartadas:
            recusar(pub, "já existe publicação descartada.")
            continue
        diag = diagnosticar_publicacao(
            pub, agora=instante, leitura=leitura, candidata=True,
            pode_emitir_link=pode_gerar_link_shopee and oferta.plataforma == Plataforma.SHOPEE,
        )
        if not diag.pronta:
            recusar(pub, " ".join(diag.bloqueios) or diag.motivo_retorno_revisao)
            continue
        filas[canal.pk].append((pub, diag))

    historicos = historicos_grupos(grupos.values(), instante)
    for pk, fila in filas.items():
        filas[pk] = _ordenar_candidatas(
            grupos[pk], fila, historicos.get(pk, ()), capacidade.pendentes[pk], instante,
        )

    abastecidas = 0
    textos = {}
    ocupadas = set()
    falhas_link = set()

    def prioridade(pk):
        # Em caso de empate, atender o grupo com menos pendências e há mais tempo sem envio.
        return (capacidade.vaga(grupos[pk]) or capacidade.limite, len(capacidade.pendentes[pk]),
                capacidade.por_canal[pk].timestamp() if capacidade.por_canal.get(pk) else 0, pk)

    # Recalcular a próxima vaga a cada admissão para não adiantar um grupo ainda fechado.
    while filas:
        pk = min(filas, key=prioridade)
        canal, fila = grupos[pk], filas[pk]
        slot = capacidade.vaga(canal)
        if slot is None:
            for pub, _ in fila:
                recusar(pub, "Sem vaga nesta rodada. Aguarda nova seleção.")
            del filas[pk]
            continue
        while fila:
            pub, diag = fila.popleft()
            chave = leitura.chave(canal, pub.oferta)
            if chave in ocupadas:
                recusar(pub, "já existe publicação na fila do grupo.")
                continue
            motivo = _motivo_vencimento(diag, slot, capacidade.validade)
            if motivo:
                recusar(pub, motivo)
                continue
            if not diag.link_ativo and pub.oferta.plataforma == Plataforma.SHOPEE and pk in falhas_link:
                recusar(pub, "Emissão de links indisponível nesta rodada.")
                continue
            try:
                criada = _preparar_selecionada(
                    pub, diag, instante, textos, transporte_shopee, pode_gerar_link_shopee,
                )
            except PreparacaoDesatualizada as erro:
                recusar(pub, " ".join(erro.messages))
                fila.clear()
                break
            except ErroShopee:
                falhas_link.add(pk)
                recusar(pub, "Falha da Shopee ao emitir o link. Nova tentativa no próximo ciclo.")
                continue
            except ValidationError as erro:
                recusar(pub, " ".join(erro.messages))
                continue
            ocupadas.add(chave)
            if criada:
                capacidade.ocupar(canal, slot)
                capacidade.pendentes[pk].append(pub.oferta)
                abastecidas += 1
                break
        if not fila:
            del filas[pk]
    _registrar_recusas(buscas, recusas)
    return abastecidas


def _intercalar_lojas(canal_id, por_loja, ultima=None):
    ordem_lojas = (Plataforma.SHOPEE, Plataforma.MERCADO_LIVRE, Plataforma.AMAZON)
    if ultima is None:
        ultima = (
            Publicacao.objects.filter(canal_id=canal_id, publicada_em__isnull=False)
            .order_by("-publicada_em", "-pk").values_list("oferta__plataforma", flat=True).first()
        )
    proxima = (ordem_lojas.index(ultima) + 1) % len(ordem_lojas) if ultima in ordem_lojas else 0
    while any(por_loja.values()):
        loja = ordem_lojas[proxima]
        proxima = (proxima + 1) % len(ordem_lojas)
        if por_loja[loja]:
            yield por_loja[loja].popleft()


def _alternar_publicacoes_por_grupo(aprovadas, diagnosticos):
    filas = defaultdict(lambda: defaultdict(deque))
    for pub in aprovadas:
        if pub.agendada_para is None and pub.canal.alternar_lojas:
            filas[pub.canal_id][pub.oferta.plataforma].append(pub)

    substituicoes = {}
    for canal_id, por_loja in filas.items():
        if len(por_loja) < 2:
            continue
        for loja, fila in por_loja.items():
            por_loja[loja] = deque(pub for pub in fila if diagnosticos[pub.pk].pronta)
        substituicoes[canal_id] = deque(_intercalar_lojas(canal_id, por_loja))

    ordenadas = []
    for pub in aprovadas:
        diag = diagnosticos.get(pub.pk)
        if pub.canal_id in substituicoes and pub.agendada_para is None and diag.pronta:
            pub = substituicoes[pub.canal_id].popleft()
        ordenadas.append(pub)
    return ordenadas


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
    notas = {}
    motivos_grupo = {}
    if not config.pausa_global:
        diagnosticos = diagnosticar_lote(aprovadas, instante)
        aprovadas = _alternar_publicacoes_por_grupo(aprovadas, diagnosticos)
        aprovadas, notas, motivos_grupo = classificar_publicacoes(aprovadas, diagnosticos, instante)

    agenda = _AgendaFila(instante)
    decisoes: list[DecisaoPublicacaoMotor] = []

    for pub in aprovadas:
        canal = pub.canal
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
        diag = diagnosticos[pub.pk]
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

        espera = _espera_por_recusa(pub, canal, instante)
        if espera:
            decisoes.append(espera)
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

        slot, cod_slot, motivo_slot = agenda.proximo(canal, pub.agendada_para)
        alerta = _alerta_vencimento_previsto(pub, slot, diag.ultima_observacao)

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

        agenda.ocupar(canal, slot)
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
            local_slot = slot.astimezone(obter_fuso_canal(canal))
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

    return [
        replace(d, nota=notas.get(d.publicacao_id), motivo_grupo=motivos_grupo.get(d.publicacao_id, ""))
        for d in decisoes
    ]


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


def _espera_por_recusa(pub, canal, instante):
    if canal.retomar_envio_em and instante < canal.retomar_envio_em:
        return DecisaoPublicacaoMotor(
            publicacao_id=pub.pk, oferta_id=pub.oferta_id, oferta_titulo=pub.oferta.titulo,
            canal_id=canal.pk, canal_nome=canal.nome, acao="retida",
            codigo_motivo="aguardando_transporte", horario_previsto=canal.retomar_envio_em,
            detalhe="Envio recusado pelo canal. Aguardando nova tentativa.",
        )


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
        Publicacao.objects.select_for_update(of=("self",))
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
    espera = _espera_por_recusa(pub, canal, instante)
    if espera:
        return espera
    with sem_ia_externa():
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


def _despachar_publicacao_com_lock(
    publicacao_id: int,
    *,
    instante: datetime,
    token_telegram: str | None = None,
    cliente_http=None,
    cliente_imagem=None,
    imediato=False,
    preparar=None,
    relogio_real=False,
    transporte_shopee=None,
) -> DecisaoPublicacaoMotor:
    """Aprovação imediata e reserva são inseparáveis. A chamada externa ocorre após o commit."""
    estado_anterior = EstadoPublicacao.APROVADA
    previa = Publicacao.objects.select_related("oferta", "canal", "busca_origem").get(pk=publicacao_id)
    try:
        conferir_anuncio_shopee(previa, timezone.now() if relogio_real else instante, transporte_shopee)
    except (ErroShopee, ValidationError) as exc:
        temporario = isinstance(exc, ErroShopee)
        motivo = "Shopee indisponível para conferência. Envio adiado." if temporario else " ".join(exc.messages)
        if not temporario:
            Publicacao.objects.filter(
                pk=publicacao_id, estado=EstadoPublicacao.APROVADA, envio_reservado_em__isnull=True,
                texto_mensagem=previa.texto_mensagem,
            ).update(estado=EstadoPublicacao.EM_REVISAO, motivo_decisao=motivo[:240])
        if imediato:
            raise ValidationError(motivo) from exc
        return DecisaoPublicacaoMotor(
            publicacao_id=previa.pk, oferta_id=previa.oferta_id, oferta_titulo=previa.oferta.titulo,
            canal_id=previa.canal_id, canal_nome=previa.canal.nome,
            acao="retida" if temporario else "bloqueada_revisao",
            codigo_motivo="revalidacao_shopee", detalhe=motivo,
        )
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
        verificar_trava_motor()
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
        resultado_envio = despachar_reserva(
            pub, despachar_oferta, tipo=canal.tipo, destino=chat_id, texto=texto_envio,
            imagem_url=url_foto, enviar_foto=deve_enviar_foto, token_telegram=chave,
            cliente_http=cliente_http, cliente_imagem=cliente_imagem,
        )
        message_id, saiu_com_foto = resultado_envio
        modo_entrega = resolver_modo_entrega(resultado_envio, saiu_com_foto=saiu_com_foto)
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
            destino = CanalDestino.objects.select_for_update().get(pk=canal.pk)
            pub_recusada = Publicacao.objects.select_for_update().get(pk=publicacao_id)
            if pub_recusada.reserva_corresponde(pub.tentativa_id, instante):
                if not imediato:
                    destino.recusas_envio += 1
                    referencia = timezone.now() if relogio_real else instante
                    destino.retomar_envio_em = referencia + espera_falhas(destino.recusas_envio)
                    destino.save(update_fields=["recusas_envio", "retomar_envio_em"])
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
        if canal.recusas_envio:
            CanalDestino.objects.filter(pk=canal.pk, recusas_envio=canal.recusas_envio).update(
                recusas_envio=0, retomar_envio_em=None,
            )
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
            pub_final.modo_entrega = modo_entrega
            pub_final.estado = EstadoPublicacao.PUBLICADA
            pub_final.publicada_em = timezone.now() if relogio_real else instante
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
    modo_saida = {
        "cartao": "como cartão clicável",
        "foto": "com foto",
        "texto": "em texto",
    }.get(modo_entrega, "com foto" if saiu_com_foto else "em texto")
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
    resultado = _despachar_publicacao_com_lock(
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
    continuo=False,
) -> ExecucaoMotor:
    """Executa um ciclo completo do motor (simulação ou execução) e persiste ExecucaoMotor."""
    if not isinstance(simular, bool):
        raise ValidationError("Informe simular como valor booleano.")
    if type(max_por_ciclo) is not int or not 1 <= max_por_ciclo <= 100:
        raise ValidationError("O limite por ciclo deve ser um inteiro entre 1 e 100.")
    instante = _validar_instante_motor(agora)

    execucao = ExecucaoMotor.objects.create(
        iniciada_em=timezone.now(), continuo=continuo and not simular,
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
                agora=agora, registro_ciclo=execucao,
                canal_id=canal_id,
                busca_id=busca_id,
                transporte_shopee=transporte_shopee,
            )
            instante = _validar_instante_motor(agora)
            abastecidas = abastecer_fila_pelas_buscas(
                agora=instante,
                canal_id=canal_id,
                busca_id=busca_id,
                emitir_links_shopee=True,
                transporte_shopee=transporte_shopee,
            )
            instante = _validar_instante_motor(agora)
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
                            codigo_motivo="limite_ciclo", nota=item_plano.nota, motivo_grupo=item_plano.motivo_grupo,
                            detalhe=f"Aguardando próximo ciclo (limite de {max_por_ciclo} envio(s) por ciclo atingido).",
                        )
                    )
                    continue
                decisao_exec = _despachar_publicacao_com_lock(
                    pub_id,
                    instante=instante, relogio_real=agora is None, transporte_shopee=transporte_shopee,
                    token_telegram=token_telegram,
                    cliente_http=cliente_http,
                    cliente_imagem=cliente_imagem,
                )
                decisoes_finais.append(replace(
                    decisao_exec, nota=item_plano.nota, motivo_grupo=item_plano.motivo_grupo,
                ))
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
                "coletas",
                "falhas_coleta",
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
        return compactar_ocioso(execucao) if execucao.continuo else execucao
    except Exception as exc:
        execucao.estado = ExecucaoMotor.Estado.FALHA
        execucao.concluida_em = timezone.now()
        execucao.resumo_erro = type(exc).__name__
        execucao.save(update_fields=["estado", "concluida_em", "resumo_erro", "coletas", "falhas_coleta"])
        raise
