.DEFAULT_GOAL := help
ENVACT				:= $(shell zsh -c "poetry env activate")
ENVDIR				:= $(shell zsh -c "dirname $(ENVACT) | tail -1")
PYTHON        := $(ENVDIR)/python
PIP           := $(ENVDIR)/pip
POETRY        := poetry
RUFF          := $(ENVDIR)/ruff
MYPY          := $(ENVDIR)/mypy
PYTEST        := $(ENVDIR)/pytest
UVICORN       := $(ENVDIR)/uvicorn

SRC_DIR       := src
TEST_DIR      := tests
DIST_DIR      := dist

# ── Colours ──────────────────────────────────────────────────────────────────
BOLD  := \033[1m
RESET := \033[0m
GREEN := \033[32m
CYAN  := \033[36m

.PHONY: help
help: ## Show this help message
	@echo ""
	@echo "  $(BOLD)PodWrangler$(RESET) — available targets"
	@echo ""
	@awk 'BEGIN {FS = ":.*##"} /^[a-zA-Z_-]+:.*##/ { printf "  $(CYAN)%-20s$(RESET) %s\n", $$1, $$2 }' $(MAKEFILE_LIST)
	@echo ""

# ── Environment ──────────────────────────────────────────────────────────────
.PHONY: venv
venv: ## Create virtual environment
	python3 -m venv .venv
	$(PIP) install --upgrade pip

.PHONY: install
install: ## Install all runtime + dev dependencies via Poetry
	$(POETRY) install --with dev

.PHONY: install-pip
install-pip: ## Install dependencies directly with pip (no Poetry)
	$(PIP) install -e ".[dev]"

# ── Code Quality ─────────────────────────────────────────────────────────────
.PHONY: lint
lint: ## Run ruff linter
	$(RUFF) check $(SRC_DIR)

.PHONY: format
format: ## Auto-format code with ruff
	$(RUFF) format $(SRC_DIR)

.PHONY: format-check
format-check: ## Check formatting without making changes
	$(RUFF) format --check $(SRC_DIR)

.PHONY: typecheck
typecheck: ## Run mypy type checker
	$(MYPY) $(SRC_DIR)

.PHONY: check
check: lint format-check typecheck ## Run all code quality checks

# ── Tests ─────────────────────────────────────────────────────────────────────
.PHONY: test
test: ## Run test suite
	PYTHONPATH=$(SRC_DIR) $(PYTEST) $(TEST_DIR) -v

.PHONY: test-cov
test-cov: ## Run tests with coverage report
	PYTHONPATH=$(SRC_DIR) $(PYTEST) $(TEST_DIR) -v \
		--cov=$(SRC_DIR) \
		--cov-report=term-missing \
		--cov-report=html:htmlcov

.PHONY: test-fast
test-fast: ## Run tests, stop on first failure
	PYTHONPATH=$(SRC_DIR) $(PYTEST) $(TEST_DIR) -x -q

# ── Run ───────────────────────────────────────────────────────────────────────
.PHONY: serve
serve: ## Start the API server (SQLite, dev mode)
	PYTHONPATH=$(SRC_DIR) $(UVICORN) api.main:app \
		--host 0.0.0.0 --port 8080 --reload

.PHONY: serve-prod
serve-prod: ## Start the API server (production, no reload)
	PYTHONPATH=$(SRC_DIR) $(UVICORN) api.main:app \
		--host 0.0.0.0 --port 8080 --workers 4

.PHONY: cli
cli: ## Run the CLI (pass ARGS="pod list" etc.)
	PYTHONPATH=$(SRC_DIR) $(PYTHON) -m cli.main $(ARGS)

# ── Build & Publish ───────────────────────────────────────────────────────────
.PHONY: build
build: clean ## Build source distribution and wheel
	$(POETRY) build
	@echo "$(GREEN)Build artifacts in $(DIST_DIR)/$(RESET)"

.PHONY: publish-test
publish-test: build ## Publish to TestPyPI
	$(POETRY) publish --repository testpypi

.PHONY: publish
publish: build ## Publish to PyPI (requires PYPI_TOKEN env var or configured credentials)
	$(POETRY) publish

# ── Docker ────────────────────────────────────────────────────────────────────
.PHONY: docker-build
docker-build: ## Build Docker image
	docker build -t podwrangler:latest .

.PHONY: docker-run
docker-run: ## Run API in Docker (SQLite)
	docker compose up

.PHONY: docker-run-pg
docker-run-pg: ## Run API in Docker with PostgreSQL
	docker compose -f docker-compose.postgres.yml up

.PHONY: docker-down
docker-down: ## Stop and remove Docker containers
	docker compose down
	docker compose -f docker-compose.postgres.yml down 2>/dev/null || true

# ── Database ──────────────────────────────────────────────────────────────────
.PHONY: db-init
db-init: ## Initialise the database (create tables)
	PYTHONPATH=$(SRC_DIR) $(PYTHON) -c \
		"import asyncio; from api.db.base import init_engine, Base; from api.db.models import *; \
		from api.config import get_settings; e = init_engine(get_settings().database_url); \
		async def _init(): async with e.begin() as c: await c.run_sync(Base.metadata.create_all); \
		asyncio.run(_init()); print('DB initialised')"

# ── Housekeeping ──────────────────────────────────────────────────────────────
.PHONY: clean
clean: ## Remove build artefacts and caches
	rm -rf $(DIST_DIR) build *.egg-info src/*.egg-info
	find . -type d -name __pycache__ -not -path './.venv/*' -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name "*.pyc"     -not -path './.venv/*' -delete 2>/dev/null || true
	find . -type d -name ".mypy_cache" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name ".ruff_cache"  -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name "htmlcov"      -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name ".coverage"    -delete 2>/dev/null || true
	@echo "$(GREEN)Clean!$(RESET)"

.PHONY: clean-venv
clean-venv: clean ## Remove virtual environment as well
	rm -rf .venv

.PHONY: all
all: install check test build ## Install, check, test, and build
