"""Phase 4D unit tests for entrypoint and audit scripts."""

from __future__ import annotations

from argparse import Namespace
import importlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def _load_script(monkeypatch, name: str, *, include_src: bool = True):
    src_dir = str(REPO_ROOT / "src")
    if include_src:
        if src_dir not in sys.path:
            monkeypatch.setattr(sys, "path", [src_dir, *sys.path])
    else:
        monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    if str(SCRIPTS_DIR) not in sys.path:
        monkeypatch.setattr(sys, "path", [str(SCRIPTS_DIR), *sys.path])
    mod = importlib.import_module(name)
    return importlib.reload(mod)


# ---------------------------------------------------------------------------
# 1. scripts/antigravity_bridge_server.py & 2. scripts/timesfm_sidecar.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("script_rel", "target_mod"),
    [
        ("scripts/antigravity_bridge_server.py", "monika.infrastructure.auth.acp_server"),
        ("scripts/timesfm_sidecar.py", "monika.infrastructure.ml.timesfm.server"),
    ],
)
def test_thin_cli_entrypoints_cover_sys_path_and_main(monkeypatch, script_rel: str, target_mod: str) -> None:
    mod = importlib.import_module(target_mod)
    monkeypatch.setattr(mod, "main", lambda: 7)

    src_dir = str(REPO_ROOT / "src")
    # Branch 1: src already on sys.path (non-__main__ run)
    if src_dir not in sys.path:
        monkeypatch.setattr(sys, "path", [src_dir, *sys.path])
    ns = runpy.run_path(str(REPO_ROOT / script_rel), run_name="test_import")
    assert ns["main"]() == 7

    # Branch 2: src NOT on sys.path + __main__ execution
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != src_dir])
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(REPO_ROOT / script_rel), run_name="__main__")
    assert exc.value.code == 7


# ---------------------------------------------------------------------------
# 3. scripts/weekly_evaluation.py
# ---------------------------------------------------------------------------


def test_weekly_evaluation_all_paths(monkeypatch, capsys) -> None:
    mod = _load_script(monkeypatch, "weekly_evaluation")

    # Success HEALTHY
    def ok_run(cmd, capture_output, text, cwd):
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"checks": [{"passed": True}, {"passed": True}]}),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", ok_run)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: b"abc1234\n")
    assert mod.main() == 0
    assert "HEALTHY | 2/2 checks passed" in capsys.readouterr().out

    # DEGRADED (one failed check)
    def degraded_run(cmd, capture_output, text, cwd):
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"checks": [{"passed": True}, {"passed": False}]}),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", degraded_run)
    assert mod.main() == 1
    assert "DEGRADED | 1/2 checks passed" in capsys.readouterr().out

    # Non-zero returncode with long stderr (> 500 chars)
    def fail_run(cmd, capture_output, text, cwd):
        return SimpleNamespace(returncode=2, stdout="", stderr="X" * 600)

    monkeypatch.setattr(subprocess, "run", fail_run)
    assert mod.main() == 2
    out = capsys.readouterr().out
    assert "AUDIT EXECUTION FAILED:" in out

    # subprocess ImportError
    monkeypatch.setitem(sys.modules, "subprocess", None)
    assert mod.main() == 1
    assert "subprocess unavailable" in capsys.readouterr().out


def test_weekly_evaluation_main_entry(monkeypatch) -> None:
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout='{"checks": []}', stderr=""),
    )
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: b"deadbee\n")
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(SCRIPTS_DIR / "weekly_evaluation.py"), run_name="__main__")
    assert exc.value.code == 0


# ---------------------------------------------------------------------------
# 4. scripts/check_env_keys.py
# ---------------------------------------------------------------------------


