# crypto-trading-bot — Claude Opus implementation.
# Single image used for the `migrate` (one-shot) and `dashboard` services.
# Runs as a non-root user; binds to 0.0.0.0 INSIDE the container only — the host
# port is bound to 127.0.0.1 by docker-compose (never expose raw ports publicly).
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install the package (pulls fastapi/uvicorn/sqlalchemy/alembic/psycopg/...).
COPY pyproject.toml README.md alembic.ini ./
COPY src ./src
COPY migrations ./migrations
COPY scripts ./scripts
RUN pip install . \
    && adduser --disabled-password --uid 10001 appuser \
    && chown -R appuser /app
USER appuser

# Dashboard/API port (host binds this to 127.0.0.1 only via compose).
EXPOSE 8503

# Default: serve the dashboard/API. The `migrate` service overrides this command.
CMD ["python", "scripts/run_dashboard.py", "--host", "0.0.0.0", "--port", "8503"]
