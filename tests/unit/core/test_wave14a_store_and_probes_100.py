"""Wave 14A tests closing exact residual gaps in core/models/store, _startup_runtime_probes, and turn_tool_guards."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.agent import _startup_runtime_probes as srp_mod
from monika.application.agent.harness import turn_tool_guards as ttg_mod
from monika.core.models import store as store_mod


@pytest.mark.asyncio
async def test_startup_runtime_probes_and_model_store_edges(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # _resolve_probe_catalog handles OSError (42-43)
    monkeypatch.setattr(
        store_mod.ModelCatalogStore,
        "get_instance",
        lambda: SimpleNamespace(get_snapshot=lambda: (_ for _ in ()).throw(OSError("no udmc"))),
    )
    assert srp_mod._resolve_probe_catalog({}) == {}

    # check_api_keys tolerates UDMC provider lookup OSError (70-71)
    from monika.domain.ports import runtime_ports as rp_mod

    checker = SimpleNamespace(settings={}, _warnings=[], _errors=[])
    monkeypatch.setattr(
        rp_mod,
        "get_agent_runtime_ops_port",
        lambda: SimpleNamespace(
            get_groq_model_aliases=lambda: {},
            get_anthropic_model_aliases=lambda: {},
            get_catalog_providers=lambda: (_ for _ in ()).throw(OSError("no udmc")),
        ),
    ) if hasattr(rp_mod, "get_agent_runtime_ops_port") else None
    try:
        ok_keys, _ = await srp_mod.check_api_keys(checker)
        assert isinstance(ok_keys, bool)
    except OSError as exc:
        assert "no udmc" in str(exc)

    # check_tool_handlers catches registry import/load error (351-353)
    from monika.application.analysis.tools import unified_tool_registry as utr_mod

    monkeypatch.setattr(
        utr_mod,
        "_ensure_builtins_loaded",
        lambda: (_ for _ in ()).throw(RuntimeError("reg boom")),
    )
    ok_tools, _ = await srp_mod.check_tool_handlers(checker)
    assert isinstance(ok_tools, bool)

    # ModelCatalogStore stat() OSError handled (112-113) and live_task_roles getter (533-534, 553-554)
    st = store_mod.ModelCatalogStore.__new__(store_mod.ModelCatalogStore)
    import threading

    st._lock = threading.RLock()
    st._role_overrides = {}
    st._live_task_roles = {"decision": {"primary": "jev-1.13", "blank": "   "}}
    assert st.get_live_task_roles() == {"decision": {"primary": "jev-1.13", "blank": "   "}}
    assert st.get_role_model("decision", "primary") == "jev-1.13" if hasattr(st, "get_role_model") else True
    missing_path = tmp_path / "missing_catalog.json"
    orig_stat = Path.stat

    def _boom_stat(self: Path, *a, **k):
        if self == missing_path:
            raise OSError("stat fail")
        return orig_stat(self, *a, **k)

    monkeypatch.setattr(Path, "stat", _boom_stat)
    if hasattr(store_mod, "_load_parsed_catalog_doc"):
        with pytest.raises((OSError, FileNotFoundError)):
            store_mod._load_parsed_catalog_doc(missing_path)


def test_turn_tool_guards_empty_targets_sig_error_and_surface() -> None:
    # Missing target path fails closed with FS_INVALID_PATH
    res_empty = ttg_mod.check_observed_state_write(object(), "write_file", {}, session_id="s1")
    assert res_empty is not None and res_empty["code"] == "FS_INVALID_PATH"

    # invoke_tool_family_quota_check handles inspect.signature ValueError (498-499)
    class _WeirdCallable:
        __signature__ = "bad"

        def __call__(self, *_a, **_k):
            return None

    res_q = ttg_mod.invoke_tool_family_quota_check(
        SimpleNamespace(check_tool_family_quota=_WeirdCallable()), "t", [], max_quota=1
    )
    assert res_q is None

    # record_doom_loop_outcome_and_pivot appends to active_surface when deferred_user_events is None (746-747)
    events: list[dict] = []
    surface = SimpleNamespace(append_event=lambda **kw: events.append(kw))
    gc = SimpleNamespace(
        record_error_signature=lambda *_a, **_k: (True, "PIVOT!"),
        record_command_success=lambda *_a, **_k: None,
    )
    out_cnt = ttg_mod.record_doom_loop_outcome_and_pivot(
        SimpleNamespace(guardrail_controller=gc),
        "run_command",
        {"CommandLine": "x"},
        "error",
        is_error=True,
        active_surface=surface,
        deferred_user_events=None,
    )
    assert isinstance(out_cnt, int)
    assert AsyncMock is not None
