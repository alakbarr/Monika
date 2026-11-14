---
name: codebase-inspection
description: "Monika codebase structure auditing, navigation, and invariant verification."
category: general
version: 1.2.0
consumers: [chat_agent, human_reference]
platforms: [windows, linux, macos]
tags: [codebase, navigation, architecture, invariants, index, structure]
---

# Monika Codebase Inspection & Navigation Playbook

## 1. Authoritative Repository Orientation
- **Exhaustive Codebase Index**: `INDEX.md` is the auto-generated symbol map. Locate symbols via `Select-String -Path INDEX.md -Pattern "<Symbol>"` or `git grep -n "<Symbol>"` (`rg` is not installed; never hand-edit `INDEX.md` or `STRUCTURE.md`, regenerate via `venv\Scripts\python.exe scripts/generate_ast_docs.py`).
- **Directory Hierarchy**: `STRUCTURE.md` provides the complete file system tree.

## 2. Core Architectural Subsystems
```text
src/monika/
├── core/                   # Telemetry, config schemas, security redactors, clocks, base paths
├── domain/                 # Pure domain entities, risk gate, indicators, ports & protocols
├── application/            # Orchestrator, cognitive engine, debates, schedulers, skills, plugins
├── infrastructure/         # MT5 broker bridge, SQLAlchemy database, scrapers, event stores
└── interfaces/             # FastAPI dashboard API, Textual TUI, CLI commands, Telegram bot
```

## 3. Tool & Protocol Inspection SOP
- When inspecting or adding an agent tool:
  1. Check declaration in `src/monika/application/analysis/tools/definitions/`.
  2. Locate business logic handler in `src/monika/application/analysis/tools/handlers/`.
  3. Verify registration in tool executor and registry.

## 4. Invariant Verification & Health Checks
- **Automated Health Check**: Run `venv\Scripts\python.exe -m monika.interfaces.cli.main doctor --offline` to verify configuration, database wiring, and tool registries.
- **Test Suite Verification**: Run `venv\Scripts\python.exe -m pytest tests -q -m "not live and not network"` to verify zero regression across all core subsystems.
- **Skill Linting**: Run `venv\Scripts\python.exe -m monika.application.skills.trading_skill_linter` before committing modifications to `skills/`.
