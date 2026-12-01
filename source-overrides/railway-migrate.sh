#!/bin/sh
set -eu
export DATABASE_URL="${DATABASE_URL_UNPOOLED:?Missing unpooled database URL}"
python manage.py migrate --noinput
# Optional one-off import passed privately via Railway variables; never blocks the deploy.
python manage.py import_pending_platform_orders || echo "Impor tertunda: perintah gagal, deploy tetap dilanjutkan."
