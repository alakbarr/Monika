# ==============================================================================
# File: core/models/store.py
# ==============================================================================

"""
Reactive, versioned in-memory snapshot store for Unified Dynamic Model & Provider Catalog.

Reads `config/models.yaml` (or factory `config/models.seed.yaml` read-only when absent) and
`data/runtime_models/discovered_catalog.json`, detects changes via `(st_mtime_ns, st_size, sha256)`,
isolates corrupt/empty files via `.good` / `.corrupt.<ts>` LKG recovery, and emits scoped
notifications (`"active"`, `"discovery"`, `"settings"`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import json
import logging
from pathlib import Path
import shutil
import threading
import time
from typing import Literal, Optional

import yaml

from monika.core.container import ContainerSingletonMeta, resolve_container_singleton
from monika.core.models.schema import (
    DiscoveredCatalogDocument,
    DiscoveredModelEntry,
    ModelCatalogDocument,
    ModelSpec,
    ProviderSpec,
)
from monika.core.paths import (
    atomic_write_text,
    get_models_seed_path,
    get_runtime_models_dir,
    resolve_models_catalog_path,
)

logger = logging.getLogger("TradingAgent.Core.ModelCatalogStore")

CatalogTopic = Literal["active", "discovery", "settings", "all"]
CatalogListener = Callable[["ModelCatalogSnapshot"], None]


class ModelCatalogLoadError(RuntimeError):
    """Raised when active model catalog is corrupt on cold boot with no recoverable LKG backup."""


@dataclass(frozen=True)
class ModelCatalogSnapshot:
    """Immutable, indexed view of active providers/models, discovery cache, and versions."""

    document: ModelCatalogDocument
    discovery: DiscoveredCatalogDocument
    active_version: int
    discovery_version: int
    settings_version: int
    models_catalog_hash: str
    bootstrapped_from_seed: bool
    provider_index: dict[str, ProviderSpec] = field(default_factory=dict)
    model_index: dict[str, ModelSpec] = field(default_factory=dict)
    canonical_id_by_lower: dict[str, str] = field(default_factory=dict)
    provider_wire_index: dict[tuple[str, str], str] = field(default_factory=dict)
    provider_canonical_index: dict[tuple[str, str], str] = field(default_factory=dict)
    global_alias_index: dict[str, str] = field(default_factory=dict)
    discovered_index: dict[str, DiscoveredModelEntry] = field(default_factory=dict)


def _file_signature(path: Path) -> Optional[tuple[int, int, str]]:
    if not path.is_file():
        return None
    st = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return int(st.st_mtime_ns), int(st.st_size), digest


def _parse_active_catalog_file(path: Path) -> tuple[ModelCatalogDocument, str]:
    raw_text = path.read_text(encoding="utf-8")
    if not raw_text.strip():
        raise ModelCatalogLoadError(f"Model catalog file '{path}' is empty")
    raw_loaded = yaml.safe_load(raw_text)
    if not isinstance(raw_loaded, dict):
        raise ModelCatalogLoadError(f"Model catalog file '{path}' must decode to a YAML mapping")
    # Security invariant: NEVER run _resolve_env_vars() on models.yaml
    doc = ModelCatalogDocument.model_validate(raw_loaded)
    digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    return doc, digest


def _archive_corrupt_file(path: Path) -> None:
    corrupt_path = Path(f"{path}.corrupt.{int(time.time())}")
    shutil.copy2(str(path), str(corrupt_path))
    logger.warning("Archived corrupt model catalog to %s", corrupt_path)


def save_models_good_backup(path: Path) -> None:
    """Atomically write `<models_path>.good` after validated mutations."""
    if not path.is_file() or path.name == "models.seed.yaml":
        return
    raw_text = path.read_text(encoding="utf-8")
    if not raw_text.strip():
        return
    good_path = Path(f"{path}.good")
    new_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    if good_path.is_file():
        old_hash = hashlib.sha256(good_path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
        if old_hash == new_hash:
            return
    atomic_write_text(good_path, raw_text)


def build_catalog_indexes(
    doc: ModelCatalogDocument,
) -> tuple[
    dict[str, ProviderSpec],
    dict[str, ModelSpec],
    dict[str, str],
    dict[tuple[str, str], str],
    dict[tuple[str, str], str],
    dict[str, str],
]:
    """Construct provider, model, provider-scoped wire/canonical, and global alias indexes."""
    provider_index: dict[str, ProviderSpec] = {}
    model_index: dict[str, ModelSpec] = {}
    canonical_id_by_lower: dict[str, str] = {}
    provider_wire_index: dict[tuple[str, str], str] = {}
    provider_canonical_index: dict[tuple[str, str], str] = {}
    alias_candidates: dict[str, set[str]] = {}

    for pid, pspec in doc.providers.items():
        p_low = pid.lower()
        provider_index[p_low] = pspec
        for src_alias, dst_wire in pspec.model_aliases.items():
            provider_wire_index[(p_low, src_alias.strip().lower())] = dst_wire

    for mid, mspec in doc.models.items():
        m_low = mid.lower()
        model_index[m_low] = mspec
        canonical_id_by_lower[m_low] = mid
        base_prov = mspec.provider.split("@", 1)[0].strip().lower()
        wire_low = mspec.wire_model.strip().lower()
        provider_wire_index.setdefault((base_prov, m_low), mspec.wire_model)
        provider_canonical_index.setdefault((base_prov, m_low), mid)
        provider_canonical_index.setdefault((base_prov, wire_low), mid)
        for prov_key, wire_val in mspec.provider_wire_models.items():
            pk_low = prov_key.strip().lower()
            provider_wire_index[(pk_low, m_low)] = wire_val
            provider_canonical_index.setdefault((pk_low, wire_val.strip().lower()), mid)
        for alias in mspec.aliases:
            a_low = alias.strip().lower()
            alias_candidates.setdefault(a_low, set()).add(mid)
            provider_wire_index.setdefault((base_prov, a_low), mspec.wire_model)
            provider_canonical_index.setdefault((base_prov, a_low), mid)

    global_alias_index: dict[str, str] = {
        a_low: next(iter(targets))
        for a_low, targets in alias_candidates.items()
        if len(targets) == 1 and a_low not in canonical_id_by_lower
    }
    return (
        provider_index,
        model_index,
        canonical_id_by_lower,
        provider_wire_index,
        provider_canonical_index,
        global_alias_index,
    )


def _build_discovered_index(disc: DiscoveredCatalogDocument) -> dict[str, DiscoveredModelEntry]:
    idx: dict[str, DiscoveredModelEntry] = {}
    for rec in disc.providers.values():
        for entry in rec.models:
            idx[entry.id.strip().lower()] = entry
    return idx


class ModelCatalogStore(metaclass=ContainerSingletonMeta):
    """Thread-safe reactive snapshot store for `models.yaml` and `discovered_catalog.json`."""

    _singleton_key = "singleton:model_catalog_store"

    def __init__(
        self,
        *,
        models_path: Optional[Path] = None,
        seed_path: Optional[Path] = None,
        discovery_path: Optional[Path] = None,
    ) -> None:
        self._explicit_models_path = models_path
        self._explicit_seed_path = seed_path
        self._explicit_discovery_path = discovery_path
        self._lock = threading.RLock()
        self._listeners: dict[str, list[CatalogListener]] = {
            "active": [],
            "discovery": [],
            "settings": [],
            "all": [],
        }
        self._active_sig: Optional[tuple[int, int, str]] = None
        self._discovery_sig: Optional[tuple[int, int, str]] = None
        self._active_version: int = 0
        self._discovery_version: int = 0
        self._settings_version: int = 0
        self._snapshot: Optional[ModelCatalogSnapshot] = None

    @classmethod
    def get_instance(cls) -> ModelCatalogStore:
        """Return the container-scoped ModelCatalogStore singleton."""
        return resolve_container_singleton("singleton:model_catalog_store", cls)

    def resolve_active_path(self) -> Path:
        return self._explicit_models_path or resolve_models_catalog_path()

    def resolve_seed_path(self) -> Path:
        return self._explicit_seed_path or get_models_seed_path()

    def resolve_discovery_path(self) -> Path:
        return self._explicit_discovery_path or (get_runtime_models_dir() / "discovered_catalog.json")

    def configure_paths(
        self,
        *,
        models_path: Optional[Path] = None,
        seed_path: Optional[Path] = None,
        discovery_path: Optional[Path] = None,
    ) -> None:
        """Override resolved paths (primarily for isolated integration tests) and invalidate snapshot."""
        with self._lock:
            if models_path is not None:
                self._explicit_models_path = Path(models_path)
            if seed_path is not None:
                self._explicit_seed_path = Path(seed_path)
            if discovery_path is not None:
                self._explicit_discovery_path = Path(discovery_path)
            self._active_sig = None
            self._discovery_sig = None
            self._snapshot = None

    def clear_path_overrides(self) -> None:
        """Clear explicit path overrides and reset cached snapshot."""
        with self._lock:
            self._explicit_models_path = None
            self._explicit_seed_path = None
            self._explicit_discovery_path = None
            self._active_sig = None
            self._discovery_sig = None
            self._snapshot = None

    def subscribe(self, topic: CatalogTopic, callback: CatalogListener) -> None:
        """Subscribe callback to `'active'`, `'discovery'`, `'settings'`, or `'all'` notifications."""
        with self._lock:
            lst = self._listeners[topic]
            if callback not in lst:
                lst.append(callback)

    def unsubscribe(self, topic: CatalogTopic, callback: CatalogListener) -> None:
        """Remove previously registered listener from a topic."""
        with self._lock:
            lst = self._listeners[topic]
            if callback in lst:
                lst.remove(callback)

    def _emit(self, topics: list[CatalogTopic], snapshot: ModelCatalogSnapshot) -> None:
        callbacks: list[CatalogListener] = []
        with self._lock:
            for t in topics:
                for cb in self._listeners.get(t, []):
                    if cb not in callbacks:
                        callbacks.append(cb)
        for cb in callbacks:
            try:
                cb(snapshot)
            except Exception as exc:
                logger.warning("ModelCatalogStore subscriber error on %s: %s", topics, exc)

    def _load_active_with_recovery(self) -> tuple[ModelCatalogDocument, str, bool, Optional[tuple[int, int, str]]]:
        active_path = self.resolve_active_path()
        if not active_path.exists():
            seed_path = self.resolve_seed_path()
            if seed_path.is_file():
                doc, digest = _parse_active_catalog_file(seed_path)
                return doc, digest, True, _file_signature(seed_path)
            empty_doc = ModelCatalogDocument(schema_version=1, providers={}, models={})
            return empty_doc, hashlib.sha256(b"{}").hexdigest(), True, None

        try:
            doc, digest = _parse_active_catalog_file(active_path)
            return doc, digest, False, _file_signature(active_path)
        except Exception as exc:
            logger.error("Corrupt or invalid active model catalog '%s': %s", active_path, exc)
            _archive_corrupt_file(active_path)
            good_path = Path(f"{active_path}.good")
            if good_path.is_file():
                try:
                    doc, digest = _parse_active_catalog_file(good_path)
                    logger.warning("Recovered model catalog from LKG backup '%s'", good_path)
                    return doc, digest, False, _file_signature(active_path)
                except Exception as good_exc:
                    logger.error("LKG backup '%s' also invalid: %s", good_path, good_exc)
            if self._snapshot is not None:
                logger.warning("Retaining in-memory LKG model catalog snapshot after corrupt reload")
                prev = self._snapshot
                return (
                    prev.document,
                    prev.models_catalog_hash,
                    prev.bootstrapped_from_seed,
                    _file_signature(active_path),
                )
            raise ModelCatalogLoadError(f"Failed loading model catalog '{active_path}' with no LKG fallback") from exc

    def _load_discovery_safe(self) -> tuple[DiscoveredCatalogDocument, Optional[tuple[int, int, str]]]:
        disc_path = self.resolve_discovery_path()
        if not disc_path.is_file():
            return DiscoveredCatalogDocument(), None
        try:
            raw = json.loads(disc_path.read_text(encoding="utf-8"))
            doc = DiscoveredCatalogDocument.model_validate(raw)
            return doc, _file_signature(disc_path)
        except Exception as exc:
            logger.warning("Ignoring corrupt discovery catalog '%s': %s", disc_path, exc)
            if self._snapshot is not None:
                return self._snapshot.discovery, _file_signature(disc_path)
            return DiscoveredCatalogDocument(), _file_signature(disc_path)

    def _compose_snapshot(
        self,
        doc: ModelCatalogDocument,
        digest: str,
        bootstrapped: bool,
        discovery: DiscoveredCatalogDocument,
    ) -> ModelCatalogSnapshot:
        p_idx, m_idx, canon_lower, wire_idx, prov_canon_idx, global_aliases = build_catalog_indexes(doc)
        return ModelCatalogSnapshot(
            document=doc,
            discovery=discovery,
            active_version=self._active_version,
            discovery_version=self._discovery_version,
            settings_version=self._settings_version,
            models_catalog_hash=digest,
            bootstrapped_from_seed=bootstrapped,
            provider_index=p_idx,
            model_index=m_idx,
            canonical_id_by_lower=canon_lower,
            provider_wire_index=wire_idx,
            provider_canonical_index=prov_canon_idx,
            global_alias_index=global_aliases,
            discovered_index=_build_discovered_index(discovery),
        )

    def get_snapshot(self, *, refresh_if_stale: bool = True) -> ModelCatalogSnapshot:
        """Return current immutable catalog snapshot, refreshing automatically if files changed."""
        topics_to_emit: list[CatalogTopic] = []
        with self._lock:
            if self._snapshot is None:
                doc, digest, boot, a_sig = self._load_active_with_recovery()
                disc, d_sig = self._load_discovery_safe()
                self._active_sig = a_sig
                self._discovery_sig = d_sig
                self._active_version = max(1, self._active_version)
                self._discovery_version = max(1, self._discovery_version) if disc.providers else self._discovery_version
                self._snapshot = self._compose_snapshot(doc, digest, boot, disc)
                return self._snapshot

            if refresh_if_stale:
                snap = self._refresh_locked(topics_to_emit)
            else:
                snap = self._snapshot

        if topics_to_emit:
            self._emit(topics_to_emit, snap)
        return snap

    def _refresh_locked(self, topics_out: list[CatalogTopic]) -> ModelCatalogSnapshot:
        assert self._snapshot is not None
        active_path = self.resolve_active_path()
        seed_path = self.resolve_seed_path()
        cur_a_sig = _file_signature(active_path) if active_path.is_file() else _file_signature(seed_path)
        disc_path = self.resolve_discovery_path()
        cur_d_sig = _file_signature(disc_path)

        doc = self._snapshot.document
        digest = self._snapshot.models_catalog_hash
        boot = self._snapshot.bootstrapped_from_seed
        disc = self._snapshot.discovery

        if cur_a_sig != self._active_sig:
            new_doc, new_digest, new_boot, new_sig = self._load_active_with_recovery()
            self._active_sig = new_sig
            if new_digest != digest or new_boot != boot:
                doc, digest, boot = new_doc, new_digest, new_boot
                self._active_version += 1
                topics_out.append("active")

        if cur_d_sig != self._discovery_sig:
            new_disc, new_d_sig = self._load_discovery_safe()
            self._discovery_sig = new_d_sig
            disc = new_disc
            self._discovery_version += 1
            topics_out.append("discovery")

        if topics_out:
            self._snapshot = self._compose_snapshot(doc, digest, boot, disc)
            topics_out.append("all")
        return self._snapshot

    def reload_active(self) -> ModelCatalogSnapshot:
        """Force reload of active `models.yaml` and notify `'active'` subscribers if content changed."""
        topics: list[CatalogTopic] = []
        with self._lock:
            if self._snapshot is None:
                return self.get_snapshot()
            self._active_sig = None
            snap = self._refresh_locked(topics)
        if topics:
            self._emit(topics, snap)
        return snap

    def reload_discovery(self) -> ModelCatalogSnapshot:
        """Reload `discovered_catalog.json` and notify `'discovery'` subscribers only."""
        topics: list[CatalogTopic] = []
        with self._lock:
            if self._snapshot is None:
                return self.get_snapshot()
            self._discovery_sig = None
            snap = self._refresh_locked(topics)
        if topics:
            self._emit(topics, snap)
        return snap

    def bump_settings_version(self) -> ModelCatalogSnapshot:
        """Increment `settings_version` (when task_roles change) and notify `'settings'`/`'all'` subscribers."""
        with self._lock:
            base = self._snapshot or self.get_snapshot(refresh_if_stale=False)
            self._settings_version += 1
            self._snapshot = self._compose_snapshot(
                base.document,
                base.models_catalog_hash,
                base.bootstrapped_from_seed,
                base.discovery,
            )
            snap = self._snapshot
        self._emit(["settings", "all"], snap)
        return snap


__all__ = [
    "CatalogListener",
    "CatalogTopic",
    "ModelCatalogLoadError",
    "ModelCatalogSnapshot",
    "ModelCatalogStore",
    "build_catalog_indexes",
    "save_models_good_backup",
]
