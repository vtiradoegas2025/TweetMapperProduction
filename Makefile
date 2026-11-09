# TweetMapper maintainer shortcuts.
COMPOSE := docker compose --env-file .env -f docker/docker-compose.yml

PYTHON ?= python3
SETUP_CONFIG ?= .tweetmapper/settings.json

.PHONY: help setup verify test test-backend test-frontend test-ops test-docker typecheck up down logs build clean require-setup storage-backup storage-verify

help:
	@echo "Targets:"
	@echo "  make setup           - interactive local or AWS setup"
	@echo "  make test            - backend + frontend tests"
	@echo "  make verify          - all tests, TypeScript, and safe operation checks"
	@echo "  make test-ops        - safe storage/Compose/release regressions"
	@echo "  make test-docker     - build and exercise isolated Docker runtime/network checks"
	@echo "  make test-backend    - pytest"
	@echo "  make test-frontend   - jest (CI mode)"
	@echo "  make typecheck       - tsc --noEmit"
	@echo "  make up / down       - safely start / stop the saved installation"
	@echo "  make logs            - tail the saved installation's logs"
	@echo "  make build           - build images without changing running services"
	@echo "  make clean           - stop containers without deleting project data"
	@echo "  SETUP_CONFIG=FILE    - use another installation's saved settings.json"
	@echo "  make storage-backup  - quiesce and verify a full /data volume backup"
	@echo "  make storage-verify BACKUP=/path/file.tar.gz"

setup:
	$(PYTHON) setup.py

test: test-backend test-frontend

verify: test typecheck test-ops

test-backend:
	TWITTERAPIIO_KEY=dummy FLASK_SECRET_KEY=dev-makefile-secret $(PYTHON) -m pytest tests/ -q

test-frontend:
	cd frontend_ui/react-ui && CI=true npm test -- --watchAll=false --runInBand

test-ops:
	$(PYTHON) -m unittest scripts.test_operations -v

test-docker: build
	$(PYTHON) scripts/verify_docker_runtime.py

typecheck:
	cd frontend_ui/react-ui && npx tsc --noEmit

require-setup:
	@test -f "$(SETUP_CONFIG)" || (echo "Saved setup settings not found: $(SETUP_CONFIG). Run make setup, or set SETUP_CONFIG=/path/to/settings.json." >&2; exit 2)

up: require-setup
	$(PYTHON) setup.py --config "$(SETUP_CONFIG)" --action start --yes --no-banner

down: require-setup
	$(PYTHON) setup.py --config "$(SETUP_CONFIG)" --action stop --yes --no-banner

logs: require-setup
	$(PYTHON) setup.py --config "$(SETUP_CONFIG)" --action logs --yes --no-banner

build:
	$(COMPOSE) build

clean: require-setup
	$(PYTHON) setup.py --config "$(SETUP_CONFIG)" --action stop --yes --no-banner

storage-backup:
	scripts/tweetmapper-storage.sh backup

storage-verify:
	@test -n "$(BACKUP)" || (echo "BACKUP=/path/to/tweetmapper-data_*.tar.gz is required" >&2; exit 2)
	scripts/tweetmapper-storage.sh verify --archive "$(BACKUP)"
