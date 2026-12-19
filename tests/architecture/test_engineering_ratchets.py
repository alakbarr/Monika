"""Deterministic cross-stack engineering ratchets for Monika.

Enforces permanent software engineering invariants across Python 3.14,
Rust C-ABI (`monika_core_rs`), Tauri Rust (`apps/monika-native`), and
React 19 / TypeScript (`frontend/`):

1. Zero duplicate public top-level class definitions in `src/monika/`.
2. Zero module-level `asyncio.*` synchronization primitives and zero new
   `WeakKeyDictionary` loop-lock wrappers outside canonical primitives.
3. Monotonic downward function-LOC ratchet (`<=250` LOC for new functions;
   frozen legacy ceiling in `docs/quality/function_loc_ratchet.json`).
4. Zero dead Rust C-ABI `extern "C" fn monika_*` exports.
5. Zero unregistered Tauri `#[tauri::command]` handlers and zero production
   `.unwrap()` calls in `apps/monika-native/src-tauri/src/`.
6. Frontend `.invoke('...')` <-> Tauri `generate_handler![]` parity.
7. Frontend `getActiveWsUrl('/ws/...')` <-> Backend `@*.websocket(...)` parity.
8. Zero orphan production `.ts`/`.tsx` modules in `frontend/src/`.
9. Zero unsanitized DOM sinks (`dangerouslySetInnerHTML`, `.innerHTML =`,
   `.outerHTML =`, `document.write(`) in `frontend/src/`.

Standalone CLI execution (used by CI `python-lint` and pre-commit):
    python tests/architecture/test_engineering_ratchets.py
"""

from __future__ import annotations

import ast
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_SRC_ROOT = _REPO_ROOT / "src" / "monika"
_RUST_KERNEL_SRC = _SRC_ROOT / "core" / "native" / "monika_core_rs" / "src"
_TAURI_SRC = _REPO_ROOT / "apps" / "monika-native" / "src-tauri" / "src"
_FRONTEND_SRC = _REPO_ROOT / "frontend" / "src"
_DASHBOARD_ROUTES = _SRC_ROOT / "interfaces" / "dashboard" / "routes"
_FUNCTION_LOC_RATCHET_FILE = _REPO_ROOT / "docs" / "quality" / "function_loc_ratchet.json"

_MODULE_ASYNC_PRIMITIVES = frozenset({"Lock", "Semaphore", "BoundedSemaphore", "Event", "Condition", "Queue"})

# Permanently frozen allowlist of canonical loop-bound lock implementations and
# low-level SQLite/WS/paper-tracker adapters audited in RC-01..RC-40.
_FROZEN_WEAKKEY_ASYNC_ALLOWLIST = frozenset(
    {
        "application/analytics/paper_tracker.py",
        "core/primitives/async_locks.py",
        "core/primitives/async_session_lock.py",
        "infrastructure/database/_sqlite_concurrency.py",
        "interfaces/dashboard/routes/ws/common.py",
    }
)

# Tauri desktop/mobile shell commands registered for native installers/tray/mobile
# flows that are not invoked directly by the web bundle.
_FROZEN_TAURI_UNINVOKED_BY_WEB_ALLOWLIST = frozenset(
    {
        "configure_vps_autostart",
        "ensure_private_lan_firewall",
        "mobile_parse_pairing_qr",
    }
)

_FRONTEND_ENTRYPOINTS = frozenset({"main.tsx", "App.tsx", "test/setup.ts"})

