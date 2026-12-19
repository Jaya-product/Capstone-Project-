FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MALLOC_ARENA_MAX=2 \
    WEB_CONCURRENCY=1

WORKDIR /app

# Install runtime dependencies
COPY pyproject.toml alembic.ini ./
COPY src ./src
COPY scripts ./scripts
COPY data ./data
COPY deploy ./deploy

RUN pip install --upgrade pip \
    && pip install . \
    && chmod +x /app/deploy/entrypoint.sh

# Run as non-root user
RUN useradd --create-home --shell /bin/bash appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

CMD ["/app/deploy/entrypoint.sh"]
