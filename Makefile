SHELL := /bin/bash
UV ?= uv
TEST_DATABASE_URL ?= postgresql+asyncpg://pds:pds@localhost:$${PICKLENS_PG_PORT:-55432}/pds_test
TEST_REDIS_URL ?= redis://localhost:$${PICKLENS_REDIS_PORT:-56379}/15
BUDGET_USD ?= 2

.PHONY: up down logs install test live eval eval-live golden lint fmt migrate test-deps sitemaps mcp

install:
	$(UV) sync --extra browser
	$(UV) run patchright install chromium

up:
	docker compose up -d --build
	@echo "API: http://localhost:$${PICKLENS_API_PORT:-8000}  review UI: http://localhost:$${PICKLENS_API_PORT:-8000}/review"

down:
	docker compose down

logs:
	docker compose logs -f api worker

migrate:
	$(UV) run alembic upgrade head

test-deps:
	@if [ -z "$$CI" ]; then docker compose up -d --wait postgres redis >/dev/null; fi

test: test-deps
	TEST_DATABASE_URL=$(TEST_DATABASE_URL) TEST_REDIS_URL=$(TEST_REDIS_URL) $(UV) run pytest -q

live:
	$(UV) run pytest -q -m live -o addopts=""

eval:
	$(UV) run picklens-eval --mode replay

golden:
	$(UV) run picklens-golden

eval-live:
	$(UV) run picklens-eval --mode live --budget-usd $(BUDGET_USD)

lint:
	$(UV) run ruff check src tests migrations scripts
	$(UV) run ruff format --check src tests migrations scripts
	$(UV) run mypy

fmt:
	$(UV) run ruff check --fix src tests migrations scripts
	$(UV) run ruff format src tests migrations scripts

sitemaps:
	$(UV) run picklens-sitemaps

mcp:
	$(UV) run picklens-mcp
