#!/bin/sh
# Os segredos devem vir apenas do arquivo privado selecionado.
set -eu
cd "$(dirname "$0")/.."
if [ "$#" -lt 2 ]; then
  echo 'Uso: sh deploy/hub.sh cliente comando-do-compose ...' >&2
  exit 1
fi
cliente=$1
shift
case "$cliente" in
  ""|*[!a-z0-9]*) echo "Cliente inválido" >&2; exit 1 ;;
esac
arquivo="clientes/$cliente.env"
if ! grep -qx "ACHADINHOS_CLIENTE=$cliente" "$arquivo"; then
  echo "Identificador incompatível com o arquivo de configuração" >&2
  exit 1
fi
unset COMPOSE_FILE COMPOSE_PROJECT_NAME COMPOSE_ENV_FILES PORTA_HUB PGPASSWORD POSTGRES_PASSWORD
for nome in $(env | sed -n 's/^\(ACHADINHOS_[A-Z0-9_]*\)=.*/\1/p'); do unset "$nome"; done
exec docker compose --env-file "$arquivo" --project-name "achadinhos-$cliente" -f compose.yaml "$@"
