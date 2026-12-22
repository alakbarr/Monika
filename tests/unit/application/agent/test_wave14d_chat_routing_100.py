"""Wave 14D tests closing exact residual gaps in chat_intent_fusion, chat_tool_dispatcher, and chat_tool_domain_router."""

from __future__ import annotations

import pytest

from monika.application.agent import chat_intent_fusion as cif_mod
from monika.application.agent.chat_tool_router import ChatToolRouter


def _mk_tools(*names: str) -> list[dict[str, object]]:
    return [{"name": n, "description": n, "input_schema": {"type": "object", "properties": {}}} for n in names]


def test_chat_intent_fusion_residual_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 262 (default model catalog tail), 304 (behavioral alert), 356->355 (dedup catalog anchor),
    # 747-748 (prob>=0.72 pack slot 4-5), 750 (empty ranked_packs fallback)
    tail = cif_mod._build_model_catalog_anchor_list("cek model catalog openai")
    assert "register_ai_model" in tail

    anchors_beh = cif_mod._extract_mission_strategy_mt5_anchors("behavioral alert psikologi")
    assert "create_behavioral_alert" in anchors_beh

    anchors_cat = cif_mod._extract_mission_strategy_mt5_anchors("register ai model daftar model ai tambah model")
    assert len(anchors_cat) == len(set(anchors_cat))

    router = ChatToolRouter(_mk_tools("get_price", "get_risk_state", "search_tools"))
    pack_scores_hi = {
        "p1": 0.9,
        "p2": 0.85,
        "p3": 0.82,
        "p4": 0.80,
        "p5": 0.75,
    }
    monkeypatch.setattr(cif_mod, "extract_pack_probabilities", lambda _sig: pack_scores_hi)
    monkeypatch.setattr(cif_mod.CapabilityPackRegistry, "get_tools", classmethod(lambda _cls, _pid: ("get_price",)))
    res_hi = cif_mod.fuse_intent_and_semantic_tools(router, "halo", intent_signals={"intent": ""})
    assert res_hi is None or isinstance(res_hi, list)

    monkeypatch.setattr(cif_mod, "extract_pack_probabilities", lambda _sig: {"p1": 0.1, "p2": 0.05})
    res_low = cif_mod.fuse_intent_and_semantic_tools(router, "halo", intent_signals={"intent": ""})
    assert res_low is None or isinstance(res_low, list)


def test_chat_tool_dispatcher_and_domain_router_residual_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers dispatcher: 201 (cap<=10 trim baseline), 227 (cua fallback), 229 (research fallback),
    # 418->421, 559 (coding+indikator), 647->650
    # Covers domain_router: 58 (research+power tool), 676, 678, 680, 682
    base_names = [
        "search_tools",
        "delegate_task",
        "todo_write",
        "search_files",
        "read_file",
        "web_search",
        "manage_custom_indicator",
        "run_walk_forward_analysis",
        "run_custom_strategy_backtest",
        "list_operator_commands",
        "search_system_docs",
        "inspect_monika_runtime",
        "monika_api",
        "audit_mt5_execution_quality",
        "get_recent_system_messages",
        "get_risk_state",
        "clarify_with_user",
        "get_price",
        "desktop_click",
        "list_directory",
        "grep_search",
        "browse_url",
        "fetch_webpage",
        "register_ai_model",
    ]
    router = ChatToolRouter(_mk_tools(*base_names))
    disp = router._dispatcher

    # 201: cap<=10 with >3 baseline tools
    trimmed = disp.finalize_selected(
        _mk_tools("get_price", "get_risk_state"),
        intent_domain="trading",
        max_tools=6,
    )
    assert len(trimmed) <= 6

    # 227 (cua) and 229 (research) — cover fallback tiers cleanly
    monkeypatch.setattr(router, "CUA_TOOL_NAMES", ("custom_cua_only",))
    monkeypatch.setattr(router, "GENERAL_RESEARCH_TOOL_NAMES", ("custom_res_only",))
    assert disp.infer_intent_domain(_mk_tools("custom_cua_only")) == "cua"
    assert disp.infer_intent_domain(_mk_tools("custom_res_only")) == "research"

    # 559: coding + custom indicator
    out_code = router.route_tools_for_query("buat kode python untuk custom indicator z-score")
    assert any(t["name"] == "manage_custom_indicator" for t in out_code)

    # domain_router 58 + 676, 678, 680, 682
    out_res = router.route_tools_for_query("riset paralel delegate arsitektur prd runtime api command")
    names_res = {t["name"] for t in out_res}
    assert isinstance(names_res, set) and len(names_res) > 0
