"""Wave 16C tests closing exact residual gaps in opencode/models, intelligence route, and market_data route."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse

from monika.core.models import store as store_mod
from monika.infrastructure.providers.opencode import models as oc_mod
from monika.interfaces.dashboard.routes import intelligence as int_mod
from monika.interfaces.dashboard.routes.trading_endpoints import market_data as md_mod


def test_opencode_models_prefix_stripping_and_unrelated_wire_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers opencode/models.py: 124-125 (opencode/ prefix stripped in get_opencode_model_specs),
    # 185 (unrelated upstream wire prefix reset to clean in resolve_opencode_model)
    fake_mspec = SimpleNamespace(
        id="opencode/test-model",
        provider="opencode",
        provider_wire_models={"opencode": "opencode/test-model"},
        wire_model="opencode/test-model",
        capabilities=frozenset(),
        context_window=128000,
        max_output_tokens=4096,
        is_free=True,
        zdr=False,
        supports_temperature=True,
        supports_top_p=True,
        reasoning_style="none",
        reasoning_efforts=(),
        supported_tool_choices=(),
        dialect="chat-completions",
        cost_tier="free",
        aliases=(),
    )
    fake_snap = SimpleNamespace(
        document=SimpleNamespace(models={"opencode/test-model": fake_mspec}),
        provider_index={},
    )
    monkeypatch.setattr(
        store_mod.ModelCatalogStore,
        "get_instance",
        classmethod(lambda _c: SimpleNamespace(get_snapshot=lambda: fake_snap)),
    )
    monkeypatch.setattr(oc_mod, "model_spec_to_opencode_spec", lambda _m: SimpleNamespace(is_free=True))
    specs = oc_mod.get_opencode_model_specs()
    assert "test-model" in specs

    monkeypatch.setattr(oc_mod, "resolve_wire_model", lambda *_a, **_k: "anthropic/other-model")
    monkeypatch.setattr(oc_mod, "resolve_model_entry", lambda *_a, **_k: (None, None))
    wire, _spec = oc_mod.resolve_opencode_model("opencode/my-clean")
    assert wire == "my-clean"


@pytest.mark.asyncio
async def test_dashboard_intelligence_fetch_full_and_market_data_drawing_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers intelligence.py: 155-159 (429 rate limit, 404 missing, 200 ok)
    # Covers market_data.py: 219 (commit on create), 247 (422), 250 (404), 265 (404), 268 (200 ok)
    monkeypatch.setattr(
        int_mod.BriefDataHubService,
        "fetch_news_full_content",
        AsyncMock(side_effect=int_mod.NewsFetchRateLimitError("slow down")),
    )
    with pytest.raises(HTTPException) as exc429:
        await int_mod.fetch_news_full_article(1, request=SimpleNamespace(), force=False)
    assert exc429.value.status_code == 429

    monkeypatch.setattr(int_mod.BriefDataHubService, "fetch_news_full_content", AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as exc404:
        await int_mod.fetch_news_full_article(1, request=SimpleNamespace(), force=False)
    assert exc404.value.status_code == 404

    monkeypatch.setattr(
        int_mod.BriefDataHubService,
        "fetch_news_full_content",
        AsyncMock(return_value={"status": "ok", "news_id": 1}),
    )
    ok_res = await int_mod.fetch_news_full_article(1, request=SimpleNamespace(), force=True)
    assert ok_res["status"] == "ok"

    # market_data.py drawings
    sess = SimpleNamespace(commit=AsyncMock())
    monkeypatch.setattr(md_mod.TerminalWorkspaceService, "create_drawing", AsyncMock(return_value={"id": "d1"}))
    payload_c = SimpleNamespace(timeframe="H1", drawing_type="trendline", points=[], style={}, label="L")
    res_c = await md_mod.create_chart_drawing("EURUSD", payload_c, SimpleNamespace(), session=sess)
    assert res_c["status"] == "ok" and sess.commit.await_count == 1

    payload_u = SimpleNamespace(points=[], style={}, label="L", timeframe="H1")
    monkeypatch.setattr(md_mod.TerminalWorkspaceService, "update_drawing", AsyncMock(side_effect=ValueError("bad")))
    res_u422 = await md_mod.update_chart_drawing("d1", payload_u, SimpleNamespace(), session=sess)
    assert isinstance(res_u422, JSONResponse) and res_u422.status_code == 422

    monkeypatch.setattr(md_mod.TerminalWorkspaceService, "update_drawing", AsyncMock(return_value=None))
    res_u404 = await md_mod.update_chart_drawing("d1", payload_u, SimpleNamespace(), session=sess)
    assert isinstance(res_u404, JSONResponse) and res_u404.status_code == 404

    monkeypatch.setattr(md_mod.TerminalWorkspaceService, "update_drawing", AsyncMock(return_value={"id": "d1"}))
    res_u_ok = await md_mod.update_chart_drawing("d1", payload_u, SimpleNamespace(), session=sess)
    assert res_u_ok["status"] == "ok" and sess.commit.await_count == 2

    monkeypatch.setattr(md_mod.TerminalWorkspaceService, "delete_drawing", AsyncMock(return_value=False))
    res_d404 = await md_mod.delete_chart_drawing("d1", SimpleNamespace(), session=sess)
    assert isinstance(res_d404, JSONResponse) and res_d404.status_code == 404

    monkeypatch.setattr(md_mod.TerminalWorkspaceService, "delete_drawing", AsyncMock(return_value=True))
    res_d_ok = await md_mod.delete_chart_drawing("d1", SimpleNamespace(), session=sess)
    assert res_d_ok["deleted"] is True and sess.commit.await_count == 3
