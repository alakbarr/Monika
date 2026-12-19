.PHONY: install run run-windows test test-fast test-smart test-coverage e2e smoke lint format lint-imports arch-guards typecheck frontend cargo cargo-cov tauri-test docs-check clean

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
	$(PYTHON) -m pytest tests -n auto --dist worksteal -q -m "not live and not network"

test-fast:
	$(PYTHON) scripts/fast_pytest.py --cold

test-smart:
	$(PYTHON) scripts/fast_pytest.py --smart

test-coverage:
	$(PYTHON) -m pytest tests -n auto --dist worksteal -q -m "not live and not network" --cov=src/monika --cov-branch --cov-report=term-missing:skip-covered --cov-fail-under=100

e2e:
	$(PYTHON) -m pytest tests/e2e -n 0 -q -m "not live and not network"
	cd frontend && npm run test:e2e

smoke:
	$(PYTHON) -m monika.interfaces.cli.main doctor --offline

lint:
	$(PYTHON) -m ruff check .

format:
	$(PYTHON) -m ruff format --check .

lint-imports:
	$(LINT_IMPORTS)

arch-guards:
	$(LINT_IMPORTS)
	$(PYTHON) tests/architecture/test_layer_contracts.py
	$(PYTHON) tests/architecture/test_engineering_ratchets.py

typecheck:
	npx pyright

frontend:
	cd frontend && npm run lint && npm run test:coverage && npm run build && npm run test:e2e

cargo:
	cd src/monika/core/native/monika_core_rs && cargo check --tests && cargo build --release
	$(PYTHON) -m pytest tests/unit/core/native/test_rust_native_bridge.py tests/architecture/test_rust_kernels_parity.py tests/architecture/test_rust_risk_parity.py tests/architecture/test_rust_simulation_parity.py tests/architecture/test_factor_primitives_rust_parity.py -q

cargo-cov:
	cd src/monika/core/native/monika_core_rs && cargo llvm-cov --fail-under-lines 100 --fail-under-regions 100

tauri-test:
	cargo test --manifest-path apps/monika-native/src-tauri/Cargo.toml

docs-check:
	$(PYTHON) scripts/generate_ast_docs.py --check
	$(PYTHON) scripts/generate_design_tokens.py --check
	$(PYTHON) scripts/generate_openapi_types.py --check --check-coverage

clean:
	$(PYTHON) -c "import os, shutil; [shutil.rmtree(os.path.join(r, d), ignore_errors=True) for r, ds, fs in os.walk('.') if not any(x in r for x in ('node_modules', '.git', 'venv', '.venv')) for d in list(ds) if d in ('__pycache__', '.pytest_cache', '.ruff_cache')]; [os.remove(os.path.join(r, f)) for r, ds, fs in os.walk('.') if not any(x in r for x in ('node_modules', '.git', 'venv', '.venv')) for f in fs if f.endswith(('.pyc', '.pyo'))]"
