"""
Canonical application path resolution for Monika Trading Agent.
Provides CWD-invariant absolute paths for data, logs, configs, and repository root.
"""

import functools
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Optional, Union


def _resolve_repo_root() -> Path:
    """Find the canonical repository root by searching upward for project markers."""
    p = Path(__file__).resolve()
    for parent in p.parents:
        if (parent / "pyproject.toml").is_file() and (parent / "src").is_dir():
            return parent
    return p.parents[3]  # fallback for src/monika/core layout


REPO_ROOT = _resolve_repo_root()


def is_packaged_runtime() -> bool:
    """Return True when running from a packaged/standalone bundle rather than a git checkout."""
    raw = os.environ.get("MONIKA_PACKAGED", "").strip().lower()
    if raw in ("1", "true", "yes"):
        return True
    if bool(getattr(sys, "frozen", False)):
        return True
    return not ((REPO_ROOT / "pyproject.toml").is_file() and (REPO_ROOT / "src").is_dir())


def _is_isolated_runtime() -> bool:
    """Return True when MONIKA_HOME is set or executing as a packaged runtime."""
    return bool(os.environ.get("MONIKA_HOME", "").strip()) or is_packaged_runtime()


def get_default_monika_home() -> Path:
    """Return platform-standard persistent user directory for Monika."""
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return Path(local_app_data) / "Monika"
        return Path.home() / "AppData" / "Local" / "Monika"
    xdg_data = os.environ.get("XDG_DATA_HOME")
    if xdg_data:
        return Path(xdg_data) / "monika"
    return Path.home() / ".local" / "share" / "monika"


def _resolve_base_dir() -> Path:
    """Resolve active base directory respecting MONIKA_HOME and packaged runtime isolation."""
    monika_home = os.environ.get("MONIKA_HOME", "").strip()
    if monika_home:
        return Path(monika_home).resolve()
    if is_packaged_runtime():
        return get_default_monika_home().resolve()
    return REPO_ROOT


BASE_DIR = _resolve_base_dir()
TRADING_AGENT_DIR = BASE_DIR


# Core runtime directories (always absolute, never dependent on current working directory)
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = BASE_DIR / "logs"
CONFIG_DIR = BASE_DIR / "config"
PROFILES_DIR = BASE_DIR / "profiles"
SUBAGENT_LOGS_DIR = LOGS_DIR / "subagents"

PACKAGE_ROOT = Path(__file__).resolve().parents[1]  # src/monika
SKILLS_DIR = BASE_DIR / "skills"
BUILTIN_SKILLS_DIR = SKILLS_DIR
USER_SKILLS_DIR = SKILLS_DIR
STATIC_SKILLS_DIR = REPO_ROOT / "skills"
STATIC_STRATEGIES_DIR = PACKAGE_ROOT / "application" / "analysis" / "strategies" / "synthesized"
RUNTIME_SKILLS_DIR = DATA_DIR / "runtime_skills"
RUNTIME_STRATEGIES_DIR = DATA_DIR / "runtime_strategies"
RUNTIME_PLAYBOOKS_DIR = RUNTIME_SKILLS_DIR / "playbooks"

CANONICAL_CONFIG_SEEDS: tuple[str, ...] = (
    "MACRO_REALITY.md",
    "TRADING_SOUL.md",
    "historical_macro_milestones.json",
    "models.seed.yaml",
    "plugin_catalog.yaml",
    "settings.example.yaml",
    "strategy_evidence_seed.json",
    "workspace_presets.json",
    "universes/us_equities_303.json",
)


def get_repo_root() -> Path:
    """Return repository root directory."""
    return REPO_ROOT


def get_base_dir() -> Path:
    """Return active base directory (respecting MONIKA_HOME or packaged runtime)."""
    if _is_isolated_runtime():
        return _resolve_base_dir()
    return BASE_DIR


def get_data_dir() -> Path:
    """Return canonical data directory (respecting MONIKA_DATA_DIR / MONIKA_HOME), ensuring it exists."""
    monika_data_dir = os.environ.get("MONIKA_DATA_DIR", "").strip()
    if monika_data_dir:
        resolved = Path(monika_data_dir).resolve()
    elif _is_isolated_runtime():
        resolved = _resolve_base_dir() / "data"
    else:
        resolved = DATA_DIR
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def get_default_mt5_common_dir() -> Path:
    """Return canonical MT5 Common/Files directory (Layer 0 helper safe for application/infrastructure reuse)."""
    import platform

    env_path = os.getenv("MT5_COMMON_FILES_PATH", "").strip()
    if env_path:
        return Path(env_path)
    if platform.system() == "Windows":
        appdata = os.path.expandvars(r"%APPDATA%\MetaQuotes\Terminal\Common\Files")
        if appdata and "%APPDATA%" not in appdata:
            return Path(appdata)
    return get_data_dir() / "mt5_common"


