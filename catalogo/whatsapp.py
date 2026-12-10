"""Cliente HTTP enxuto para a ponte local de WhatsApp (127.0.0.1:3001) com distinção entre falha definitiva e incerta."""

import base64
import errno
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


VARIAVEL_WHATSAPP_URL = "ACHADINHOS_WHATSAPP_URL"
VARIAVEL_WHATSAPP_TOKEN = "ACHADINHOS_WHATSAPP_TOKEN"
URL_WHATSAPP_PADRAO = "http://127.0.0.1:3001"
LIMITE_LEGENDA_FOTO_WHATSAPP = 2048


class ErroWhatsApp(RuntimeError):
    """Falha operacional ou de comunicação ao acionar a ponte de WhatsApp."""


class ErroWhatsAppDefinitivo(ErroWhatsApp):
    """A mensagem certamente não saiu (ex.: ponte offline antes de conectar, WhatsApp desconectado ou erro 4xx)."""


class ErroWhatsAppIncerto(ErroWhatsApp):
    """O envio pode ter ocorrido, mas a confirmação se perdeu (ex.: timeout durante o disparo ou erro 5xx)."""


def obter_url_whatsapp_bridge(url: str | None = None) -> str:
    bruta = (os.environ.get(VARIAVEL_WHATSAPP_URL, URL_WHATSAPP_PADRAO) if url is None else url).strip()
    if not bruta:
        bruta = URL_WHATSAPP_PADRAO
    bruta = bruta.rstrip("/")
    partes = urlsplit(bruta)
    host = (partes.hostname or "").lower()
    if partes.scheme == "http" and host not in {"127.0.0.1", "localhost"}:
        raise ErroWhatsAppDefinitivo(
            "Por segurança, conexões HTTP sem TLS com a ponte WhatsApp só são permitidas em 127.0.0.1/localhost."
        )
    if partes.scheme not in {"http", "https"} or not host:
        raise ErroWhatsAppDefinitivo("URL da ponte WhatsApp inválida em ACHADINHOS_WHATSAPP_URL.")
    return bruta


def obter_token_whatsapp_bridge(token: str | None = None) -> str:
    return (os.environ.get(VARIAVEL_WHATSAPP_TOKEN, "") if token is None else token).strip()


def _eh_recusa_conexao_local(exc: BaseException) -> bool:
    if isinstance(exc, ConnectionRefusedError):
        return True
    motivo = getattr(exc, "reason", None)
    if isinstance(motivo, ConnectionRefusedError):
        return True
    err_no = getattr(motivo, "errno", None) or getattr(exc, "errno", None)
    if err_no in {errno.ECONNREFUSED, 10061}:
        return True
    texto = str(exc).lower()
    return "10061" in texto or "connection refused" in texto or "recusou ativamente" in texto


