"""
Atomic YAML configuration writer with comment preservation, fsync, and automatic backups.
"""

import logging
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Union

import yaml

logger = logging.getLogger("TradingAgent.Config.AtomicWriter")
_FAST_YAML_DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)

# Regexes to detect scalar strings that PyYAML / YAML 1.1 coerces into int/bool if unquoted:
# - Sexagesimal time strings: "15:00", "07:00", "20:00:00"
RE_SEXAGESIMAL = re.compile(r"^\d{1,2}:[0-5]\d(:[0-5]\d)?$")
# - Numeric strings with leading zeroes: "088691", "099741"
RE_LEADING_ZERO = re.compile(r"^0\d+$")
# - YAML 1.1 boolean/null keywords: "yes", "no", "y", "n", "on", "off", "true", "false", "null"
RE_YAML_SPECIAL = re.compile(r"^(y|n|yes|no|on|off|true|false|null)$", re.IGNORECASE)

try:
    from ruamel.yaml.scalarstring import SingleQuotedScalarString

    def _single_quote_representer(dumper, data):
        return dumper.represent_scalar("tag:yaml.org,2002:str", str(data), style="'")

    yaml.add_representer(SingleQuotedScalarString, _single_quote_representer)
    yaml.add_representer(SingleQuotedScalarString, _single_quote_representer, Dumper=yaml.SafeDumper)
except ImportError as exc:
    logger.debug("ruamel.yaml representer registration skipped; optional package missing: %s", exc)


