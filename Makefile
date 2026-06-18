# crypto-trading-bot (Opus) — convenience targets.
# Deployment targets wrap docker compose with --env-file .env.opus.
ENV_FILE ?= .env.opus
COMPOSE  := docker compose --env-file $(ENV_FILE)

.PHONY: help test lint typecheck check build up down ps logs migrate health backup restore gate-a tools

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

# --- local dev ---------------------------------------------------------------
test:       ## run the test suite
	pytest
lint:       ## ruff lint
	ruff check .
typecheck:  ## mypy
	mypy src
check: lint typecheck test  ## lint + types + tests

# --- VPS deployment (docker compose) -----------------------------------------
build:      ## build images
	$(COMPOSE) build
up:         ## start the stack (migrate runs first, then dashboard)
	$(COMPOSE) up -d --build
down:       ## stop and remove containers (keeps the pgdata volume)
	$(COMPOSE) down
ps:         ## list services + health
	$(COMPOSE) ps
logs:       ## follow logs (all services)
	$(COMPOSE) logs -f
migrate:    ## run database migrations to head
	$(COMPOSE) run --rm migrate

# --- run scripts IN docker (no local Postgres needed) ------------------------
gate-a:     ## Gate A in docker: make gate-a ARGS="--timeframe 15m --csv-file data/ETHUSDT_15m_linear.csv"
	$(COMPOSE) --profile tools build tools
	$(COMPOSE) --profile tools run --rm tools python scripts/run_gate_a.py $(ARGS)
tools:      ## run any project script in docker: make tools ARGS="scripts/run_gate_a.py --help"
	$(COMPOSE) --profile tools build tools
	$(COMPOSE) --profile tools run --rm tools python $(ARGS)
health:     ## curl the local (localhost-only) health endpoint
	curl -fsS http://127.0.0.1:8503/health && echo
backup:     ## dump the database to backups/
	./scripts/backup_db.sh
restore:    ## restore from a backup: make restore FILE=backups/<file>.sql.gz
	./scripts/restore_db.sh $(FILE)
