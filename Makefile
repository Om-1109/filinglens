.DEFAULT_GOAL := help
.PHONY: help install lint format typecheck test test-slow check db-up db-down

help: ## Show available targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

install: ## Install exact locked dependencies into .venv
	uv sync --locked

lint: ## Ruff lint + format check (no changes)
	uv run ruff check .
	uv run ruff format --check .

format: ## Auto-format and apply safe lint fixes
	uv run ruff format .
	uv run ruff check --fix .

typecheck: ## mypy --strict over src and tests
	uv run mypy

test: ## Fast tests (everything except slow)
	uv run pytest -m "not slow"

test-slow: ## Slow tests: real docling + bge model
	uv run pytest -m slow

check: lint typecheck test ## What CI runs

db-up: ## Start local Postgres + pgvector and wait until healthy
	docker compose up -d --wait

db-down: ## Stop local Postgres (data volume is kept)
	docker compose down
