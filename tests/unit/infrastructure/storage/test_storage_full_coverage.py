"""Full statement and branch coverage tests for infrastructure.storage."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import monika.infrastructure.storage.crypto_audit_ledger as cal_mod
from monika.infrastructure.storage.crypto_audit_ledger import (
    CryptographicAuditLedger,
    LedgerCorruptionError,
    LedgerLockError,
)
import monika.infrastructure.storage.journal_helper as jh_mod
from monika.infrastructure.storage.pending_action import (
    PendingAction,
    PendingActionManager,
    PendingActionStatus,
    _exact_nonce_match,
    _extract_comment,
    _extract_ticket,
    default_pending_dir,
)
from monika.infrastructure.storage.playbook_catalog_repository import PlaybookCatalogRepository
import monika.infrastructure.storage.spill_store as ss_mod
from monika.infrastructure.storage.spill_store import (
    SpillStore,
    encode_safe_segment,
    get_default_spill_dir,
    get_spill_store,
)


@pytest.mark.asyncio
async def test_crypto_audit_ledger_full_coverage(tmp_path: Path) -> None:
    # HMAC-keyed ledger + blank-only file init + >64KB tail record + delta verify + corruption branches
    ledger_path = tmp_path / "hmac_ledger.jsonl"
    ledger = CryptographicAuditLedger(ledger_path=ledger_path, secret=b"super-secret")
    rec0 = ledger.append_record("ORDER", {"sym": "EURUSD"})
    rec1 = ledger.append_audit_record("FILL", {"pad": "x" * 70000})
    rec2 = await ledger.append_async("CLOSE", {"pnl": 10.5})
    assert rec2.seq == 2
    assert ledger.verify_integrity() is True
    assert ledger.verify_chain_integrity() == (True, "Chain integrity verified")

    # _verify_tail_o1 delta verify when an external instance appends to the same file
    ledger_b = CryptographicAuditLedger(ledger_path=ledger_path, secret=b"super-secret")
    ledger_b.append("EXT", {"n": 1})
    # Also test blank trailing line on disk while current_size > _last_verified_size (calling _verify_delta_from_last directly)
    with open(ledger_path, "a", encoding="utf-8") as f:
        f.write("\n")
    ledger.append("LOCAL_AFTER_DELTA", {"ok": True})
    with open(ledger_path, "a", encoding="utf-8") as f:
        f.write("   \n")
    ledger._verify_delta_from_last(ledger_path.stat().st_size)
    assert ledger.verify_integrity() is True

    # Blank trailing lines before last record (>64KB chunk boundary)
    with open(ledger_path, "a", encoding="utf-8") as f:
        f.write("\n" * 100)
    tail_line = ledger._read_last_non_empty_line(ledger_path.stat().st_size)
    assert "LOCAL_AFTER_DELTA" in tail_line

    # _read_last_non_empty_line on all-whitespace file raises LedgerCorruptionError
    blank_path = tmp_path / "blank_only.jsonl"
    blank_path.write_text("\n\n   \n", encoding="utf-8")
    blank_ledger = CryptographicAuditLedger(ledger_path=blank_path)
    assert blank_ledger._last_record is None
    with pytest.raises(LedgerCorruptionError, match="missing expected final record"):
        blank_ledger._read_last_non_empty_line(blank_path.stat().st_size)

    # read_all on missing file + _verify_tail_o1 when _last_record is None and size == 0
    missing_ledger = CryptographicAuditLedger(ledger_path=tmp_path / "missing.jsonl")
    assert missing_ledger.read_all() == []
    missing_ledger.ledger_path.write_text("", encoding="utf-8")
    missing_ledger._verify_tail_o1()
    missing_ledger.ledger_path.write_text(
        '{"seq":0,"prev_record_hash":"'
        + "0" * 64
        + '","record_hash":"bad","timestamp_utc":"t","action":"a","payload":{}}\n',
        encoding="utf-8",
    )
    # _verify_tail_o1 when _last_record is None and current_size > 0 -> calls _init_or_load -> raises
    with pytest.raises(LedgerCorruptionError, match="Tampered record"):
        missing_ledger.append("X", {})

    # Subsequent append / verify_chain_integrity after _load_error is latched
    assert missing_ledger.verify_chain_integrity()[0] is False
    with pytest.raises(LedgerCorruptionError, match="Cannot append to corrupted"):
        missing_ledger.append("Y", {})

    # _verify_delta_from_last when _last_record is None calls _init_or_load
    fresh = CryptographicAuditLedger(ledger_path=tmp_path / "fresh.jsonl")
    fresh.append("A", {})
    fresh._last_record = None
    fresh._verify_delta_from_last(fresh.ledger_path.stat().st_size)

    # Vanished file & truncated file detection
    fresh_size = fresh.ledger_path.stat().st_size
    fresh.ledger_path.write_text("x", encoding="utf-8")
    with pytest.raises(LedgerCorruptionError, match="truncation detected"):
        fresh._verify_tail_o1()
    fresh.ledger_path.unlink()
    with pytest.raises(LedgerCorruptionError, match="vanished"):
        fresh._verify_tail_o1()

    # Seq mismatch, broken prev_hash, corrupt JSON in _init_or_load & _verify_delta_from_last
    corrupt_json = tmp_path / "corrupt.jsonl"
    corrupt_json.write_text("{bad\n", encoding="utf-8")
    c_led = CryptographicAuditLedger(ledger_path=corrupt_json)
    assert c_led._load_error is not None
    assert c_led.verify_integrity() is False

    seq_bad = tmp_path / "seq_bad.jsonl"
    l_ok = CryptographicAuditLedger(ledger_path=seq_bad)
    r0 = l_ok.append("A", {})
    seq_bad.write_text(json.dumps({**r0.__dict__, "seq": 5}) + "\n", encoding="utf-8")
    assert CryptographicAuditLedger(ledger_path=seq_bad).verify_chain_integrity()[0] is False

    prev_bad = tmp_path / "prev_bad.jsonl"
    l_p = CryptographicAuditLedger(ledger_path=prev_bad)
    r0p = l_p.append("A", {})
    prev_bad.write_text(json.dumps({**r0p.__dict__, "prev_record_hash": "f" * 64}) + "\n", encoding="utf-8")
    assert CryptographicAuditLedger(ledger_path=prev_bad).verify_chain_integrity()[0] is False

    # Delta tamper cases (seq mismatch, prev_hash mismatch, digest mismatch)
    delta_p = tmp_path / "delta_tamper.jsonl"
    ld1 = CryptographicAuditLedger(ledger_path=delta_p)
    ld1.append("A", {})
    ld2 = CryptographicAuditLedger(ledger_path=delta_p)
    r_delta = ld2.append("B", {})
    # Replace line 2 with wrong seq
    lines = delta_p.read_text(encoding="utf-8").splitlines()
    bad_d1 = json.loads(lines[1])
    bad_d1["seq"] = 99
    delta_p.write_text(lines[0] + "\n" + json.dumps(bad_d1) + "\n", encoding="utf-8")
    with pytest.raises(LedgerCorruptionError, match="Sequence mismatch"):
        ld1._verify_delta_from_last(delta_p.stat().st_size)

    bad_d2 = json.loads(lines[1])
    bad_d2["prev_record_hash"] = "a" * 64
    delta_p.write_text(lines[0] + "\n" + json.dumps(bad_d2) + "\n", encoding="utf-8")
    with pytest.raises(LedgerCorruptionError, match="prev_hash mismatch"):
        ld1._verify_delta_from_last(delta_p.stat().st_size)

    bad_d3 = json.loads(lines[1])
    bad_d3["record_hash"] = "b" * 64
    delta_p.write_text(lines[0] + "\n" + json.dumps(bad_d3) + "\n", encoding="utf-8")
    with pytest.raises(LedgerCorruptionError, match="hash mismatch"):
        ld1._verify_delta_from_last(delta_p.stat().st_size)

    # Tail tampering at identical size (seq mismatch & digest mismatch)
    tail_p = tmp_path / "tail_tamper.jsonl"
    lt = CryptographicAuditLedger(ledger_path=tail_p)
    rt = lt.append("A", {})
    fake_seq = json.dumps({**rt.__dict__, "seq": 9}, sort_keys=True, separators=(",", ":")) + "\n"
    tail_p.write_text(fake_seq, encoding="utf-8")
    with pytest.raises(LedgerCorruptionError, match="Tail record tampering"):
        lt._verify_tail_o1()

    # Digest mismatch with matching seq & record_hash + verify_chain_integrity catching corruption at runtime
    lt._hmac_secret = b"different-secret"
    tail_p.write_text(rt.to_json() + "\n", encoding="utf-8")
    with pytest.raises(LedgerCorruptionError, match="digest mismatch"):
        lt._verify_tail_o1()
    assert lt.verify_chain_integrity()[0] is False

    # FileLockGuard error -> LedgerLockError
    with patch.object(cal_mod, "FileLockGuard", side_effect=TimeoutError("locked")):
        with pytest.raises(LedgerLockError, match="Failed acquiring audit ledger lock"):
            lt.append("LOCKED", {})


def test_journal_helper_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OBSIDIAN_VAULT_PATH", raising=False)
    monkeypatch.delenv("EXCEL_JOURNAL_PATH", raising=False)
    assert jh_mod._safe_confidence(None, 0.5) == 0.5
    assert jh_mod._safe_confidence(True, 0.5) == 0.5
    assert jh_mod._safe_confidence(float("nan"), 0.5) == 0.5
    assert jh_mod._safe_confidence("bad", 0.5) == 0.5
    assert jh_mod._safe_confidence(0.85, None) == 0.85

    md = jh_mod.format_dataview_journal({"symbol": "XAUUSD", "confidence": None})
    assert "**Confidence**: `N/A`" in md
    row = jh_mod.format_spreadsheet_row({"symbol": "EURUSD", "action": "buy"})
    assert row["Symbol"] == "EURUSD"

    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    csv_path = tmp_path / "journal.csv"
    xlsx_path = tmp_path / "journal.xlsx"

    trade = {"date": "2026-11-24", "symbol": "EURUSD", "action": "BUY", "ticket": "#123", "confidence": 0.9}
    # 1. Obsidian + CSV
    res_csv = jh_mod.record_trade_to_workspace(
        {"workspace": {"obsidian": {"vault_path": str(vault_dir)}, "excel": {"journal_path": str(csv_path)}}},
        trade,
    )
    assert res_csv["obsidian_saved"] is True and res_csv["excel_saved"] is True

    # 2. New xlsx + existing xlsx (same sheet + new sheet)
    res_x1 = jh_mod.record_trade_to_workspace(
        {"workspace": {"excel": {"journal_path": str(xlsx_path), "sheet_name": "Trades"}}},
        trade,
    )
    res_x2 = jh_mod.record_trade_to_workspace(
        {"workspace": {"excel": {"journal_path": str(xlsx_path), "sheet_name": "Trades"}}},
        trade,
    )
    res_x3 = jh_mod.record_trade_to_workspace(
        {"workspace": {"excel": {"journal_path": str(xlsx_path), "sheet_name": "OtherSheet"}}},
        trade,
    )
    assert res_x1["excel_saved"] and res_x2["excel_saved"] and res_x3["excel_saved"]

    # 3. Obsidian traversal rejection & filename escape via is_relative_to mock
    res_trav = jh_mod.record_trade_to_workspace(
        {"workspace": {"obsidian": {"vault_path": str(vault_dir), "journal_folder": "../../escape"}}},
        trade,
    )
    assert "Obsidian write failed" in (res_trav["error"] or "")

    orig_rel = Path.is_relative_to

    def _rel_fail_second(self_p: Path, other: Path) -> bool:
        if self_p.suffix == ".md":
            return False
        return orig_rel(self_p, other)

    with patch.object(Path, "is_relative_to", _rel_fail_second):
        res_fname_esc = jh_mod.record_trade_to_workspace(
            {"workspace": {"obsidian": {"vault_path": str(vault_dir)}}},
            trade,
        )
    assert "Obsidian write failed" in (res_fname_esc["error"] or "")

    # 4. Excel write failure + _atomic_save_workbook unlink cleanup error + xlsx init unlink cleanup
    wb_mock = MagicMock()
    wb_mock.save.side_effect = OSError("save fail")
    with patch.object(Path, "unlink", side_effect=OSError("unlink fail")):
        with pytest.raises(OSError, match="save fail"):
            jh_mod._atomic_save_workbook(wb_mock, xlsx_path)

    with patch("pandas.ExcelWriter", side_effect=OSError("init fail")):
        res_ex_err = jh_mod.record_trade_to_workspace(
            {
                "workspace": {
                    "obsidian": {"vault_path": str(vault_dir), "journal_folder": "../../escape"},
                    "excel": {"journal_path": str(tmp_path / "fail_init.xlsx")},
                }
            },
            trade,
        )
    assert "Obsidian write failed" in (res_ex_err["error"] or "") and "Excel write failed" in (
        res_ex_err["error"] or ""
    )

    # Also test tmp_path unlink error in init xlsx branch
    with (
        patch("pandas.ExcelWriter", side_effect=OSError("init fail 2")),
        patch.object(Path, "unlink", side_effect=OSError("unlink fail 2")),
    ):
        res_ex_err2 = jh_mod.record_trade_to_workspace(
            {"workspace": {"excel": {"journal_path": str(tmp_path / "fail_init2.xlsx")}}},
            trade,
        )
    assert "Excel write failed" in (res_ex_err2["error"] or "")


@pytest.mark.asyncio
async def test_pending_action_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    assert default_pending_dir() == tmp_path / "pending_orders"

    # Legacy migration + OSError swallow
    legacy = tmp_path / "legacy_pending"
    legacy.mkdir()
    (legacy / "pending_action_leg1.json").write_text("{}", encoding="utf-8")
    with patch("monika.infrastructure.storage.pending_action.LEGACY_PENDING_DIR", legacy):
        mgr_default = PendingActionManager(base_dir=None)
        assert (mgr_default.base_dir / "pending_action_leg1.json").exists()
        # Run migration again when target exists
        (legacy / "pending_action_leg1.json").write_text("{}", encoding="utf-8")
        mgr_default._migrate_legacy_pending_dir()

    with patch("monika.infrastructure.storage.pending_action.LEGACY_PENDING_DIR", tmp_path / "missing_leg"):
        PendingActionManager(base_dir=None)

    with patch.object(Path, "resolve", side_effect=OSError("perm denied")):
        mgr_default._migrate_legacy_pending_dir()

    # Helpers: from_dict invalid status, _extract_comment, _extract_ticket, _exact_nonce_match
    pa_bad_status = PendingAction.from_dict({"status": "WEIRD"})
    assert pa_bad_status.status == PendingActionStatus.AMBIGUOUS_RECONCILE_REQUIRED
    assert _extract_comment(type("O", (), {"comment": "c"})()) == "c"
    assert _extract_ticket({"order": 11}) == 11
    assert _extract_ticket(type("O", (), {"position_id": 22})()) == 22
    assert _extract_ticket({}) is None
    assert _extract_ticket({"ticket": "bad"}) is None
    assert (
        _exact_nonce_match(
            PendingAction(client_order_id="1", symbol="X", action="buy", volume=1.0, nonce="short"), "short"
        )
        is False
    )

    mgr = PendingActionManager(base_dir=tmp_path / "pa")
    # Missing action returns None on all state transitions
    assert mgr.commit_action("nope") is None
    assert mgr.fail_action("nope", "e") is None
    assert mgr.mark_unconfirmed("nope", "e") is None
    assert mgr.mark_ambiguous("nope", "e") is None

    # Corrupt action file -> get_action returns None; get_unconfirmed returns ambiguous; cleanup skips
    (mgr.base_dir / "pending_action_corrupt.json").write_text("{bad", encoding="utf-8")
    assert mgr.get_action("corrupt") is None
    assert mgr.has_ambiguous_actions() is True
    assert mgr.cleanup_old_actions() == 0
    (mgr.base_dir / "pending_action_corrupt.json").unlink()

    # Non-existent base_dir branches
    empty_mgr = PendingActionManager(base_dir=tmp_path / "pa_empty")
    empty_mgr.base_dir.rmdir()
    assert empty_mgr.get_unconfirmed_actions() == []
    assert empty_mgr.cleanup_old_actions() == 0

    # Reconcile empty
    assert await mgr.reconcile_at_boot(None) == []

    # Reconcile with mt5_client=None
    act_none = mgr.begin_action("EURUSD", "buy", 0.1, client_order_id="id_none")
    res_none = await mgr.reconcile_at_boot(None)
    assert res_none[0]["status"] == "RECONCILED_AMBIGUOUS"

    # Reconcile with missing nonce
    (mgr.base_dir / "pending_action_id_none.json").unlink()
    act_no_nonce = mgr.begin_action("EURUSD", "buy", 0.1, client_order_id="id_no_nonce")
    act_no_nonce.nonce = ""
    mgr._atomic_write_action(act_no_nonce)
    res_no_nonce = await mgr.reconcile_at_boot(MagicMock())
    assert res_no_nonce[0]["status"] == "RECONCILED_AMBIGUOUS"
    (mgr.base_dir / "pending_action_id_no_nonce.json").unlink()

    # Reconcile matching via orders, deals, broker error, grace period expired -> FAILED, recent -> UNCONFIRMED
    a_ord = mgr.begin_action("EURUSD", "buy", 0.1, client_order_id="id_ord")
    mt5_ord = MagicMock()
    mt5_ord.get_open_positions = AsyncMock(return_value=[{"comment": "other", "ticket": 1}])
    mt5_ord.get_orders = AsyncMock(
        return_value=[{"comment": "wrong", "ticket": 1}, {"comment": f"m:{a_ord.nonce}", "ticket": 55}]
    )
    res_ord = await mgr.reconcile_at_boot(mt5_ord)
    assert res_ord[0]["status"] == "RECONCILED_COMMITTED" and res_ord[0]["ticket"] == 55

    a_deal = mgr.begin_action("EURUSD", "buy", 0.1, client_order_id="id_deal")
    mt5_deal = MagicMock(spec=["get_open_positions", "get_deal_history"])
    mt5_deal.get_open_positions = AsyncMock(return_value=[])
    mt5_deal.get_deal_history = AsyncMock(
        return_value=[{"comment": "wrong", "ticket": 1}, {"comment": f"m:{a_deal.nonce}", "ticket": 77}]
    )
    res_deal = await mgr.reconcile_at_boot(mt5_deal)
    assert res_deal[0]["status"] == "RECONCILED_COMMITTED" and res_deal[0]["ticket"] == 77

    a_err = mgr.begin_action("EURUSD", "buy", 0.1, client_order_id="id_err")
    mt5_err = MagicMock()
    mt5_err.get_open_positions = AsyncMock(side_effect=RuntimeError("pos err"))
    mt5_err.get_orders = AsyncMock(side_effect=RuntimeError("ord err"))
    mt5_err.get_deal_history = AsyncMock(side_effect=RuntimeError("deal err"))
    res_err = await mgr.reconcile_at_boot(mt5_err)
    assert res_err[0]["status"] == "RECONCILED_AMBIGUOUS"
    (mgr.base_dir / "pending_action_id_err.json").unlink()

    a_old = mgr.begin_action("EURUSD", "buy", 0.1, client_order_id="id_old")
    a_old.timestamp = time.time() - 500.0
    mgr._atomic_write_action(a_old)
    mt5_empty = MagicMock()
    mt5_empty.get_open_positions = AsyncMock(return_value=[])
    mt5_empty.get_orders = AsyncMock(return_value=[])
    mt5_empty.get_deal_history = AsyncMock(return_value=[])
    res_old = await mgr.reconcile_at_boot(mt5_empty)
    assert res_old[0]["status"] == "RECONCILED_FAILED"

    a_recent = mgr.begin_action("EURUSD", "buy", 0.1, client_order_id="id_recent")
    res_rec = await mgr.reconcile_at_boot(mt5_empty)
    assert res_rec[0]["status"] == "RECONCILED_UNCONFIRMED"

    # cleanup_old_actions removes old committed/failed and keeps recent
    a_old_loaded = mgr.get_action("id_old")
    assert a_old_loaded is not None
    a_old_loaded.updated_at = time.time() - 200000.0
    mgr._atomic_write_action(a_old_loaded)
    assert mgr.cleanup_old_actions(max_age_seconds=100.0) == 1


def test_playbook_catalog_repository_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "data"))
    repo = PlaybookCatalogRepository()
    # Default dir resolves to REPO_ROOT/skills/trading/playbooks
    default_dir = repo.get_playbooks_dir()
    assert default_dir.name == "playbooks"

    # Missing dir returns []
    missing_repo = PlaybookCatalogRepository()
    missing_repo._playbooks_dir = tmp_path / "missing_pb"
    with patch("monika.infrastructure.storage.playbook_catalog_repository.REPO_ROOT", tmp_path / "no_repo"):
        assert missing_repo.load_playbooks_for_symbol("XAUUSD") == []
        assert missing_repo.load_reserve_playbooks() == []

    pb_dir = tmp_path / "pb"
    pb_dir.mkdir()
    repo.set_playbooks_dir(pb_dir)
    assert repo.get_playbooks_dir() == pb_dir

    # Static & runtime playbooks + parse failure skipped + cache hit
    (pb_dir / "other_pb.md").write_text("ignored", encoding="utf-8")
    (pb_dir / "xauusd_1.md").write_text(
        "---\nname: pb1\nsymbol: XAUUSD\nprofit_factor: 2.1\nregime: trend\nwalk_forward_validated: true\nsharpe_ratio: 1.8\n---\nStop-Loss = 1.2x ATR\nTake-Profit = 3.0x ATR\nMax Holding = 12 bars\n",
        encoding="utf-8",
    )
    (pb_dir / "xauusd_bad.md").write_text("---\nname: bad\n", encoding="utf-8")
    rt_dir = tmp_path / "data" / "runtime_playbooks"
    rt_dir.mkdir(parents=True)
    (rt_dir / "other_rt.md").write_text("ignored", encoding="utf-8")
    (rt_dir / "xauusd_2.md").write_text(
        "---\nname: pb2\nsymbol: XAUUSD\nprofit_factor: 1.5\nregime: range\nlegacy_unvalidated: false\n---\nset at 2.0x ATR\nplaced at 4.0x ATR\nwithin 10 bars\n",
        encoding="utf-8",
    )
    with patch("monika.core.paths.get_runtime_playbooks_dir", return_value=rt_dir):
        with patch.object(
            repo,
            "parse_playbook_file",
            side_effect=[
                repo.parse_playbook_file(pb_dir / "xauusd_1.md", "XAUUSD"),
                RuntimeError("parse boom"),
                repo.parse_playbook_file(rt_dir / "xauusd_2.md", "XAUUSD"),
            ],
        ):
            specs = repo.load_playbooks_for_symbol("xauusd")
            assert len(specs) == 2
            # Cache hit
            assert repo.load_playbooks_for_symbol("XAUUSD") is specs

        # Also test when parse_playbook_file returns None
        repo._cached_specs.clear()
        with patch.object(repo, "parse_playbook_file", return_value=None):
            assert repo.load_playbooks_for_symbol("XAUUSD") == []

    # Also test when runtime playbooks dir doesn't exist
    repo._cached_specs.clear()
    with patch("monika.core.paths.get_runtime_playbooks_dir", return_value=tmp_path / "missing_rt_dir"):
        assert len(repo.load_playbooks_for_symbol("XAUUSD")) >= 1

    # parse_playbook_text edge branches (non-dict YAML falls back to line parser)
    assert repo.parse_playbook_text("no frontmatter", "XAUUSD") is None
    assert repo.parse_playbook_text("---\nonly one fence", "XAUUSD") is None
    assert repo.parse_playbook_text("---\njust a yaml string\n---\nbody\n", "XAUUSD") is not None
    # YAML error -> fallback key:value parser (including comment & blank lines) + symbol mismatch
    fallback_yaml = "---\n# comment\n\nbadline\nname: fb\n: [unclosed\nsymbol: EURUSD\n---\nbody\n"
    assert repo.parse_playbook_text(fallback_yaml, "XAUUSD") is None

    # Regimes, NaN/Inf/bad float/int, legacy_unvalidated=true
    for reg, legacy_flag in (
        ("breakout", "true"),
        ("volatile", "false"),
        ("custom_reg", "maybe"),
    ):
        txt = f"---\nname: p\nsymbol: XAUUSD\nprofit_factor: nan\nmax_drawdown_pct: bad\nregime: {reg}\nlegacy_unvalidated: {legacy_flag}\n---\nMax Holding = bad bars\nwithin bad bars\n"
        sp = repo.parse_playbook_text(txt, "XAUUSD")
        assert sp is not None

    # Reserve catalog branches
    (pb_dir / "reserve_catalog.json").write_text(
        json.dumps({"XAUUSD": [{"name": "r1"}], "BAD": "not-list", "EURUSD": [{"name": "r2"}]}),
        encoding="utf-8",
    )
    assert len(repo.load_reserve_playbooks("XAUUSD")) == 1
    assert repo.load_reserve_playbooks("BAD") == []
    assert len(repo.load_reserve_playbooks()) == 2
    (pb_dir / "reserve_catalog.json").write_text("{corrupt", encoding="utf-8")
    assert repo.load_reserve_playbooks() == []


def test_spill_store_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "data"))
    assert get_default_spill_dir() == tmp_path / "data" / "tool_spill"
    monkeypatch.delenv("MONIKA_DATA_DIR", raising=False)
    monkeypatch.delenv("MONIKA_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert get_default_spill_dir() == tmp_path / "local" / "monika" / "tool_spill"
    with patch.object(sys, "platform", "linux"):
        assert "tool_spill" in str(get_default_spill_dir())

    assert encode_safe_segment(".") == "~002E"
    assert encode_safe_segment("..") == "~002E~002E"
    assert encode_safe_segment("a~b/c") == "a~007Eb~002Fc"

    SpillStore.reset()
    store = SpillStore.get_instance(base_dir=tmp_path / "spill", max_preview_chars=20)
    assert get_spill_store() is store
    assert store.generate_preview("short", 100) == "short"
    assert "spilled to disk" in store.generate_preview("a" * 50, max_chars=10, head_ratio=1.0)

    # spill_artifact boundary violation & write error & explicit artifact_id
    with patch.object(Path, "is_relative_to", return_value=False):
        bad_bound = store.spill_artifact("hi", artifact_id="x1")
        assert bad_bound["spilled"] is False and "Security boundary" in bad_bound["error"]

    with patch("monika.infrastructure.storage.spill_store.atomic_write_text", side_effect=OSError("disk full")):
        bad_write = store.spill_artifact({"k": "v"}, artifact_id="x2")
        assert bad_write["spilled"] is False and "disk full" in bad_write["error"]

    ok_res = store.spill_artifact("hello world", artifact_id="my_art")
    assert ok_res["spilled"] is True
    assert store.load_artifact("my_art") == "hello world"
    assert store.load_artifact("my_art.txt") == "hello world"
    assert store.load_artifact(ok_res["file_path"]) == "hello world"

    # Corrupt .json load falls back to raw str; missing/directory path returns None
    bad_json_art = store.base_dir / "corrupt_art.json"
    bad_json_art.write_text("{not-json", encoding="utf-8")
    assert store.load_artifact("corrupt_art") == "{not-json"
    assert store.load_artifact("../outside") is None
    assert store.load_artifact("missing_art") is None
    assert store.load_artifact(str(store.base_dir)) is None

    # cleanup_expired: missing dir, expired file, unlink error, glob error
    assert SpillStore(base_dir=tmp_path / "nonexistent_spill").cleanup_expired() == 0
    # Wait: SpillStore(base_dir=...) creates base_dir in __init__, so use root_dir to leave base_dir missing!
    no_dir_store = SpillStore(root_dir=tmp_path / "no_base_dir")
    assert no_dir_store.cleanup_expired() == 0
    assert no_dir_store.reap_expired() == 0

    (store.base_dir / "subdir").mkdir()
    old_f = store.base_dir / "old.txt"
    old_f.write_text("old", encoding="utf-8")
    os.utime(old_f, (1.0, 1.0))
    assert store.cleanup_expired(max_age_seconds=10) >= 1

    old_f2 = store.base_dir / "old2.txt"
    old_f2.write_text("old2", encoding="utf-8")
    os.utime(old_f2, (1.0, 1.0))
    with patch.object(Path, "unlink", side_effect=OSError("locked")):
        assert store.cleanup_expired(max_age_seconds=10) == 0
    with patch.object(Path, "glob", side_effect=OSError("glob err")):
        assert store.cleanup_expired() == 0

    # reap_expired: expired ttl, stat/unlink errors, size cap eviction
    assert store.clean_session("no-such-sess") is False
    ref = store.save_text("sess-1", "bash", "abcdef" * 20)
    assert Path(ref.locator).exists()
    s_dir = store.get_session_dir("sess-1")
    (s_dir / "ignore.dir").mkdir()
    (s_dir / "dir_named.txt").mkdir()
    old_spill = s_dir / "expired.txt"
    old_spill.write_text("old", encoding="utf-8")
    os.utime(old_spill, (1.0, 1.0))
    # Add two more files to exceed max_bytes=10
    (s_dir / "f1.txt").write_text("12345678", encoding="utf-8")
    (s_dir / "f2.txt").write_text("12345678", encoding="utf-8")
    assert store.reap_expired(ttl_seconds=100.0, max_bytes=10) >= 2

    # reap_expired error branches (stat raises, unlink raises during size cap)
    (s_dir / "f3.txt").write_text("123456789012345", encoding="utf-8")
    with patch.object(Path, "stat", side_effect=OSError("stat err")):
        assert store.reap_expired() == 0
    with patch.object(Path, "unlink", side_effect=OSError("unlink err")):
        assert store.reap_expired(ttl_seconds=999999999.0, max_bytes=1) == 0

    assert store.clean_session("sess-1") is True
    SpillStore.reset()