_RUST_FFI_EXPORT_RE = re.compile(r'pub\s+(?:unsafe\s+)?extern\s+"C"\s+fn\s+(monika_[A-Za-z0-9_]+)')
_TAURI_COMMAND_RE = re.compile(
    r"#\[tauri::command[^\]]*\]\s*(?:#\[[^\]]*\]\s*)*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z0-9_]+)"
)
_TAURI_GENERATE_HANDLER_RE = re.compile(r"generate_handler!\s*\[(.*?)\]", re.S)
_FE_INVOKE_RE = re.compile(r"""\.invoke(?:<[^>]+>)?\(\s*['"]([A-Za-z0-9_]+)['"]""")
_BACKEND_WS_ROUTE_RE = re.compile(r"""\.websocket\(\s*['"](/ws/[^'"]+)['"]""")
_FE_WS_ROUTE_RE = re.compile(r"""getActiveWsUrl\(\s*['"](/ws/[^'"]+)['"]""")
_FE_IMPORT_SPEC_RE = re.compile(r"""(?:from|import)\s*\(?\s*['"]([^'"]+)['"]""")
_FE_DOM_SINK_RE = re.compile(r"\bdangerouslySetInnerHTML\b|\.innerHTML\s*=|\.outerHTML\s*=|\bdocument\.write\s*\(")


def _iter_frontend_prod_files(frontend_src: Path) -> list[Path]:
    files: list[Path] = []
    for pattern in ("*.ts", "*.tsx"):
        for path in sorted(frontend_src.rglob(pattern)):
            rel = path.relative_to(frontend_src).as_posix()
            if "__tests__" in rel or rel.endswith((".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx", ".d.ts")):
                continue
            files.append(path)
    return sorted(files)


def find_duplicate_public_classes(src_root: Path) -> dict[str, list[str]]:
    """Return mapping of public top-level class names defined in >1 module."""
    classes: dict[str, list[str]] = defaultdict(list)
    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(src_root).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8", errors="replace"), filename=rel)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
                classes[node.name].append(rel)
    return {name: paths for name, paths in sorted(classes.items()) if len(paths) > 1}


def find_forbidden_async_lock_patterns(
    src_root: Path,
    *,
    weakkey_allowlist: frozenset[str] = _FROZEN_WEAKKEY_ASYNC_ALLOWLIST,
) -> list[str]:
    """Detect module-level asyncio.* primitives and unapproved WeakKeyDictionary lock wrappers."""
    violations: list[str] = []
    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(src_root).as_posix()
        text = py_file.read_text(encoding="utf-8", errors="replace")
        if "asyncio" not in text and "WeakKeyDictionary" not in text:
            continue

        if (
            "WeakKeyDictionary" in text
            and rel not in weakkey_allowlist
            and any(tok in text for tok in ("Lock", "Semaphore", "Queue", "Event", "get_running_loop"))
        ):
            violations.append(
                f"{rel}: unapproved WeakKeyDictionary async/lock wrapper; use monika.core.primitives.async_locks"
            )

        tree = ast.parse(text, filename=rel)
        for node in tree.body:
            value: ast.expr | None = None
            if isinstance(node, ast.Assign):
                value = node.value
            elif isinstance(node, ast.AnnAssign):
                value = node.value
            if isinstance(value, ast.Call):
                fn = value.func
                if (
                    isinstance(fn, ast.Attribute)
                    and isinstance(fn.value, ast.Name)
                    and fn.value.id == "asyncio"
                    and fn.attr in _MODULE_ASYNC_PRIMITIVES
                ):
                    violations.append(
                        f"{rel}:{node.lineno} forbidden module-level asyncio.{fn.attr}(); "
                        "use LoopBoundAsync* from core/primitives/async_locks.py"
                    )
    return violations


