"""Concurrency regression tests for ApprovalHub serialized mandate persistence (RC-07)."""

from __future__ import annotations

import asyncio
import json

import pytest

from monika.domain.risk.approval_hub import ApprovalHub


class _SlowMandateRepo:
    def __init__(self) -> None:
        self.active_writers = 0
        self.max_concurrent_writers = 0
        self.kv: dict[str, str] = {}
        self.saved_active_ids: list[str | None] = []
        self.saved_revoked_sets: list[frozenset[str]] = []

    async def set_system_config_value(self, key: str, value: str, session=None) -> None:
        _ = session
        self.active_writers += 1
        self.max_concurrent_writers = max(self.max_concurrent_writers, self.active_writers)
        try:
            await asyncio.sleep(0.015)
            self.kv[key] = value
            if key == "active_bounded_mandate":
                parsed = json.loads(value) if isinstance(value, str) else value
                self.saved_active_ids.append(parsed.get("mandate_id") if isinstance(parsed, dict) else None)
            elif key == "revoked_mandate_ids":
                parsed = json.loads(value) if isinstance(value, str) else value
                revoked = parsed.get("revoked_ids") if isinstance(parsed, dict) else parsed
                self.saved_revoked_sets.append(frozenset(revoked or []))
        finally:
            self.active_writers -= 1


@pytest.mark.asyncio
async def test_approval_hub_drain_serializes_mandate_persistence() -> None:
    """Rapid issue -> revoke cycles must persist strictly monotonically without overlap."""
    hub = ApprovalHub(mandate_secret="test-secret-key-0123456789abcdef")
    repo = _SlowMandateRepo()
    hub.bind_mandate_repository(repo)

    m1 = hub.issue_mandate(operator="alice", authorized_symbols=["EURUSD"])
    m2 = hub.issue_mandate(operator="alice", authorized_symbols=["GBPUSD"])
    hub.revoke_mandate(m1.mandate_id, operator="alice", reason="rotated")

    tasks = list(hub._persist_tasks)
    assert tasks
    await asyncio.gather(*tasks)

    assert repo.max_concurrent_writers == 1
    assert repo.saved_active_ids
    assert repo.saved_active_ids[-1] == m2.mandate_id
    assert m1.mandate_id in repo.saved_revoked_sets[-1]
    assert hub._persisted_mandate_version >= hub._mandate_version