def get_logs_dir() -> Path:
    """Return canonical logs directory (respecting MONIKA_LOGS_DIR / MONIKA_HOME), ensuring it exists."""
    monika_logs_dir = os.environ.get("MONIKA_LOGS_DIR", "").strip()
    if monika_logs_dir:
        resolved = Path(monika_logs_dir).resolve()
    elif _is_isolated_runtime():
        resolved = _resolve_base_dir() / "logs"
    else:
        resolved = LOGS_DIR
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def get_config_dir() -> Path:
    """Return canonical config directory (respecting MONIKA_CONFIG_DIR / MONIKA_HOME), ensuring it exists."""
    monika_config_dir = os.environ.get("MONIKA_CONFIG_DIR", "").strip()
    if monika_config_dir:
        resolved = Path(monika_config_dir).resolve()
    elif _is_isolated_runtime():
        resolved = _resolve_base_dir() / "config"
    else:
        resolved = CONFIG_DIR
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def get_profiles_dir() -> Path:
    """Return canonical profiles directory, ensuring it exists."""
    resolved = (_resolve_base_dir() / "profiles") if _is_isolated_runtime() else PROFILES_DIR
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def get_subagent_logs_dir() -> Path:
    """Return canonical subagent logs directory, ensuring it exists."""
    resolved = (
        (get_logs_dir() / "subagents")
        if (_is_isolated_runtime() or os.environ.get("MONIKA_LOGS_DIR", "").strip())
        else SUBAGENT_LOGS_DIR
    )
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def get_builtin_skills_dir() -> Path:
    """Return canonical skills directory (backward compatibility alias)."""
    resolved = (_resolve_base_dir() / "skills") if _is_isolated_runtime() else SKILLS_DIR
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def get_skills_dir() -> Path:
    """Return canonical skills directory, ensuring it exists."""
    resolved = (_resolve_base_dir() / "skills") if _is_isolated_runtime() else SKILLS_DIR
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def get_static_skills_dir() -> Path:
    """Return immutable git-tracked static skills directory (anchored to REPO_ROOT)."""
    return STATIC_SKILLS_DIR


def get_static_strategies_dir() -> Path:
    """Return immutable git-tracked static synthesized strategies directory."""
    return STATIC_STRATEGIES_DIR


def get_runtime_skills_dir() -> Path:
    """Return dynamic runtime skills directory inside DATA_DIR (respecting MONIKA_RUNTIME_DATA_DIR)."""
    override = os.environ.get("MONIKA_RUNTIME_DATA_DIR")
    base = Path(override).resolve() if override else get_data_dir()
    p = base / "runtime_skills"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_runtime_strategies_dir() -> Path:
    """Return dynamic runtime strategies directory inside DATA_DIR."""
    override = os.environ.get("MONIKA_RUNTIME_DATA_DIR")
    base = Path(override).resolve() if override else get_data_dir()
    p = base / "runtime_strategies"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_runtime_playbooks_dir() -> Path:
    """Return dynamic runtime playbooks directory inside runtime skills."""
    p = get_runtime_skills_dir() / "playbooks"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_runtime_models_dir() -> Path:
    """Return dynamic runtime models directory inside DATA_DIR (respecting MONIKA_RUNTIME_DATA_DIR)."""
    override = os.environ.get("MONIKA_RUNTIME_DATA_DIR")
    base = Path(override).resolve() if override else get_data_dir()
    p = base / "runtime_models"
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_monika_env_file() -> Path:
    """Return canonical active .env path anchored to MONIKA_HOME / BASE_DIR."""
    return (get_base_dir() / ".env").resolve()


def load_monika_dotenv(
    *,
    override: bool = False,
    fallback_paths: tuple[Union[str, os.PathLike[str]], ...] = (),
) -> bool:
    """Load `.env` isolated to `MONIKA_HOME` when packaged/isolated, else CWD + fallbacks."""
    import dotenv

    if _is_isolated_runtime():
        env_path = get_monika_env_file()
        if env_path.is_file():
            return bool(dotenv.load_dotenv(dotenv_path=env_path, override=override))
        return False

    loaded = bool(dotenv.load_dotenv(override=override))
    for path_item in fallback_paths:
        if dotenv.load_dotenv(path_item, override=override):
            loaded = True
    return loaded


