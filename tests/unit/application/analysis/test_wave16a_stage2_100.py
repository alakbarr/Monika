"""Wave 16A tests closing exact residual gaps in stage2_prefetcher.py."""

from __future__ import annotations

import base64
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from monika.application.analysis.prefetch import stage2_prefetcher as s2_mod


@pytest.mark.asyncio
async def test_stage2_prefetcher_eth_error_missing_png_and_mtf_vision_image(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Covers stage2_prefetcher.py: 282->299 (ETHUSD stablecoin error),
    # 424->429 (png_path exists=False when current_bytes is None), 456-459 (multi_tf_vision_image populated)
    from monika.application.analysis.tools.domain import multimodal_tools as mm_mod
    from monika.application.analysis.validators import core_data_validator as cdv_mod
    from monika.application.analysis.validators import multi_tf_chart_renderer as mtcr_mod
    from monika.application.analytics import chart_generator as cg_mod
    from monika.application.services import technical_indicator_service as tis_mod
    from monika.application.validation import data_validator as dv_mod

    monkeypatch.setattr(
        cdv_mod.CoreDataValidator,
        "validate_and_fetch_core_data",
        AsyncMock(return_value=(True, {}, [])),
    )
    monkeypatch.setattr(dv_mod, "validate_data_freshness", AsyncMock(return_value=(True, [])))
    monkeypatch.setattr(dv_mod, "check_data_coherence", AsyncMock(return_value={"coherent": True, "issues": []}))
    monkeypatch.setattr(
        s2_mod,
        "get_analysis_data_port",
        lambda _s: SimpleNamespace(resolve_chart_workspace_config=AsyncMock(return_value={})),
    )
    monkeypatch.setattr(s2_mod, "get_timesfm_engine", lambda: None)
    monkeypatch.setattr(
        s2_mod,
        "_stage2_report__format_bundle_report",
        AsyncMock(side_effect=lambda _self, data, *_a, **_k: ("report", data)),
    )

    df = pd.DataFrame(
        {"open": [1.0] * 25, "high": [2.0] * 25, "low": [0.5] * 25, "close": [1.5] * 25, "volume": [10.0] * 25}
    )

    class _FakeTech:
        def __init__(self, *_a: object, **_k: object) -> None:
            return None

        async def compute_multi_tf_workspace_summary(self, *_a: object, **_k: object) -> dict[str, object]:
            return {"primary_timeframe": "H4", "timeframes": {"H4": {"ok": True}}}

        def get_cached_workspace_df(self, *_a: object, **_k: object) -> pd.DataFrame:
            return df

        async def _load_ohlcv(self, *_a: object, **_k: object) -> pd.DataFrame:
            return df

    monkeypatch.setattr(tis_mod, "TechnicalIndicatorService", _FakeTech)
    monkeypatch.setattr(
        cg_mod,
        "generate_configured_workspace_chart_async",
        AsyncMock(return_value=str(tmp_path / "missing_chart.png")),
    )
    monkeypatch.setattr(
        mtcr_mod,
        "render_multi_tf_chart_png",
        lambda *_a, **_k: (base64.b64encode(b"pngbytes").decode("ascii"), {"timeframe": "D1+H4"}),
    )
    monkeypatch.setattr(
        mm_mod.VisionImageProcessor,
        "clamp_image_to_budget",
        staticmethod(lambda raw: (raw, "image/png")),
    )

    async def _exec(name: str, _args: object) -> dict[str, object]:
        if name == "get_stablecoin_liquidity":
            return {"error": "unavailable"}
        return {"ok": True}

    bundler = s2_mod.Stage2DataBundler.__new__(s2_mod.Stage2DataBundler)
    bundler.executor = SimpleNamespace(session=SimpleNamespace(), settings={}, execute=_exec)
    bundler.settings = {}
    bundler.read_only = True
    report, data = await bundler.fetch_bundle("ETHUSD")
    assert report == "report"
    assert "stablecoin_liquidity" not in data
    assert "multi_tf_vision_image" in data
