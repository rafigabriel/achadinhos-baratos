"""Importação transacional do ranking MLB. Somente a consulta HTTP ocorre fora do banco."""

import os
import re
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .conectores.mercado_livre import ErroColeta, coletar_categoria
from .models import ExecucaoColeta, Plataforma
from .servicos import registrar_observacao


@dataclass(frozen=True)
class ResultadoExecucao:
    novas: int
    existentes: int
    ignorados: list[str]
    reutilizada: bool = False


def _validar_parametros(categoria_id, coleta_id, limite):
    if not isinstance(categoria_id, str) or not re.fullmatch(r"MLB[0-9]{1,37}", categoria_id):
        raise ValidationError("Informe uma categoria brasileira no formato MLB seguido de dígitos.")
    if not isinstance(coleta_id, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", coleta_id):
        raise ValidationError(
            "O ID da coleta deve começar com letra ou número e usar até 80 letras, números, pontos, hífens ou sublinhados."
        )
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
                pk=coleta_id, defaults={"categoria_id": categoria_id, "limite": limite},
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
        credencial = (os.environ.get("ACHADINHOS_ML_ACCESS_TOKEN", "") if token is None else token).strip()
        if not credencial:
            raise ErroColeta("Configure o token na variável ACHADINHOS_ML_ACCESS_TOKEN.")
        # O horário representa a consulta atual, inclusive ao retomar uma falha antiga.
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
