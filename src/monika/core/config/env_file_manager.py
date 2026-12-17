# ==============================================================================
# Package: monika.core.config
# File: env_file_manager.py
# ==============================================================================

"""
Atomic .env file manager.
Safely reads and updates key-value pairs in environment configuration files
while preserving existing comments, whitespace, and ordering without corrupting formatting.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from monika.core.paths import get_monika_env_file, get_profiles_dir, get_repo_root, is_packaged_runtime

logger = logging.getLogger("TradingAgent.Utils.EnvFileManager")


class EnvFileManager:
    """Atomic updater and validator for environment configuration files."""

    @staticmethod
    def get_default_env_path() -> str:
        """Returns the canonical root .env file path respecting MONIKA_HOME."""
        if os.environ.get("MONIKA_HOME", "").strip() or is_packaged_runtime():
            return str(get_monika_env_file())
        return str(get_repo_root() / ".env")

    @classmethod
    def get_active_env_path(cls) -> str:
        """Resolve .env path respecting active ProfileManager profile before root .env."""
        marker_candidates = [get_profiles_dir() / "active_profile"]
        if not os.environ.get("MONIKA_HOME", "").strip() and not is_packaged_runtime():
            marker_candidates.insert(0, Path("profiles/active_profile"))
        for marker in marker_candidates:
            if marker.is_file():
                try:
                    profile_name = marker.read_text(encoding="utf-8").strip()
                    if profile_name and profile_name != "default":
                        profile_env = marker.parent / profile_name / ".env"
                        if profile_env.exists() or (marker.parent / profile_name).is_dir():
                            return str(profile_env)
                except OSError as exc:
                    logger.debug("Active profile marker lookup failed: %s", exc)
        return cls.get_default_env_path()

    @staticmethod
    def _format_env_value(val: str) -> str:
        """Quote and escape .env values safely for python-dotenv."""
        if any(c in val for c in (" ", "#", '"', "'", "\n", "\\", "$", "=")) or val != val.strip():
            escaped_val = val.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
            return f'"{escaped_val}"'
        return val

    @classmethod
    def _get_write_lock(cls):
        import threading

        _env_lock = getattr(cls, "_write_lock", None)
        if _env_lock is None:
            _env_lock = threading.RLock()
            setattr(cls, "_write_lock", _env_lock)
        return _env_lock

    @staticmethod
    def _restrict_temp_file_permissions(path: Path) -> None:
        try:
            from monika.core.security.credential_vault import _EncryptedFileVault

            _EncryptedFileVault._restrict_file_permissions(path)
        except Exception as exc:
            logger.debug("ACL restriction on .env skipped: %s", exc)

    @classmethod
    def update_env_values(
        cls,
        updates: Dict[str, str],
        env_path: Optional[str] = None,
        *,
        allow_bootstrap_vars: bool = False,
    ) -> bool:
        """
        Atomically updates or inserts key-value pairs into the target .env file.
        Preserves existing comments, blank lines, and line ordering.
        """
        from monika.core.config.security import validate_env_mutation

        for key, val in updates.items():
            if not isinstance(val, str):
                val = str(val)
            validate_env_mutation(key, value=val, allow_bootstrap_vars=allow_bootstrap_vars)
            if "\n" in val or "\r" in val:
                raise ValueError(f"Environment variable value for '{key}' cannot contain literal newline characters.")

        target_path = env_path or cls.get_default_env_path()
        with cls._get_write_lock():
            lines: List[str] = []
            if os.path.exists(target_path):
                try:
                    with open(target_path, "r", encoding="utf-8", errors="replace") as f:
                        lines = f.readlines()
                except Exception as e:
                    logger.error(f"Failed to read existing env file {target_path}: {e}")
                    return False

            remaining_updates = {k: (v if isinstance(v, str) else str(v)) for k, v in updates.items()}
            new_lines: List[str] = []
            key_pattern = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=")

            for line in lines:
                match = key_pattern.match(line.strip())
                if match:
                    key = match.group(1)
                    if key in remaining_updates:
                        val = remaining_updates.pop(key)
                        new_lines.append(f"{key}={cls._format_env_value(val)}\n")
                        continue
                new_lines.append(line if line.endswith("\n") else f"{line}\n")

            if remaining_updates:
                if new_lines and not new_lines[-1].strip() == "":
                    new_lines.append("\n")
                new_lines.append("# Added by Setup Wizard\n")
                for key, val in remaining_updates.items():
                    new_lines.append(f"{key}={cls._format_env_value(val)}\n")

            ok = cls._atomic_write_lines(target_path, new_lines)
            if ok:
                logger.info(f"Successfully updated {len(updates)} key(s) in {target_path}")
            return ok

    @classmethod
    def _atomic_write_lines(cls, target_path: str, new_lines: List[str]) -> bool:
        import time

        target_dir = os.path.dirname(os.path.abspath(target_path))
        os.makedirs(target_dir, exist_ok=True)
        with cls._get_write_lock():
            tmp_path: Optional[str] = None
            try:
                fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix=".env_tmp_", text=True)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.writelines(new_lines)
                cls._restrict_temp_file_permissions(Path(tmp_path))
                for attempt in range(4):
                    try:
                        os.replace(tmp_path, target_path)
                        break
                    except OSError:
                        time.sleep(0.02 * (2**attempt))
                else:
                    os.replace(tmp_path, target_path)
                return True
            except Exception as e:
                logger.error(f"Atomic update failed for {target_path}: {e}")
                if tmp_path is not None and os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError as exc:
                        logger.debug("Temp .env file cleanup failed: %s", exc)
                return False

    @classmethod
    def delete_env_keys(cls, keys: List[str], env_path: Optional[str] = None) -> bool:
        """Atomically remove environment variable keys from the target .env file."""
        from monika.core.config.security import validate_env_mutation

        clean_keys = {str(k).strip() for k in keys if str(k).strip()}
        if not clean_keys:
            return True
        for key in clean_keys:
            validate_env_mutation(key)

        target_path = env_path or cls.get_default_env_path()
        with cls._get_write_lock():
            if not os.path.exists(target_path):
                return True
            with open(target_path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
            key_pattern = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=")
            new_lines = [
                line if line.endswith("\n") else f"{line}\n"
                for line in lines
                if not ((m := key_pattern.match(line.strip())) and m.group(1) in clean_keys)
            ]
            return cls._atomic_write_lines(target_path, new_lines)

    @classmethod
    def is_configured(cls, env_path: Optional[str] = None) -> bool:
        """
        Checks if essential runtime credentials are present.
        If env_path is explicitly passed, inspects that file.
        Otherwise checks os.environ and falls back to default .env path.
        """
        if env_path is None:
            # First check active process os.environ
            has_mt5 = (
                bool(os.environ.get("MT5_ACCOUNT"))
                or bool(os.environ.get("PAPER_TRADING_MODE"))
                or bool(os.environ.get("EXECUTION_ADAPTER"))
            )
            has_db = bool(os.environ.get("DATABASE_URL"))
            has_llm = any(
                bool(os.environ.get(k))
                for k in [
                    "GEMINI_API_KEY",
                    "GEMINI_API_KEYS",
                    "ANTHROPIC_API_KEY",
                    "OPENAI_API_KEY",
                    "GROQ_API_KEY",
                    "DEEPSEEK_API_KEY",
                ]
            )
            if has_mt5 and has_db and has_llm:
                return True

        target_path = env_path or cls.get_default_env_path()
        if not os.path.exists(target_path):
            return False

        found_keys = set()
        try:
            key_pattern = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$")
            with open(target_path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = key_pattern.match(line.strip())
                    if m:
                        val = m.group(2).strip().strip('"').strip("'")
                        if val:
                            found_keys.add(m.group(1))
        except Exception:
            return False

        file_has_mt5 = (
            "MT5_ACCOUNT" in found_keys or "PAPER_TRADING_MODE" in found_keys or "EXECUTION_ADAPTER" in found_keys
        )
        file_has_db = "DATABASE_URL" in found_keys
        file_has_llm = any(
            k in found_keys
            for k in [
                "GEMINI_API_KEY",
                "GEMINI_API_KEYS",
                "ANTHROPIC_API_KEY",
                "OPENAI_API_KEY",
                "GROQ_API_KEY",
                "DEEPSEEK_API_KEY",
            ]
        )
        return file_has_mt5 and file_has_db and file_has_llm

    @staticmethod
    def _mask_secret_preview(value: str) -> str:
        clean = value.strip()
        if not clean:
            return ""
        if len(clean) >= 10:
            return f"****{clean[-4:]}"
        return "********"

    @classmethod
    def get_masked_key_statuses(
        cls,
        keys: Iterable[str],
        env_path: Optional[str] = None,
        *,
        unmasked_keys: frozenset[str] = frozenset(),
        full_mask_keys: frozenset[str] = frozenset(),
    ) -> Dict[str, Dict[str, Any]]:
        """Return safe presence and masked-preview metadata for allowed env keys without exposing secrets."""
        target_keys = [str(k).strip() for k in keys if str(k).strip()]
        dotenv_values: Dict[str, str] = {}
        target_path = env_path or cls.get_default_env_path()
        if os.path.exists(target_path):
            key_pattern = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
            try:
                with open(target_path, "r", encoding="utf-8", errors="replace") as f:
                    for raw_line in f:
                        stripped = raw_line.strip()
                        if not stripped or stripped.startswith("#"):
                            continue
                        m = key_pattern.match(stripped)
                        if not m:
                            continue
                        k_name = m.group(1)
                        val = m.group(2).strip().strip('"').strip("'")
                        if val:
                            dotenv_values[k_name] = val
            except OSError as exc:
                logger.warning("Failed reading env metadata from %s: %s", target_path, exc)

        def _format_preview(k_name: str, raw_val: str) -> str:
            if k_name in full_mask_keys:
                return "********"
            if k_name in unmasked_keys:
                return raw_val
            return cls._mask_secret_preview(raw_val)

        statuses: Dict[str, Dict[str, Any]] = {}
        for key in target_keys:
            env_val = str(os.environ.get(key, "") or "").strip()
            dotenv_val = dotenv_values.get(key, "").strip()
            if env_val:
                statuses[key] = {
                    "is_set": True,
                    "source": "both" if dotenv_val else "env",
                    "masked_preview": _format_preview(key, env_val),
                }
            elif dotenv_val:
                statuses[key] = {
                    "is_set": True,
                    "source": "dotenv",
                    "masked_preview": _format_preview(key, dotenv_val),
                }
            else:
                statuses[key] = {
                    "is_set": False,
                    "source": "unset",
                    "masked_preview": "",
                }
        return statuses


__all__ = ["EnvFileManager"]
