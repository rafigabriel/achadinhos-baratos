"""Carregamento seguro do arquivo .env local sem sobrescrever variáveis já definidas no shell."""

import os
import sys
from pathlib import Path


def carregar_dotenv(caminho: Path) -> None:
    """Lê pares CHAVE=VALOR de um arquivo .env local (UTF-8) para os.environ.

    - Ignora linhas vazias, comentários (#) e durante suíte de testes (`manage.py test`),
      salvo se `ACHADINHOS_CARREGAR_ENV_EM_TESTE=1` estiver definido.
    - Nunca sobrescreve variáveis já exportadas na sessão do terminal (`os.environ.setdefault`).
    """
    if "test" in sys.argv and os.environ.get("ACHADINHOS_CARREGAR_ENV_EM_TESTE") != "1":
        return
    if not caminho.is_file():
        return

    conteudo = caminho.read_text(encoding="utf-8-sig")
    for linha_bruta in conteudo.splitlines():
        linha = linha_bruta.strip()
        if not linha or linha.startswith("#"):
            continue
        if linha.startswith("export "):
            linha = linha[7:].strip()
        if "=" not in linha:
            continue

        chave, valor = linha.split("=", 1)
        chave = chave.strip()
        if not chave:
            continue

        valor = valor.strip()
        if len(valor) >= 2 and valor[0] == valor[-1] and valor[0] in {'"', "'"}:
            valor = valor[1:-1]
        elif " #" in valor:
            valor = valor.split(" #", 1)[0].strip()

        os.environ.setdefault(chave, valor)