def test_check_env_keys_modes_and_missing_env(monkeypatch, tmp_path: Path, capsys) -> None:
    for key in ("DATABASE_URL", "GEMINI_API_KEY", "MT5_ACCOUNT"):
        monkeypatch.delenv(key, raising=False)

    mod = _load_script(monkeypatch, "check_env_keys", include_src=False)
    monkeypatch.setattr(mod, "REPO_ROOT", tmp_path)

    # No .monika_tier -> trial; no .env -> early return
    assert mod._detect_default_mode() == "trial"
    mod.check_keys("trial")
    assert "File .env tidak ditemukan!" in capsys.readouterr().out

    # .monika_tier with 'trial' vs 'full' vs 'live'
    tier = tmp_path / ".monika_tier"
    tier.write_text("trial\n", encoding="utf-8")
    assert mod._detect_default_mode() == "trial"
    tier.write_text("full\n", encoding="utf-8")
    assert mod._detect_default_mode() == "full"
    tier.write_text("live\n", encoding="utf-8")
    assert mod._detect_default_mode() == "full"

    # .env exists with trial keys (no LLM key, and placeholder ignored)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DATABASE_URL=sqlite:///test.db\nEMPTY_KEY=\nGEMINI_API_KEY=your_gemini_api_key_here\n", encoding="utf-8"
    )
    mod.check_keys("trial")
    out = capsys.readouterr().out
    assert "[X] DATABASE_URL" in out
    assert "BELUM ADA di .env" in out

    # .env exists with full mode & LLM key
    env_file.write_text("DATABASE_URL=pg://x\nGEMINI_API_KEY=abc\nMT5_ACCOUNT=123\n", encoding="utf-8")
    mod.check_keys("full")
    out = capsys.readouterr().out
    assert "REQUIRED (FULL MODE)" in out
    assert "Minimal 1 aktif: OK" in out
    assert "[X] MT5_ACCOUNT" in out


def test_check_env_keys_cli_main(monkeypatch, tmp_path: Path, capsys) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(sys, "argv", ["check_env_keys.py", "--mode", "trial"])
    monkeypatch.setattr("dotenv.dotenv_values", lambda p: {"DATABASE_URL": "x"})
    orig_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: False if self.name == ".monika_tier" else True)
    runpy.run_path(str(SCRIPTS_DIR / "check_env_keys.py"), run_name="__main__")
    monkeypatch.setattr(Path, "exists", orig_exists)
    assert "REQUIRED (TRIAL MODE)" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 5. scripts/audit_settings_keys.py
# ---------------------------------------------------------------------------


def test_audit_settings_keys_all_branches(monkeypatch, tmp_path: Path, capsys) -> None:
    mod = _load_script(monkeypatch, "audit_settings_keys", include_src=False)
    monkeypatch.setattr(mod, "get_repo_root", lambda: tmp_path)

    # Missing explicit settings path
    res_missing = mod.audit_keys(tmp_path / "does_not_exist.yaml")
    assert res_missing["root_keys"] == set()
    assert "settings.yaml not found" in capsys.readouterr().out

    # Create config/settings.example.yaml (fallback when settings.yaml missing)
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    example_yaml = cfg_dir / "settings.example.yaml"
    example_yaml.write_text("trading:\n  risk:\n    max_dd: 5\n", encoding="utf-8")

    # Create ignored dir, non-py file, readable py file, unreadable py file
    ignored = tmp_path / ".git"
    ignored.mkdir()
    (ignored / "ignored.py").write_text("settings['ghost']\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("settings['txt_key']\n", encoding="utf-8")
    py_ok = tmp_path / "app.py"
    py_ok.write_text("x = settings.get('trading')\ny = settings['missing_key']\n", encoding="utf-8")
    py_bad = tmp_path / "bad.py"
    py_bad.write_text("x = settings['other']\n", encoding="utf-8")

    orig_open = open

    def flaky_open(file, *args, **kwargs):
        if str(file).endswith("bad.py"):
            raise OSError("permission denied")
        return orig_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", flaky_open)
    res_with_missing = mod.audit_keys()
    out = capsys.readouterr().out
    assert "Skipped unreadable file" in out
    assert "missing_key" in res_with_missing["missing_root"]
    assert "trading" in res_with_missing["valid_keys"] or "trading.risk.max_dd" in res_with_missing["valid_keys"]

    # All keys found branch + empty match tuple branch
    monkeypatch.setattr("builtins.open", orig_open)
    py_bad.unlink()
    py_ok.write_text("x = settings.get('trading')\n", encoding="utf-8")
    settings_yaml = cfg_dir / "settings.yaml"
    settings_yaml.write_text("trading:\n  enabled: true\n", encoding="utf-8")

    orig_findall = mod.re.findall
    monkeypatch.setattr(mod.re, "findall", lambda pat, txt: [("", ""), *orig_findall(pat, txt)])
    res_clean = mod.audit_keys()
    assert res_clean["missing_root"] == []
    assert "All queried root settings keys found" in capsys.readouterr().out


def test_audit_settings_keys_main(monkeypatch, tmp_path: Path, capsys) -> None:
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: tmp_path)
    runpy.run_path(str(SCRIPTS_DIR / "audit_settings_keys.py"), run_name="__main__")
    assert "settings.yaml not found" in capsys.readouterr().out


