# Shortcuts for the commands in docs/testing.md. Every target prints what it runs.
# Cost tags in `make help`:
#   [offline]   no network, no API key, free
#   [mercari]   real Mercari requests (rate-limited), no LLM, free
#   [llm]       calls the LLM API (a few cents); Mercari data replayed from cassettes/
#   [llm+mercari] calls the LLM and real Mercari
# Windows without make: copy the command after each target from docs/testing.md.

PY      := .venv/bin/python
PIP     := .venv/bin/pip
EVAL_SET ?= eval_v1
REPEAT  ?= 1
CASES   ?=
CASES_ARG := $(if $(CASES),--cases $(CASES),)

.DEFAULT_GOAL := help
.PHONY: help install install-dev test lint format smoke run demo live eval eval-record compare zip

help: ## [offline] list targets with their cost
	@awk 'BEGIN {FS = ":.*## "} /^[a-z-]+:.*## / {printf "  make %-12s %s\n", $$1, $$2}' $(MAKEFILE_LIST)
	@echo ""
	@echo "  Variables: Q=\"query\"  CASES=E1,E9  REPEAT=5  CASSETTE=name  EVAL_SET=name  A=run.json B=run.json"
	@echo "  Details: docs/testing.md"

install: ## [offline*] create .venv and install runtime deps + the package (*downloads packages)
	python3 -m venv .venv
	$(PIP) install -r requirements.txt
	$(PIP) install -e .

install-dev: install ## [offline*] also install pytest, ruff, setuptools
	$(PIP) install -r requirements-dev.txt

test: ## [offline] all offline tests: units, tools, loop, CLI end to end (scripted LLM + fake source)
	.venv/bin/pytest -q

lint: ## [offline] ruff lint + format check (no changes)
	.venv/bin/ruff check .
	.venv/bin/ruff format --check .

format: ## [offline] apply ruff fixes and formatting
	.venv/bin/ruff check --fix .
	.venv/bin/ruff format .

smoke: ## [llm] check the LLM key, model and tool calling (no Mercari)
	$(PY) -m mercari_shopper.llm --smoke

run: ## [llm+mercari] one real run: make run Q="vintage Seiko watch under 30000 yen"
	@test -n "$(Q)" || { echo 'usage: make run Q="what to buy"'; exit 2; }
	$(PY) -m mercari_shopper --no-interactive "$(Q)"

demo: ## [llm] the Switch Pro demo with Mercari replayed from cassettes/demo
	$(PY) -m mercari_shopper --replay demo --no-interactive "想买二手的 Switch Pro 手柄，2 万日元以内，成色好一点"

live: ## [mercari] live tests against the real Mercari API (interface-change alarm)
	.venv/bin/pytest -q -m live

eval: ## [llm] eval suite on replayed Mercari data: make eval [CASES=E1,E9] [REPEAT=5]
	$(PY) evals/run_evals.py --replay $(EVAL_SET) $(CASES_ARG) --repeat $(REPEAT)

eval-record: ## [llm+mercari] eval suite recording Mercari data: make eval-record CASSETTE=name [CASES=..]
	@test -n "$(CASSETTE)" || { echo 'usage: make eval-record CASSETTE=name  (eval_v1 is the shared benchmark data; name it on purpose)'; exit 2; }
	$(PY) evals/run_evals.py --record $(CASSETTE) $(CASES_ARG) --repeat $(REPEAT)

compare: ## [offline] compare two eval results: make compare A=evals/runs/x.json B=evals/runs/y.json
	@test -n "$(A)" -a -n "$(B)" || { echo 'usage: make compare A=before.json B=after.json'; exit 2; }
	$(PY) evals/compare.py "$(A)" "$(B)"

zip: ## [offline] delivery ZIP of the last commit (git archive: no .env, no .venv)
	git archive --format=zip --prefix=mercari_shopper/ -o mercari_shopper.zip HEAD
	@echo "wrote mercari_shopper.zip from $$(git rev-parse --short HEAD)"
