# Production-ready Cloud Run container for PoC Auto-Remediation Agent (Sentry -> GitHub)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    POETRY_VERSION=2.4.1 \
    POETRY_VIRTUALENVS_CREATE=false \
    POETRY_NO_INTERACTION=1 \
    PORT=8080

WORKDIR /app

# Install Poetry
RUN pip install --no-cache-dir "poetry==${POETRY_VERSION}"

# Copy dependency descriptors first for Docker layer caching
COPY pyproject.toml poetry.lock README.md ./

# Install runtime dependencies only (omit dev tools like pytest/ruff in production image)
RUN poetry install --only main --no-root --no-ansi

# Copy application source and canonical fixtures
COPY src ./src
COPY fixtures ./fixtures

# Install local workspace packages (`dummy_app` and `remediation_agent`)
RUN poetry install --only main --no-ansi

# Run as a non-root user with write access to /app/fixtures
RUN useradd --create-home --shell /bin/bash appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8080

CMD ["sh", "-c", "uvicorn dummy_app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
