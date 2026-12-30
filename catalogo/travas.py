"""Travas de sessão entre processos diferentes do mesmo banco PostgreSQL."""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256

from django.core.exceptions import ValidationError
from django.db import connection


_sessao_motor = ContextVar("sessao_motor", default=None)


def verificar_trava_motor():
    """Uma conexão de trabalho recuperada não recupera a trava da sessão dedicada."""
    sessao = _sessao_motor.get()
    if sessao is not None and not sessao.is_usable():
        raise ValidationError("O motor perdeu a conexão de exclusividade. Reinicie o serviço.")


@contextmanager
def trava_postgres(recurso, aviso):
    # A sessão dedicada evita a reentrada de pg_try_advisory_lock na conexão do Django.
    # Fechá-la libera a trava mesmo em falhas. Não mantemos transação aberta durante HTTP.
    chave = int.from_bytes(sha256(recurso.encode()).digest()[:8], "big", signed=True)
    sessao = connection.copy()
    try:
        with sessao.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s)", [chave])
            if not cursor.fetchone()[0]:
                raise ValidationError(aviso)
        token = _sessao_motor.set(sessao) if recurso == "motor" else None
        try:
            yield
        finally:
            if token is not None:
                _sessao_motor.reset(token)
    finally:
        sessao.close()
