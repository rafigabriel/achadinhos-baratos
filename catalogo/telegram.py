"""Cliente enxuto para a Telegram Bot API com distinção entre falha definitiva e incerta."""

import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4


VARIAVEL_TOKEN_TELEGRAM = "ACHADINHOS_TELEGRAM_TOKEN"
LIMITE_LEGENDA_FOTO_TELEGRAM = 1024


class ErroTelegram(RuntimeError):
    """Falha de configuração ou comunicação ao acionar a Bot API do Telegram."""


class ErroTelegramDefinitivo(ErroTelegram):
    """A mensagem certamente não foi entregue (ex.: credencial ausente ou recusa 4xx da API)."""


class ErroTelegramIncerto(ErroTelegram):
    """O envio pode ter ocorrido, mas a confirmação se perdeu (ex.: timeout, queda de rede ou erro 5xx)."""


def obter_token_telegram() -> str:
    return os.environ.get(VARIAVEL_TOKEN_TELEGRAM, "").strip()


def _ocultar_segredo(texto: str, token: str) -> str:
    if not token:
        return texto
    return texto.replace(token, "[TOKEN_OCULTO]")


def _executar_requisicao_telegram(
    requisicao: Request,
    *,
    token: str,
    cliente_http=None,
    timeout: int = 10,
) -> dict:
    executor = cliente_http or urlopen
    try:
        with executor(requisicao, timeout=timeout) as resposta:
            bruto = resposta.read().decode("utf-8")
    except HTTPError as exc:
        detalhe = ""
        try:
            detalhe = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detalhe = str(exc)
        limpo = _ocultar_segredo(detalhe, token)
        if 400 <= exc.code < 500:
            raise ErroTelegramDefinitivo(
                f"O Telegram recusou a operação ({exc.code}): {limpo}"
            ) from None
        raise ErroTelegramIncerto(
            f"Resposta instável do Telegram ({exc.code}); verifique o canal antes de reenviar: {limpo}"
        ) from None
    except (URLError, TimeoutError, OSError) as exc:
        limpo = _ocultar_segredo(str(exc), token)
        raise ErroTelegramIncerto(
            f"Falha de rede durante a comunicação com o Telegram (resultado incerto): {limpo}"
        ) from None

    try:
        dados = json.loads(bruto)
    except ValueError:
        raise ErroTelegramIncerto(
            "Resposta truncada ou inválida recebida do Telegram; confira o canal antes de reenviar."
        ) from None

    if not isinstance(dados, dict):
        raise ErroTelegramIncerto(
            "Formato inesperado retornado pelo Telegram; confira o canal antes de reenviar."
        )
    if not dados.get("ok"):
        descricao = _ocultar_segredo(str(dados.get("description") or "erro desconhecido"), token)
        raise ErroTelegramDefinitivo(f"A API do Telegram recusou o envio: {descricao}")
    return dados


