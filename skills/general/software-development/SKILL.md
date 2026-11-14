---
name: software-development
description: "Surgical software engineering and quality invariants for Monika."
category: general
version: 1.1.0
consumers: [chat_agent, human_reference]
platforms: [windows, linux, macos]
tags: [software_engineering, architecture, testing, refactoring, invariants]
---

# Software Development Skill & Engineering Standards

## 1. Pre-Edit Mandatory Checklist
Before making any file modifications:
1. **Read-Before-Write**: Always read the target file completely using `read_file` to understand surrounding context and existing imports.
2. **Identify Callers**: Search for all call-sites across the codebase to ensure interface changes do not break downstream consumers.
3. **Locate Test Fixtures**: Find corresponding test files in `tests/` to prepare validation assertions.
4. **Stale Overwrite Protection**: Never overwrite a file without inspecting its latest disk state.

## 2. Surgical Precision & Minimal Blast Radius
- **Surgical Edits**: Restrict changes strictly to the narrowest responsible layer. Never perform indiscriminate multi-file refactors when a localized patch solves the issue.
- **Backward Compatibility**: Preserve existing function signatures and dataclass/Pydantic schemas where external modules depend on them.
- **Type Annotations**: All new functions and methods MUST include complete Python 3.14+ type hints without `# type: ignore`, `# noqa`, `# pyright: ignore`, or speculative `cast()`.

## 3. Post-Edit Mandatory Verification Checklist
After modifying any Python source file:
- [ ] Run targeted unit test (Windows PowerShell 5.1; chain commands with `;`, never `&&`; write helper scripts to `scratch/` instead of inline `python -c "..."`):
  ```powershell
  venv\Scripts\python.exe -m pytest tests/path/to/test_modified_module.py -q
  ```
- [ ] Run full offline test suite regression check + AST docs sync:
  ```powershell
  venv\Scripts\python.exe -m pytest tests -q -m "not live and not network"
  venv\Scripts\python.exe scripts/generate_ast_docs.py --check
  ```
- [ ] Ensure zero new `ruff`, `lint-imports`, or `pyright` issues.

## 4. Prohibited Anti-Patterns
- PROHIBITED: Blind file overwriting without reading existing content.
- PROHIBITED: Modifying database schemas without an accompanying Alembic migration script (`upgrade()` + `downgrade()`).
- PROHIBITED: Introducing new third-party dependencies without explicit owner approval and Python standard library checks.
- PROHIBITED: Leaving empty exception handlers (`except Exception: pass`) or stub placeholders (`TODO`/`NotImplementedError`).
