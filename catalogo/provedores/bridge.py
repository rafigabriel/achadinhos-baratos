"""Cliente HTTP enxuto para a ponte local de WhatsApp (127.0.0.1:3001) com distinção entre falha definitiva e incerta."""

import base64
import errno
import json
from http.client import HTTPException
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request

from .base import ErroWhatsAppDefinitivo, ErroWhatsAppIncerto, IdMensagemEnviada, ProvedorWhatsApp, abrir_http


VARIAVEL_WHATSAPP_URL = "ACHADINHOS_WHATSAPP_URL"
VARIAVEL_WHATSAPP_TOKEN = "ACHADINHOS_WHATSAPP_TOKEN"
VARIAVEL_WHATSAPP_AUTOSTART = "ACHADINHOS_WHATSAPP_AUTOSTART"
VARIAVEL_WHATSAPP_PORTA = "ACHADINHOS_WHATSAPP_PORT"
URL_WHATSAPP_PADRAO = "http://127.0.0.1:3001"

_LOCK_AUTOSTART = threading.Lock()
_RAIZ_PROJETO = Path(__file__).resolve().parents[2]


def obter_url_whatsapp_bridge(url: str | None = None) -> str:
    bruta = (os.environ.get(VARIAVEL_WHATSAPP_URL, "") if url is None else url).strip()
    if not bruta:
        porta = os.environ.get(VARIAVEL_WHATSAPP_PORTA, "").strip()
        bruta = f"http://127.0.0.1:{porta}" if porta else URL_WHATSAPP_PADRAO
    bruta = bruta.rstrip("/")
    try:
        partes = urlsplit(bruta)
        host = (partes.hostname or "").lower()
        porta = partes.port
    except ValueError:
        raise ErroWhatsAppDefinitivo("Confira a URL e a porta configuradas para a ponte WhatsApp.") from None
    if partes.scheme == "http" and host not in {"127.0.0.1", "localhost"}:
        raise ErroWhatsAppDefinitivo(
            "Por segurança, conexões HTTP sem TLS com a ponte WhatsApp só são permitidas em 127.0.0.1/localhost."
        )
    if (partes.scheme not in {"http", "https"} or not host or porta == 0
            or partes.username is not None or partes.query or partes.fragment):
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


def _autostart_habilitado() -> bool:
    if ("test" in sys.argv or os.environ.get("ACHADINHOS_MOTOR_MODO", "local").strip().lower() != "local"
            or os.environ.get("ACHADINHOS_WHATSAPP_PROVEDOR", "bridge").strip().lower() != "bridge"):
        return False
    flag = os.environ.get(VARIAVEL_WHATSAPP_AUTOSTART, "1").strip().lower()
    return flag not in {"0", "false", "no", "off"}