def _requisitar_api_telegram(metodo: str, carga: dict, *, token: str, cliente_http=None, timeout: int = 10) -> dict:
    url = f"https://api.telegram.org/bot{token}/{metodo}"
    corpo = json.dumps(carga).encode("utf-8")
    requisicao = Request(
        url,
        data=corpo,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    return _executar_requisicao_telegram(
        requisicao,
        token=token,
        cliente_http=cliente_http,
        timeout=timeout,
    )


def _montar_multipart_foto(chat_id: str, legenda: str, foto_bytes: bytes, nome_arquivo: str = "oferta.jpg") -> tuple[bytes, str]:
    boundary = f"----AchadinhosBoundary{uuid4().hex}"
    linhas: list[bytes] = []

    for campo, valor in (("chat_id", chat_id), ("caption", legenda)):
        linhas.extend(
            [
                f"--{boundary}\r\n".encode("utf-8"),
                f'Content-Disposition: form-data; name="{campo}"\r\n\r\n'.encode("utf-8"),
                f"{valor}\r\n".encode("utf-8"),
            ]
        )

    linhas.extend(
        [
            f"--{boundary}\r\n".encode("utf-8"),
            f'Content-Disposition: form-data; name="photo"; filename="{nome_arquivo}"\r\n'.encode("utf-8"),
            b"Content-Type: image/jpeg\r\n\r\n",
            foto_bytes,
            b"\r\n",
            f"--{boundary}--\r\n".encode("utf-8"),
        ]
    )
    return b"".join(linhas), f"multipart/form-data; boundary={boundary}"


def identificar_bot_telegram(*, token: str, cliente_http=None) -> str:
    """Valida a autenticação do bot e retorna seu nome de usuário."""
    chave = token.strip()
    if not chave:
        raise ErroTelegramDefinitivo("Informe o token do bot do Telegram.")
    resposta = _requisitar_api_telegram("getMe", {}, token=chave, cliente_http=cliente_http)
    resultado = resposta.get("result")
    usuario = resultado.get("username") if isinstance(resultado, dict) else None
    if not isinstance(usuario, str) or not usuario:
        raise ErroTelegramDefinitivo("O Telegram respondeu sem identificar o bot.")
    return usuario


def verificar_destino_telegram(destino: str, *, token: str, cliente_http=None) -> dict:
    """Resolve o nome e verifica as permissões do bot no grupo ou canal."""
    if not token:
        raise ErroTelegramDefinitivo("O Telegram ainda não está conectado ao Hub.")
    bot = _requisitar_api_telegram("getMe", {}, token=token, cliente_http=cliente_http)["result"]
    chat = _requisitar_api_telegram("getChat", {"chat_id": destino}, token=token, cliente_http=cliente_http)["result"]
    if chat.get("type") not in {"group", "supergroup", "channel"}:
        raise ErroTelegramDefinitivo("Escolha um grupo ou canal do Telegram.")
    membro = _requisitar_api_telegram(
        "getChatMember", {"chat_id": chat["id"], "user_id": bot["id"]},
        token=token, cliente_http=cliente_http,
    )["result"]
    estado = membro.get("status")
    if chat["type"] == "channel":
        permitido = estado == "creator" or (estado == "administrator" and membro.get("can_post_messages"))
    else:
        permitido = estado in {"creator", "administrator"} or (
            estado == "member" and chat.get("permissions", {}).get("can_send_messages", True)
        ) or (estado == "restricted" and membro.get("is_member") and membro.get("can_send_messages"))
    if not permitido:
        raise ErroTelegramDefinitivo("Permita que o bot publique nesse grupo ou canal e tente novamente.")
    return {"id": str(chat["id"]), "nome": chat["title"], "publico": bool(chat.get("username"))}


def localizar_grupo_telegram(comando: str, *, token: str, cliente_http=None) -> dict | None:
    atualizacoes = _requisitar_api_telegram(
        "getUpdates", {"timeout": 0}, token=token, cliente_http=cliente_http,
    )["result"]
    for item in atualizacoes:
        mensagem = item.get("message") or item.get("channel_post") or {}
        if mensagem.get("text", "").strip() == comando and mensagem.get("chat", {}).get("id"):
            return verificar_destino_telegram(str(mensagem["chat"]["id"]), token=token, cliente_http=cliente_http)
    return None


def enviar_mensagem_telegram(
    *,
    chat_id: str,
    texto: str,
    token: str | None = None,
    cliente_http=None,
    timeout: int = 10,
) -> str:
    chave = obter_token_telegram() if token is None else token.strip()
    if not chave:
        raise ErroTelegramDefinitivo(
            f"Defina o token do bot na variável de ambiente {VARIAVEL_TOKEN_TELEGRAM} antes de publicar no Telegram."
        )
    destino = (chat_id or "").strip()
    if not destino:
        raise ErroTelegramDefinitivo(
            "Preencha o endereço ou ID do canal (por exemplo @seu_canal) no cadastro do canal de destino."
        )
    if not (texto or "").strip():
        raise ErroTelegramDefinitivo("O texto da mensagem para o Telegram não pode estar vazio.")

    resposta = _requisitar_api_telegram(
        "sendMessage",
        {"chat_id": destino, "text": texto, "disable_web_page_preview": False},
        token=chave,
        cliente_http=cliente_http,
        timeout=timeout,
    )
    resultado = resposta.get("result") or {}
    message_id = resultado.get("message_id")
    if message_id is None:
        raise ErroTelegramIncerto(
            "O Telegram respondeu sem informar o message_id; confira o canal antes de reenviar."
        )
    return str(message_id)


def enviar_foto_telegram(
    *,
    chat_id: str,
    foto_bytes: bytes,
    legenda: str,
    token: str | None = None,
    cliente_http=None,
    timeout: int = 15,
) -> str:
    chave = obter_token_telegram() if token is None else token.strip()
    if not chave:
        raise ErroTelegramDefinitivo(
            f"Defina o token do bot na variável de ambiente {VARIAVEL_TOKEN_TELEGRAM} antes de publicar no Telegram."
        )
    destino = (chat_id or "").strip()
    if not destino:
        raise ErroTelegramDefinitivo(
            "Preencha o endereço ou ID do canal (por exemplo @seu_canal) no cadastro do canal de destino."
        )
    texto_legenda = (legenda or "").strip()
    if not texto_legenda:
        raise ErroTelegramDefinitivo("A legenda da foto para o Telegram não pode estar vazia.")
    if len(texto_legenda) > LIMITE_LEGENDA_FOTO_TELEGRAM:
        raise ErroTelegramDefinitivo(
            f"A legenda excede o limite de {LIMITE_LEGENDA_FOTO_TELEGRAM} caracteres do sendPhoto."
        )
    if not foto_bytes:
        raise ErroTelegramDefinitivo("Os bytes da imagem para o Telegram não podem estar vazios.")

    corpo, content_type = _montar_multipart_foto(destino, texto_legenda, foto_bytes)
    url = f"https://api.telegram.org/bot{chave}/sendPhoto"
    requisicao = Request(
        url,
        data=corpo,
        headers={"Content-Type": content_type},
        method="POST",
    )
    resposta = _executar_requisicao_telegram(
        requisicao,
        token=chave,
        cliente_http=cliente_http,
        timeout=timeout,
    )
    resultado = resposta.get("result") or {}
    message_id = resultado.get("message_id")
    if message_id is None:
        raise ErroTelegramIncerto(
            "O Telegram respondeu ao sendPhoto sem informar o message_id; confira o canal antes de reenviar."
        )
    return str(message_id)


def editar_legenda_telegram(
    *,
    chat_id: str,
    message_id: str,
    legenda: str,
    token: str | None = None,
    cliente_http=None,
    timeout: int = 10,
) -> None:
    chave = obter_token_telegram() if token is None else token.strip()
    if not chave:
        raise ErroTelegramDefinitivo(
            f"Defina o token do bot na variável de ambiente {VARIAVEL_TOKEN_TELEGRAM} para atualizar mensagens."
        )
    destino = (chat_id or "").strip()
    identificador = (message_id or "").strip()
    if not destino or not identificador:
        raise ErroTelegramDefinitivo("Canal e ID da mensagem são obrigatórios para editar no Telegram.")
    id_convertido = int(identificador) if identificador.isdigit() else identificador
    _requisitar_api_telegram(
        "editMessageCaption",
        {
            "chat_id": destino,
            "message_id": id_convertido,
            "caption": (legenda or "")[:LIMITE_LEGENDA_FOTO_TELEGRAM],
        },
        token=chave,
        cliente_http=cliente_http,
        timeout=timeout,
    )


def editar_mensagem_telegram(
    *,
    chat_id: str,
    message_id: str,
    texto: str,
    token: str | None = None,
    cliente_http=None,
    timeout: int = 10,
) -> None:
    chave = obter_token_telegram() if token is None else token.strip()
    if not chave:
        raise ErroTelegramDefinitivo(
            f"Defina o token do bot na variável de ambiente {VARIAVEL_TOKEN_TELEGRAM} para atualizar mensagens."
        )
    destino = (chat_id or "").strip()
    identificador = (message_id or "").strip()
    if not destino or not identificador:
        raise ErroTelegramDefinitivo("Canal e ID da mensagem são obrigatórios para editar no Telegram.")
    id_convertido = int(identificador) if identificador.isdigit() else identificador
    _requisitar_api_telegram(
        "editMessageText",
        {
            "chat_id": destino,
            "message_id": id_convertido,
            "text": texto,
            "disable_web_page_preview": False,
        },
        token=chave,
        cliente_http=cliente_http,
        timeout=timeout,
    )