def get_tier_marker_path() -> Path:
    """Return canonical .monika_tier marker file anchored to MONIKA_HOME / BASE_DIR."""
    return (get_base_dir() / ".monika_tier").resolve()


def get_alembic_migrations_dir() -> Path:
    """Return packaged Alembic migrations directory inside PACKAGE_ROOT."""
    return (PACKAGE_ROOT / "infrastructure" / "database" / "migrations").resolve()


def get_quarantine_dir() -> Path:
    """Return runtime strategy quarantine directory inside active data directory."""
    return (get_data_dir() / "quarantine").resolve()


def get_node_identity_path() -> Path:
    """Return persistent node_identity.json path inside active data directory."""
    return (get_data_dir() / "node_identity.json").resolve()


def get_backups_dir() -> Path:
    """Return persistent backups directory inside active base directory."""
    backups = (get_base_dir() / "backups").resolve()
    backups.mkdir(parents=True, exist_ok=True)
    return backups


def get_config_seed_dir() -> Path:
    """Return factory config seed directory (override -> packaged config_seed -> repo config/)."""
    env_seed = os.environ.get("MONIKA_CONFIG_SEED_DIR", "").strip()
    if env_seed:
        return Path(env_seed).resolve()
    packaged_seed = (PACKAGE_ROOT / "config_seed").resolve()
    if packaged_seed.is_dir():
        return packaged_seed
    return (get_repo_root() / "config").resolve()


def seed_monika_home_configs(
    target_config_dir: Optional[Path] = None,
    seed_dir: Optional[Path] = None,
) -> list[str]:
    """Idempotently populate MONIKA_HOME/config from factory seeds without overwriting user files."""
    if target_config_dir is None and not _is_isolated_runtime() and not os.environ.get("MONIKA_CONFIG_DIR", "").strip():
        return []

    dst_dir = Path(target_config_dir).resolve() if target_config_dir is not None else get_config_dir().resolve()
    src_dir = Path(seed_dir).resolve() if seed_dir is not None else get_config_seed_dir().resolve()
    if src_dir == dst_dir or not src_dir.is_dir():
        return []

    dst_dir.mkdir(parents=True, exist_ok=True)
    seeded: list[str] = []
    for rel_item in CANONICAL_CONFIG_SEEDS:
        src_file = src_dir / rel_item
        dst_file = dst_dir / rel_item
        if src_file.is_file() and not dst_file.exists():
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
            seeded.append(rel_item)

    settings_dst = dst_dir / "settings.yaml"
    settings_ex = dst_dir / "settings.example.yaml"
    if not settings_dst.exists() and settings_ex.is_file():
        shutil.copy2(settings_ex, settings_dst)
        seeded.append("settings.yaml")
    return seeded


def get_models_seed_path() -> Path:
    """Return factory baseline catalog path (`config/models.seed.yaml`)."""
    cfg_seed = (get_config_dir() / "models.seed.yaml").resolve()
    if cfg_seed.is_file():
        return cfg_seed
    seed_dir_file = (get_config_seed_dir() / "models.seed.yaml").resolve()
    if seed_dir_file.is_file():
        return seed_dir_file
    return (get_repo_root() / "config" / "models.seed.yaml").resolve()


def resolve_models_catalog_path() -> Path:
    """Resolve active `models.yaml` path mirroring active profile selection before canonical `config/`."""
    marker_candidates = [get_profiles_dir() / "active_profile"]
    if not _is_isolated_runtime():
        marker_candidates.insert(0, Path("profiles/active_profile"))
    for marker in marker_candidates:
        if marker.exists():
            cand_dir: Optional[Path] = None
            try:
                p_name = marker.read_text(encoding="utf-8").strip()
                if p_name and p_name != "default":
                    cand_dir = marker.parent / p_name
                    if (cand_dir / "models.yaml").is_file() or (cand_dir / "settings.yaml").is_file():
                        return (cand_dir / "models.yaml").resolve()
            except OSError as exc:
                import logging as _logging

                _logging.getLogger(__name__).debug("Skipping unreachable models.yaml candidate %s: %s", cand_dir, exc)
    return (get_config_dir() / "models.yaml").resolve()


def get_state_dir() -> Path:
    """Return canonical ADR-004 runtime auxiliary SQLite state directory (``<data_dir>/state``)."""
    state_dir = get_data_dir() / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir


def get_session_db_path() -> Path:
    """Return canonical ADR-004 path for ``session_db.sqlite``."""
    return get_state_dir() / "session_db.sqlite"


