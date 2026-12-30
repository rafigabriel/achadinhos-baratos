"""Transporte de ofertas e testes. Não aprova, agenda ou modifica a fila."""
from django.core.exceptions import ValidationError

from .apresentacao import ErroMidiaOferta, baixar_e_preparar_foto_oferta
from .models import TipoCanal
from .telegram import (
    LIMITE_LEGENDA_FOTO_TELEGRAM, ErroTelegramDefinitivo, enviar_foto_telegram, enviar_mensagem_telegram,
)
from .whatsapp import (
    LIMITE_LEGENDA_FOTO_WHATSAPP, ErroWhatsAppDefinitivo, enviar_foto_whatsapp, enviar_mensagem_whatsapp,
    listar_grupos_whatsapp,
)


class ResultadoEntrega(tuple):
    """Compatível com (message_id, saiu_com_foto), preservando modo_entrega."""

    def __new__(cls, message_id, saiu_com_foto: bool, modo_entrega: str = ""):
        inst = super().__new__(cls, (message_id, bool(saiu_com_foto)))
        inst.message_id = message_id
        inst.saiu_com_foto = bool(saiu_com_foto)
        inst.modo_entrega = modo_entrega
        return inst


def resolver_modo_entrega(resultado, *, saiu_com_foto: bool) -> str:
    modo = getattr(resultado, "modo_entrega", "")
    if modo in {"cartao", "foto", "texto", "manual"}:
        return modo
    return "foto" if saiu_com_foto else "texto"


def enviar_teste(tipo, destino, texto):
    if tipo == TipoCanal.TELEGRAM:
        return enviar_mensagem_telegram(chat_id=destino, texto=texto)
    if tipo == TipoCanal.WHATSAPP:
        if not any(g.get("jid") == destino and g.get("pode_publicar") is True for g in listar_grupos_whatsapp()):
            raise ErroWhatsAppDefinitivo("Escolha um grupo disponível com permissão de envio.")
        return enviar_mensagem_whatsapp(jid=destino, texto=texto)
    raise ValidationError("Escolha um grupo de WhatsApp ou Telegram.")


def despachar_oferta(*, tipo, destino, texto, imagem_url, enviar_foto, token_telegram=None,
                     cliente_http=None, cliente_imagem=None):
    parametros = dict(texto=texto, imagem_url=imagem_url, enviar_foto=enviar_foto,
                      cliente_http=cliente_http, cliente_imagem=cliente_imagem)
    if tipo == TipoCanal.WHATSAPP:
        return despachar_midia_ou_texto_whatsapp(jid=destino, **parametros)
    if tipo == TipoCanal.TELEGRAM:
        return despachar_midia_ou_texto_telegram(chat_id=destino, token=token_telegram, **parametros)
    raise ValidationError("Este canal não possui transporte automático.")


def despachar_midia_ou_texto_telegram(
    *,
    chat_id: str,
    texto: str,
    imagem_url: str,
    enviar_foto: bool,
    token: str,
    cliente_http=None,
    cliente_imagem=None,
) -> tuple[str, bool]:
    """Envia a foto do produto via sendPhoto quando elegível; faz fallback automático para sendMessage se a mídia falhar."""
    url_img = (imagem_url or "").strip()
    if enviar_foto and url_img and len(texto) <= LIMITE_LEGENDA_FOTO_TELEGRAM:
        foto_pronta: bytes | None = None
        try:
            foto_pronta = baixar_e_preparar_foto_oferta(
                url_img,
                cliente_http=cliente_imagem,
            )
        except ErroMidiaOferta:
            foto_pronta = None

        if foto_pronta:
            try:
                msg_id = enviar_foto_telegram(
                    chat_id=chat_id,
                    foto_bytes=foto_pronta,
                    legenda=texto,
                    token=token,
                    cliente_http=cliente_http,
                )
                return ResultadoEntrega(msg_id, True, "foto")
            except ErroTelegramDefinitivo as exc:
                # Se a recusa for específica da imagem, entrega texto; se for chat/token inválido, propaga o erro real.
                texto_erro = str(exc).lower()
                if any(
                    termo in texto_erro
                    for termo in ("photo", "image", "media", "caption", "send_photos")
                ):
                    pass
                else:
                    raise

    msg_id = enviar_mensagem_telegram(
        chat_id=chat_id,
        texto=texto,
        token=token,
        cliente_http=cliente_http,
    )
    return ResultadoEntrega(msg_id, False, "texto")


def despachar_midia_ou_texto_whatsapp(
    *,
    jid: str,
    texto: str,
    imagem_url: str,
    enviar_foto: bool,
    base_url: str | None = None,
    token: str | None = None,
    cliente_http=None,
    cliente_imagem=None,
) -> tuple[str, bool]:
    """Envia foto do produto com legenda no WhatsApp; cai para texto se download/imagem falhar."""
    url_img = (imagem_url or "").strip()
    if enviar_foto and url_img and len(texto) <= LIMITE_LEGENDA_FOTO_WHATSAPP:
        foto_pronta: bytes | None = None
        try:
            foto_pronta = baixar_e_preparar_foto_oferta(
                url_img,
                cliente_http=cliente_imagem,
            )
        except ErroMidiaOferta:
            foto_pronta = None

        if foto_pronta:
            try:
                msg_id = enviar_foto_whatsapp(
                    jid=jid,
                    foto_bytes=foto_pronta,
                    legenda=texto,
                    base_url=base_url,
                    token=token,
                    cliente_http=cliente_http,
                )
                modo = getattr(msg_id, "modo_entrega", "") or "foto"
                return ResultadoEntrega(msg_id, True, modo)
            except ErroWhatsAppDefinitivo as exc:
                texto_erro = str(exc).lower()
                if any(termo in texto_erro for termo in ("imagem", "image", "media", "legenda", "caption")):
                    pass
                else:
                    raise

    msg_id = enviar_mensagem_whatsapp(
        jid=jid,
        texto=texto,
        base_url=base_url,
        token=token,
        cliente_http=cliente_http,
    )
    return ResultadoEntrega(msg_id, False, "texto")
