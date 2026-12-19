#!/usr/bin/env sh
set -eu

echo "[entrypoint] Running database migrations..."
alembic upgrade head

echo "[entrypoint] Running idempotent corpus index / deploy bootstrap..."
python -m scripts.bootstrap_deploy

PORT="${PORT:-8000}"
echo "[entrypoint] Starting Uvicorn (1 worker) on 0.0.0.0:${PORT}..."
exec uvicorn groww_ops.api.main:app --host 0.0.0.0 --port "${PORT}" --workers 1 --limit-concurrency 32