def test_audit_settings_integrity_all_branches(monkeypatch, tmp_path: Path) -> None:
    mod = _load_script(monkeypatch, "audit_settings_keys", include_src=True)

    # 1. Duplicate YAML key rejected
    dup_yaml = tmp_path / "dup.yaml"
    dup_yaml.write_text("trading:\n  dry_run: false\ntrading:\n  dry_run: true\n", encoding="utf-8")
    v_dup = mod.audit_settings_integrity(dup_yaml)
    assert any("Duplicate YAML key" in msg for msg in v_dup)

    # 2. Non-dict YAML root rejected
    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- item1\n- item2\n", encoding="utf-8")
    v_list = mod.audit_settings_integrity(list_yaml)
    assert any("Root YAML document" in msg for msg in v_list)

    # 3. Real settings.example.yaml passes cleanly (0 violations)
    v_real = mod.audit_settings_integrity(REPO_ROOT / "config" / "settings.example.yaml")
    assert v_real == []

    # 4. Trigger every violation branch on synthetic broken YAML + valid sibling models.yaml
    broken_models = tmp_path / "models.yaml"
    broken_models.write_text(
        "schema_version: 1\n"
        "providers:\n"
        "  openrouter:\n"
        "    id: openrouter\n"
        "    display_name: OpenRouter\n"
        "    kind: router\n"
        "  anthropic:\n"
        "    id: anthropic\n"
        "    display_name: Anthropic\n"
        "    kind: direct\n"
        "models:\n"
        "  ok-model:\n"
        "    id: ok-model\n"
        "    provider: anthropic\n"
        "    wire_model: ok-model\n",
        encoding="utf-8",
    )
    broken_yaml = tmp_path / "broken.yaml"
    broken_yaml.write_text(
        "_config_version: 3\n"
        "unknown_extra_root: 123\n"
        "paper_trading:\n"
        "  enabled: false\n"
        "trading:\n"
        "  paper_trading:\n"
        "    enabled: true\n"
        "cost_tracking:\n"
        "  unknown_cost_key: 1\n"
        "data_retention_days:\n"
        "  unknown_ret_key: 1\n"
        "data_quality:\n"
        "  key_data_tolerance:\n"
        "    cot_leveraged_pct: null\n"
        "search:\n"
        "  tavily_api_key: tvly-1234567890abcdefghij123456\n"
        "  brave_api_key: ${BRAVE_API_KEY:}\n"
        "llm:\n"
        "  providers:\n"
        "    openrouter:\n"
        "      enabled: true\n"
        "  model_catalog:\n"
        "    ok-model:\n"
        "      provider: openrouter\n"
        "  task_roles:\n"
        "    non_dict_role: bad\n"
        "    stage1_fundamental:\n"
        "      primary: ok-model\n"
        "      fallback_1: ghost-model\n"
        "      provider:\n"
        "        primary: gemini\n"
        "    extra_fake_role:\n"
        "      primary: ok-model\n"
        "      provider:\n"
        "        primary: openrouter\n"
        "benchmark:\n"
        "  tiers:\n"
        "    bad_tier:\n"
        "      name: Bad\n"
        "      target_tasks:\n"
        "        - nonexistent_task_id\n"
        "    non_dict_tier: bad\n",
        encoding="utf-8",
    )
    v_broken = mod.audit_settings_integrity(broken_yaml, require_paper_enabled=True)
    joined = "\n".join(v_broken)
    assert "TradingAgentConfig" in joined or "model_extra" in joined
    assert "CostTrackingConfig" in joined
    assert "DataRetentionDaysConfig" in joined
    assert "_config_version" in joined
    assert "was_migrated=True" in joined
    assert "trading.paper_trading" in joined
    assert "paper_trading.enabled" in joined
    assert "cot_leveraged_pct" in joined
    assert "Legacy v4 'llm.providers'" in joined
    assert "Legacy v4 'llm.model_catalog'" in joined
    assert "missing canonical roles" in joined
    assert "non-canonical roles" in joined
    assert "ghost-model" in joined
    assert "is incompatible with catalog model" in joined
    assert "nonexistent_task_id" in joined
    assert "Hardcoded secret-like value" in joined

    # 4b. Catalog port-8000 conflict & parse error detection (raw YAML + snapshot)
    broken_models.write_text(
        "schema_version: 1\n"
        "providers:\n"
        "  non_dict_prov: bad\n"
        "  openai_compatible:\n"
        "    id: openai_compatible\n"
        "    display_name: OpenAI Compatible\n"
        "    kind: local\n"
        "    allow_local_endpoint: true\n"
        "    base_url: http://localhost:8000/v1\n",
        encoding="utf-8",
    )
    v_port = mod.audit_settings_integrity(broken_yaml, require_paper_enabled=True)
    assert any("localhost:8000" in msg for msg in v_port)
    from monika.core.models.store import ModelCatalogStore

    real_snap = ModelCatalogStore.get_instance().get_snapshot()

    class _PortConflictSnap:
        provider_index = {
            **real_snap.provider_index,
            "local_8000": SimpleNamespace(id="local_8000", prefixes=(), base_url="http://127.0.0.1:8000/v1"),
        }

        def __getattr__(self, name: str):
            return getattr(real_snap, name)

    with monkeypatch.context() as mp:
        mp.setattr(mod, "_load_catalog_snapshot_for_audit", lambda _p: _PortConflictSnap())
        v_snap_port = mod.audit_settings_integrity(broken_yaml, require_paper_enabled=True)
        assert any("127.0.0.1:8000" in msg for msg in v_snap_port)
    broken_models.write_text("schema_version: 1\nschema_version: 2\n", encoding="utf-8")
    v_dup_m = mod.audit_settings_integrity(broken_yaml, require_paper_enabled=True)
    assert any("Model catalog parse error" in msg for msg in v_dup_m)

    # 5. Direct model_extra branch (valid TradingAgentConfig with extra root, no llm/benchmark/dq/cost/ret)
    broken_models.unlink()
    extra_only = tmp_path / "extra_only.yaml"
    extra_only.write_text(
        "_config_version: 5\npaper_trading:\n  enabled: true\ncustom_unmanaged_ns:\n  foo: bar\n",
        encoding="utf-8",
    )
    v_extra = mod.audit_settings_integrity(extra_only, require_paper_enabled=False)
    assert any("model_extra" in msg for msg in v_extra)

    # 6. Canonical v5 settings with compatible role provider override
    import yaml as pyyaml
    from monika.core.models.resolver import resolve_model_entry
    from monika.core.models.store import ModelCatalogStore

    snap = ModelCatalogStore.get_instance().get_snapshot()
    ex_data = pyyaml.safe_load((REPO_ROOT / "config" / "settings.example.yaml").read_text(encoding="utf-8"))
    primary_mid = ex_data["llm"]["task_roles"]["stage1_fundamental"]["primary"]
    _, p_spec = resolve_model_entry(primary_mid, snap)
    assert p_spec is not None
    ex_data["llm"]["task_roles"]["stage1_fundamental"]["provider"] = {"primary": p_spec.provider.split("@", 1)[0]}
    ok_prov = tmp_path / "ok_prov.yaml"
    ok_prov.write_text(pyyaml.safe_dump(ex_data, sort_keys=False), encoding="utf-8")
    assert mod.audit_settings_integrity(ok_prov) == []


