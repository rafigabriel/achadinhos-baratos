"""Evolution API v2, com uma instância previamente criada pelo operador."""
import base64
from http.client import HTTPException
import json
import os
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request

from .base import ErroWhatsAppDefinitivo, ErroWhatsAppIncerto, IdMensagemEnviada, ProvedorWhatsApp, abrir_http


_GRUPO = re.compile(r"[0-9]+(?:-[0-9]+)?@g\.us")
_LIMITE_RESPOSTA = 4_000_000


def endpoint():
    return os.environ.get("ACHADINHOS_EVOLUTION_URL", "").strip().rstrip("/")


def instancia():
    return os.environ.get("ACHADINHOS_EVOLUTION_INSTANCIA", "").strip()


def numero_remetente():
    return os.environ.get("ACHADINHOS_EVOLUTION_NUMERO", "").strip()


def _administrador(grupo, numero):
    if not numero:
        return False
    for campo in ("participants", "participantsData"):
        pessoas = grupo.get(campo)
        if not isinstance(pessoas, list):
            continue
        for pessoa in pessoas:
            if not isinstance(pessoa, dict):
                continue
            admin = (pessoa.get("admin") in ("admin", "superadmin") or pessoa.get("isAdmin") is True
                     or pessoa.get("isSuperAdmin") is True)
            if admin and any(
                re.fullmatch(rf"{numero}(?::[0-9]+)?(?:@s\.whatsapp\.net)?", str(pessoa.get(chave) or ""))
                for chave in ("id", "phoneNumber")
            ):
                return True
    return False


