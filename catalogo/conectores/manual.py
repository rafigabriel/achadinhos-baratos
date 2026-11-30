"""Leitura de observações manuais das duas plataformas, sem acesso à rede."""

import json
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path


PLATAFORMAS_MANUAIS = {"mercado_livre", "shopee"}
CAMPOS_TEXTO = (
    "plataforma", "anuncio_id", "vendedor_id", "variante", "titulo", "categoria", "url"
)
CAMPOS_OBRIGATORIOS = {*CAMPOS_TEXTO, "observado_em", "preco", "disponivel"}
CAMPOS_OPCIONAIS = {"posicao", "elegivel"}


def _objeto_unico(pares):
    objeto = {}
    for campo, valor in pares:
        if campo in objeto:
            raise ValueError(f"Campo duplicado no JSON: {campo}.")
        objeto[campo] = valor
    return objeto


def ler_lote(caminho: Path) -> list:
    """Abre um array JSON codificado em UTF-8, inclusive com BOM do Windows."""
    with caminho.open(encoding="utf-8-sig") as arquivo:
        lote = json.load(arquivo, object_pairs_hook=_objeto_unico)
    if not isinstance(lote, list) or not lote:
        raise ValueError("O arquivo deve conter uma lista JSON com ao menos uma observação.")
    return lote


def normalizar_registro(registro: dict) -> dict:
    """Converte os tipos JSON para o contrato do serviço de observações."""
    if not isinstance(registro, dict):
        raise ValueError("Esperado um objeto com os campos da observação.")
    faltantes = CAMPOS_OBRIGATORIOS.difference(registro)
    if faltantes:
        raise ValueError(f"Campos obrigatórios ausentes: {', '.join(sorted(faltantes))}.")
    extras = registro.keys() - CAMPOS_OBRIGATORIOS - CAMPOS_OPCIONAIS
    if extras:
        raise ValueError(f"Campos desconhecidos: {', '.join(sorted(extras))}.")

    dados = registro.copy()
    for campo in CAMPOS_TEXTO:
        valor = dados[campo]
        if not isinstance(valor, str) or not valor.strip():
            raise ValueError(f"{campo} deve conter texto.")
        dados[campo] = valor.strip()
    if dados["plataforma"] not in PLATAFORMAS_MANUAIS:
        raise ValueError("plataforma deve ser mercado_livre ou shopee.")

    preco = dados["preco"]
    if not isinstance(preco, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", preco):
        raise ValueError('preco deve ser texto em reais, por exemplo "39.90".')
    dados["preco"] = Decimal(preco)
    try:
        instante = datetime.fromisoformat(dados["observado_em"].replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        raise ValueError("observado_em deve ser uma data ISO 8601 com horário e fuso.") from None
    if instante.tzinfo is None:
        raise ValueError("Informe o fuso de observado_em, por exemplo -03:00.")
    dados["observado_em"] = instante

    if type(dados["disponivel"]) is not bool:
        raise ValueError("disponivel deve ser true ou false.")
    if dados.get("elegivel") is not None and type(dados["elegivel"]) is not bool:
        raise ValueError("elegivel deve ser true, false ou null.")
    posicao = dados.get("posicao")
    if posicao is not None and (type(posicao) is not int or posicao < 1):
        raise ValueError("posicao deve ser um inteiro positivo ou null.")
    return dados
