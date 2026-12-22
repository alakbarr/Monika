"""Wave 12 tests closing validation and edge gaps in core config and primitives."""

from __future__ import annotations

import os
from pathlib import Path
import threading

import msgspec
import pytest

from monika.core.config._schemas_cppi import SelectiveVixShieldConfig
from monika.core.config._schemas_trading import RiskConfig
from monika.core.primitives import _decision_parsing as dp_mod
from monika.core.primitives.file_lock import FileLockGuard


def test_core_schema_validators_and_decision_msgspec() -> None:
    # SelectiveVixShieldConfig validators (89, 91, 93)
    with pytest.raises(ValueError, match="finite"):
        SelectiveVixShieldConfig.model_construct(
            mild_ratio=float("nan"),
            severe_ratio=1.2,
            mild_mult=0.75,
            severe_mult=0.5,
            stale_fallback_mult=0.8,
        )._validate_shield_bounds()
    with pytest.raises(ValueError, match="mild_ratio"):
        SelectiveVixShieldConfig.model_construct(
            mild_ratio=1.4,
            severe_ratio=1.2,
            mild_mult=0.75,
            severe_mult=0.5,
            stale_fallback_mult=0.8,
        )._validate_shield_bounds()
    with pytest.raises(ValueError, match="severe_mult"):
        SelectiveVixShieldConfig.model_construct(
            mild_ratio=1.1,
            severe_ratio=1.3,
            mild_mult=0.5,
            severe_mult=0.9,
            stale_fallback_mult=0.8,
        )._validate_shield_bounds()

    # RiskConfig validators (235-237, 248, 254)
    with pytest.raises(ValueError):
        RiskConfig(strategy_min_rr_overrides={"index_ibs_pullback": 0.01})
    with pytest.raises(ValueError):
        RiskConfig(sleeve_vol_parity_multipliers={"index_ibs_pullback": 99.0})
    with pytest.raises(ValueError):
        RiskConfig(group_slot_decay_weights={"us_equity": []})

    # _build_rich_decision_models with msgspec.Struct bases (239-249)
    class _BaseNoul(msgspec.Struct, frozen=True, kw_only=True):
        label: str = "x"

    class _BaseResp(msgspec.Struct, frozen=True, kw_only=True):
        ok: bool = True

    noul_cls, resp_cls = dp_mod._build_rich_decision_models(_BaseNoul, _BaseResp)
    assert noul_cls.__name__ == "RichNoulAnswer"
    assert resp_cls.__name__ == "RichDecisionResponse"


def test_file_lock_guard_double_close_and_cancel(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    lock_path = tmp_path / "t.lock"
    g = FileLockGuard(lock_path, timeout=0.1)
    g._close_fd()
    g._close_fd()

    # Cancel event triggers InterruptedError after BlockingIOError (72-73)
    cancel = threading.Event()
    if os.name == "nt":
        import msvcrt

        orig_locking = msvcrt.locking

        def _lock_and_cancel(*_a, **_k):
            cancel.set()
            raise OSError("locked")

        monkeypatch.setattr(msvcrt, "locking", _lock_and_cancel)
        g2 = FileLockGuard(lock_path, timeout=0.5, cancel_event=cancel)
        with pytest.raises((InterruptedError, TimeoutError, OSError)):
            g2.__enter__()
        monkeypatch.setattr(msvcrt, "locking", orig_locking)
    else:
        import fcntl

        def _flock_cancel(*_a, **_k):
            cancel.set()
            raise BlockingIOError("locked")

        monkeypatch.setattr(fcntl, "flock", _flock_cancel)
        if hasattr(fcntl, "fcntl"):
            monkeypatch.setattr(fcntl, "fcntl", _flock_cancel)
        g2 = FileLockGuard(lock_path, timeout=0.5, cancel_event=cancel)
        with pytest.raises(InterruptedError):
            g2.__enter__()
