"""Content-addressed Merkle dependency graph and cache for honest incremental pytest runs.

Fail-closed guarantees:
- Global salt covers Python version/platform, conftest.py files, pytest.ini, pyproject.toml,
  alembic.ini, config/settings.example.yaml, Alembic migrations, OpenAPI schema artifacts,
  native Rust binaries, and the fast runner/cache implementation itself.
- Marker expression changes force a cold fallback so deselected tests can never produce false-greens.
- Any global salt change, missing/corrupt DB, new test file, prior failure, or changed dependency
  content (SHA-256, memoized by mtime_ns+size) forces execution of every transitively affected test.
- Repo-scanning tests (architecture/, e2e/, or glob/rglob/os.walk users) carry a content-addressed
  repository manifest dependency so newly added or modified files always trigger them.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

GRAPH_VERSION = "2"
CACHE_DB_REL = Path(".pytest_cache") / "monika_depgraph.sqlite"
DURATIONS_REL = Path(".pytest_cache") / "monika_file_durations.json"
_MONIKA_STR_RE = re.compile(r"monika(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
_FS_SCAN_TOKENS = ("rglob(", "os.walk(", ".glob(")
_MANIFEST_DIRS = ("src/monika", "scripts", "config", "deploy", "tests/support")


@dataclass(frozen=True)
class SmartPlan:
    """Deterministic execution plan produced by `plan_smart_run`."""

    mode: str  # "smart" | "cold_fallback"
    fallback_reason: str
    to_run: tuple[str, ...]
    cached_count: int
    global_salt: str
    merkle_map: dict[str, str]
    baseline_commit: str


def _sha256_file(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "MISSING"


def _git_short_head(repo_root: Path) -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except OSError, subprocess.SubprocessError:
        pass
    return "unknown"


def compute_global_salt(repo_root: Path) -> str:
    """Compute SHA-256 invalidation salt over test harness, configs, migrations, OpenAPI, and native binaries."""
    hasher = hashlib.sha256()
    hasher.update(f"graph_v={GRAPH_VERSION}|py={sys.version}|plat={sys.platform}\n".encode("utf-8"))

    fixed_files = (
        "pytest.ini",
        "pyproject.toml",
        "alembic.ini",
        "config/settings.example.yaml",
        "tests/conftest.py",
        "tests/integration/interfaces/dashboard/conftest.py",
        "tests/support/smart_cache.py",
        "tests/support/monika_fast_plugin.py",
        "scripts/fast_pytest.py",
        "frontend/src/types/openapi.json",
        "frontend/src/types/openapi.ts",
    )
    for rel in fixed_files:
        fp = repo_root / rel
        hasher.update(f"file:{rel}:{_sha256_file(fp)}\n".encode("utf-8"))

    mig_dir = repo_root / "src" / "monika" / "infrastructure" / "database" / "migrations" / "versions"
    if mig_dir.is_dir():
        for fp in sorted(mig_dir.glob("*.py")):
            rel = fp.relative_to(repo_root).as_posix()
            hasher.update(f"mig:{rel}:{_sha256_file(fp)}\n".encode("utf-8"))

    native_dir = repo_root / "src" / "monika" / "core" / "native"
    if native_dir.is_dir():
        for ext in ("*.dll", "*.so", "*.dylib"):
            for fp in sorted(native_dir.rglob(ext)):
                if "target" in fp.parts and "release" not in fp.parts:
                    continue
                rel = fp.relative_to(repo_root).as_posix()
                hasher.update(f"bin:{rel}:{_sha256_file(fp)}\n".encode("utf-8"))

    return hasher.hexdigest()


def _scan_manifest_files(repo_root: Path) -> list[tuple[str, int, int]]:
    """Fast os.scandir walk returning sorted (rel_posix, mtime_ns, size) for manifest directories."""
    root_str = str(repo_root)
    root_len = len(root_str) + 1
    out: list[tuple[str, int, int]] = []
    for sub in _MANIFEST_DIRS:
        start = os.path.join(root_str, sub.replace("/", os.sep))
        if not os.path.isdir(start):
            continue
        stack = [start]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        name = entry.name
                        if name == "__pycache__":
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif not name.endswith((".pyc", ".pyo")):
                            st = entry.stat(follow_symlinks=False)
                            rel = entry.path[root_len:].replace("\\", "/")
                            out.append((rel, st.st_mtime_ns, st.st_size))
            except OSError:
                continue
    out.sort(key=lambda item: item[0])
    return out


class FileHasher:
    """Per-invocation memoized SHA-256 hasher backed by SQLite (mtime_ns, size) stat cache."""

    def __init__(self, repo_root: Path, stat_cache: dict[str, tuple[int, int, str]] | None = None) -> None:
        self.repo_root = repo_root.resolve()
        self._cache: dict[str, str] = {}
        self._stat_cache: dict[str, tuple[int, int, str]] = stat_cache if stat_cache is not None else {}
        self.dirty_stats: dict[str, tuple[int, int, str]] = {}

    def digest_with_stat(self, rel_posix: str, mtime_ns: int, size: int) -> str:
        cached = self._cache.get(rel_posix)
        if cached is not None:
            return cached
        prev = self._stat_cache.get(rel_posix)
        if prev is not None and prev[0] == mtime_ns and prev[1] == size:
            val = prev[2]
        else:
            val = _sha256_file(self.repo_root / rel_posix)
            entry = (mtime_ns, size, val)
            self._stat_cache[rel_posix] = entry
            self.dirty_stats[rel_posix] = entry
        self._cache[rel_posix] = val
        return val

    def digest(self, rel_posix: str) -> str:
        cached = self._cache.get(rel_posix)
        if cached is not None:
            return cached
        fp = self.repo_root / rel_posix
        try:
            st = fp.stat()
        except OSError:
            self._cache[rel_posix] = "MISSING"
            return "MISSING"
        return self.digest_with_stat(rel_posix, st.st_mtime_ns, st.st_size)

    def repo_manifest_digest(self) -> str:
        """Content-addressed SHA-256 manifest (insensitive to mtime-only restores/touches)."""
        cached = self._cache.get("<repo_manifest>")
        if cached is not None:
            return cached
        hasher = hashlib.sha256()
        for rel, mtime_ns, size in _scan_manifest_files(self.repo_root):
            sha = self.digest_with_stat(rel, mtime_ns, size)
            hasher.update(f"{rel}:{sha}\n".encode("utf-8"))
        val = hasher.hexdigest()
        self._cache["<repo_manifest>"] = val
        return val


def build_module_map(repo_root: Path) -> dict[str, str]:
    """Map dotted Python module names under src/, scripts/, and tests/ to repo-relative POSIX paths."""
    mod_map: dict[str, str] = {}
    roots = (
        (repo_root / "src", repo_root / "src"),
        (repo_root / "scripts", repo_root),
        (repo_root / "tests", repo_root),
    )
    for scan_root, base_root in roots:
        if not scan_root.is_dir():
            continue
        for fp in sorted(scan_root.rglob("*.py")):
            if "__pycache__" in fp.parts:
                continue
            rel_repo = fp.relative_to(repo_root).as_posix()
            rel_mod = fp.relative_to(base_root).with_suffix("")
            parts = list(rel_mod.parts)
            if parts and parts[-1] == "__init__":
                parts = parts[:-1]
            if parts:
                mod_map[".".join(parts)] = rel_repo
    return mod_map


def _resolve_dotted(cand: str, mod_map: dict[str, str], out: set[str]) -> None:
    if cand in mod_map:
        out.add(mod_map[cand])
        parts = cand.split(".")
        while len(parts) > 1:
            parts.pop()
            parent = ".".join(parts)
            if parent in mod_map:
                out.add(mod_map[parent])
        return
    parts = cand.split(".")
    while len(parts) > 1:
        parts.pop()
        parent = ".".join(parts)
        if parent in mod_map:
            out.add(mod_map[parent])


def extract_direct_deps(
    repo_root: Path,
    rel_posix: str,
    mod_map: dict[str, str],
) -> tuple[set[str], bool]:
    """Extract direct local Python module dependencies and whether file performs repo-wide scanning."""
    path = repo_root / rel_posix
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set(), True

    is_sentinel = rel_posix.startswith(("tests/architecture/", "tests/e2e/")) or any(
        tok in text for tok in _FS_SCAN_TOKENS
    )
    deps: set[str] = set()
    try:
        tree = ast.parse(text, filename=rel_posix)
    except SyntaxError:
        return deps, True

    own_mod = ""
    if rel_posix.startswith("src/"):
        rel_src = rel_posix[4:]
        parts = list(Path(rel_src).with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        own_mod = ".".join(parts)
    else:
        parts = list(Path(rel_posix).with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        own_mod = ".".join(parts)
    is_pkg = path.name == "__init__.py"
    pkg_parts = own_mod.split(".") if is_pkg else own_mod.split(".")[:-1]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _resolve_dotted(alias.name, mod_map, deps)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level > 0:
                up = node.level - 1
                prefix = pkg_parts if up == 0 else pkg_parts[: max(0, len(pkg_parts) - up)]
                base = ".".join(prefix + ([base] if base else []))
            if base:
                _resolve_dotted(base, mod_map, deps)
                for alias in node.names:
                    if alias.name != "*":
                        _resolve_dotted(f"{base}.{alias.name}", mod_map, deps)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "monika." in node.value:
            for match in _MONIKA_STR_RE.findall(node.value):
                _resolve_dotted(match, mod_map, deps)

    deps.discard(rel_posix)
    return deps, is_sentinel


def compute_merkle_sha(
    test_file: str,
    deps: set[str],
    global_salt: str,
    hasher: FileHasher,
    *,
    is_sentinel: bool,
) -> str:
    """Compute SHA-256 Merkle digest for a single test file over its full dependency closure."""
    h = hashlib.sha256()
    h.update(f"salt:{global_salt}\n".encode("utf-8"))
    h.update(f"self:{test_file}:{hasher.digest(test_file)}\n".encode("utf-8"))
    if is_sentinel:
        h.update(f"manifest:{hasher.repo_manifest_digest()}\n".encode("utf-8"))
    for dep in sorted(deps):
        h.update(f"dep:{dep}:{hasher.digest(dep)}\n".encode("utf-8"))
    return h.hexdigest()


def _open_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS file_deps (
            test_file TEXT PRIMARY KEY,
            deps_json TEXT NOT NULL,
            merkle_sha TEXT NOT NULL,
            outcome TEXT NOT NULL,
            is_sentinel INTEGER NOT NULL DEFAULT 0,
            duration_s REAL NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(file_deps)").fetchall()}
    if "is_sentinel" not in cols:
        conn.execute("DROP TABLE file_deps")
        conn.execute(
            """
            CREATE TABLE file_deps (
                test_file TEXT PRIMARY KEY,
                deps_json TEXT NOT NULL,
                merkle_sha TEXT NOT NULL,
                outcome TEXT NOT NULL,
                is_sentinel INTEGER NOT NULL DEFAULT 0,
                duration_s REAL NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS file_stat_cache (
            rel_path TEXT PRIMARY KEY,
            mtime_ns INTEGER NOT NULL,
            size INTEGER NOT NULL,
            sha256 TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS static_deps_cache (
            rel_path TEXT PRIMARY KEY,
            mtime_ns INTEGER NOT NULL,
            size INTEGER NOT NULL,
            deps_json TEXT NOT NULL,
            is_sentinel INTEGER NOT NULL
        )
        """
    )
    return conn


def _load_stat_caches(
    conn: sqlite3.Connection,
) -> tuple[dict[str, tuple[int, int, str]], dict[str, tuple[int, int, set[str], bool]]]:
    file_stats = {
        row[0]: (int(row[1]), int(row[2]), str(row[3]))
        for row in conn.execute("SELECT rel_path, mtime_ns, size, sha256 FROM file_stat_cache").fetchall()
    }
    static_stats: dict[str, tuple[int, int, set[str], bool]] = {}
    for rel, mtime_ns, size, deps_json, is_sent in conn.execute(
        "SELECT rel_path, mtime_ns, size, deps_json, is_sentinel FROM static_deps_cache"
    ).fetchall():
        try:
            deps_set = set(json.loads(deps_json))
        except ValueError:
            continue
        static_stats[str(rel)] = (int(mtime_ns), int(size), deps_set, bool(is_sent))
    return file_stats, static_stats


def _flush_stat_caches(
    conn: sqlite3.Connection,
    dirty_hashes: dict[str, tuple[int, int, str]],
    dirty_static: dict[str, tuple[int, int, set[str], bool]],
) -> None:
    if dirty_hashes:
        conn.executemany(
            """
            INSERT INTO file_stat_cache (rel_path, mtime_ns, size, sha256)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(rel_path) DO UPDATE SET
                mtime_ns = excluded.mtime_ns,
                size = excluded.size,
                sha256 = excluded.sha256
            """,
            [(rel, m, sz, sha) for rel, (m, sz, sha) in dirty_hashes.items()],
        )
    if dirty_static:
        conn.executemany(
            """
            INSERT INTO static_deps_cache (rel_path, mtime_ns, size, deps_json, is_sentinel)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(rel_path) DO UPDATE SET
                mtime_ns = excluded.mtime_ns,
                size = excluded.size,
                deps_json = excluded.deps_json,
                is_sentinel = excluded.is_sentinel
            """,
            [(rel, m, sz, json.dumps(sorted(deps)), int(sent)) for rel, (m, sz, deps, sent) in dirty_static.items()],
        )


def compute_static_closure(
    repo_root: Path,
    seed_files: set[str],
    mod_map: dict[str, str],
    direct_cache: dict[str, tuple[set[str], bool]],
    static_stat_cache: dict[str, tuple[int, int, set[str], bool]] | None = None,
    dirty_static: dict[str, tuple[int, int, set[str], bool]] | None = None,
) -> tuple[set[str], bool]:
    """Expand transitive static AST dependencies from seed_files with optional stat-keyed memoization."""
    visited: set[str] = set()
    queue = list(seed_files)
    is_sentinel = False
    while queue:
        cur = queue.pop()
        if cur in visited:
            continue
        visited.add(cur)
        if cur not in direct_cache:
            cached_pair: tuple[set[str], bool] | None = None
            st_cur = None
            if static_stat_cache is not None:
                try:
                    st_cur = (repo_root / cur).stat()
                    prev = static_stat_cache.get(cur)
                    if prev is not None and prev[0] == st_cur.st_mtime_ns and prev[1] == st_cur.st_size:
                        cached_pair = (prev[2], prev[3])
                except OSError:
                    cached_pair = (set(), True)
            if cached_pair is not None:
                direct_cache[cur] = cached_pair
            else:
                parsed = extract_direct_deps(repo_root, cur, mod_map)
                direct_cache[cur] = parsed
                if st_cur is not None and dirty_static is not None and static_stat_cache is not None:
                    entry = (st_cur.st_mtime_ns, st_cur.st_size, parsed[0], parsed[1])
                    static_stat_cache[cur] = entry
                    dirty_static[cur] = entry
        deps, sent = direct_cache[cur]
        if sent and cur in seed_files:
            is_sentinel = True
        for dep in deps:
            if dep not in visited:
                queue.append(dep)
    visited -= seed_files
    return visited, is_sentinel


def plan_smart_run(
    repo_root: Path,
    all_test_files: list[str],
    *,
    marker: str = "not live and not network",
) -> SmartPlan:
    """Compare current content hashes against the last green baseline in O(unique files) time."""
    repo_root = repo_root.resolve()
    global_salt = compute_global_salt(repo_root)
    db_path = repo_root / CACHE_DB_REL
    baseline_commit = "unknown"

    if not db_path.is_file():
        return SmartPlan(
            mode="cold_fallback",
            fallback_reason="no dependency cache found yet (first run builds baseline)",
            to_run=tuple(all_test_files),
            cached_count=0,
            global_salt=global_salt,
            merkle_map={},
            baseline_commit=baseline_commit,
        )

    try:
        conn = _open_db(db_path)
        try:
            meta_rows = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            if meta_rows.get("global_salt") != global_salt or meta_rows.get("graph_version") != GRAPH_VERSION:
                return SmartPlan(
                    mode="cold_fallback",
                    fallback_reason="global invalidation salt changed (conftest/config/migrations/native/runner)",
                    to_run=tuple(all_test_files),
                    cached_count=0,
                    global_salt=global_salt,
                    merkle_map={},
                    baseline_commit=meta_rows.get("last_commit", "unknown"),
                )
            if meta_rows.get("last_marker", "") != marker:
                return SmartPlan(
                    mode="cold_fallback",
                    fallback_reason=f"marker changed ({meta_rows.get('last_marker')!r} -> {marker!r})",
                    to_run=tuple(all_test_files),
                    cached_count=0,
                    global_salt=global_salt,
                    merkle_map={},
                    baseline_commit=meta_rows.get("last_commit", "unknown"),
                )
            baseline_commit = meta_rows.get("last_commit", "unknown")
            prev_manifest_sha = meta_rows.get("last_manifest_sha", "")
            stored_rows: dict[str, tuple[set[str], str, str, bool]] = {}
            all_paths: set[str] = set(all_test_files)
            for test_file, deps_json, prev_sha, prev_outcome, is_sent in conn.execute(
                "SELECT test_file, deps_json, merkle_sha, outcome, is_sentinel FROM file_deps"
            ).fetchall():
                try:
                    deps_set = set(json.loads(deps_json))
                except ValueError:
                    continue
                stored_rows[str(test_file)] = (deps_set, str(prev_sha), str(prev_outcome), bool(is_sent))
                all_paths.update(deps_set)

            file_stats, _ = _load_stat_caches(conn)
            prev_shas = {rel: entry[2] for rel, entry in file_stats.items()}
            hasher = FileHasher(repo_root, stat_cache=file_stats)

            # Check every unique referenced path ONCE (O(unique_files), avoiding 1.9M redundant hashes).
            changed_files: set[str] = set()
            for rel_path in all_paths:
                old_sha = prev_shas.get(rel_path)
                cur_sha = hasher.digest(rel_path)
                if old_sha is None or cur_sha != old_sha or cur_sha == "MISSING":
                    changed_files.add(rel_path)

            cur_manifest_sha = hasher.repo_manifest_digest()
            manifest_changed = cur_manifest_sha != prev_manifest_sha

            to_run: list[str] = []
            merkle_map: dict[str, str] = {}
            cached_count = 0

            for rel in all_test_files:
                row = stored_rows.get(rel)
                if row is None:
                    to_run.append(rel)
                    continue
                deps_set, prev_sha, prev_outcome, is_sentinel = row
                if prev_outcome not in ("passed", "deselected"):
                    to_run.append(rel)
                    continue
                if rel in changed_files or (deps_set & changed_files) or (is_sentinel and manifest_changed):
                    to_run.append(rel)
                    continue
                merkle_map[rel] = prev_sha
                cached_count += 1

            if hasher.dirty_stats:
                with conn:
                    _flush_stat_caches(conn, hasher.dirty_stats, {})
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError) as exc:
        return SmartPlan(
            mode="cold_fallback",
            fallback_reason=f"cache unreadable ({exc})",
            to_run=tuple(all_test_files),
            cached_count=0,
            global_salt=global_salt,
            merkle_map={},
            baseline_commit="unknown",
        )

    return SmartPlan(
        mode="smart",
        fallback_reason="",
        to_run=tuple(to_run),
        cached_count=cached_count,
        global_salt=global_salt,
        merkle_map=merkle_map,
        baseline_commit=baseline_commit,
    )


def update_smart_cache(
    repo_root: Path,
    global_salt: str,
    file_results: dict[str, dict[str, object]],
    *,
    full_cold_run: bool,
    marker: str = "not live and not network",
) -> None:
    """Persist content-addressed Merkle hashes and dynamic+static dependencies for executed test files."""
    repo_root = repo_root.resolve()
    mod_map = build_module_map(repo_root)
    direct_cache: dict[str, tuple[set[str], bool]] = {}
    now_iso = datetime.now(UTC).isoformat()
    commit = _git_short_head(repo_root)

    conn = _open_db(repo_root / CACHE_DB_REL)
    try:
        file_stats, static_stats = _load_stat_caches(conn)
        hasher = FileHasher(repo_root, stat_cache=file_stats)
        cur_manifest_sha = hasher.repo_manifest_digest()
        dirty_static: dict[str, tuple[int, int, set[str], bool]] = {}
        rows_to_upsert: list[tuple[str, str, str, str, int, float, str]] = []
        for rel, info in file_results.items():
            raw_deps = info.get("deps")
            dyn_deps = {str(d) for d in raw_deps} if isinstance(raw_deps, list) else set()
            dyn_deps = {d for d in dyn_deps if d != rel and (repo_root / d).is_file()}
            static_deps, is_sentinel = compute_static_closure(
                repo_root, {rel}, mod_map, direct_cache, static_stats, dirty_static
            )
            all_deps = sorted((dyn_deps | static_deps) - {rel})
            outcome = str(info.get("outcome", "failed"))
            duration_s = float(info.get("duration_s", 0.0))
            merkle_sha = compute_merkle_sha(rel, set(all_deps), global_salt, hasher, is_sentinel=is_sentinel)
            rows_to_upsert.append(
                (rel, json.dumps(all_deps), merkle_sha, outcome, int(is_sentinel), duration_s, now_iso)
            )

        with conn:
            if full_cold_run:
                conn.execute("DELETE FROM file_deps")
            conn.executemany(
                """
                INSERT INTO file_deps (test_file, deps_json, merkle_sha, outcome, is_sentinel, duration_s, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(test_file) DO UPDATE SET
                    deps_json = excluded.deps_json,
                    merkle_sha = excluded.merkle_sha,
                    outcome = excluded.outcome,
                    is_sentinel = excluded.is_sentinel,
                    duration_s = excluded.duration_s,
                    updated_at = excluded.updated_at
                """,
                rows_to_upsert,
            )
            _flush_stat_caches(conn, hasher.dirty_stats, dirty_static)
            meta_updates = (
                ("global_salt", global_salt),
                ("graph_version", GRAPH_VERSION),
                ("last_commit", commit),
                ("last_marker", marker),
                ("last_manifest_sha", cur_manifest_sha),
            )
            conn.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                meta_updates,
            )
    finally:
        conn.close()


def load_file_durations(repo_root: Path) -> dict[str, float]:
    """Load persisted per-file historical durations for LPT shard balancing."""
    target = repo_root / DURATIONS_REL
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): max(0.0, float(v)) for k, v in data.items()}
    except OSError, ValueError, TypeError:
        pass
    return {}


def save_file_durations(repo_root: Path, updates: dict[str, float]) -> None:
    """Atomically merge and persist per-file durations."""
    merged = load_file_durations(repo_root)
    merged.update({k: round(max(0.0, float(v)), 4) for k, v in updates.items()})
    target = repo_root / DURATIONS_REL
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(merged, indent=None, sort_keys=True), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        return
