"""Cliente enxuto para a Telegram Bot API com distinção entre falha definitiva e incerta."""

import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


VARIAVEL_TOKEN_TELEGRAM = "ACHADINHOS_TELEGRAM_TOKEN"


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


def _requisitar_api_telegram(metodo: str, carga: dict, *, token: str, cliente_http=None, timeout: int = 10) -> dict:
    url = f"https://api.telegram.org/bot{token}/{metodo}"
    corpo = json.dumps(carga).encode("utf-8")
    requisicao = Request(
        url,
        data=corpo,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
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
