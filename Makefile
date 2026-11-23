.PHONY: install run run-windows test smoke lint format lint-imports typecheck frontend cargo docs-check clean

ifeq ($(OS),Windows_NT)
PYTHON ?= venv\Scripts\python.exe
LINT_IMPORTS ?= venv\Scripts\lint-imports.exe
else
PYTHON ?= $(shell if [ -x venv/bin/python ]; then echo venv/bin/python; else echo python3; fi)
LINT_IMPORTS ?= $(shell if [ -x venv/bin/lint-imports ]; then echo venv/bin/lint-imports; else echo lint-imports; fi)
endif

export PYTHONIOENCODING := utf-8
export NODE_OPTIONS := --max-old-space-size=4096
export PYTHONPATH := src

install:
	$(PYTHON) -m pip install -r requirements.txt
	$(PYTHON) -m pip install -e ".[dev]"
	cd frontend && npm ci

run:
	bash start_monika.sh

run-windows:
	start_monika.bat

test:
	$(PYTHON) -m pytest tests -q -m "not live and not network"

smoke:
	$(PYTHON) -m monika.interfaces.cli.main doctor --offline

lint:
	$(PYTHON) -m ruff check .

format:
	$(PYTHON) -m ruff format --check .

lint-imports:
	$(LINT_IMPORTS)

typecheck:
	npx pyright

frontend:
	cd frontend && npm run lint && npm test && npm run build

cargo:
	cd src/monika/core/native/monika_core_rs && cargo check --tests && cargo build --release
	$(PYTHON) -m pytest tests/unit/core/native/test_rust_native_bridge.py tests/architecture/test_rust_kernels_parity.py tests/architecture/test_rust_risk_parity.py tests/architecture/test_rust_simulation_parity.py tests/architecture/test_factor_primitives_rust_parity.py -q

docs-check:
	$(PYTHON) scripts/generate_ast_docs.py --check
	$(PYTHON) scripts/generate_design_tokens.py --check
	$(PYTHON) scripts/generate_openapi_types.py --check --check-coverage

clean:
	$(PYTHON) -c "import os, shutil; [shutil.rmtree(os.path.join(r, d), ignore_errors=True) for r, ds, fs in os.walk('.') if not any(x in r for x in ('node_modules', '.git', 'venv', '.venv')) for d in list(ds) if d in ('__pycache__', '.pytest_cache', '.ruff_cache')]; [os.remove(os.path.join(r, f)) for r, ds, fs in os.walk('.') if not any(x in r for x in ('node_modules', '.git', 'venv', '.venv')) for f in fs if f.endswith(('.pyc', '.pyo'))]"
