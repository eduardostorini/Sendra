#!/bin/sh
set -e
python -m app.bootstrap
flask --app wsgi:app db upgrade
exec "$@"
