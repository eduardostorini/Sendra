#!/bin/sh
set -e
flask --app wsgi:app db upgrade
exec "$@"

