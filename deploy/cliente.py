"""Gera configuração privada por cliente sem imprimir credenciais."""
from argparse import ArgumentParser
import os
from pathlib import Path
import re
import secrets
from string import Template


def gerar(cliente, dominio, porta, pasta):
    if not re.fullmatch("[a-z][a-z0-9]{1,30}", cliente):
        raise ValueError("Use de 2 a 31 letras minúsculas ou números e comece por uma letra.")
    if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", dominio) or len(dominio) > 253:
        raise ValueError("Use um domínio DNS válido em minúsculas.")
    if not 1024 <= porta <= 65535:
        raise ValueError("Escolha uma porta de 1024 a 65535.")
    pasta.mkdir(parents=True, exist_ok=True, mode=0o700)
    destino = pasta / f"{cliente}.env"
    modelo = Path(__file__).with_name("cliente.env.example").read_text(encoding="utf-8")
    conteudo = Template(modelo).substitute(
        cliente=cliente, dominio=dominio, porta=porta, chave=secrets.token_hex(48),
        postgres=secrets.token_hex(32), senha=secrets.token_hex(32),
    )
    with os.fdopen(os.open(destino, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        f.write(conteudo)
    caddy = pasta / f"{cliente}.caddy"
    with caddy.open("x", encoding="utf-8") as f:
        f.write(f"""{dominio} {{
    request_body {{
        max_size 1MB
    }}
    reverse_proxy 127.0.0.1:{porta} {{
        header_up X-Real-IP {{remote_host}}
        header_up X-Forwarded-Proto https
    }}
}}
""")
    return destino, caddy


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("cliente")
    parser.add_argument("dominio")
    parser.add_argument("porta", type=int)
    parser.add_argument("--pasta", type=Path, default=Path("clientes"))
    args = parser.parse_args()
    try:
        for caminho in gerar(args.cliente, args.dominio, args.porta, args.pasta):
            print(caminho)
    except (ValueError, FileExistsError) as erro:
        parser.error(str(erro))
