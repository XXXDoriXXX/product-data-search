FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra browser --no-install-project

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        tesseract-ocr tesseract-ocr-ukr tesseract-ocr-pol tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/*

RUN patchright install-deps chromium firefox && useradd --create-home pds

USER pds
RUN patchright install chromium \
    && python -m camoufox fetch official/156.0.1-beta.36 \
    && python -c "from camoufox.pkgman import launch_path; print(launch_path())"
USER root

COPY README.md ./
COPY src ./src
COPY migrations ./migrations
COPY alembic.ini ./
COPY config ./config
COPY data ./data
RUN uv sync --frozen --no-dev --extra browser

USER pds
EXPOSE 8000
CMD ["pds-api"]
