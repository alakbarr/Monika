"""Wave 19A tests closing exact tot=1..2 gaps in context_verifier, custom_strategy_service, settings_vault_service, fxssi_sentiment, and web_reader."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.services import custom_strategy_service as css_mod
from monika.application.services import settings_vault_service as svs_mod
from monika.application.services.pattern_similarity import context_verifier as cv_mod
from monika.infrastructure.data_ingestion.scrapers.sentiment import fxssi_sentiment as fxssi_mod
from monika.infrastructure.data_ingestion.sources import web_reader as wr_mod


def test_context_verifier_non_finite_spread_confidence() -> None:
    # Covers context_verifier.py: 205->207 (spread_map present with sc is None)
    verifier = cv_mod.PatternContextVerifier.__new__(cv_mod.PatternContextVerifier)
    match = SimpleNamespace(
        similarity=0.8,
        symbol="EURUSD",
        date="2026-01-01",
        outcome="win",
        pnl_r=1.5,
        macro_regime="RISK_ON",
    )
    verdict = verifier._verdict_from_response(
        {
            "adjustment_level": "full_weight",
            "relevance": "high",
            "is_macro_driver_similar": True,
            "_score_spread_confidences": {"adjustment_level": "not-a-number"},
        },
        match=match,
    )
    assert verdict.adjustment_factor == 1.0


@pytest.mark.asyncio
async def test_custom_strategy_service_rejects_unsafe_ai_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers custom_strategy_service.py: 345->371 (check_sandbox_ast_escapes returns False)
    from monika.application.services import agent_runtime_service as ars_mod

    fake_cli = SimpleNamespace(
        model_name="fake-model",
        generate=AsyncMock(return_value="```python\nimport os\ndef evaluate(bars, indicators):\n    return None\n```"),
    )
    monkeypatch.setattr(css_mod, "load_all_config", lambda: {})
    monkeypatch.setattr(ars_mod.AgentRuntimeFacade, "resolve_llm_client", staticmethod(lambda *_a, **_k: fake_cli))
    out = await css_mod.CustomStrategyService.draft_with_ai(
        prompt="momentum breakout",
        symbol="EURUSD",
        timeframe="H1",
        mode="python",
    )
    assert out["model_used"] == "deterministic_template"


@pytest.mark.asyncio
async def test_settings_vault_service_skips_none_non_budget_bucket_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Covers settings_vault_service.py: 284->283 (v is None and k not in budget keys)
    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text("cost_tracking:\n  trading:\n    daily_budget_usd: 5.0\n", encoding="utf-8")
    monkeypatch.setattr(
        svs_mod, "_read_and_materialize_yaml_sync", lambda _p: {"cost_tracking": {"trading": {"daily_budget_usd": 5.0}}}
    )
    fake_ops = SimpleNamespace(get_budget_status=AsyncMock(return_value={}))
    merged, _diff, _reloaded = await svs_mod.SettingsVaultService.update_budget_and_limits(
        patch={"buckets": {"trading": {"alert_threshold_pct": None}}},
        settings_path=cfg_file,
        runtime_ops=fake_ops,
    )
    assert "alert_threshold_pct" not in merged.get("cost_tracking", {}).get("trading", {})


def test_fxssi_sentiment_parser_value_error_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers fxssi_sentiment.py: 109 (except lxml_etree.ParserError, ValueError: return {})
    monkeypatch.setattr(
        fxssi_mod.lxml_html, "fromstring", lambda *_a, **_k: (_ for _ in ()).throw(ValueError("bad html"))
    )
    fetcher = fxssi_mod.FXSSISentimentFetcher.__new__(fxssi_mod.FXSSISentimentFetcher)
    assert fetcher._parse_html("<html>broken</html>") == {}


def test_web_reader_extract_content_parser_value_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers web_reader.py: 625-626 (except lxml_etree.ParserError, ValueError -> empty html element)
    monkeypatch.setattr(wr_mod.lxml_html, "fromstring", lambda *_a, **_k: (_ for _ in ()).throw(ValueError("bad html")))
    reader = wr_mod.WebReader.__new__(wr_mod.WebReader)
    reader.max_chars = 1000
    out = reader._extract_content("https://example.com", "<html>bad</html>", 200)
    assert isinstance(out, dict)