def _porta_local_aberta(host: str, porta: int, timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection((host, porta), timeout=timeout):
            return True
    except OSError:
        return False


def _localizar_binario_node() -> str:
    encontrado = shutil.which("node")
    if encontrado:
        return encontrado
    for candidato in (
        r"C:\Program Files\nodejs\node.exe",
        r"C:\Program Files (x86)\nodejs\node.exe",
        "/usr/local/bin/node",
        "/usr/bin/node",
    ):
        if os.path.exists(candidato):
            return candidato
    return ""


def _ponte_responde(url: str) -> bool:
    chave = obter_token_whatsapp_bridge()
    cabecalhos = {"X-WhatsApp-Token": chave} if chave else {}
    try:
        with abrir_http(Request(f"{url}/status", headers=cabecalhos), timeout=0.6) as resposta:
            dados = json.loads(resposta.read(2_000_000))
    except (OSError, ValueError):
        return False
    return isinstance(dados, dict) and dados.get("ok") is True and isinstance(dados.get("connected"), bool)


def garantir_bridge_whatsapp_local(*, base_url: str | None = None, aguardar_segundos: float = 8.0) -> bool:
    """Reaproveita a ponte local ou inicia o Node e aguarda a resposta de /status."""
    if not _autostart_habilitado():
        return False
    url_efetiva = obter_url_whatsapp_bridge(base_url)
    partes = urlsplit(url_efetiva)
    if partes.scheme != "http" or partes.hostname not in {"127.0.0.1", "localhost"}:
        return False
    porta = partes.port or 80
    url_local = f"http://127.0.0.1:{porta}"

    with _LOCK_AUTOSTART:
        if _ponte_responde(url_local):
            return True
        if _porta_local_aberta("127.0.0.1", porta):
            raise ErroWhatsAppDefinitivo(
                f"A porta {porta} está ocupada, mas a ponte não respondeu. Confira a porta e o token do WhatsApp."
            )

        pasta_bridge = _RAIZ_PROJETO / "whatsapp_bridge"
        node_bin = _localizar_binario_node()
        if not node_bin:
            raise ErroWhatsAppDefinitivo("Instale o Node.js para iniciar a ponte local.")
        if not (pasta_bridge / "node_modules" / "@whiskeysockets" / "baileys").is_dir():
            raise ErroWhatsAppDefinitivo("Instale as dependências da ponte com npm ci --prefix whatsapp_bridge.")
        pasta_sessao = _RAIZ_PROJETO / ".whatsapp_session"
        caminho_log = pasta_sessao / "bridge.log"

        env_filho = {
            nome: valor for nome, valor in os.environ.items()
            if not nome.startswith("ACHADINHOS_") or nome == VARIAVEL_WHATSAPP_TOKEN
        }
        env_filho[VARIAVEL_WHATSAPP_PORTA] = str(porta)

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            pasta_sessao.mkdir(parents=True, exist_ok=True)
            with caminho_log.open("ab") as arq_log:
                processo = subprocess.Popen(
                    [node_bin, str(pasta_bridge / "server.js")],
                    cwd=pasta_bridge,
                    env=env_filho,
                    stdin=subprocess.DEVNULL,
                    stdout=arq_log,
                    stderr=subprocess.STDOUT,
                    creationflags=flags,
                    start_new_session=os.name != "nt",
                )
        except OSError as exc:
            raise ErroWhatsAppDefinitivo(f"Não foi possível iniciar a ponte local: {exc.strerror or exc}.") from None

        prazo = time.monotonic() + aguardar_segundos
        while time.monotonic() < prazo:
            if _ponte_responde(url_local):
                return True
            if processo.poll() is not None:
                break
            time.sleep(0.18)
        raise ErroWhatsAppDefinitivo("A ponte local não ficou pronta. Consulte .whatsapp_session/bridge.log.")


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
    executor = cliente_http or abrir_http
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
        if (400 <= exc.code < 500 and exc.code != 408) or codigo_erro in {"not_connected", "invalid_input", "unauthorized"}:
            raise ErroWhatsAppDefinitivo(f"A ponte WhatsApp recusou a operação ({exc.code}): {msg_limpa}") from None
        if operacao_envio:
            raise ErroWhatsAppIncerto(
                f"Falha interna da ponte WhatsApp durante o envio ({exc.code}); confira o grupo antes de reenviar: {msg_limpa}"
            ) from None
        raise ErroWhatsAppDefinitivo(f"Erro na ponte WhatsApp ({exc.code}): {msg_limpa}") from None
    except (URLError, TimeoutError, OSError, UnicodeError, HTTPException) as exc:
        if _eh_recusa_conexao_local(exc):
            if cliente_http is None and garantir_bridge_whatsapp_local(base_url=url_base, aguardar_segundos=4.0):
                return _requisitar_bridge(
                    caminho, metodo=metodo, carga=carga, base_url=url_base, token=chave,
                    cliente_http=executor, timeout=timeout, operacao_envio=operacao_envio,
                )
            raise ErroWhatsAppDefinitivo("A conexão com a ponte do WhatsApp foi recusada.") from None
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

    if operacao_envio and (not isinstance(dados, dict) or dados.get("ok") is not True):
        raise ErroWhatsAppIncerto("Resposta inesperada da ponte após envio. Confira o grupo antes de repetir.")
    if not isinstance(dados, dict):
        raise ErroWhatsAppDefinitivo("Formato inesperado retornado pela ponte WhatsApp.")
    if not dados.get("ok"):
        erro_txt = str(dados.get("error") or "erro desconhecido")
        raise ErroWhatsAppDefinitivo(f"A ponte WhatsApp recusou a operação: {erro_txt}")
    return dados


class PonteLocal(ProvedorWhatsApp):
    def _chamar(self, rota, **kwargs):
        return _requisitar_bridge(
            rota, base_url=self.base_url, token=self.token, cliente_http=self.cliente_http, **kwargs,
        )

    def status(self, timeout):
        # A consulta curta do painel não deve esperar o Node inicializar.
        if timeout < 1 and self.cliente_http is None:
            dados = _requisitar_bridge(
                "/status", timeout=timeout, base_url=self.base_url, token=self.token, cliente_http=abrir_http,
            )
        else:
            dados = self._chamar("/status", timeout=timeout)
        return {
            "bridge_online": True,
            "connected": bool(dados.get("connected")),
            "state": str(dados.get("state") or "disconnected"),
            "me": dados.get("me") or None,
            "qr_data_url": str(dados.get("qr_data_url") or ""),
            "last_error": str(dados.get("last_error") or ""),
        }

    def conectar(self):
        return self._chamar("/connect", metodo="POST", carga={}, timeout=10)

    def desconectar(self):
        return self._chamar("/logout", metodo="POST", carga={}, timeout=8)

    def grupos(self):
        chats = self._chamar("/chats", timeout=10).get("chats")
        if not isinstance(chats, list):
            raise ErroWhatsAppDefinitivo("Lista de grupos inválida na ponte local.")
        return chats

    def enviar(self, jid, texto, foto, timeout):
        if foto:
            rota = "/send-media"
            carga = {"jid": jid, "legenda": texto, "imagem_base64": base64.b64encode(foto).decode("ascii")}
        else:
            rota = "/send-text"
            carga = {"jid": jid, "texto": texto}
        resposta = self._chamar(rota, metodo="POST", carga=carga, timeout=timeout, operacao_envio=True)
        msg_id = resposta.get("message_id")
        modo_bruto = str(resposta.get("delivery_mode") or "").strip().lower()
        modo = {"card": "cartao", "photo": "foto", "text": "texto"}.get(
            modo_bruto,
            "foto" if foto else "texto",
        )
        if isinstance(msg_id, str):
            return IdMensagemEnviada(msg_id, modo)
        return msg_id

    def editar(self, jid, message_id, texto, timeout):
        self._chamar(
            "/edit-text", metodo="POST", timeout=timeout,
            carga={"jid": jid, "message_id": message_id, "texto": texto},
        )
