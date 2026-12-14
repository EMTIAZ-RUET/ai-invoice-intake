.PHONY: help setup up down logs process test test-cloud lint bench bench-score cloud-build cloud-dev e2e-cloud deploy clean

help:            ## list targets
	@grep -E '^[a-z-]+:.*##' Makefile | sed 's/:.*##/\t/'

setup:           ## local dev environment (Python 3.12 via uv, Node for the Cloudflare version)
	uv venv -p 3.12 .venv && uv pip install -p .venv -r requirements-dev.txt
	cd cloudflare && npm ci
	@test -f .env || (cp .env.example .env && echo "Created .env - add LLM_BASE_URL and LLM_API_KEY")

up:              ## start accounting API + review UI (http://localhost:8000)
	docker compose up --build -d && echo "Review UI: http://localhost:8000"

down:            ## stop everything
	docker compose down

logs:
	docker compose logs -f

process:         ## process the sample invoices from the command line (stack must be up)
	docker compose exec app python -m invoice_intake process /app/invoices

test:            ## unit tests (no network, no API key needed)
	.venv/bin/python -m pytest

test-cloud:      ## Cloudflare version: same answers as Python on every cached AI answer + service tests (no network)
	.venv/bin/python scripts/make_parity_fixtures.py && cd cloudflare && npm test

lint:
	.venv/bin/ruff check invoice_intake benchmark tests scripts

bench:           ## run the model benchmark (resumable, cached)
	set -a; . ./.env; set +a; .venv/bin/python -m benchmark.run_benchmark

bench-score:     ## re-score cached benchmark calls (free)
	.venv/bin/python -m benchmark.run_benchmark --score-only

cloud-build:     ## build the Cloudflare version into cloudflare/public
	.venv/bin/python scripts/build_cloudflare.py

cloud-dev:       ## run the Cloudflare version on this computer (http://127.0.0.1:8788, secrets in cloudflare/.dev.vars)
	$(MAKE) cloud-build && cd cloudflare && npx wrangler pages dev public --port 8788 --ip 127.0.0.1

e2e-cloud:       ## real browser + real AI against BASE (default the local cloud-dev); costs about $$0.02
	cd cloudflare && node test/e2e.mjs

deploy:          ## test, build and publish the Cloudflare version (https://invoice-intake-demo-crf.pages.dev)
	$(MAKE) test-cloud && $(MAKE) cloud-build && cd cloudflare && npx wrangler pages deploy --branch main --commit-dirty=true

clean:
	docker compose down -v; rm -rf data .pytest_cache
