FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra browser --no-install-project

RUN patchright install --with-deps chromium && patchright install-deps firefox && python -m camoufox fetch

COPY src ./src
COPY migrations ./migrations
COPY alembic.ini ./
COPY config ./config
COPY data ./data
RUN uv sync --frozen --no-dev --extra browser

EXPOSE 8000
CMD ["picklens-api"]
