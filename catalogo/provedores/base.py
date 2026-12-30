"""Contrato do WhatsApp. Dados de sessão e formatos HTTP ficam nos adaptadores."""
from abc import ABC, abstractmethod
from urllib.request import HTTPRedirectHandler, build_opener


class IdMensagemEnviada(str):
    """Identificador externo de mensagem que preserva o modo efetivo de entrega."""

    def __new__(cls, valor: str, modo_entrega: str = ""):
        inst = super().__new__(cls, valor)
        inst.modo_entrega = modo_entrega
        return inst


class ErroWhatsApp(RuntimeError):
    """Falha operacional no provedor selecionado."""


class ErroWhatsAppDefinitivo(ErroWhatsApp):
    """A mensagem não saiu ou o provedor recusou a operação."""


class ErroWhatsAppIncerto(ErroWhatsApp):
    """Pode ter ocorrido entrega. Não repetir sem conciliação."""


class _SemRedirecionar(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A credencial deve permanecer no servidor configurado.
        return None


def abrir_http(req, timeout):
    return build_opener(_SemRedirecionar).open(req, timeout=timeout)


class ProvedorWhatsApp(ABC):
    def __init__(self, *, base_url=None, token=None, cliente_http=None):
        self.base_url = base_url
        self.token = token
        self.cliente_http = cliente_http

    @abstractmethod
    def status(self, timeout: float) -> dict: ...

    @abstractmethod
    def conectar(self) -> dict: ...

    @abstractmethod
    def desconectar(self) -> dict: ...

    @abstractmethod
    def grupos(self) -> list[dict]: ...

    @abstractmethod
    def enviar(self, jid: str, texto: str, foto: bytes | None, timeout: float) -> str: ...

    @abstractmethod
    def editar(self, jid: str, message_id: str, texto: str, timeout: float) -> None: ...