def collect_function_locs(py_file: Path, rel_src: str) -> dict[str, int]:
    """Return mapping of `rel_src::qualname` -> physical line span for all functions/methods."""
    tree = ast.parse(py_file.read_text(encoding="utf-8", errors="replace"), filename=rel_src)
    found: dict[str, int] = {}

    def _visit(node: ast.AST, stack: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                _visit(child, [*stack, child.name])
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qname = ".".join([*stack, child.name])
                if child.end_lineno is not None:
                    span = child.end_lineno - child.lineno + 1
                    key = f"{rel_src}::{qname}"
                    found[key] = max(found.get(key, 0), span)
                _visit(child, [*stack, child.name])
            else:
                _visit(child, stack)

    _visit(tree, [])
    return found


def find_function_loc_ratchet_violations(
    src_root: Path,
    legacy_ceilings: dict[str, int],
    *,
    max_new_loc: int = 250,
) -> list[str]:
    """Ensure zero new functions >max_new_loc and no legacy function grows beyond its ceiling."""
    violations: list[str] = []
    for py_file in sorted(src_root.rglob("*.py")):
        if py_file.name == "0001_initial_schema.py":
            continue
        rel = py_file.relative_to(src_root).as_posix()
        for key, span in collect_function_locs(py_file, rel).items():
            if span <= max_new_loc:
                continue
            ceiling = legacy_ceilings.get(key)
            if ceiling is None:
                violations.append(f"{key}: {span} LOC exceeds new-function ceiling ({max_new_loc} LOC)")
            elif span > ceiling:
                violations.append(f"{key}: grew to {span} LOC (frozen legacy ceiling {ceiling} LOC)")
    return violations


def find_dead_rust_ffi_exports(rust_src_root: Path, py_src_root: Path) -> list[str]:
    """Ensure every `pub extern \"C\" fn monika_*` in Rust is referenced in Python `src/monika/`."""
    exports: dict[str, str] = {}
    for rs_file in sorted(rust_src_root.rglob("*.rs")):
        text = rs_file.read_text(encoding="utf-8", errors="replace")
        for match in _RUST_FFI_EXPORT_RE.finditer(text):
            exports[match.group(1)] = rs_file.relative_to(rust_src_root).as_posix()

    py_corpus = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in py_src_root.rglob("*.py"))
    return [f"{name} ({exports[name]})" for name in sorted(exports) if name not in py_corpus]


def extract_tauri_commands_and_handlers(tauri_src_root: Path) -> tuple[dict[str, str], set[str], list[str]]:
    """Return `(defined_commands, registered_handlers, prod_unwrap_violations)` for Tauri Rust."""
    commands: dict[str, str] = {}
    registered: set[str] = set()
    unwrap_violations: list[str] = []

    for rs_file in sorted(tauri_src_root.rglob("*.rs")):
        rel = rs_file.relative_to(tauri_src_root).as_posix()
        text = rs_file.read_text(encoding="utf-8", errors="replace")
        for match in _TAURI_COMMAND_RE.finditer(text):
            commands[match.group(1)] = rel
        for handler_match in _TAURI_GENERATE_HANDLER_RE.finditer(text):
            registered.update(re.findall(r"(?:[A-Za-z0-9_]+::)*([A-Za-z0-9_]+)", handler_match.group(1)))

        prod_part = text.split("#[cfg(test)]", 1)[0]
        for idx, line in enumerate(prod_part.splitlines(), start=1):
            stripped = line.lstrip()
            if stripped.startswith("//"):
                continue
            if ".unwrap()" in line:
                unwrap_violations.append(f"{rel}:{idx} forbidden production .unwrap()")

    return commands, registered, unwrap_violations


def find_frontend_tauri_invoke_mismatches(
    frontend_src: Path,
    tauri_src_root: Path,
    *,
    uninvoked_allowlist: frozenset[str] = _FROZEN_TAURI_UNINVOKED_BY_WEB_ALLOWLIST,
) -> list[str]:
    """Ensure every frontend `.invoke('cmd')` exists in Tauri `generate_handler![]`."""
    _, registered, _ = extract_tauri_commands_and_handlers(tauri_src_root)
    invoked: dict[str, list[str]] = defaultdict(list)
    for fe_file in _iter_frontend_prod_files(frontend_src):
        rel = fe_file.relative_to(frontend_src).as_posix()
        text = fe_file.read_text(encoding="utf-8", errors="replace")
        for match in _FE_INVOKE_RE.finditer(text):
            invoked[match.group(1)].append(rel)

    violations: list[str] = []
    for cmd in sorted(invoked):
        if cmd not in registered:
            violations.append(f"Frontend invokes unregistered Tauri command '{cmd}' in {sorted(set(invoked[cmd]))}")

    for cmd in sorted(registered):
        if cmd not in invoked and cmd not in uninvoked_allowlist:
            violations.append(
                f"Registered Tauri command '{cmd}' is never invoked by frontend/src/ and not in shell allowlist"
            )
    return violations


