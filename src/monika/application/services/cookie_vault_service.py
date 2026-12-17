# ==============================================================================
# File: application/services/cookie_vault_service.py
# Description: Application Service for Canonical Playwright Cookie Session Vault
# ==============================================================================

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import re
from typing import Any, Dict, Optional

from monika.application.bootstrap import resolve_port
from monika.application.services.brief_data_hub_service import inspect_twitter_session_health
from monika.core.paths import get_data_dir
from monika.core.serialization import fast_json
from monika.domain.ports.settings_vault_port import SettingsRuntimeOpsPort

_TWITTER_SLUG_RE = re.compile(r"^[a-z0-9_-]{1,40}$")
_TWITTER_QUARANTINE_TTL_SECONDS = 6 * 3600


def resolve_settings_ops(runtime_ops: Optional[SettingsRuntimeOpsPort] = None) -> SettingsRuntimeOpsPort:
    return resolve_port("settings_runtime_ops", SettingsRuntimeOpsPort, explicit=runtime_ops)


def as_int(val: object, default: int = 0) -> int:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, str):
        try:
            return int(float(val.strip()))
        except ValueError:
            return default
    return default


def as_str_list(val: object) -> list[str]:
    if isinstance(val, (list, tuple, set)):
        return [str(x) for x in val]
    return []


def _default_sessions_dir(session_dir: Optional[Path] = None) -> Path:
    return (session_dir or (get_data_dir() / "sessions")).resolve()