# ---------------------------------------------------------------------------
# 6. scripts/audit_token_usage.py
# ---------------------------------------------------------------------------


def _patch_token_auditor(monkeypatch, auditor_cls, *, avg_latency: float = 12.5) -> None:
    async def get_summary(hours: int):
        return {
            "total_calls": 10,
            "success_count": 8,
            "fallback_count": 1,
            "error_count": 1,
            "total_tokens": 1000,
            "input_tokens": 700,
            "output_tokens": 300,
            "cached_tokens": 200,
            "cache_hit_rate_pct": 20.0,
            "total_cost_usd": 0.012345,
            "avg_latency_ms": avg_latency,
        }

    async def get_cache_performance_audit(hours: int):
        return {
            "total_calls": 10,
            "total_input_tokens": 700,
            "cache_read_tokens": 200,
            "cache_creation_tokens": 50,
            "uncached_input_tokens": 450,
            "global_cache_hit_rate_pct": 28.57,
            "estimated_savings_usd": 0.004,
            "model_cache_breakdown": [
                {
                    "model_name": "gemini-flash",
                    "calls": 5,
                    "input_tokens": 500,
                    "cached_tokens": 200,
                    "cache_hit_rate_pct": 40.0,
                }
            ],
        }

    async def get_subsystem_breakdown(hours: int):
        return [
            {
                "subsystem": "analysis",
                "calls": 4,
                "sum_total": 500,
                "sum_cached": 100,
                "sum_cost_usd": 0.01,
                "pct_cost": 50.0,
            }
        ]

    async def get_role_breakdown(hours: int):
        return [
            {
                "task_role": "macro",
                "subsystem": "analysis",
                "calls": 4,
                "avg_input": 100,
                "avg_output": 25,
                "avg_total": 125,
                "sum_cost_usd": 0.01,
            }
        ]

    async def get_symbol_breakdown(hours: int):
        return [{"symbol": "EURUSD", "calls": 3, "sum_total": 300, "sum_cached": 50, "sum_cost_usd": 0.005}]

    async def get_provider_breakdown(hours: int):
        return [
            {"provider": "gemini", "model_name": "gemini-flash", "calls": 5, "sum_total": 500, "sum_cost_usd": 0.01}
        ]

    async def get_recent_logs(limit: int):
        return [
            {
                "timestamp": "2026-01-01T00:00:00Z",
                "task_role": "macro",
                "task_name": "t1",
                "model_name": "m1",
                "input_tokens": 10,
                "output_tokens": 5,
                "cost_estimate": 0.001,
            },
            {
                "timestamp": None,
                "task_role": "",
                "task_name": "fallback_task",
                "model_name": "m2",
                "input_tokens": 20,
                "output_tokens": 10,
                "cost_estimate": None,
            },
        ]

    monkeypatch.setattr(auditor_cls, "get_summary", staticmethod(get_summary))
    monkeypatch.setattr(auditor_cls, "get_cache_performance_audit", staticmethod(get_cache_performance_audit))
    monkeypatch.setattr(auditor_cls, "get_subsystem_breakdown", staticmethod(get_subsystem_breakdown))
    monkeypatch.setattr(auditor_cls, "get_role_breakdown", staticmethod(get_role_breakdown))
    monkeypatch.setattr(auditor_cls, "get_symbol_breakdown", staticmethod(get_symbol_breakdown))
    monkeypatch.setattr(auditor_cls, "get_provider_breakdown", staticmethod(get_provider_breakdown))
    monkeypatch.setattr(auditor_cls, "get_recent_logs", staticmethod(get_recent_logs))