class AtomicConfigWriter:
    """Safely updates or writes YAML configuration files atomically without destroying comments."""

    DEFAULT_MAX_BACKUPS = 10

    @staticmethod
    def _atomic_replace(src: str, dst: str, max_retries: int = 5, initial_delay: float = 0.02) -> None:
        """Atomically replaces src with dst, with exponential backoff for Windows file locking."""
        import time

        for attempt in range(max(max_retries - 1, 0)):
            try:
                os.replace(src, dst)
                return
            except OSError:
                time.sleep(initial_delay * (2**attempt))
        os.replace(src, dst)

    def __init__(self, config_path: Optional[str] = None):
        self.config_path = config_path

    def _resolve_target_path(self) -> Path:
        from monika.core.paths import get_base_dir, get_config_dir, get_repo_root, is_packaged_runtime

        if self.config_path is None:
            return get_config_dir() / "settings.yaml"
        p = Path(self.config_path)
        if p.is_absolute():
            return p
        base_dir = (
            get_base_dir() if (os.environ.get("MONIKA_HOME", "").strip() or is_packaged_runtime()) else get_repo_root()
        )
        return base_dir / p

    def update_setting(self, dot_key: str, value: Any, *, validate: bool = False) -> bool:
        """Instance method to update a single dotted key path atomically, preserving comments."""
        target_path = self._resolve_target_path()

        parts = dot_key.split(".")
        curr_delta: dict[str, Any] = {}
        temp = curr_delta
        for p_elem in parts[:-1]:
            temp[p_elem] = {}
            temp = temp[p_elem]

        val = value
        if isinstance(val, str):
            if val.lower() == "true":
                val = True
            elif val.lower() == "false":
                val = False
            else:
                try:
                    val = int(val)
                except ValueError:
                    try:
                        val = float(val)
                    except ValueError as exc:
                        logger.debug("Scalar YAML override value left as string for %r: %s", val, exc)
        temp[parts[-1]] = val

        if validate:
            from monika.core.config._dict_utils import deep_merge
            from monika.core.config.schemas import TradingAgentConfig

            existing: dict[str, Any] = {}
            if target_path.exists():
                raw_loaded = yaml.safe_load(target_path.read_text(encoding="utf-8"))
                if isinstance(raw_loaded, dict):
                    existing = raw_loaded
            TradingAgentConfig.model_validate(deep_merge(existing, curr_delta))

        self.update_in_place(target_path, curr_delta, create_backup=True)
        logger.info(f"[AtomicConfigWriter] Atomically updated {dot_key} = {val} in {target_path} (comments preserved)")
        return True

    @classmethod
    def _sanitize_scalars(cls, data: Any) -> Any:
        """
        Wraps scalar strings vulnerable to YAML 1.1 sexagesimal/octal coercion
        (such as '15:00' or '088691') into SingleQuotedScalarString.
        """
        try:
            from ruamel.yaml.scalarstring import SingleQuotedScalarString
        except ImportError:
            return data

        if isinstance(data, str):
            if RE_SEXAGESIMAL.match(data) or RE_LEADING_ZERO.match(data) or RE_YAML_SPECIAL.match(data):
                return SingleQuotedScalarString(data)
            return data
        elif isinstance(data, dict):
            return {k: cls._sanitize_scalars(v) for k, v in data.items()}
        elif isinstance(data, list):
            return [cls._sanitize_scalars(item) for item in data]
        return data

    @classmethod
    def _is_env_template(cls, val: Any) -> bool:
        """Check if value is an environment variable template string like ${VAR} or ${VAR:default}."""
        if isinstance(val, str):
            s = val.strip()
            return s.startswith("${") and s.endswith("}")
        return False

    @classmethod
    def _sync_dict_to_ruamel(cls, dest: Any, src: dict[str, Any], preserve_env_templates: bool = True) -> None:
        """Recursively synchronizes a dictionary into a ruamel.yaml CommentedMap while preserving comments."""
        if not hasattr(dest, "items"):
            return
        for k, v in src.items():
            if preserve_env_templates and k in dest and cls._is_env_template(dest[k]):
                if isinstance(v, str) and not cls._is_env_template(v):
                    continue
            if k in dest and isinstance(dest[k], dict) and isinstance(v, dict):
                cls._sync_dict_to_ruamel(dest[k], v, preserve_env_templates=preserve_env_templates)
            else:
                dest[k] = v
        for k in list(dest.keys()):
            if k not in src:
                del dest[k]

    @classmethod
    def backup(cls, path: Union[str, Path], max_backups: int = DEFAULT_MAX_BACKUPS) -> Path | None:
        """Creates a timestamped backup of the target config file in a 'backups' subdirectory."""
        target = Path(path).resolve()
        if not target.exists():
            return None

        backup_dir = target.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_path = backup_dir / f"{target.stem}_{timestamp}{target.suffix}"

        try:
            shutil.copy2(str(target), str(backup_path))
            logger.debug(f"Created config backup at {backup_path}")

            # Prune older backups beyond max_backups
            pattern = f"{target.stem}_*{target.suffix}"
            existing_backups = sorted(backup_dir.glob(pattern), key=lambda p: p.stat().st_mtime)
            if len(existing_backups) > max_backups:
                for old in existing_backups[:-max_backups]:
                    try:
                        old.unlink(missing_ok=True)
                    except OSError as exc:
                        logger.debug("Old config backup rotation unlink failed for %s: %s", old, exc)
            return backup_path
        except Exception as e:
            logger.warning(f"Failed to create config backup for {target}: {e}")
            return None

    @classmethod
    def write(
        cls,
        path: Union[str, Path],
        data: dict[str, Any],
        *,
        create_backup: bool = True,
        preserve_comments: bool = True,
    ) -> Path:
        """
        Atomically writes full data dict to YAML path using temporary file and atomic replace.
        Prefers ruamel.yaml for comment preservation when `preserve_comments=True`; falls back to PyYAML
        and uses C-accelerated SafeDumper directly for bulk machine-generated catalogs when False.
        """
        target = Path(path).resolve()
        config_dir = target.parent
        config_dir.mkdir(parents=True, exist_ok=True)

        from monika.core.config.file_lock import config_file_lock

        with config_file_lock(config_dir):
            cls._write_locked(
                target,
                config_dir,
                data,
                create_backup=create_backup,
                preserve_comments=preserve_comments,
            )

        logger.info(f"Atomically wrote config to {target}")
        return target

    @classmethod
    def _write_locked(
        cls,
        target: Path,
        config_dir: Path,
        data: dict[str, Any],
        *,
        create_backup: bool,
        preserve_comments: bool = True,
    ) -> None:
        """Execute atomic YAML write while holding the directory config lock."""
        if create_backup and target.exists():
            cls.backup(target)

        ruamel_success = False
        temp_name = None
        if preserve_comments:
            try:
                from ruamel.yaml import YAML

                ryaml = YAML()
                ryaml.preserve_quotes = True

                sanitized_data = cls._sanitize_scalars(data)
                dump_data = sanitized_data

                if target.exists():
                    try:
                        with open(target, encoding="utf-8") as f:
                            doc = ryaml.load(f)
                        if isinstance(doc, dict):
                            cls._sync_dict_to_ruamel(doc, sanitized_data)
                            dump_data = doc
                    except Exception as read_err:
                        logger.debug(f"Failed loading existing AST for comment preservation ({read_err})")

                with tempfile.NamedTemporaryFile("w", dir=str(config_dir), delete=False, encoding="utf-8") as tf:
                    temp_name = tf.name
                    ryaml.dump(dump_data, tf)
                    tf.flush()
                    os.fsync(tf.fileno())

                cls._atomic_replace(temp_name, str(target))
                ruamel_success = True
            except Exception as r_err:
                logger.debug(f"ruamel.yaml atomic write failed ({r_err}), falling back to yaml.dump")
                if temp_name and os.path.exists(temp_name):
                    try:
                        os.remove(temp_name)
                    except OSError as exc:
                        logger.debug("AtomicWriter temp cleanup failed for %s: %s", temp_name, exc)

        if not ruamel_success:
            fallback_temp = None
            dumper = yaml.SafeDumper if preserve_comments else _FAST_YAML_DUMPER
            try:
                with tempfile.NamedTemporaryFile("w", dir=str(config_dir), delete=False, encoding="utf-8") as tf:
                    fallback_temp = tf.name
                    yaml.dump(data, tf, Dumper=dumper, default_flow_style=False, sort_keys=False, allow_unicode=True)
                    tf.flush()
                    os.fsync(tf.fileno())
                cls._atomic_replace(fallback_temp, str(target))
            finally:
                if fallback_temp and os.path.exists(fallback_temp):
                    try:
                        os.remove(fallback_temp)
                    except OSError as exc:
                        logger.debug("AtomicWriter fallback temp cleanup failed for %s: %s", fallback_temp, exc)

        logger.info(f"Atomically wrote config to {target}")

    @classmethod
    def update_in_place(
        cls,
        path: Union[str, Path],
        update_dict: dict[str, Any],
        *,
        create_backup: bool = True,
    ) -> Path:
        """
        Selectively merges update_dict into an existing YAML file while strictly preserving
        comments, formatting, and quotes via ruamel.yaml round-trip AST editing.
        """
        target = Path(path).resolve()
        config_dir = target.parent
        config_dir.mkdir(parents=True, exist_ok=True)

        from monika.core.config.file_lock import config_file_lock

        with config_file_lock(config_dir):
            cls._update_in_place_locked(target, config_dir, update_dict, create_backup=create_backup)

        logger.info(f"Atomically updated config in {target} (comments preserved)")
        return target

    @classmethod
    def _update_in_place_locked(
        cls,
        target: Path,
        config_dir: Path,
        update_dict: dict[str, Any],
        *,
        create_backup: bool,
    ) -> None:
        """Execute round-trip YAML merge while holding the directory config lock."""
        if create_backup and target.exists():
            cls.backup(target)

        from ruamel.yaml import YAML

        ryaml = YAML()
        ryaml.preserve_quotes = True

        if target.exists():
            with open(target, encoding="utf-8") as f:
                loaded_doc = ryaml.load(f)
                doc = loaded_doc if isinstance(loaded_doc, dict) else {}
        else:
            doc = {}

        sanitized_update = cls._sanitize_scalars(update_dict)

        def _recursive_merge(dest: Any, src: dict[str, Any]):
            for k, v in src.items():
                if k in dest and cls._is_env_template(dest[k]) and isinstance(v, str) and not cls._is_env_template(v):
                    continue
                if isinstance(v, dict) and isinstance(dest.get(k), dict):
                    _recursive_merge(dest[k], v)
                else:
                    dest[k] = v

        _recursive_merge(doc, sanitized_update)

        temp_name = None
        try:
            with tempfile.NamedTemporaryFile("w", dir=str(config_dir), delete=False, encoding="utf-8") as tf:
                temp_name = tf.name
                ryaml.dump(doc, tf)
                tf.flush()
                os.fsync(tf.fileno())
            cls._atomic_replace(temp_name, str(target))
        finally:
            if temp_name and os.path.exists(temp_name):
                try:
                    os.remove(temp_name)
                except OSError as exc:
                    logger.debug("AtomicWriter update temp cleanup failed for %s: %s", temp_name, exc)