def find_frontend_backend_ws_mismatches(frontend_src: Path, dashboard_routes_root: Path) -> list[str]:
    """Ensure every frontend `getActiveWsUrl('/ws/...')` matches a FastAPI `@*.websocket(...)` route."""
    backend_routes: set[str] = set()
    for py_file in sorted(dashboard_routes_root.rglob("*.py")):
        text = py_file.read_text(encoding="utf-8", errors="replace")
        backend_routes.update(_BACKEND_WS_ROUTE_RE.findall(text))

    violations: list[str] = []
    for fe_file in _iter_frontend_prod_files(frontend_src):
        rel = fe_file.relative_to(frontend_src).as_posix()
        text = fe_file.read_text(encoding="utf-8", errors="replace")
        for route in sorted(set(_FE_WS_ROUTE_RE.findall(text))):
            if route not in backend_routes:
                violations.append(
                    f"{rel}: frontend opens WebSocket '{route}' not found in backend routes {sorted(backend_routes)}"
                )
    return violations


def find_frontend_orphan_modules(
    frontend_src: Path,
    *,
    entrypoints: frozenset[str] = _FRONTEND_ENTRYPOINTS,
) -> list[str]:
    """Detect unreferenced production `.ts`/`.tsx` modules in `frontend/src/`."""
    prod_files = _iter_frontend_prod_files(frontend_src)
    imported_tokens: set[str] = set()
    for fe_file in prod_files:
        text = fe_file.read_text(encoding="utf-8", errors="replace")
        for match in _FE_IMPORT_SPEC_RE.finditer(text):
            spec = match.group(1)
            if spec.startswith((".", "@/", "/")):
                imported_tokens.add(Path(spec).stem)
                imported_tokens.add(spec.lstrip("./").lstrip("@/"))

    orphans: list[str] = []
    for fe_file in prod_files:
        rel = fe_file.relative_to(frontend_src).as_posix()
        if rel in entrypoints:
            continue
        stem = fe_file.stem
        no_ext = rel.rsplit(".", 1)[0]
        parent_rel = fe_file.parent.relative_to(frontend_src).as_posix()
        if stem == "index" and (parent_rel in imported_tokens or fe_file.parent.name in imported_tokens):
            continue
        if stem not in imported_tokens and no_ext not in imported_tokens:
            orphans.append(rel)
    return orphans


