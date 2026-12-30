"""Ciclo de vida do processo do motor, independente do servidor HTTP."""
from contextlib import contextmanager
from datetime import timedelta
from hashlib import sha256
import logging
import os
from pathlib import Path
from tempfile import gettempdir
from threading import Event, Thread
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files import locks
from django.db import DatabaseError, close_old_connections, connection
from django.utils import timezone

from .conectores.mercado_livre import ErroColeta
from .conectores.shopee import ErroShopee
from .models import BuscaSalva, ConfiguracaoMotor
from .operacao import encerrar_interrompidos
from .travas import trava_postgres
from .motor import coletar_fontes_automaticas_do_motor


def motor_externo():
    modo = os.environ.get("ACHADINHOS_MOTOR_MODO", "local").strip().lower()
    if modo not in ("local", "externo"):
        raise ValidationError("Configure ACHADINHOS_MOTOR_MODO como local ou externo.")
    return modo == "externo"


def servico_recente(config, agora):
    if motor_externo() != config.servico_id.startswith("ext-"):
        return False
    return bool(config.servico_visto_em and config.servico_visto_em > agora - timedelta(minutes=2))


@contextmanager
def exclusividade_motor():
    """Um executor por banco, inclusive quando o painel roda em outro contêiner."""
    if connection.vendor == "postgresql":
        with trava_postgres("motor", "Já existe outro motor executando neste banco."):
            yield
        return
    banco = str(settings.DATABASES["default"]["NAME"])
    chave = sha256(os.path.normcase(os.path.abspath(banco)).encode()).hexdigest()[:24]
    caminho = Path(gettempdir()) / f"achadinhos-motor-{chave}.lock"
    with caminho.open("a+b") as arquivo:
        if not locks.lock(arquivo, locks.LOCK_EX | locks.LOCK_NB):
            raise ValidationError("Já existe outro motor executando neste banco.")
        yield


def _manter_sinal(dono, parar):
    # O Django cria uma conexão própria para esta thread. Não compartilhar a transação do ciclo.
    try:
        while not parar.wait(20):
            try:
                close_old_connections()
                if not sinalizar_servico(dono, iniciado_pelo_hub=False):
                    return
            except DatabaseError:
                connection.close()
                logging.getLogger(__name__).warning("Falha ao atualizar o sinal do motor.")
    finally:
        connection.close()


@contextmanager
def registrar_servico(*, servico_hub, continuo, simular):
    if simular:
        yield None
        return
    externo = motor_externo()
    if servico_hub and (externo or not continuo):
        raise ValidationError("O Hub só inicia o motor contínuo no modo local.")
    with exclusividade_motor():
        encerrar_interrompidos()
        if not continuo:
            yield None
            return
        config = ConfiguracaoMotor.obter()
        dono = servico_hub or (("ext-" if externo else "") + uuid4().hex[:28])
        registros = ConfiguracaoMotor.objects.filter(pk=1, servico_id=config.servico_id)
        if servico_hub and config.servico_id != servico_hub:
            raise ValidationError("A solicitação do Hub foi substituída.")
        if not registros.update(servico_id=dono, servico_visto_em=timezone.now()):
            raise ValidationError("O serviço foi alterado antes do início do motor.")
        parar = Event()
        sinal = Thread(target=_manter_sinal, args=(dono, parar), daemon=True, name="sinal-motor")
        sinal.start()
        try:
            yield dono
        finally:
            parar.set()
            sinal.join(timeout=5)
            ConfiguracaoMotor.objects.filter(pk=1, servico_id=dono).update(servico_id="", servico_visto_em=None)


def sinalizar_servico(dono, *, iniciado_pelo_hub):
    registros = ConfiguracaoMotor.objects.filter(pk=1, servico_id=dono)
    if iniciado_pelo_hub:
        registros = registros.filter(pausa_global=False)
    return bool(registros.update(servico_visto_em=timezone.now()))


def atender_buscas_manuais():
    """Uma coleta explícita pode rodar com envios pausados, sem preparar disparos."""
    pendentes = BuscaSalva.objects.filter(excluida_em__isnull=True, coleta_solicitada_em__isnull=False)
    if not ConfiguracaoMotor.obter().pausa_global:
        # O ciclo convencional já processa as buscas ativas.
        pendentes = pendentes.filter(abastecer_fila=False)
    for pk, instante in pendentes.order_by("coleta_solicitada_em").values_list("pk", "coleta_solicitada_em")[:10]:
        try:
            coletar_fontes_automaticas_do_motor(busca_id=pk, solicitacao=instante)
        except (ErroColeta, ErroShopee, ValidationError):
            BuscaSalva.objects.filter(pk=pk, coleta_solicitada_em=instante).update(coleta_solicitada_em=None)
            logging.getLogger(__name__).warning("Não foi possível concluir a coleta manual da busca %s.", pk)
