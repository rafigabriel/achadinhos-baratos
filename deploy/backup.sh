#!/bin/sh
set -eu
umask 077
backup() {
    arquivo="/backups/$PGDATABASE-$(date -u +%Y%m%dT%H%M%SZ).dump"
    pg_dump --no-owner --no-acl --format=custom --file="$arquivo.tmp"
    pg_restore --list "$arquivo.tmp" >/dev/null
    mv "$arquivo.tmp" "$arquivo"
    touch /backups/ultimo-sucesso
    find /backups -type f -name "$PGDATABASE-*.dump" -mtime +6 -delete
    echo "Backup concluído em $(date -u)"
}
if [ "${1:-}" = "agora" ]; then
    backup
    exit
fi
while true; do
    backup
    sleep 86400
done