def find_frontend_unsanitized_dom_sinks(frontend_src: Path) -> list[str]:
    """Detect forbidden raw HTML/XSS DOM sinks in `frontend/src/` production files."""
    violations: list[str] = []
    for fe_file in _iter_frontend_prod_files(frontend_src):
        rel = fe_file.relative_to(frontend_src).as_posix()
        for idx, line in enumerate(fe_file.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            stripped = line.lstrip()
            if stripped.startswith("//") or stripped.startswith("*"):
                continue
            if _FE_DOM_SINK_RE.search(line):
                violations.append(f"{rel}:{idx} forbidden unsanitized DOM sink: {stripped[:100]}")
    return violations


# ==============================================================================
# Repository Ratchet Assertions (Run by Pytest & Standalone CI Guard)
# ==============================================================================


def test_zero_new_duplicate_public_classes() -> None:
    """Lock public top-level class definitions in `src/monika/` at zero duplicates."""
    dups = find_duplicate_public_classes(_SRC_ROOT)
    assert not dups, f"Duplicate public top-level class definitions in src/monika/: {dups}"


def test_zero_module_level_async_primitives_and_weakkey_locks() -> None:
    """Block module-level asyncio.* primitives and unapproved WeakKeyDictionary lock wrappers."""
    violations = find_forbidden_async_lock_patterns(_SRC_ROOT)
    assert not violations, "Forbidden async lock pattern(s) detected:\n" + "\n".join(violations)


def test_monotonic_function_loc_ratchet() -> None:
    """Enforce <=250 LOC ceiling on new functions and monotonic downward ratchet on legacy functions."""
    assert _FUNCTION_LOC_RATCHET_FILE.is_file(), f"Missing ratchet manifest: {_FUNCTION_LOC_RATCHET_FILE}"
    data = json.loads(_FUNCTION_LOC_RATCHET_FILE.read_text(encoding="utf-8"))
    max_new_loc = int(data["max_new_function_loc"])
    legacy_ceilings = {str(k): int(v) for k, v in data["legacy_functions"].items()}
    assert max_new_loc == 250
    violations = find_function_loc_ratchet_violations(_SRC_ROOT, legacy_ceilings, max_new_loc=max_new_loc)
    assert not violations, "Function LOC ratchet violation(s):\n" + "\n".join(violations)


def test_zero_dead_rust_ffi_exports() -> None:
    """Every `pub extern \"C\" fn monika_*` export in `monika_core_rs` must be referenced in Python."""
    dead = find_dead_rust_ffi_exports(_RUST_KERNEL_SRC, _SRC_ROOT)
    assert not dead, "Unreferenced dead Rust C-ABI export(s):\n" + "\n".join(dead)


def test_tauri_commands_registered_and_zero_prod_unwrap() -> None:
    """Every Tauri `#[tauri::command]` must be registered in `generate_handler![]` with 0 prod `.unwrap()`."""
    commands, registered, unwraps = extract_tauri_commands_and_handlers(_TAURI_SRC)
    assert commands, "Expected Tauri commands under apps/monika-native/src-tauri/src/"
    unregistered = [f"{cmd} ({commands[cmd]})" for cmd in sorted(commands) if cmd not in registered]
    assert not unregistered, "Unregistered Tauri command(s):\n" + "\n".join(unregistered)
    assert not unwraps, "Forbidden production .unwrap() in Tauri Rust:\n" + "\n".join(unwraps)


def test_frontend_tauri_invoke_parity() -> None:
    """Every frontend `.invoke('cmd')` must match a registered Rust Tauri command."""
    violations = find_frontend_tauri_invoke_mismatches(_FRONTEND_SRC, _TAURI_SRC)
    assert not violations, "Frontend <-> Tauri invoke parity violation(s):\n" + "\n".join(violations)


def test_frontend_backend_websocket_route_parity() -> None:
    """Every frontend `getActiveWsUrl('/ws/...')` must exist on the FastAPI dashboard backend."""
    violations = find_frontend_backend_ws_mismatches(_FRONTEND_SRC, _DASHBOARD_ROUTES)
    assert not violations, "Frontend <-> Backend WebSocket route mismatch(es):\n" + "\n".join(violations)


def test_zero_new_frontend_orphan_modules() -> None:
    """Lock production `.ts`/`.tsx` modules in `frontend/src/` at zero orphans."""
    orphans = find_frontend_orphan_modules(_FRONTEND_SRC)
    assert not orphans, "Orphan production frontend module(s) detected:\n" + "\n".join(orphans)


def test_frontend_zero_unsanitized_dom_sinks() -> None:
    """Block raw HTML/XSS DOM sinks in `frontend/src/`."""
    violations = find_frontend_unsanitized_dom_sinks(_FRONTEND_SRC)
    assert not violations, "Forbidden unsanitized DOM sink(s) in frontend/src/:\n" + "\n".join(violations)


# ==============================================================================
# Negative-Proof Self-Tests (Prove Every Ratchet Catches Real Violations)
# ==============================================================================


def test_ratchets_reject_synthetic_violations(tmp_path: Path) -> None:
    """Prove every ratchet detector fails closed when presented with a synthetic violation."""
    # 1. Duplicate public class
    py_root = tmp_path / "src"
    (py_root / "a.py").parent.mkdir(parents=True)
    (py_root / "a.py").write_text("class SplitBrainModel:\n    pass\n", encoding="utf-8")
    (py_root / "b.py").write_text("class SplitBrainModel:\n    pass\n", encoding="utf-8")
    assert "SplitBrainModel" in find_duplicate_public_classes(py_root)

    # 2. Module-level asyncio.Lock() & WeakKeyDictionary async lock
    (py_root / "bad_async.py").write_text(
        "import asyncio\nfrom weakref import WeakKeyDictionary\n_L = asyncio.Lock()\n_M: WeakKeyDictionary = WeakKeyDictionary()\n",
        encoding="utf-8",
    )
    async_hits = find_forbidden_async_lock_patterns(py_root, weakkey_allowlist=frozenset())
    assert len(async_hits) == 2

    # 3. Monotonic function LOC ratchet (new >250 LOC & grown legacy function)
    body_260 = "\n".join("    x = 1" for _ in range(260))
    (py_root / "god.py").write_text(f"def new_god():\n{body_260}\ndef old_god():\n{body_260}\n", encoding="utf-8")
    loc_hits = find_function_loc_ratchet_violations(py_root, {"god.py::old_god": 255}, max_new_loc=250)
    assert len(loc_hits) == 2

    # 4. Dead Rust C-ABI export
    rust_root = tmp_path / "rust"
    rust_root.mkdir()
    (rust_root / "lib.rs").write_text('pub extern "C" fn monika_unused_kernel() -> i32 { 0 }\n', encoding="utf-8")
    assert find_dead_rust_ffi_exports(rust_root, py_root) == ["monika_unused_kernel (lib.rs)"]

    # 5 & 6. Unregistered Tauri command, prod .unwrap(), and Frontend invoke mismatch
    tauri_root = tmp_path / "tauri"
    tauri_root.mkdir()
    (tauri_root / "lib.rs").write_text(
        "#[tauri::command]\npub fn ghost_cmd() -> String { Some(1).unwrap().to_string() }\n"
        "fn run() { let _ = tauri::generate_handler![real_cmd]; }\n",
        encoding="utf-8",
    )
    cmds, reg, unwraps = extract_tauri_commands_and_handlers(tauri_root)
    assert "ghost_cmd" in cmds and "ghost_cmd" not in reg
    assert len(unwraps) == 1

    fe_root = tmp_path / "fe"
    fe_root.mkdir()
    (fe_root / "App.tsx").write_text(
        "import { api } from './used';\n"
        "runtime.invoke('typo_cmd');\n"
        "nodeRegistry.getActiveWsUrl('/ws/nonexistent');\n"
        "export const X = () => <div dangerouslySetInnerHTML={{ __html: api }} />;\n",
        encoding="utf-8",
    )
    (fe_root / "used.ts").write_text("export const api = 'ok';\n", encoding="utf-8")
    (fe_root / "OrphanWidget.tsx").write_text("export const OrphanWidget = () => null;\n", encoding="utf-8")

    invoke_hits = find_frontend_tauri_invoke_mismatches(fe_root, tauri_root, uninvoked_allowlist=frozenset())
    assert any("typo_cmd" in h for h in invoke_hits)

    # 7. WebSocket route mismatch
    routes_root = tmp_path / "routes"
    routes_root.mkdir()
    (routes_root / "ws.py").write_text('@router.websocket("/ws/live-feed")\nasync def f(): ...\n', encoding="utf-8")
    ws_hits = find_frontend_backend_ws_mismatches(fe_root, routes_root)
    assert len(ws_hits) == 1 and "/ws/nonexistent" in ws_hits[0]

    # 8 & 9. Frontend orphan module & unsanitized DOM sink
    assert find_frontend_orphan_modules(fe_root) == ["OrphanWidget.tsx"]
    assert len(find_frontend_unsanitized_dom_sinks(fe_root)) == 1


def _run_engineering_ratchets() -> int:
    """Standalone CLI entrypoint for fast CI lint job and pre-commit hook."""
    checks = (
        test_zero_new_duplicate_public_classes,
        test_zero_module_level_async_primitives_and_weakkey_locks,
        test_monotonic_function_loc_ratchet,
        test_zero_dead_rust_ffi_exports,
        test_tauri_commands_registered_and_zero_prod_unwrap,
        test_frontend_tauri_invoke_parity,
        test_frontend_backend_websocket_route_parity,
        test_zero_new_frontend_orphan_modules,
        test_frontend_zero_unsanitized_dom_sinks,
    )
    failed = 0
    for check in checks:
        try:
            check()
            print(f"[PASS] {check.__name__}")
        except AssertionError as exc:
            print(f"[FAIL] {check.__name__}:\n{exc}\n")
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(_run_engineering_ratchets())