def get_checkpoints_db_path() -> Path:
    """Return canonical ADR-004 path for LangGraph ``checkpoints.sqlite``."""
    return get_state_dir() / "checkpoints.sqlite"


def get_harness_state_db_path() -> Path:
    """Return canonical ADR-004 path for ``harness_state.db``."""
    return get_state_dir() / "harness_state.db"


def atomic_write_text(
    target: Union[str, Path],
    content: str,
    encoding: str = "utf-8",
    max_retries: int = 3,
    *,
    fsync: bool = True,
) -> None:
    """
    Atomically writes text using a temporary file, optional fsync, and os.replace with backoff retry.
    Prevents 0-byte truncation poisoning and Windows WinError 32 file lock conflicts.
    """
    target_path = Path(target).resolve()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.parent / f".tmp_{uuid.uuid4().hex}"
    try:
        with open(tmp_path, "w", encoding=encoding) as f:
            f.write(content)
            f.flush()
            if fsync:
                os.fsync(f.fileno())
        for attempt in range(max_retries):
            try:
                os.replace(tmp_path, target_path)
                break
            except PermissionError, OSError:
                if attempt == max_retries - 1:
                    raise
                time.sleep(0.05 * (2**attempt))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError as exc:
                import logging as _logging

                _logging.getLogger(__name__).debug("Atomic .env temp file unlink skipped: %s", exc)


def resolve_data_path(rel_or_name: str) -> Path:
    """Resolve a filename or sub-path safely inside the canonical data directory."""
    data_root = get_data_dir().resolve()
    clean_name = rel_or_name.replace("\\", "/").replace("trading-agent/data/", "").lstrip("/")
    target = (data_root / Path(clean_name)).resolve()
    if not target.is_relative_to(data_root):
        raise ValueError(f"Path traversal outside data directory rejected: {rel_or_name}")
    if not target.exists():
        repo_root_data = (REPO_ROOT / "data").resolve()
        repo_data = (repo_root_data / Path(clean_name)).resolve()
        if repo_data.is_relative_to(repo_root_data) and repo_data.exists():
            return repo_data
    return target


def resolve_config_path(rel_or_name: str) -> Path:
    """Resolve a config filename safely inside active config/ first, then seed/repo config/."""
    cfg_root = get_config_dir().resolve()
    clean_name = rel_or_name.replace("\\", "/").replace("trading-agent/config/", "").lstrip("/")
    target = (cfg_root / Path(clean_name)).resolve()
    if not target.is_relative_to(cfg_root):
        raise ValueError(f"Path traversal outside config directory rejected: {rel_or_name}")
    if target.exists():
        return target
    if _is_isolated_runtime():
        seed_root = get_config_seed_dir().resolve()
        seed_cfg = (seed_root / Path(clean_name)).resolve()
        if seed_cfg.is_relative_to(seed_root) and seed_cfg.exists():
            return seed_cfg
    repo_cfg_root = (REPO_ROOT / "config").resolve()
    repo_cfg = (repo_cfg_root / Path(clean_name)).resolve()
    if repo_cfg.is_relative_to(repo_cfg_root) and repo_cfg.exists():
        return repo_cfg
    return target


@functools.lru_cache(maxsize=1)
def load_curated_equity_universe_file() -> tuple[frozenset[str], frozenset[str]]:
    """Load exact & canonical US equity CFD symbols from curated config/universes/us_equities_303.json."""
    exact: set[str] = set()
    canonical: set[str] = set()
    if _is_isolated_runtime() or os.environ.get("MONIKA_CONFIG_DIR", "").strip():
        cand = get_config_dir() / "universes" / "us_equities_303.json"
        cfg_path: Path = cand if cand.is_file() else (get_config_seed_dir() / "universes" / "us_equities_303.json")
    else:
        cfg_path = get_repo_root() / "config" / "universes" / "us_equities_303.json"
    if cfg_path.is_file():
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        for row in data.get("symbols", []):
            raw_s = str(row.get("symbol", "")).strip().upper()
            canon_s = str(row.get("canonical", "")).strip().upper()
            if raw_s:
                exact.add(raw_s)
                canon_stripped = raw_s.lstrip("#_").split(".")[0]
                if canon_stripped:
                    canonical.add(canon_stripped)
                    canonical.add(canon_stripped.replace("-", ""))
            if canon_s:
                base_canon = canon_s.split(".")[0]
                canonical.add(base_canon)
                canonical.add(base_canon.replace("-", ""))
    return frozenset(exact), frozenset(canonical)
