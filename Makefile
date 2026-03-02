.PHONY: help setup-env install openhands-up openhands-down dataset-compare

DATASET ?= ./examples/TICKETS_DATASET.md
RESULTS ?= ./artifacts/RESULTS.csv
SNAPSHOT_DIR ?= ./artifacts

help:
	@echo "Available targets:"
	@echo "  make setup-env                # Create .env from .env.example if missing"
	@echo "  make install                  # pip install -e ."
	@echo "  make openhands-up             # Start OpenHands UI (docker)"
	@echo "  make openhands-down           # Stop OpenHands UI (docker)"
	@echo "  make dataset-compare W=... T=... # Compare smart-router vs baseline for a ticket"

setup-env:
	@if [ ! -f .env ]; then cp .env.example .env; echo ".env created from .env.example"; else echo ".env already exists"; fi

install:
	pip install -e .

openhands-up: setup-env
	docker compose -f ./docker/openhands-docker-compose.yaml --env-file ./.env up -d

openhands-down:
	docker compose -f ./docker/openhands-docker-compose.yaml --env-file ./.env down

dataset-compare:
	@if [ -z "$(W)" ] || [ -z "$(T)" ]; then \
		echo "Usage: make dataset-compare W=/abs/path/to/repo T=T-003"; \
		exit 1; \
	fi
	@mkdir -p "$(SNAPSHOT_DIR)"
	@python3 -m openhands_e2e_runner.cli dataset-compare \
		--workspace "$(W)" \
		--dataset "$(DATASET)" \
		--ticket "$(T)" \
		--smart-model "litellm_proxy/smart-router" \
		--results-csv "$(RESULTS)" \
		--snapshot-dir "$(SNAPSHOT_DIR)"