def _parse_iso_utc(raw: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


class CookieVaultService:
    """Canonical Playwright Cookie Session Vault workflows under DATA_DIR/sessions."""

    @staticmethod
    def resolve_cookie_target(
        *,
        sessions_dir: Path,
        platform: str,
        name: str,
        allow_existing_legacy_twitter: bool = False,
    ) -> tuple[str, Path, str]:
        clean_name = name.strip()
        if not clean_name or "/" in clean_name or "\\" in clean_name or ".." in clean_name:
            raise ValueError(f"Unsafe cookie session name '{name}'.")

        base_dir = sessions_dir.resolve()
        if platform == "tradingview":
            filename = "tv_session.json"
            default_domain = ".tradingview.com"
        elif platform == "twitter":
            if allow_existing_legacy_twitter and clean_name == "twitter_session.json":
                filename = "twitter_session.json"
            else:
                slug = clean_name
                if slug.startswith("twitter_session_"):
                    slug = slug.removeprefix("twitter_session_")
                if slug.endswith(".json"):
                    slug = slug.removesuffix(".json")
                if not _TWITTER_SLUG_RE.fullmatch(slug):
                    raise ValueError(f"Twitter session slug '{name}' must match ^[a-z0-9_-]{{1,40}}$.")
                filename = f"twitter_session_{slug}.json"
            default_domain = ".x.com"
        else:
            raise ValueError(f"Unsupported cookie session platform: {platform!r}")

        target = (base_dir / filename).resolve()
        if not target.is_relative_to(base_dir):
            raise ValueError(f"Path traversal blocked for cookie session '{name}'.")
        return filename, target, default_domain

    @staticmethod
    def infer_platform(name: str) -> str:
        clean = name.strip().lower()
        if clean in ("tv_session.json", "tradingview", "tv"):
            return "tradingview"
        return "twitter"

    @staticmethod
    def _load_active_quarantine_keys(sessions_dir: Path) -> set[str]:
        q_file = sessions_dir / "twitter_quarantined.json"
        if not q_file.is_file():
            return set()
        now = datetime.now(timezone.utc)
        active: set[str] = set()
        raw = fast_json.loads(q_file.read_bytes())
        if isinstance(raw, dict):
            for k, ts_raw in raw.items():
                dt = _parse_iso_utc(str(ts_raw)) if isinstance(ts_raw, str) else None
                if dt is not None and 0.0 <= (now - dt).total_seconds() < _TWITTER_QUARANTINE_TTL_SECONDS:
                    active.add(str(k))
                    active.add(Path(str(k)).name)
        return active

    @classmethod
    def list_cookie_sessions(
        cls,
        *,
        session_dir: Optional[Path] = None,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> Dict[str, Any]:
        target_dir = _default_sessions_dir(session_dir)
        ops = resolve_settings_ops(runtime_ops)
        twitter_health = inspect_twitter_session_health(session_dir=target_dir)
        quarantined_keys = cls._load_active_quarantine_keys(target_dir) if target_dir.exists() else set()

        sessions = []
        if target_dir.exists():
            candidates: list[tuple[str, Path]] = []
            tv_file = target_dir / "tv_session.json"
            if tv_file.is_file():
                candidates.append(("tradingview", tv_file))
            for tw_file in sorted(target_dir.glob("twitter_session*.json")):
                if tw_file.is_file() and "poisoned" not in tw_file.name:
                    candidates.append(("twitter", tw_file))

            for platform, file_path in candidates:
                info = ops.inspect_cookie_file(target_path=file_path)
                is_quar = platform == "twitter" and (
                    str(file_path) in quarantined_keys or file_path.name in quarantined_keys
                )
                updated_raw = info.get("updated_at")
                sessions.append(
                    {
                        "name": file_path.name,
                        "platform": platform,
                        "exists": bool(info.get("exists", True)),
                        "cookie_count": as_int(info.get("cookie_count")),
                        "domains": as_str_list(info.get("domains")),
                        "quarantined": is_quar,
                        "size_bytes": as_int(info.get("size_bytes")),
                        "updated_at": str(updated_raw) if updated_raw is not None else None,
                    }
                )

        return {
            "status": "success",
            "count": len(sessions),
            "twitter_health": twitter_health,
            "sessions": sessions,
        }

    @classmethod
    def upload_cookie_session(
        cls,
        *,
        name: str,
        platform: str,
        cookies_json: Any,
        session_dir: Optional[Path] = None,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> Dict[str, Any]:
        target_dir = _default_sessions_dir(session_dir)
        filename, target_path, default_domain = cls.resolve_cookie_target(
            sessions_dir=target_dir,
            platform=platform,
            name=name,
        )
        res = resolve_settings_ops(runtime_ops).normalize_and_write_cookies(
            target_path=target_path,
            raw_cookies=cookies_json,
            default_domain=default_domain,
        )
        if platform == "twitter":
            cls.clear_twitter_quarantine(name=filename, session_dir=target_dir)
        return {
            "status": "success",
            "name": filename,
            "cookie_count": as_int(res.get("cookie_count")),
            "domains": as_str_list(res.get("domains")),
            "message": f"Stored {platform} cookie session '{filename}'.",
        }

    @classmethod
    def delete_cookie_session(
        cls,
        *,
        name: str,
        session_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        target_dir = _default_sessions_dir(session_dir)
        platform = cls.infer_platform(name)
        filename, target_path, _ = cls.resolve_cookie_target(
            sessions_dir=target_dir,
            platform=platform,
            name=name,
            allow_existing_legacy_twitter=True,
        )
        if not target_path.exists():
            raise FileNotFoundError(filename)
        target_path.unlink()
        if platform == "twitter":
            cls.clear_twitter_quarantine(name=filename, session_dir=target_dir)
        return {
            "status": "success",
            "name": filename,
            "cookie_count": 0,
            "domains": [],
            "message": f"Deleted cookie session '{filename}'.",
        }

    @classmethod
    def clear_twitter_quarantine(
        cls,
        *,
        name: Optional[str] = None,
        session_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        target_dir = _default_sessions_dir(session_dir)
        q_file = (target_dir / "twitter_quarantined.json").resolve()
        if not q_file.exists():
            return {
                "status": "success",
                "name": name or "all",
                "cookie_count": 0,
                "domains": [],
                "message": "No active Twitter quarantine entries found.",
            }

        raw = fast_json.loads(q_file.read_bytes())
        data: Dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
        target_label = name or "all"
        if name:
            filename, resolved_session, _ = cls.resolve_cookie_target(
                sessions_dir=target_dir,
                platform="twitter",
                name=name,
                allow_existing_legacy_twitter=True,
            )
            keys_to_drop = {
                str(resolved_session),
                resolved_session.name,
                filename,
                name.strip(),
            }
            remaining = {
                k: v
                for k, v in data.items()
                if str(k) not in keys_to_drop and Path(str(k)).name != resolved_session.name
            }
            target_label = filename
        else:
            remaining = {}

        if remaining:
            tmp_path = q_file.with_suffix(".tmp")
            tmp_path.write_bytes(fast_json.dumps_bytes(remaining))
            os.replace(tmp_path, q_file)
        else:
            q_file.unlink()
        return {
            "status": "success",
            "name": target_label,
            "cookie_count": len(remaining),
            "domains": [],
            "message": f"Cleared Twitter quarantine for '{target_label}'.",
        }

    @classmethod
    def test_cookie_session(
        cls,
        *,
        name: str,
        session_dir: Optional[Path] = None,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> Dict[str, Any]:
        target_dir = _default_sessions_dir(session_dir)
        platform = cls.infer_platform(name)
        filename, target_path, _ = cls.resolve_cookie_target(
            sessions_dir=target_dir,
            platform=platform,
            name=name,
            allow_existing_legacy_twitter=True,
        )
        info = resolve_settings_ops(runtime_ops).inspect_cookie_file(target_path=target_path)
        if not info.get("exists"):
            return {
                "status": "success",
                "name": filename,
                "platform": platform,
                "ok": False,
                "cookie_count": 0,
                "domains": [],
                "quarantined": False,
                "has_auth_cookies": False,
                "message": f"Cookie session '{filename}' not found.",
            }

        cookie_names = set(as_str_list(info.get("cookie_names")))
        if platform == "tradingview":
            has_auth = "sessionid" in cookie_names or "sessionid_sign" in cookie_names
        else:
            has_auth = "auth_token" in cookie_names or "ct0" in cookie_names

        q_keys = cls._load_active_quarantine_keys(target_dir)
        is_quar = platform == "twitter" and (str(target_path) in q_keys or target_path.name in q_keys)
        cookie_count = as_int(info.get("cookie_count"))
        ok = cookie_count > 0 and has_auth and not is_quar
        msg = (
            f"Session '{filename}' valid ({cookie_count} cookies)."
            if ok
            else f"Session '{filename}' degraded (cookies={cookie_count}, has_auth={has_auth}, quarantined={is_quar})."
        )
        return {
            "status": "success",
            "name": filename,
            "platform": platform,
            "ok": ok,
            "cookie_count": cookie_count,
            "domains": as_str_list(info.get("domains")),
            "quarantined": is_quar,
            "has_auth_cookies": has_auth,
            "message": msg,
        }


__all__ = ["CookieVaultService", "as_int", "as_str_list", "resolve_settings_ops"]
