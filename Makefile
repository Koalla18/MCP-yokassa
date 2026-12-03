SHELL := /bin/bash
COMPOSE := docker compose
COMPOSE_DEV := docker compose -f compose.yaml -f compose.dev.yaml
PYTHON := $(shell if [ -x .venv/bin/python ]; then echo .venv/bin/python; else echo python3; fi)
RUFF := $(shell if [ -x .venv/bin/ruff ]; then echo .venv/bin/ruff; else echo ruff; fi)

.PHONY: help up down dev build restart logs status migrate migration seed cli \
        test test-unit test-backend test-frontend test-integration lint format reset-volumes

help: ## Show available targets
	@awk 'BEGIN {FS = ":.*##"; printf "PaymentOps Autopilot — Make targets:\n\n"} /^[a-zA-Z0-9_-]+:.*?##/ { printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

up: ## Start production-like Docker Compose stack (PostgreSQL + migrate + backend + frontend + Caddy)
	$(COMPOSE) up -d --build

down: ## Stop Docker Compose stack (preserves PostgreSQL & Caddy volumes)
	$(COMPOSE) down

dev: ## Start development Docker Compose stack (reload + Vite HMR + localhost PostgreSQL port)
	$(COMPOSE_DEV) up --build

build: ## Build backend and frontend Docker images
	$(COMPOSE) build

restart: ## Restart running services
	$(COMPOSE) restart

logs: ## Tail logs from all Compose services
	$(COMPOSE) logs -f --tail=100

status: ## Show Compose service status and health
	$(COMPOSE) ps

migrate: ## Run Alembic database migrations inside Docker Compose
	$(COMPOSE) run --rm --no-deps migrate python -m backend.app.presentation.cli migrate

migration: ## Create a new Alembic revision locally (usage: make migration MSG="add_column")
	@test -n "$(MSG)" || (echo "Usage: make migration MSG=\"short_description\"" && exit 1)
	$(PYTHON) -m alembic revision --autogenerate -m "$(MSG)"

seed: ## Seed/verify default workspace profiles inside Docker Compose
	$(COMPOSE) run --rm --no-deps migrate python -m backend.app.presentation.cli seed

cli: ## Run headless CLI inside backend container (usage: make cli ARGS="overview --profile studio")
	$(COMPOSE) exec backend python -m backend.app.presentation.cli $(ARGS)

lint: ## Run Ruff lint checks across backend, scripts, and evaluations
	$(RUFF) check backend/ scripts/ evaluations/

format: ## Format Python code with Ruff
	$(RUFF) format backend/ scripts/ evaluations/

test-unit: ## Run fast unit, architecture, agent, and pure-port Application tests (no PostgreSQL required)
	$(PYTHON) -m pytest -q -m "not postgres" backend/tests

test-backend: ## Run full backend test suite including PostgreSQL integration tests (requires TEST_DATABASE_URL and a test role with CREATEDB)
	$(PYTHON) -m pytest -q backend/tests

test-frontend: ## Run frontend tests and production TypeScript+Vite build check
	npm --prefix frontend test
	npm --prefix frontend run build

test-integration: ## Run open regression K1-K10 and full PostgreSQL backend integration tests
	$(PYTHON) -m pytest -q -m "postgres" backend/tests
	$(PYTHON) -m evaluations.open_regression --seed 42

test: ## Run lint, unit tests, backend tests, frontend tests, and open regression
	$(MAKE) lint
	$(MAKE) test-backend
	$(MAKE) test-frontend
	$(PYTHON) -m evaluations.open_regression --seed 42

reset-volumes: ## DANGEROUS: stop stack and permanently destroy postgres_data, caddy_data, caddy_config volumes
	@echo "WARNING: This permanently deletes local PostgreSQL and Caddy Docker volumes!"
	@test "$(CONFIRM)" = "YES" || (echo "Re-run with CONFIRM=YES to proceed: make reset-volumes CONFIRM=YES" && exit 1)
	$(COMPOSE) down -v
