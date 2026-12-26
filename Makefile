.DEFAULT_GOAL := help
.PHONY: help lint test verify check deploy

help:
	@echo "make lint    check style and types"
	@echo "make test    run every test; needs Surge XT 1.4.0 installed"
	@echo "make verify  lint, then test (check is an alias)"
	@echo "make deploy  unsupported"

lint:
	uv sync --locked --inexact --no-install-project
	uv run --no-sync ruff check
	uv run --no-sync mypy

test:
	uv run --locked pytest

verify check: lint test

deploy:
	@echo "deploy is unsupported: this is a command-line tool with nothing to deploy" >&2
	@exit 2
