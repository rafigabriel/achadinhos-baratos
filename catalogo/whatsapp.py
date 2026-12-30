"""Interface de WhatsApp usada pelo painel, pelo motor e pelos serviços de entrega."""
from hashlib import sha256
import os

from .provedores import bridge, evolution
from .provedores.base import (
    ErroWhatsApp, ErroWhatsAppDefinitivo, ErroWhatsAppIncerto, IdMensagemEnviada, ProvedorWhatsApp,
)


LIMITE_LEGENDA_FOTO_WHATSAPP = 2048
_PROVEDORES = {"bridge": bridge.PonteLocal, "evolution": evolution.Evolution}


def nome_provedor():
    return os.environ.get("ACHADINHOS_WHATSAPP_PROVEDOR", "bridge").strip().lower()


def identidade_provedor():
    """Não persistir URL, credencial, número ou nome da instância na fila."""
    nome = nome_provedor()
    if nome == "bridge":
        origem = os.environ.get(bridge.VARIAVEL_WHATSAPP_URL, "").strip().rstrip("/")
        if not origem or origem in {bridge.URL_WHATSAPP_PADRAO, "http://localhost:3001"}:
            return ""
    else:
        origem = f"{nome}/{evolution.endpoint()}/{evolution.instancia()}/{evolution.numero_remetente()}"
    return sha256(origem.encode()).hexdigest()


def verificar_configuracao():
    provedor()


def provedor(*, base_url=None, token=None, cliente_http=None) -> ProvedorWhatsApp:
    if nome_provedor() == "desativado":
        raise ErroWhatsAppDefinitivo("WhatsApp desativado nesta instalação.")
    classe = _PROVEDORES.get(nome_provedor())
    if classe is None:
        raise ErroWhatsAppDefinitivo("Use bridge ou evolution em ACHADINHOS_WHATSAPP_PROVEDOR.")
    return classe(base_url=base_url, token=token, cliente_http=cliente_http)


def garantir_bridge_whatsapp_local(*, base_url=None, aguardar_segundos=8.0):
    if nome_provedor() != "bridge":
        return False
    return bridge.garantir_bridge_whatsapp_local(base_url=base_url, aguardar_segundos=aguardar_segundos)


def obter_status_whatsapp(*, timeout=4, **opcoes):
    try:
        status = provedor(**opcoes).status(timeout)
    except ErroWhatsApp as exc:
        status = {
            "bridge_online": False, "connected": False, "state": "offline", "me": None,
            "qr_data_url": "", "last_error": str(exc),
        }
    status["provedor"] = nome_provedor()
    return status


def iniciar_conexao_whatsapp(**opcoes):
    return provedor(**opcoes).conectar()


def desconectar_whatsapp(**opcoes):
    return provedor(**opcoes).desconectar()


def listar_grupos_whatsapp(**opcoes):
    return provedor(**opcoes).grupos()


def _enviar(jid, texto, foto, timeout, opcoes):
    destino = (jid or "").strip()
    corpo = (texto or "").strip()
    if not destino or not corpo:
        raise ErroWhatsAppDefinitivo("Informe o grupo e a mensagem para o WhatsApp.")
    if foto is not None and (not foto or len(corpo) > LIMITE_LEGENDA_FOTO_WHATSAPP):
        raise ErroWhatsAppDefinitivo("Confira a foto e o tamanho da legenda no WhatsApp.")
    identificador = provedor(**opcoes).enviar(destino, corpo, foto, timeout)
    if not isinstance(identificador, str) or not identificador.strip() or len(identificador) > 160:
        raise ErroWhatsAppIncerto("Confirmação sem ID válido. Confira o grupo antes de reenviar.")
    modo = getattr(identificador, "modo_entrega", "")
    limpo = identificador.strip()
    return IdMensagemEnviada(limpo, modo) if modo else limpo


def enviar_mensagem_whatsapp(*, jid, texto, timeout=18, **opcoes):
    return _enviar(jid, texto, None, timeout, opcoes)


def enviar_foto_whatsapp(*, jid, foto_bytes, legenda, timeout=22, **opcoes):
    if not foto_bytes:
        raise ErroWhatsAppDefinitivo("Informe a imagem da oferta.")
    return _enviar(jid, legenda, foto_bytes, timeout, opcoes)


def editar_mensagem_whatsapp(*, jid, message_id, texto, timeout=10, **opcoes):
    destino = (jid or "").strip()
    ident = (message_id or "").strip()
    if not destino or not ident or not texto.strip():
        raise ErroWhatsAppDefinitivo("Grupo, ID e texto são obrigatórios para editar no WhatsApp.")
    provedor(**opcoes).editar(destino, ident, texto, timeout)
