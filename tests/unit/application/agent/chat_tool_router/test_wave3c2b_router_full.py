"""Full statement and branch coverage tests for ChatToolRouter, dispatcher, and domain router."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.analysis.tools.tools_definitions import OPERATOR_INTERACTIVE_TOOLS


def test_chat_tool_router_core_and_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    # Minimal toolset for update_tools, find_missing_referenced_tools, and strip_dangerous_tools
    tiny_tools = [
        {"name": "terminal", "description": "run shell"},
        {"name": "patch", "description": "legacy patch"},
        {
            "name": "apply_file_patch",
            "description": "apply file patch",
            "input_schema": {"properties": {"path": {"description": "file path", "enum": ["a", "b"]}}},
        },
        {"name": "search_tools", "description": "search tools"},
        {"name": "read_file", "description": "read file"},
        {"name": ""},  # nameless entry exercises dispatcher line 45
    ]
    r = ChatToolRouter(list(tiny_tools))

    # update_tools: no-op on existing/empty, then real addition
    r.update_tools([{"name": "terminal"}, {"name": ""}])
    r.update_tools([{"name": "custom_skill_tool", "description": "custom skill"}])
    assert "custom_skill_tool" in r.tool_map

    missing = r.find_missing_referenced_tools()
    assert "load_tool_category" in missing

    # _infer_intent_domain variants
    assert r._infer_intent_domain([], explicit_domain="custom") == "custom"
    assert r._infer_intent_domain([{"name": "read_file"}]) == "coding"
    assert r._infer_intent_domain([{"name": "computer_use"}]) == "cua"
    assert r._infer_intent_domain([{"name": "search_academic"}]) == "research"
    assert r._infer_intent_domain([{"name": "get_market_quote"}]) == "trading"

    # strip_dangerous_tools: domain="coding" coerced to "trading", all-dangerous stripped -> [], safe kept -> returned
    r_danger = ChatToolRouter([{"name": "terminal", "description": "shell"}])
    assert r_danger.route_tools_for_query("docker deploy", domain="coding", is_admin=False) == []
    r_mixed = ChatToolRouter(
        [
            {"name": "terminal", "description": "shell"},
            {"name": "read_file", "description": "read"},
        ]
    )
    mixed_res = r_mixed.route_tools_for_query("fix bug", domain="coding", is_admin=False)
    assert any(t["name"] == "read_file" for t in mixed_res)
    r_full_cap = ChatToolRouter(list(OPERATOR_INTERACTIVE_TOOLS))
    assert len(r_full_cap.route_tools_for_query("fix bug src/a.py", max_tools=1)) <= 1
    assert r_mixed._finalize_selected(["bad_entry", {"name": "read_file"}]) == [{"name": "read_file"}]
    monkeypatch.setitem(r_mixed.DOMAIN_BASELINES, "general", ("get_system_health",))
    assert r_mixed._finalize_selected([{"name": "read_file"}], intent_domain="general") == [{"name": "read_file"}]

    # Empty core selection -> returns []
    assert ChatToolRouter([]).route_tools_for_query("hello random unknown") == []

    # model_name/provider_name compact budget branch
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda *_a: SimpleNamespace(resolve_compact_tool_budget_if_needed=lambda **_kw: 2),
    )
    capped = r.route_tools_for_query("fix test in src/foo.py", model_name="ollama:qwen", provider_name="ollama")
    assert len(capped) <= 2

    # _finalize_selected empty & non-dict entry & apply_file_patch suppressing patch
    assert r._finalize_selected([]) == []
    fin_input = [{"name": "apply_file_patch"}, {"name": "patch"}, "not_a_dict", {"name": ""}]
    fin = r._finalize_selected(fin_input, intent_domain="coding")
    fin_names = {t["name"] for t in fin}
    assert "apply_file_patch" in fin_names and "patch" not in fin_names


def test_chat_tool_dispatcher_and_domain_router_full(monkeypatch: pytest.MonkeyPatch) -> None:
    tools = list(OPERATOR_INTERACTIVE_TOOLS) + [
        {"name": "mcp_workspace_notes", "description": "obsidian workspace notes"},
        {"name": "mcp_google_drive_read", "description": "google drive gsheet"},
        {"name": "my_custom_skill_helper", "description": "skill helper"},
        {"name": "tool_search", "description": "alias search"},
    ]
    r = ChatToolRouter(tools)

    # Tokenizer & semantic search edge cases
    assert r._tokenize("") == []
    assert r._semantic_vector_search("the and or") == []
    # Substring token match (len >= 4) & mcp_ skip without workspace intent
    r._semantic_vector_search("obsidianxxxx workspace", top_k=5, min_score=0.01)
    r._semantic_vector_search("chartingxxx", top_k=5, min_score=0.0)
    # Zero norm query when tokens exist (q_norm == 0 -> [])
    orig_tok = r._tokenize
    r._tokenize = lambda _q: ["zero_idf_tok"]
    r._idf["zero_idf_tok"] = 0.0
    assert r._semantic_vector_search("zero") == []
    r._tokenize = orig_tok
    r._idf.pop("zero_idf_tok", None)

    # _resolve_tool_entry alias & unified_registry hit & exception
    r_alias = ChatToolRouter([{"name": "tool_search", "description": "s"}])
    assert r_alias._resolve_tool_entry("search_tools") is not None
    assert r._resolve_tool_entry("apply_patch") is not None
    monkeypatch.setattr(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry.resolve_name",
        lambda _n: (_ for _ in ()).throw(RuntimeError("reg err")),
    )
    assert r._resolve_tool_entry("totally_nonexistent_tool_xyz") is None

    # Explicit domains
    assert len(r.route_tools_for_query("fix bug", domain="coding")) > 0
    assert len(r.route_tools_for_query("deploy container", domain="devops")) > 0
    assert len(r.route_tools_for_query("hello", domain="general")) > 0
    assert len(r.route_tools_for_query("open mt5 chart", domain="cua")) > 0
    assert len(r.route_tools_for_query("click button", domain="cua")) > 0
    assert len(r.route_tools_for_query("async python patterns", domain="research")) > 0
    assert len(r.route_tools_for_query("EURUSD fomc", domain="research")) > 0
    # Empty explicit domain catalog returns None and falls through
    assert ChatToolRouter([])._dispatcher.route_explicit_domain("q", "unknown") is None
    assert ChatToolRouter([])._dispatcher.route_explicit_domain("q", "coding") is None
    assert ChatToolRouter([])._dispatcher.route_explicit_domain("q", "devops") is None
    assert ChatToolRouter([])._dispatcher.route_explicit_domain("q", "general") is None
    assert ChatToolRouter([])._dispatcher.route_explicit_domain("q", "cua") is None
    assert ChatToolRouter([])._dispatcher.route_explicit_domain("q", "research") is None

    # Special intents (and empty-catalog fallthrough branches on dispatcher)
    r_empty = ChatToolRouter([])
    for q in (
        "ubah config risk parameter",
        "/research AI agents",
        "fix bug src/a.py",
        "docker kubernetes deploy nginx",
        "klik mouse di desktop gui",
        "baca file workspace",
    ):
        assert r_empty._dispatcher.route_special_intents(q) in (None, [])
    assert r.route_tools_for_query("translate hello world") == []
    assert len(r.route_tools_for_query("translate EURUSD price")) > 0
    assert len(r.route_tools_for_query("ubah config risk parameter")) > 0
    assert r.route_tools_for_query("/help") == []
    assert len(r.route_tools_for_query("/research AI agents")) > 0
    assert len(r.route_tools_for_query("/unknown_slash_cmd")) > 0
    assert len(r.route_tools_for_query("compile mql5 expert advisor .mq5")) > 0
    assert len(r.route_tools_for_query("docker kubernetes deploy nginx")) > 0
    assert len(r.route_tools_for_query("catat bahwa fed hawkish hari ini")) > 0
    assert len(r.route_tools_for_query("buat skill baru untuk analisis")) > 0
    assert len(r.route_tools_for_query("klik mouse di desktop gui")) > 0
    assert len(r.route_tools_for_query("klik chart mt5 metatrader")) > 0
    assert len(r.route_tools_for_query("baca file excel google drive gsheet broker mt5 log berita EURUSD")) > 0
    assert len(r.route_tools_for_query("baca file workspace")) > 0

    # Domain verticals + general research empty + pre_event/daily_playbook without symbol
    assert r_empty.route_tools_for_query("python async", domain="research") == []
    assert len(r.route_tools_for_query("deep research distributed consensus algorithms")) > 0
    assert len(r.route_tools_for_query("belajar dari kesalahan negative constraint")) > 0
    assert len(r.route_tools_for_query("kenapa order EURUSD ditolak rejection?")) > 0
    assert len(r.route_tools_for_query("buatkan script python custom indicator")) > 0
    assert len(r.route_tools_for_query("jalankan backtest monte carlo walk forward")) > 0
    assert len(r.route_tools_for_query("pre-event FOMC briefing XAUUSD")) > 0
    assert len(r.route_tools_for_query("beberapa jam lagi rilis CPI EURUSD")) > 0
    assert len(r.route_tools_for_query("pre-event FOMC briefing")) > 0
    assert len(r.route_tools_for_query("daily playbook briefing XAUUSD hari ini")) > 0
    assert len(r.route_tools_for_query("daily playbook briefing hari ini")) > 0
    assert len(r.route_tools_for_query("proyeksi timesfm harga besok")) > 0
    assert len(r.route_tools_for_query("buy EURUSD margin alert trailing close")) > 0

    # Multi-domain fallback round0 & round2 & workspace & empty selection fallback directly
    dr = r._dispatcher._domain_router
    dr.route_multi_domain_fallback(
        "file workspace technical smt divergence pivot ichimoku pattern seasonality fibo volatility breaker "
        "macro news indonesia earnings redline cot komprehensif "
        "laporan report statistik edge excel docx pptx tearsheet "
        "posisi saldo equity margin portfolio komisi tick shock history paper trigger "
        "sentimen retail fxssi funding "
        "kesehatan system health token latency cpu compile mql5 database sql korelasi correlation EURUSD",
        None,
    )
    assert dr.route_multi_domain_fallback("harga EURUSD posisi", "trading")
    assert r_empty._dispatcher._domain_router.route_multi_domain_fallback("harga EURUSD", "trading") == []

    # Dispatcher wrapper methods & fallback to general / all_tools
    assert len(r._dispatcher._route_trade_intent("buy EURUSD")) > 0
    assert r._dispatcher._route_domain_verticals("random plain text") is None
    assert r._dispatcher.route_multi_domain_fallback("plain text", None)
    # Force empty ordered_names + empty core_tools -> all_tools fallback
    r_tiny = ChatToolRouter([{"name": "unrelated_tool", "description": "zzzz"}])
    assert r_tiny._dispatcher.route_multi_domain_fallback("unmatched alpha", None) == r_tiny.all_tools
    # General fallback when core_tools present (get_system_health)
    r_gen = ChatToolRouter([{"name": "get_system_health", "description": "health"}])
    assert len(r_gen._dispatcher.route_multi_domain_fallback("unmatched alpha", None)) == 1