class Evolution(ProvedorWhatsApp):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.base_url = endpoint() if self.base_url is None else self.base_url.strip().rstrip("/")
        if self.token is None:
            self.token = os.environ.get("ACHADINHOS_EVOLUTION_API_KEY", "").strip()
        self.instancia = instancia()
        self.numero = numero_remetente()
        if self.numero and not re.fullmatch("[0-9]{8,15}", self.numero):
            raise ErroWhatsAppDefinitivo("Use apenas dígitos com DDI em ACHADINHOS_EVOLUTION_NUMERO.")
        if not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,127}", self.instancia):
            raise ErroWhatsAppDefinitivo("Confira o nome da instância em ACHADINHOS_EVOLUTION_INSTANCIA.")
        if not self.token or not self.token.isascii() or not self.token.isprintable() or not self.token.strip():
            raise ErroWhatsAppDefinitivo("Configure ACHADINHOS_EVOLUTION_API_KEY no servidor.")
        try:
            url = urlsplit(self.base_url)
            valida = (
                url.hostname and url.port != 0 and url.username is None and not url.query and not url.fragment
                and not re.search(r"[\s\\]", self.base_url) and self.base_url.isascii()
                and (url.scheme == "https" or (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}))
            )
        except ValueError:
            valida = False
        if not valida:
            raise ErroWhatsAppDefinitivo("Confira ACHADINHOS_EVOLUTION_URL. Use HTTPS ou HTTP em localhost.")

    def _chamar(self, rota, *, metodo="GET", carga=None, consulta="", timeout=10, envio=False):
        req = Request(
            f"{self.base_url}/{rota}/{self.instancia}{consulta}",
            method=metodo, headers={"apikey": self.token, "Accept": "application/json"},
        )
        if carga is not None:
            req.add_header("Content-Type", "application/json")
            req.data = json.dumps(carga).encode("utf-8")
        # Não propagar respostas brutas, números dos participantes ou cabeçalhos ao Hub.
        erro = ErroWhatsAppIncerto if envio else ErroWhatsAppDefinitivo
        try:
            with (self.cliente_http or abrir_http)(req, timeout=timeout) as resposta:
                bruto = resposta.read(_LIMITE_RESPOSTA + 1)
            if len(bruto) > _LIMITE_RESPOSTA:
                raise ValueError()
            dados = json.loads(bruto)
        except HTTPError as exc:
            if 400 <= exc.code < 500 and exc.code not in (408, 499):
                raise ErroWhatsAppDefinitivo(f"Evolution API recusou a operação (HTTP {exc.code}).") from None
            raise erro(f"Evolution API sem confirmação (HTTP {exc.code}).") from None
        except (HTTPException, OSError, ValueError):
            raise erro("Evolution API sem resposta válida. Confira a conexão e a instância.") from None
        if isinstance(dados, dict) and (dados.get("error") or dados.get("status") in ("ERROR", "FAILED")):
            raise erro("A Evolution API retornou uma falha. Confira a instância.")
        return dados

    def status(self, timeout):
        dados = self._chamar("instance/connectionState", timeout=timeout)
        info = dados.get("instance") if isinstance(dados, dict) else None
        if not isinstance(info, dict) or info.get("instanceName", self.instancia) != self.instancia:
            raise ErroWhatsAppDefinitivo("Confira a instância da Evolution API.")
        estado = info.get("state")
        return {
            "bridge_online": True, "connected": estado == "open",
            "state": "connected" if estado == "open" else "connecting" if estado == "connecting" else "needs_pairing",
            "me": None, "qr_data_url": "", "last_error": "",
        }

    def conectar(self):
        dados = self._chamar("instance/connect")
        qr = dados.get("base64") if isinstance(dados, dict) else None
        if not qr:
            return {"ok": True}
        if not isinstance(qr, str) or not re.fullmatch(r"(?:data:image/png;base64,)?[A-Za-z0-9+/]+=*", qr):
            raise ErroWhatsAppDefinitivo("QR Code inválido na resposta da Evolution API.")
        return {"ok": True, "qr_data_url": "data:image/png;base64," + qr.split(",")[-1]}

    def desconectar(self):
        self._chamar("instance/logout", metodo="DELETE")
        return {"ok": True}

    def grupos(self):
        participantes = "true" if self.numero else "false"
        dados = self._chamar("group/fetchAllGroups", consulta=f"?getParticipants={participantes}")
        if not isinstance(dados, list):
            raise ErroWhatsAppDefinitivo("Resposta inválida ao consultar grupos na Evolution API.")
        grupos = {}
        for grupo in dados:
            if not isinstance(grupo, dict):
                continue
            jid = str(grupo.get("id") or "")
            if not _GRUPO.fullmatch(jid) or grupo.get("isCommunity") or grupo.get("isCommunityAnnounce"):
                continue
            grupos[jid] = {
                "jid": jid, "nome": str(grupo.get("subject") or jid),
                "pode_publicar": grupo.get("announce") is False or _administrador(grupo, self.numero),
            }
        return sorted(grupos.values(), key=lambda g: g["nome"].casefold())

    def _validar_grupo(self, jid):
        if not _GRUPO.fullmatch(jid):
            raise ErroWhatsAppDefinitivo("A integração Evolution aceita apenas grupos do WhatsApp.")

    def enviar(self, jid, texto, foto, timeout):
        self._validar_grupo(jid)
        if foto:
            rota = "message/sendMedia"
            carga = {
                "number": jid, "mediatype": "image", "mimetype": "image/jpeg",
                "fileName": "oferta.jpg", "caption": texto, "media": base64.b64encode(foto).decode("ascii"),
            }
        else:
            rota = "message/sendText"
            carga = {"number": jid, "text": texto}
        dados = self._chamar(rota, metodo="POST", carga=carga, timeout=timeout, envio=True)
        chave = dados.get("key") if isinstance(dados, dict) else None
        if (not isinstance(chave, dict) or chave.get("remoteJid", jid) != jid
                or chave.get("fromMe", True) is not True):
            raise ErroWhatsAppIncerto("Confirmação da Evolution API divergente. Confira o grupo.")
        msg_id = chave.get("id")
        if isinstance(msg_id, str):
            return IdMensagemEnviada(msg_id, "foto" if foto else "texto")
        return msg_id

    def editar(self, jid, message_id, texto, timeout):
        self._validar_grupo(jid)
        self._chamar(
            "chat/updateMessage", metodo="POST", timeout=timeout,
            carga={"number": jid, "text": texto, "key": {"remoteJid": jid, "fromMe": True, "id": message_id}},
        )