def _requisitar_bridge(
    caminho: str,
    *,
    metodo: str = "GET",
    carga: dict | None = None,
    base_url: str | None = None,
    token: str | None = None,
    cliente_http=None,
    timeout: int = 12,
    operacao_envio: bool = False,
) -> dict:
    url_base = obter_url_whatsapp_bridge(base_url)
    chave = obter_token_whatsapp_bridge(token)
    cabecalhos = {"Accept": "application/json"}
    if chave:
        cabecalhos["X-WhatsApp-Token"] = chave

    dados_bytes = None
    if carga is not None:
        dados_bytes = json.dumps(carga).encode("utf-8")
        cabecalhos["Content-Type"] = "application/json; charset=utf-8"

    req = Request(
        f"{url_base}{caminho}",
        data=dados_bytes,
        headers=cabecalhos,
        method=metodo,
    )
    executor = cliente_http or urlopen
    try:
        with executor(req, timeout=timeout) as resp:
            bruto = resp.read(2_000_000).decode("utf-8")
    except HTTPError as exc:
        detalhe_bruto = ""
        try:
            detalhe_bruto = exc.read(100_000).decode("utf-8", errors="replace")
        except Exception:
            detalhe_bruto = str(exc)
        msg_limpa = detalhe_bruto
        codigo_erro = ""
        try:
            obj_err = json.loads(detalhe_bruto)
            if isinstance(obj_err, dict):
                msg_limpa = str(obj_err.get("error") or detalhe_bruto)
                codigo_erro = str(obj_err.get("code") or "")
        except ValueError:
            pass
        if 400 <= exc.code < 500 or codigo_erro in {"not_connected", "invalid_input", "unauthorized"}:
            raise ErroWhatsAppDefinitivo(f"A ponte WhatsApp recusou a operação ({exc.code}): {msg_limpa}") from None
        if operacao_envio:
            raise ErroWhatsAppIncerto(
                f"Falha interna da ponte WhatsApp durante o envio ({exc.code}); confira o grupo antes de reenviar: {msg_limpa}"
            ) from None
        raise ErroWhatsAppDefinitivo(f"Erro na ponte WhatsApp ({exc.code}): {msg_limpa}") from None
    except (URLError, TimeoutError, OSError) as exc:
        if _eh_recusa_conexao_local(exc):
            raise ErroWhatsAppDefinitivo(
                "A ponte local do WhatsApp não está rodando em 127.0.0.1:3001. Inicie o serviço WhatsApp Bridge."
            ) from None
        if operacao_envio:
            raise ErroWhatsAppIncerto(
                f"Timeout ou queda de conexão com a ponte WhatsApp durante o disparo (resultado incerto): {exc}"
            ) from None
        raise ErroWhatsAppDefinitivo(f"Não foi possível comunicar com a ponte WhatsApp: {exc}") from None

    try:
        dados = json.loads(bruto)
    except ValueError:
        if operacao_envio:
            raise ErroWhatsAppIncerto(
                "Resposta truncada da ponte WhatsApp após disparo; confira o grupo antes de reenviar."
            ) from None
        raise ErroWhatsAppDefinitivo("Resposta JSON inválida da ponte WhatsApp.") from None

    if not isinstance(dados, dict):
        raise ErroWhatsAppDefinitivo("Formato inesperado retornado pela ponte WhatsApp.")
    if not dados.get("ok"):
        erro_txt = str(dados.get("error") or "erro desconhecido")
        raise ErroWhatsAppDefinitivo(f"A ponte WhatsApp recusou a operação: {erro_txt}")
    return dados


def obter_status_whatsapp(*, base_url: str | None = None, token: str | None = None, cliente_http=None) -> dict:
    """Consulta estado da conexão e QR Code sem lançar exceção quando a ponte estiver desligada."""
    try:
        dados = _requisitar_bridge(
            "/status",
            metodo="GET",
            base_url=base_url,
            token=token,
            cliente_http=cliente_http,
            timeout=4,
        )
        return {
            "bridge_online": True,
            "connected": bool(dados.get("connected")),
            "state": str(dados.get("state") or "disconnected"),
            "me": dados.get("me") or None,
            "qr_data_url": str(dados.get("qr_data_url") or ""),
            "last_error": str(dados.get("last_error") or ""),
        }
    except ErroWhatsApp as exc:
        return {
            "bridge_online": False,
            "connected": False,
            "state": "offline",
            "me": None,
            "qr_data_url": "",
            "last_error": str(exc),
        }


def iniciar_conexao_whatsapp(*, base_url: str | None = None, token: str | None = None, cliente_http=None) -> dict:
    return _requisitar_bridge(
        "/connect",
        metodo="POST",
        carga={},
        base_url=base_url,
        token=token,
        cliente_http=cliente_http,
        timeout=6,
    )


def desconectar_whatsapp(*, base_url: str | None = None, token: str | None = None, cliente_http=None) -> dict:
    return _requisitar_bridge(
        "/logout",
        metodo="POST",
        carga={},
        base_url=base_url,
        token=token,
        cliente_http=cliente_http,
        timeout=8,
    )


