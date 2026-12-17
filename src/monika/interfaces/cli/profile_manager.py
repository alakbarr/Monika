"""
File: cli/profile_manager.py
Multi-profile environment manager for Monika (MT5 Trading Agent).
Enables seamless isolation of trading accounts, prop firm rules, and paper/live environments.
"""

import logging
import os
import shutil
from dataclasses import dataclass
from typing import Dict, List, Optional

logger = logging.getLogger("TradingAgent.CLI.Profile")


@dataclass
class ProfileInfo:
    name: str
    is_active: bool
    path: str
    has_settings: bool
    has_env: bool = False
    has_data: bool = False
    has_models: bool = False


class ProfileManager:
    """Manages profile creation, listing, switching, and directory isolation."""

    def __init__(self, root_dir: Optional[str] = None):
        if root_dir:
            self.root_dir = root_dir
        else:
            from monika.core.paths import get_profiles_dir

            self.root_dir = str(get_profiles_dir())
        os.makedirs(self.root_dir, exist_ok=True)
        self.active_marker_file = os.path.join(self.root_dir, "active_profile")

    def get_active_profile_name(self) -> str:
        """Returns the currently active profile name ('default' if not set)."""
        if os.path.exists(self.active_marker_file):
            try:
                with open(self.active_marker_file, "r", encoding="utf-8") as f:
                    name = f.read().strip()
                    if name:
                        return name
            except Exception as exc:
                logger.debug("Active profile file read skipped: %s", exc)
        return "default"

    @staticmethod
    def _validate_profile_name(name: str, *, allow_default: bool = False) -> str:
        import re
        from pathlib import Path

        clean_name = name.strip().lower()
        if clean_name == "default":
            if not allow_default:
                raise ValueError("Profile name 'default' is reserved.")
            return clean_name
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", clean_name):
            raise ValueError(f"Invalid profile name '{name}'. Must match ^[a-z0-9][a-z0-9_-]{{0,63}}$.")
        return clean_name

    def _safe_profile_dir(self, clean_name: str) -> str:
        from pathlib import Path

        root = Path(self.root_dir).resolve()
        target = (root / clean_name).resolve()
        if not target.is_relative_to(root) or target == root:
            raise ValueError(f"Security error: profile path '{clean_name}' escapes profiles root.")
        return str(target)

    def set_active_profile(self, name: str) -> bool:
        """Switches active profile to the given name."""
        clean_name = self._validate_profile_name(name, allow_default=True)
        if clean_name != "default":
            profile_dir = self._safe_profile_dir(clean_name)
            if not os.path.exists(profile_dir):
                raise FileNotFoundError(f"Profile '{clean_name}' does not exist at {profile_dir}")

        os.makedirs(self.root_dir, exist_ok=True)
        with open(self.active_marker_file, "w", encoding="utf-8") as f:
            f.write(clean_name)
        logger.info(f"Switched active profile to: {clean_name}")
        return True

    @staticmethod
    def _default_root_dir() -> str:
        from monika.core.paths import _is_isolated_runtime, get_base_dir, get_repo_root

        return str(get_base_dir() if _is_isolated_runtime() else get_repo_root())

    def list_profiles(self) -> List[ProfileInfo]:
        """Lists all existing profiles."""
        repo_root = self._default_root_dir()
        active_name = self.get_active_profile_name()
        profiles = [
            ProfileInfo(
                name="default",
                is_active=(active_name == "default"),
                path=os.path.join(repo_root, "config", "settings.yaml"),
                has_settings=os.path.exists(os.path.join(repo_root, "config", "settings.yaml")),
                has_env=os.path.exists(os.path.join(repo_root, ".env")),
                has_data=os.path.exists(os.path.join(repo_root, "data")),
                has_models=os.path.exists(os.path.join(repo_root, "config", "models.yaml")),
            )
        ]

        if os.path.exists(self.root_dir):
            for item in sorted(os.listdir(self.root_dir)):
                p_path = os.path.join(self.root_dir, item)
                if os.path.isdir(p_path) and item != "__pycache__":
                    has_cfg = os.path.exists(os.path.join(p_path, "settings.yaml"))
                    has_env = os.path.exists(os.path.join(p_path, ".env"))
                    has_data = os.path.exists(os.path.join(p_path, "data"))
                    has_models = os.path.exists(os.path.join(p_path, "models.yaml"))
                    profiles.append(
                        ProfileInfo(
                            name=item,
                            is_active=(active_name == item),
                            path=p_path,
                            has_settings=has_cfg,
                            has_env=has_env,
                            has_data=has_data,
                            has_models=has_models,
                        )
                    )
        return profiles

    def create_profile(self, name: str, clone_from: Optional[str] = None) -> str:
        """Creates a new isolated profile directory with settings, data dir, and isolated .env."""
        clean_name = self._validate_profile_name(name, allow_default=False)
        p_dir = self._safe_profile_dir(clean_name)
        if os.path.exists(p_dir):
            raise FileExistsError(f"Profile '{clean_name}' already exists.")

        os.makedirs(p_dir, exist_ok=True)
        # Create isolated data dir
        os.makedirs(os.path.join(p_dir, "data"), exist_ok=True)

        repo_root = self._default_root_dir()
        source_cfg = os.path.join(repo_root, "config", "settings.yaml")
        source_models = os.path.join(repo_root, "config", "models.yaml")

        if clone_from and clone_from.strip().lower() != "default":
            clean_clone = self._validate_profile_name(clone_from, allow_default=False)
            source_dir = self._safe_profile_dir(clean_clone)
            clone_cfg = os.path.join(source_dir, "settings.yaml")
            if os.path.exists(clone_cfg):
                source_cfg = clone_cfg
            clone_models = os.path.join(source_dir, "models.yaml")
            if os.path.exists(clone_models):
                source_models = clone_models

        if os.path.exists(source_cfg):
            target_cfg = os.path.join(p_dir, "settings.yaml")
            shutil.copy2(source_cfg, target_cfg)
        if os.path.exists(source_models):
            shutil.copy2(source_models, os.path.join(p_dir, "models.yaml"))

        # Copy .env.example as initial placeholder if present
        example_env = os.path.join(repo_root, ".env.example")
        if os.path.exists(example_env):
            target_env = os.path.join(p_dir, ".env")
            shutil.copy2(example_env, target_env)

        logger.info(f"Created profile '{clean_name}' at {p_dir}")
        return p_dir

    def delete_profile(self, name: str) -> bool:
        """Deletes an isolated profile directory."""
        clean_name = self._validate_profile_name(name, allow_default=False)
        p_dir = self._safe_profile_dir(clean_name)
        if not os.path.exists(p_dir):
            raise FileNotFoundError(f"Profile '{clean_name}' not found.")

        active = self.get_active_profile_name()
        if active == clean_name:
            # Revert to default before deleting
            self.set_active_profile("default")

        shutil.rmtree(p_dir)
        logger.info(f"Deleted profile '{clean_name}'")
        return True

    @staticmethod
    def _is_secret_file(filename: str, rel_path: str) -> bool:
        low_name = filename.lower()
        low_rel = rel_path.replace("\\", "/").lower()
        if low_name == ".env" or (low_name.startswith(".env.") and low_name != ".env.example"):
            return True
        if low_name.endswith((".key", ".pem")) or "credentials" in low_name:
            return True
        if low_rel.startswith("vault/") or "/vault/" in low_rel:
            return True
        return False

    def export_profile(self, name: str, export_zip_path: str, *, include_secrets: bool = False) -> str:
        """Exports profile directory to a zip archive (excluding secrets by default)."""
        import zipfile

        clean_name = self._validate_profile_name(name, allow_default=True)
        repo_root = self._default_root_dir()

        if clean_name == "default":
            # Export default settings and data folder safely without packing other profiles
            with zipfile.ZipFile(export_zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
                default_cfg = os.path.join(repo_root, "config", "settings.yaml")
                if os.path.exists(default_cfg):
                    zipf.write(default_cfg, "settings.yaml")
                default_models = os.path.join(repo_root, "config", "models.yaml")
                if os.path.exists(default_models):
                    zipf.write(default_models, "models.yaml")
                default_data = os.path.join(repo_root, "data")
                if os.path.exists(default_data):
                    for root, _, files in os.walk(default_data):
                        for file in files:
                            file_path = os.path.join(root, file)
                            arcname = os.path.join("data", os.path.relpath(file_path, default_data))
                            if not include_secrets and self._is_secret_file(file, arcname):
                                continue
                            zipf.write(file_path, arcname)
            logger.info(f"Exported profile 'default' to {export_zip_path}")
            return export_zip_path

        p_dir = self._safe_profile_dir(clean_name)
        if not os.path.exists(p_dir):
            raise FileNotFoundError(f"Profile '{clean_name}' does not exist.")

        with zipfile.ZipFile(export_zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
            for root, _, files in os.walk(p_dir):
                for file in files:
                    file_path = os.path.join(root, file)
                    arcname = os.path.relpath(file_path, p_dir)
                    if not include_secrets and self._is_secret_file(file, arcname):
                        continue
                    zipf.write(file_path, arcname)

        logger.info(f"Exported profile '{clean_name}' to {export_zip_path}")
        return export_zip_path

    def import_profile(self, zip_path: str, new_name: Optional[str] = None) -> str:
        """Imports profile from a zip archive with Zip Slip path traversal protection."""
        import zipfile

        if not os.path.exists(zip_path):
            raise FileNotFoundError(f"Zip archive not found: {zip_path}")

        raw_name = new_name or os.path.splitext(os.path.basename(zip_path))[0]
        target_name = self._validate_profile_name(raw_name, allow_default=False)
        target_dir = self._safe_profile_dir(target_name)
        if os.path.exists(target_dir):
            raise FileExistsError(f"Profile '{target_name}' already exists.")

        os.makedirs(target_dir, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zipf:
            for member in zipf.infolist():
                member_path = os.path.abspath(os.path.join(target_dir, member.filename))
                if not member_path.startswith(target_dir + os.sep) and member_path != target_dir:
                    raise ValueError(f"Security error: Attempted Zip Slip path traversal in member {member.filename}")
            zipf.extractall(target_dir)

        logger.info(f"Imported profile '{target_name}' from {zip_path}")
        return target_dir

    def get_settings_path_for_active(self) -> Optional[str]:
        """Returns the settings.yaml path for the active profile (or None for default)."""
        active = self.get_active_profile_name()
        if active == "default":
            return None
        p_cfg = os.path.join(self.root_dir, active, "settings.yaml")
        if os.path.exists(p_cfg):
            return p_cfg
        return None

    def get_models_catalog_path_for_active(self) -> Optional[str]:
        """Returns the isolated models.yaml path for active profile (or None for default)."""
        active = self.get_active_profile_name()
        if active == "default":
            return None
        p_models = os.path.join(self.root_dir, active, "models.yaml")
        if os.path.exists(p_models):
            return p_models
        return None

    def get_env_path_for_active(self) -> Optional[str]:
        """Returns the isolated .env path for the active profile (or None for default)."""
        active = self.get_active_profile_name()
        if active == "default":
            return None
        p_env = os.path.join(self.root_dir, active, ".env")
        if os.path.exists(p_env):
            return p_env
        return None

    def get_data_dir_for_active(self) -> str:
        """Returns the isolated data directory path for active profile."""
        active = self.get_active_profile_name()
        if active == "default":
            from monika.core.paths import get_data_dir

            d_dir = str(get_data_dir())
        else:
            d_dir = os.path.join(self.root_dir, active, "data")
        os.makedirs(d_dir, exist_ok=True)
        return d_dir
