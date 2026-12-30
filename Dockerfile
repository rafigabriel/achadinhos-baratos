FROM python:3.13-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 ACHADINHOS_IGNORAR_ENV=1
WORKDIR /app
COPY requirements.txt requirements-prod.txt ./
RUN pip install --no-cache-dir -r requirements-prod.txt && useradd -r -u 10001 -d /app hub
COPY manage.py ./
COPY achadinhos/ achadinhos/
COPY catalogo/ catalogo/
RUN python manage.py collectstatic --noinput --verbosity 0
ENV ACHADINHOS_AMBIENTE=producao
USER hub
EXPOSE 8000
CMD ["gunicorn", "achadinhos.wsgi:application", "--bind=0.0.0.0:8000", "--workers=2", "--threads=3", "--timeout=120", "--graceful-timeout=45", "--worker-tmp-dir=/tmp"]