def listar_grupos_whatsapp(*, base_url: str | None = None, token: str | None = None, cliente_http=None) -> list[dict]:
    dados = _requisitar_bridge(
        "/chats",
        metodo="GET",
        base_url=base_url,
        token=token,
        cliente_http=cliente_http,
        timeout=10,
    )
    chats = dados.get("chats")
    return chats if isinstance(chats, list) else []


def enviar_mensagem_whatsapp(
    *,
    jid: str,
    texto: str,
    base_url: str | None = None,
    token: str | None = None,
    cliente_http=None,
    timeout: int = 18,
) -> str:
    destino = (jid or "").strip()
    if not destino:
        raise ErroWhatsAppDefinitivo("Selecione o grupo ou canal de WhatsApp no cadastro do canal.")
    corpo_txt = (texto or "").strip()
    if not corpo_txt:
        raise ErroWhatsAppDefinitivo("O texto da mensagem para o WhatsApp não pode estar vazio.")

    dados = _requisitar_bridge(
        "/send-text",
        metodo="POST",
        carga={"jid": destino, "texto": corpo_txt},
        base_url=base_url,
        token=token,
        cliente_http=cliente_http,
        timeout=timeout,
        operacao_envio=True,
    )
    msg_id = str(dados.get("message_id") or "").strip()
    if not msg_id:
        raise ErroWhatsAppIncerto(
            "A ponte WhatsApp confirmou envio sem retornar message_id; confira o grupo antes de reenviar."
        )
    return msg_id


def enviar_foto_whatsapp(
    *,
    jid: str,
    foto_bytes: bytes,
    legenda: str,
    base_url: str | None = None,
    token: str | None = None,
    cliente_http=None,
    timeout: int = 22,
) -> str:
    destino = (jid or "").strip()
    if not destino:
        raise ErroWhatsAppDefinitivo("Selecione o grupo ou canal de WhatsApp no cadastro do canal.")
    texto_legenda = (legenda or "").strip()
    if not texto_legenda:
        raise ErroWhatsAppDefinitivo("A legenda da foto para o WhatsApp não pode estar vazia.")
    if len(texto_legenda) > LIMITE_LEGENDA_FOTO_WHATSAPP:
        raise ErroWhatsAppDefinitivo(
            f"A legenda excede o limite de {LIMITE_LEGENDA_FOTO_WHATSAPP} caracteres da foto no WhatsApp."
        )
    if not foto_bytes:
        raise ErroWhatsAppDefinitivo("Os bytes da imagem para o WhatsApp não podem estar vazios.")

    b64 = base64.b64encode(foto_bytes).decode("ascii")
    dados = _requisitar_bridge(
        "/send-media",
        metodo="POST",
        carga={"jid": destino, "legenda": texto_legenda, "imagem_base64": b64},
        base_url=base_url,
        token=token,
        cliente_http=cliente_http,
        timeout=timeout,
        operacao_envio=True,
    )
    msg_id = str(dados.get("message_id") or "").strip()
    if not msg_id:
        raise ErroWhatsAppIncerto(
            "A ponte WhatsApp respondeu ao envio de foto sem message_id; confira o grupo antes de reenviar."
        )
    return msg_id


def editar_mensagem_whatsapp(
    *,
    jid: str,
    message_id: str,
    texto: str,
    base_url: str | None = None,
    token: str | None = None,
    cliente_http=None,
    timeout: int = 10,
) -> None:
    destino = (jid or "").strip()
    ident = (message_id or "").strip()
    if not destino or not ident:
        raise ErroWhatsAppDefinitivo("Grupo e ID da mensagem são obrigatórios para editar no WhatsApp.")
    _requisitar_bridge(
        "/edit-text",
        metodo="POST",
        carga={"jid": destino, "message_id": ident, "texto": texto},
        base_url=base_url,
        token=token,
        cliente_http=cliente_http,
        timeout=timeout,
    )
