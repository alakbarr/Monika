# ==============================================================================
# File: tests/storage/test_audit_ledger_concurrency.py
# Description: Wave 7 tests for CryptographicAuditLedger, SpillStore consolidation,
#              PlaybookCatalogRepository YAML parsing, and AlphaCatalogLoader
# ==============================================================================

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from monika.domain.market.playbook_screener import PlaybookRegistry
from monika.infrastructure.catalogs.alpha_catalog_loader import AlphaCatalogLoader
from monika.infrastructure.storage.crypto_audit_ledger import (
    CryptographicAuditLedger,
    LedgerCorruptionError,
    LedgerLockError,
)
from monika.infrastructure.storage.playbook_catalog_repository import PlaybookCatalogRepository
from monika.infrastructure.storage.spill_store import SpillStore as CanonicalSpillStore


def test_audit_ledger_large_record_over_64kb_and_incremental_delta_verify(tmp_path: Path):
    """Ledger handles records >64 KB in O(1) tail check and O(delta) external appends cleanly."""
    ledger_path = tmp_path / "audit.jsonl"
    ledger_a = CryptographicAuditLedger(ledger_path)
    ledger_b = CryptographicAuditLedger(ledger_path)

    big_text = "X" * 80_000
    r0 = ledger_a.append("risk.verdict", {"note": big_text})
    assert r0.seq == 0

    # Tail record is >64 KB: appending another record via ledger_a exercises chunked tail scan
    r1 = ledger_a.append("risk.verdict", {"note": "second"})
    assert r1.seq == 1
    assert ledger_a.verify_integrity() is True

    # External writer appends r2; ledger_b sees size growth > 0 and verifies delta incrementally
    r2 = ledger_b.append("risk.verdict", {"note": "from_b"})
    assert r2.seq == 2
    r3 = ledger_a.append("risk.verdict", {"note": "from_a_after_b"})
    assert r3.seq == 3
    assert ledger_a.verify_integrity() is True


def test_audit_ledger_concurrent_threads_and_lock_error(tmp_path: Path):
    """Concurrent threads appending to one ledger produce a valid contiguous hash chain; lock timeout fails closed."""
    ledger_path = tmp_path / "concurrent_audit.jsonl"
    ledger = CryptographicAuditLedger(ledger_path)

    def _worker(idx: int) -> int:
        rec = ledger.append("order.dispatch", {"worker": idx})
        return rec.seq

    with ThreadPoolExecutor(max_workers=6) as pool:
        seqs = sorted(pool.map(_worker, range(18)))

    assert seqs == list(range(18))
    ok, msg = ledger.verify_chain_integrity()
    assert ok is True, msg

    with patch(
        "monika.infrastructure.storage.crypto_audit_ledger.FileLockGuard", side_effect=TimeoutError("lock busy")
    ):
        with pytest.raises(LedgerLockError):
            ledger.append("order.dispatch", {"worker": 999})


def test_audit_ledger_detects_truncation(tmp_path: Path):
    """Truncating the ledger raises LedgerCorruptionError on next append."""
    ledger_path = tmp_path / "trunc.jsonl"
    ledger = CryptographicAuditLedger(ledger_path)
    ledger.append("a", {"v": 1})
    ledger.append("b", {"v": 2})

    content = ledger_path.read_text(encoding="utf-8").splitlines()
    ledger_path.write_text(content[0] + "\n", encoding="utf-8")

    with pytest.raises(LedgerCorruptionError):
        ledger.append("c", {"v": 3})


def test_spill_store_single_canonical_class_and_secret_redaction(tmp_path: Path):
    """Verify Decision 5: single SpillStore class shared across infrastructure & harness."""
    from monika.application.agent.harness.spill_store import SpillPolicy, SpillStore as HarnessSpillStore

    assert HarnessSpillStore is CanonicalSpillStore

    store = CanonicalSpillStore(base_dir=tmp_path / "spill")
    res = store.spill_artifact("token=ghp_1234567890abcdef1234567890abcdef1234", artifact_type="log")
    assert res["spilled"] is True
    assert "ghp_1234567890" not in Path(res["file_path"]).read_text(encoding="utf-8")

    policy = SpillPolicy(store=store, max_inline_tokens=50)
    ex, ref = policy.apply("sess1", "search", "data " * 200)
    assert ref is not None
    assert Path(ref.locator).exists()
    assert store.clean_session("sess1") is True


def test_playbook_repo_yaml_frontmatter_and_alpha_catalog_loader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """PlaybookCatalogRepository parses colon-containing YAML frontmatter; AlphaCatalogLoader respects MONIKA_DATA_DIR."""
    repo = PlaybookCatalogRepository()
    md = (
        "---\n"
        'name: "london_sweep: breakout"\n'
        "symbol: EURUSD\n"
        "profit_factor: 2.1\n"
        "win_rate: 0.62\n"
        "min_rr: 1.8\n"
        "regime: trending\n"
        "---\n"
        "Stop-Loss = 1.2x ATR\nTake-Profit = 2.4x ATR\nMax Holding = 12 bars\n"
    )
    spec = repo.parse_playbook_text(md, "EURUSD")
    assert spec is not None
    assert spec.name == "london_sweep: breakout"
    assert spec.sl_atr_mult == 1.2
    assert spec.tp_atr_mult == 2.4
    assert spec.max_hold_bars == 12
    assert PlaybookRegistry is not None

    # Dynamic MONIKA_DATA_DIR lookup & malformed root list fail-closed
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    cat_file = tmp_path / "alpha_catalog" / "factors.json"
    cat_file.parent.mkdir(parents=True, exist_ok=True)
    cat_file.write_text('["not", "a", "dict"]', encoding="utf-8")
    assert AlphaCatalogLoader.load_catalog_dict() == {}

    cat_file.write_text('{"factors": {"alpha_1": {"family": "momentum"}}}', encoding="utf-8")
    loaded = AlphaCatalogLoader.load_catalog_dict()
    assert "alpha_1" in loaded
