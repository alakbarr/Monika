"""Wave 17A tests closing exact residual gaps in docx/pptx report generators, migration 0006, and _london_gold_outcome."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from monika.application.backtest import _london_gold_outcome as lgo_mod
from monika.core.telemetry.reporting import docx_report_generator as docx_mod
from monika.core.telemetry.reporting import pptx_deck_generator as pptx_mod
from monika.core.validation import market_calendar as mc_mod


def test_docx_and_pptx_extension_and_escape_guards(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Covers docx_report_generator.py: 202 (invalid ext), 209 (is_relative_to escape)
    # Covers pptx_deck_generator.py: 246 (invalid ext), 253 (is_relative_to escape)
    dg = docx_mod.DocxReportGenerator(output_dir=str(tmp_path))
    with pytest.raises(ValueError, match="extension"):
        dg.generate_report({}, filename="bad.txt")

    pg = pptx_mod.PptxDeckGenerator(output_dir=str(tmp_path))
    with pytest.raises(ValueError, match="extension"):
        pg.generate_pitch_deck({}, filename="bad.txt")

    orig_resolve = Path.resolve

    def _escape_resolve(self: Path, strict: bool = False) -> Path:
        if self.name in ("escape.docx", "escape.pptx"):
            return tmp_path.parent / self.name
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _escape_resolve)
    with pytest.raises(ValueError, match="escapes output directory"):
        dg.generate_report({}, filename="escape.docx")
    with pytest.raises(ValueError, match="escapes output directory"):
        pg.generate_pitch_deck({}, filename="escape.pptx")


def test_migration_0006_pg_index_sql_and_online_skip_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 0006_chart_drawings_and_pending_orders.py: 73 (pg_indexes branch),
    # 129->exit (needs_recreate=False), 148->147 (col absent during downgrade)
    mig_path = (
        Path(__file__).resolve().parents[4]
        / "src"
        / "monika"
        / "infrastructure"
        / "database"
        / "migrations"
        / "versions"
        / "0006_chart_drawings_and_pending_orders.py"
    )
    spec = importlib.util.spec_from_file_location("m0006_wave17a", str(mig_path))
    assert spec is not None and spec.loader is not None
    m0006 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m0006)

    pg_bind = SimpleNamespace(
        dialect=SimpleNamespace(name="postgresql"),
        execute=lambda *_a, **_k: SimpleNamespace(fetchone=lambda: ("CREATE INDEX ... decision_source ...",)),
    )
    assert "decision_source" in m0006._index_sql(pg_bind, "uq_orders_symbol_active")

    all_cols = {name for name, _t in m0006._ORDER_COLUMNS}
    monkeypatch.setattr(
        m0006,
        "_inspect_state",
        lambda: (
            pg_bind,
            {"chart_drawings", "orders"},
            all_cols,
            {"uq_orders_symbol_active"},
            {"ix_chart_drawings_symbol", "idx_chart_drawings_sym_tf"},
            False,
        ),
    )
    fake_op = MagicMock()
    monkeypatch.setattr(m0006, "op", fake_op)
    m0006.upgrade()
    assert fake_op.drop_index.call_count == 0

    monkeypatch.setattr(
        m0006,
        "_inspect_state",
        lambda: (
            pg_bind,
            {"chart_drawings", "orders"},
            set(),
            {"uq_orders_symbol_active"},
            {"ix_chart_drawings_symbol", "idx_chart_drawings_sym_tf"},
            False,
        ),
    )
    m0006.downgrade()
    assert fake_op.drop_column.call_count == 0


def test_london_gold_outcome_d1_atr_trail_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _london_gold_outcome.py: 202->212 (same date bar), 233->176 (len(trs) < 14),
    # 237->176 (buy cand <= cur_sl), 241->176 (sell cand >= cur_sl)
    base_dt = datetime(2026, 8, 3, 12, 0, tzinfo=timezone.utc)
    bars = [
        SimpleNamespace(
            timestamp=base_dt + timedelta(minutes=i * 30),
            open=100.0,
            high=102.0,
            low=98.0,
            close=100.0,
        )
        for i in range(16)
    ]
    monkeypatch.setattr(mc_mod, "is_nyse_holiday", lambda _d: False)
    ev = SimpleNamespace(_calculate_outcome=lambda *_a, **_k: {"outcome": "hit"})
    trade_buy = SimpleNamespace(direction="buy", entry_price=100.0, stop_loss=95.0, take_profit=120.0)
    out_buy = lgo_mod.evaluate_d1_atr_trail_bars(
        ev,
        trade=trade_buy,
        bars=bars,
        prior_bars=[],
        trade_entry_time=base_dt,
        spread_pip=0.0,
        apply_costs=False,
        atr_pips=10.0,
        strats_cfg={},
        strat_id="xau_d1_trend",
    )
    trade_sell = SimpleNamespace(direction="sell", entry_price=100.0, stop_loss=105.0, take_profit=80.0)
    out_sell = lgo_mod.evaluate_d1_atr_trail_bars(
        ev,
        trade=trade_sell,
        bars=bars,
        prior_bars=[],
        trade_entry_time=base_dt,
        spread_pip=0.0,
        apply_costs=False,
        atr_pips=10.0,
        strats_cfg={},
        strat_id="xau_d1_trend",
    )
    assert out_buy is None and out_sell is None