@pytest.mark.asyncio
async def test_audit_token_usage_all_flags(monkeypatch, capsys) -> None:
    mod = _load_script(monkeypatch, "audit_token_usage")
    _patch_token_auditor(monkeypatch, mod.TokenAuditor, avg_latency=15.0)

    # JSON output with --days
    await mod.run_audit(
        Namespace(
            hours=24,
            days=2,
            json=True,
            cache=False,
            by_role=False,
            by_subsystem=False,
            by_symbol=False,
            by_provider=False,
            recent=0,
        )
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["total_calls"] == 10

    # Default text output (shows subsystem + role)
    await mod.run_audit(
        Namespace(
            hours=24,
            days=None,
            json=False,
            cache=False,
            by_role=False,
            by_subsystem=False,
            by_symbol=False,
            by_provider=False,
            recent=0,
        )
    )
    out = capsys.readouterr().out
    assert "Average API Latency" in out
    assert "BREAKDOWN PER SUBSYSTEM" in out
    assert "BREAKDOWN PER TASK ROLE" in out

    # All explicit flags + avg_latency == 0
    _patch_token_auditor(monkeypatch, mod.TokenAuditor, avg_latency=0.0)
    await mod.run_audit(
        Namespace(
            hours=12,
            days=None,
            json=False,
            cache=True,
            by_role=False,
            by_subsystem=False,
            by_symbol=True,
            by_provider=True,
            recent=2,
        )
    )
    out2 = capsys.readouterr().out
    assert "Average API Latency" not in out2
    assert "PROMPT CACHE PERFORMANCE AUDIT" in out2
    assert "BREAKDOWN PER SYMBOL" in out2
    assert "BREAKDOWN PER PROVIDER" in out2
    assert "RECENT 2 TOKEN LOG ENTRIES" in out2
    assert "$0.0000" in out2


def test_audit_token_usage_main_win_and_linux(monkeypatch, capsys) -> None:
    from monika.application.analytics.token_auditor import TokenAuditor

    _patch_token_auditor(monkeypatch, TokenAuditor)
    monkeypatch.setattr(sys, "argv", ["audit_token_usage.py", "--json"])
    monkeypatch.setattr(sys, "platform", "win32")
    runpy.run_path(str(SCRIPTS_DIR / "audit_token_usage.py"), run_name="__main__")
    assert '"total_calls": 10' in capsys.readouterr().out

    mod = _load_script(monkeypatch, "audit_token_usage")
    _patch_token_auditor(monkeypatch, mod.TokenAuditor)
    monkeypatch.setattr(sys, "platform", "linux")
    mod.main()
    assert '"total_calls": 10' in capsys.readouterr().out
