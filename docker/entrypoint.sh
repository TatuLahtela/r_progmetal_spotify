#!/bin/bash
set -e

echo "DB_HOST=${DB_HOST} DB_PORT=${DB_PORT:-5432} DB_USER=${DB_USER}"
echo "Waiting for database..."

RETRIES=0
until pg_isready -h "$DB_HOST" -p "${DB_PORT:-5432}" -U "$DB_USER"; do
    RETRIES=$((RETRIES + 1))
    if [ "$RETRIES" -ge 30 ]; then
        echo "Database not reachable after 30 seconds, giving up."
        exit 1
    fi
    sleep 1
done

echo "Database is ready."

echo "Running migrations..."
python manage.py migrate --noinput

echo "Starting server..."
exec python manage.py runserver 0.0.0.0:8000
