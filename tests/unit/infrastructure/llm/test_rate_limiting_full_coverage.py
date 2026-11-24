"""Comprehensive unit tests for monika.infrastructure.llm.rate_limiting modules."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest

import monika.infrastructure.llm.rate_limiting.claude_rate_limiter as claude_rl
import monika.infrastructure.llm.rate_limiting.credit_balance_tracker as cbt_mod
import monika.infrastructure.llm.rate_limiting.gemini_rate_limiter as gem_rl
import monika.infrastructure.llm.rate_limiting.groq_rate_limiter as groq_rl
import monika.infrastructure.llm.rate_limiting.http_retry as retry_mod
import monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter as or_rl
import monika.infrastructure.llm.rate_limiting.streaming as stream_mod


@pytest.mark.asyncio
async def test_claude_rate_limiter_full_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    claude_rl.ClaudeRateLimiter.reset()
    try:
        # Provider / model bypass
        await claude_rl.ClaudeRateLimiter.acquire_session_slot(model_name="claude-4-sonnet", provider_name="openai")
        await claude_rl.ClaudeRateLimiter.acquire_session_slot(model_name="gpt-4o", provider_name="anthropic")

        # Key bucket hashing, RPM throttling, TPM throttling, MIN_DELAY throttling, clock rollback reset
        sleeps: list[float] = []

        async def _fake_sleep(secs: float) -> None:
            sleeps.append(secs)

        monkeypatch.setattr(claude_rl.asyncio, "sleep", _fake_sleep)
        t = {"now": 100.0}
        monkeypatch.setattr(claude_rl.time, "monotonic", lambda: t["now"])
        monkeypatch.setattr(claude_rl.ClaudeRateLimiter, "MAX_CALLS_PER_MINUTE", 1)
        monkeypatch.setattr(claude_rl.ClaudeRateLimiter, "MAX_TOKENS_PER_MINUTE", 100)
        monkeypatch.setattr(claude_rl.ClaudeRateLimiter, "MIN_DELAY_BETWEEN_SESSIONS", 5.0)

        await claude_rl.ClaudeRateLimiter.acquire_session_slot(
            model_name="claude-4-sonnet", estimated_tokens=60, provider_name="anthropic", key_id="key_a"
        )
        assert claude_rl.ClaudeRateLimiter.get_current_rpm("key_a") == 1
        assert claude_rl.ClaudeRateLimiter.get_current_tpm("key_a") == 60

        # Next acquire hits RPM + TPM + min delay (wait_time >= 3.0 triggers warning log), then advance clock past 60s
        calls_mono = {"n": 0}

        def _advancing_mono() -> float:
            calls_mono["n"] += 1
            if calls_mono["n"] >= 3:
                t["now"] = 200.0
            return t["now"]

        monkeypatch.setattr(claude_rl.time, "monotonic", _advancing_mono)
        await claude_rl.ClaudeRateLimiter.acquire_session_slot(
            model_name="claude-4-sonnet", estimated_tokens=60, provider_name="anthropic", key_id="key_a"
        )
        assert sleeps and sleeps[0] >= 3.0

        # Future last_session_start (clock skew) gets popped + info sleep (< 3.0s)
        t["now"] = 200.0
        monkeypatch.setattr(claude_rl.time, "monotonic", lambda: t["now"])
        bucket = claude_rl.ClaudeRateLimiter._bucket_for_key("key_b")
        claude_rl.ClaudeRateLimiter._last_session_start[bucket] = 9999.0
        await claude_rl.ClaudeRateLimiter.acquire_session_slot(
            model_name="claude-4-sonnet", estimated_tokens=0, provider_name="anthropic", key_id="key_b"
        )
        assert claude_rl.ClaudeRateLimiter._last_session_start[bucket] == 200.0

        # Trigger <3.0s sleep info log
        monkeypatch.setattr(claude_rl.ClaudeRateLimiter, "MAX_CALLS_PER_MINUTE", 10)
        monkeypatch.setattr(claude_rl.ClaudeRateLimiter, "MIN_DELAY_BETWEEN_SESSIONS", 2.0)

        def _short_wait_mono() -> float:
            calls_mono["n"] += 1
            return 200.0 if calls_mono["n"] <= 1 else 205.0

        calls_mono["n"] = 0
        monkeypatch.setattr(claude_rl.time, "monotonic", _short_wait_mono)
        await claude_rl.ClaudeRateLimiter.acquire_session_slot(
            model_name="claude-4-sonnet", provider_name="anthropic", key_id="key_b"
        )
    finally:
        claude_rl.ClaudeRateLimiter.reset()


@pytest.mark.asyncio
async def test_gemini_and_groq_and_openrouter_limiters_full_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ------------------------------------------------------------------
    # gemini_rate_limiter.py
    # ------------------------------------------------------------------
    gem_rl.GeminiRateLimiter._daily_counts.clear()
    gem_rl.GeminiRateLimiter._rpm_windows.clear()
    gem_rl.GeminiRateLimiter._initialized = False
    gem_rl._CUSTOM_QUOTAS.clear()

    assert len(gem_rl.get_today_pt()) == 10
    assert gem_rl.seconds_until_midnight_pt() >= 60.0
    assert gem_rl.canonical_gemini_model_name("") == ""
    assert gem_rl.canonical_gemini_model_name("gc/gemini-3.5-flash-high") == "gemini-3.5-flash"

    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert gem_rl._get_num_keys() == 1
    monkeypatch.setenv("GEMINI_API_KEY", "k_single")
    assert gem_rl._get_num_keys() == 1
    assert gem_rl.get_quota_for_model("gemini-4-argon-high")["rpm"] == 360
    assert gem_rl.get_quota_for_model("gemini-3.5-flash-lite")["rpm"] == 15
    assert gem_rl.get_quota_for_model("gemini-3.5-flash")["rpm"] == 15
    gem_rl.configure_from_settings({})
    gem_rl.configure_from_settings({"gemini": {"flash_daily_quota": 40, "flash_lite_daily_quota": 80}})
    assert gem_rl._CUSTOM_QUOTAS["flash_daily_quota"] == 40 and gem_rl._CUSTOM_QUOTAS["flash_lite_daily_quota"] == 80

    today = gem_rl.get_today_pt()
    key_hash = gem_rl.GeminiRateLimiter._resolve_key_id("k1")
    assert key_hash != "default" and gem_rl.GeminiRateLimiter._resolve_key_id(None) == "default"

    class _FakeExecRes:
        def __init__(self, cfgs: list[Any]) -> None:
            self._cfgs = cfgs

        def scalars(self) -> Any:
            return SimpleNamespace(all=lambda: self._cfgs)

    class _FakeDbSess:
        def __init__(self, cfgs: list[Any] | None = None, fail: bool = False) -> None:
            self._cfgs = cfgs or []
            self._fail = fail
            self.committed = False

        async def execute(self, _stmt: Any) -> Any:
            if self._fail:
                raise RuntimeError("db err")
            return _FakeExecRes(self._cfgs)

        async def commit(self) -> None:
            if self._fail:
                raise RuntimeError("commit err")
            self.committed = True

    import monika.infrastructure.database.db as db_mod
    import monika.infrastructure.database.models as models_mod

    monkeypatch.setattr(models_mod.SystemConfig, "upsert", lambda *_a, **_kw: asyncio.sleep(0))

    bad_cfgs = [
        SimpleNamespace(key="short", value="1"),
        SimpleNamespace(key=f"gemini_quota_gemini-3.5-flash_{today}", value="bad_int"),
        SimpleNamespace(key=f"gemini_quota_gemini-3.5-flash_{key_hash}_{today}", value="3"),
    ]
    sess_ok = _FakeDbSess(bad_cfgs)
    lim = gem_rl.GeminiRateLimiter(session=sess_ok)
    await lim._ensure_initialized(sess_ok)
    await lim._ensure_initialized(sess_ok)  # cached
    assert lim._daily_counts[("gemini-3.5-flash", key_hash)]["count"] == 3

    # Init error path
    gem_rl.GeminiRateLimiter._initialized = False
    await lim._ensure_initialized(_FakeDbSess(fail=True))

    # _persist_count with and without session and on error
    await gem_rl.GeminiRateLimiter(session=None)._persist_count("gemini-3.5-flash")
    await lim._persist_count("gemini-3.5-flash", key_hash)
    assert sess_ok.committed is True
    await gem_rl.GeminiRateLimiter(session=_FakeDbSess(fail=True))._persist_count("gemini-3.5-flash")

    # try_acquire RPM & RPD limits, periodic background persist every 5 acquisitions, check_quota, consume_quota, get_usage
    class _Ctx:
        def __init__(self, s: Any) -> None:
            self._s = s

        async def __aenter__(self) -> Any:
            return self._s

        async def __aexit__(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr(db_mod, "get_session", lambda **_kw: _Ctx(_FakeDbSess()))
    gem_rl.GeminiRateLimiter._daily_counts.clear()
    lim_clean = gem_rl.GeminiRateLimiter(session=_FakeDbSess())
    monkeypatch.setattr(gem_rl, "get_quota_for_model", lambda _m: {"rpd": 6, "rpm": 10})
    # Expire old timestamp entry in window + hit count % 5 == 0 -> _persist_async
    old_t = gem_rl.time.time() - 120.0
    lim_clean._rpm_windows[("gemini-3.5-flash", "default")].append(old_t)
    assert await lim_clean.consume_quota("gemini-3.5-flash") is True
    for _ in range(4):
        assert await lim_clean.try_acquire("gemini-3.5-flash") is True
    if gem_rl.GeminiRateLimiter._BACKGROUND_TASKS:
        await asyncio.gather(*list(gem_rl.GeminiRateLimiter._BACKGROUND_TASKS), return_exceptions=True)

    # Fail path inside _persist_async
    monkeypatch.setattr(db_mod, "get_session", lambda **_kw: (_ for _ in ()).throw(RuntimeError("async db err")))
    await lim_clean._persist_async("gemini-3.5-flash", today, ("gemini-3.5-flash", "default"))

    # Daily quota exhausted
    assert await lim_clean.try_acquire("gemini-3.5-flash") is True
    assert await lim_clean.check_quota("gemini-3.5-flash") is False
    assert await lim_clean.try_acquire("gemini-3.5-flash") is False

    # RPM limit reached
    monkeypatch.setattr(gem_rl, "get_quota_for_model", lambda _m: {"rpd": 100, "rpm": 1})
    assert await lim_clean.try_acquire("gemini-3.5-flash-lite", api_key="k2") is True
    assert await lim_clean.try_acquire("gemini-3.5-flash-lite", api_key="k2") is False

    # get_usage across flash, flash_lite, specific model, ignoring non-tuple / stale date entries
    lim_clean._daily_counts["legacy"] = {"date": today, "count": 99}
    lim_clean._daily_counts[("gemini-3.5-flash-lite", "k2")] = {"date": today, "count": 2}
    lim_clean._daily_counts[("gemini-3.5-flash", "old")] = {"date": "1999-01-01", "count": 50}
    assert (await lim_clean.get_usage("flash"))["used"] == 6
    assert (await lim_clean.get_usage("flash_lite"))["used"] >= 2
    assert (await lim_clean.get_usage("gemini-3.5-flash"))["used"] == 6

    # session=None branches for try_acquire, check_quota, get_usage
    lim_nosess = gem_rl.GeminiRateLimiter(session=None)
    monkeypatch.setattr(gem_rl, "get_quota_for_model", lambda _m: {"rpd": 100, "rpm": 100})
    assert await lim_nosess.try_acquire("gemini-3.5-flash") is True
    assert await lim_nosess.check_quota("gemini-3.5-flash") is True
    assert (await lim_nosess.get_usage("gemini-3.5-flash"))["used"] >= 1

    # RuntimeError branch in _get_quota_lock / _get_rpm_lock when no running loop
    monkeypatch.setattr(gem_rl, "_QUOTA_LOCK", None)
    monkeypatch.setattr(gem_rl.asyncio, "get_running_loop", lambda: (_ for _ in ()).throw(RuntimeError("no loop")))
    gem_rl._get_quota_lock()
    gem_rl.GeminiRateLimiter._rpm_lock = None
    gem_rl.GeminiRateLimiter._get_rpm_lock()
    monkeypatch.undo()

    # Re-apply cleanup after undo
    gem_rl.GeminiRateLimiter._daily_counts.clear()
    gem_rl.GeminiRateLimiter._rpm_windows.clear()
    gem_rl.GeminiRateLimiter._initialized = False
    gem_rl._CUSTOM_QUOTAS.clear()

    # ------------------------------------------------------------------
    # groq_rate_limiter.py & openrouter_rate_limiter.py
    # ------------------------------------------------------------------
    monkeypatch.setattr(groq_rl, "get_data_dir", lambda: tmp_path / "groq_data")
    monkeypatch.setattr(or_rl, "get_data_dir", lambda: tmp_path / "or_data")

    assert groq_rl._hash_key_id(None) == "default" and groq_rl._hash_key_id("gk") != "default"
    monkeypatch.setenv("GROQ_API_KEYS", "gk1, gk2")
    assert groq_rl.get_api_keys() == ["gk1", "gk2"]

    assert or_rl._hash_key_id(None) == "default" and or_rl._hash_key_id("ok") != "default"
    monkeypatch.delenv("OPENROUTER_PAID_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEYS", "or_f1, or_f2")
    assert or_rl.get_all_keys() == ["or_f1", "or_f2"]
    monkeypatch.setenv("OPENROUTER_PAID_API_KEY", "or_paid")
    monkeypatch.setenv("OPENROUTER_API_KEYS", "or_f1, or_f2, or_paid")
    assert or_rl.get_all_keys() == ["or_paid", "or_f1", "or_f2"]
    assert or_rl.is_free_tier_model("") is False
    assert or_rl.is_free_tier_model("openrouter/free") is True
    assert or_rl.is_free_tier_model("custom/ox-alpha") is True
    assert or_rl.is_free_tier_model("meta/llama:free") is True
    assert or_rl.is_free_tier_model("openai/gpt-4o") is False

    for cls_rl, state_fn, model_name, free_model in [
        (groq_rl.GroqRateLimiter, groq_rl._state_file_path, "groq/compound", "groq/compound"),
        (or_rl.OpenRouterRateLimiter, or_rl._state_file_path, "meta/m:free", "meta/m:free"),
    ]:
        cls_rl._loaded_from_disk = False
        cls_rl.reset()
        sf = state_fn()
        if sf.exists():
            sf.unlink()
        cls_rl._loaded_from_disk = False
        cls_rl._ensure_loaded()  # missing file branch
        inst = cls_rl()
        # Fresh key check_quota + get_usage before try_acquire
        assert await inst.check_quota(free_model, api_key="never_seen") is True
        assert (await inst.get_usage(free_model, api_key="never_seen"))["used"] == 0
        # Write state file with valid & malformed entries then reload
        sf = state_fn()
        sf.write_text(
            json.dumps(
                {
                    "daily_counts": {f"{model_name}||default": {"date": "2020-01-01", "count": 1}, "bad": 1},
                    "cooldowns": {f"{model_name}||expired": time.time() - 10, "bad": 0},
                }
            ),
            encoding="utf-8",
        )
        cls_rl._loaded_from_disk = False
        inst = cls_rl()
        assert await inst.try_acquire(free_model) is True
        assert await inst.check_quota(free_model) is True
        assert (await inst.get_usage(free_model))["used"] == 1

        # Cooldown active & expired cooldown cleanup
        cls_rl.mark_cooldown(free_model, api_key="k_cd", cooldown_seconds=60.0)
        assert await inst.try_acquire(free_model, api_key="k_cd") is False
        assert await inst.check_quota(free_model, api_key="k_cd") is False
        cls_rl._cooldowns[(free_model, cls_rl._resolve_key_id(None))] = time.time() - 5.0
        # RPM eviction + RPM exhaustion + RPD exhaustion
        kid_d = inst._resolve_key_id(None)
        cls_rl._rpm_windows[(free_model, kid_d)].appendleft(time.time() - 120.0)
        assert await inst.try_acquire(free_model) is True
        # Exhaust RPM (keyed by hashed key_id)
        rpm_kid = inst._resolve_key_id("rpm_k")
        for _ in range(30):
            cls_rl._rpm_windows[(free_model, rpm_kid)].append(time.time())
        assert await inst.try_acquire(free_model, api_key="rpm_k") is False
        # Exhaust RPD
        today_utc = time.strftime("%Y-%m-%d", time.gmtime())
        rpd_kid = inst._resolve_key_id("rpd_k")
        cls_rl._daily_counts[(free_model, rpd_kid)] = {"date": today_utc, "count": 99999}
        assert await inst.try_acquire(free_model, api_key="rpd_k") is False
        assert await inst.check_quota(free_model, api_key="rpd_k") is False

        # Corrupt JSON on disk + _save_state atomic failure cleanup
        sf.write_text("{corrupt", encoding="utf-8")
        cls_rl._loaded_from_disk = False
        cls_rl._ensure_loaded()
        orig_replace = os.replace
        orig_remove = os.remove
        orig_exists = os.path.exists
        monkeypatch.setattr(os, "replace", lambda *_a: (_ for _ in ()).throw(OSError("replace fail")))
        cls_rl._save_state()
        monkeypatch.setattr(os, "remove", lambda *_a: (_ for _ in ()).throw(OSError("rm fail")))
        cls_rl._save_state()
        monkeypatch.setattr(os, "remove", orig_remove)
        monkeypatch.setattr(os.path, "exists", lambda _p: False)
        cls_rl._save_state()
        monkeypatch.setattr(os.path, "exists", orig_exists)
        monkeypatch.setattr(os, "replace", orig_replace)

        # Partial reset(model) + full reset()
        cls_rl.reset(model=free_model)
        cls_rl.reset()

    # Check _get_lock outside loop on both classes
    groq_rl.GroqRateLimiter._lock = None
    or_rl.OpenRouterRateLimiter._lock = None
    monkeypatch.setattr(asyncio, "get_running_loop", lambda: (_ for _ in ()).throw(RuntimeError("no loop")))
    groq_rl.GroqRateLimiter._get_lock()
    or_rl.OpenRouterRateLimiter._get_lock()


@pytest.mark.asyncio
async def test_credit_balance_http_retry_and_streaming_full_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # ------------------------------------------------------------------
    # credit_balance_tracker.py
    # ------------------------------------------------------------------
    class _FakeResp:
        def __init__(
            self,
            status: int,
            json_val: Any = None,
            text_val: str = "",
            headers: dict[str, str] | None = None,
            raise_json: bool = False,
        ) -> None:
            self.status = status
            self._json = json_val
            self._text = text_val
            self.headers = headers or {}
            self._raise_json = raise_json

        async def json(self) -> Any:
            if self._raise_json:
                raise ValueError("bad json")
            return self._json

        async def text(self) -> str:
            return self._text

        async def __aenter__(self) -> _FakeResp:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

    class _FakeSession:
        def __init__(self, handler: Any) -> None:
            self._handler = handler

        def get(self, url: str, **_kw: Any) -> Any:
            return self._handler("GET", url, _kw)

        def request(self, method: str, url: str, **kw: Any) -> Any:
            return self._handler(method, url, kw)

        def post(self, url: str, **kw: Any) -> Any:
            return self._handler("POST", url, kw)

        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr(or_rl, "get_paid_key", lambda: "paid_k")
    monkeypatch.setattr(or_rl, "get_free_keys", lambda: ["", "fk_200", "fk_500", "fk_err"])

    def _or_handler_401(_m: str, url: str, kw: dict[str, Any]) -> Any:
        if "credits" in url:
            if kw.get("headers", {}).get("Authorization") == "Bearer err_paid":
                raise RuntimeError("credits err")
            return _FakeResp(401)
        auth = kw["headers"]["Authorization"]
        if "fk_200" in auth:
            return _FakeResp(200, {"data": {"label": "L1", "is_free_tier": True}})
        if "fk_500" in auth:
            return _FakeResp(500)
        raise RuntimeError("fk boom")

    monkeypatch.setattr(cbt_mod.aiohttp, "ClientSession", lambda **_kw: _FakeSession(_or_handler_401))
    res_or1 = await cbt_mod.CreditBalanceTracker.fetch_openrouter_credits()
    assert res_or1["paid_key"]["status"] == "auth_error" and res_or1["free_keys"]["active_count"] == 1
    assert (await cbt_mod.CreditBalanceTracker.fetch_openrouter_credits(api_key="err_paid"))["paid_key"][
        "status"
    ] == "error"

    # 402 + unconfigured paid key with free_tier_only + outer timeout + outer error
    monkeypatch.setattr(or_rl, "get_paid_key", lambda: None)
    monkeypatch.setattr(or_rl, "get_free_keys", lambda: ["fk_200"])
    assert (await cbt_mod.CreditBalanceTracker.fetch_openrouter_credits())["status"] == "free_tier_only"
    monkeypatch.setattr(or_rl, "get_paid_key", lambda: "paid_k")
    monkeypatch.setattr(cbt_mod, "_SessionLease", lambda _t: _FakeSession(lambda *_a: _FakeResp(402)))
    assert (await cbt_mod.CreditBalanceTracker.fetch_openrouter_credits())["paid_key"][
        "status"
    ] == "insufficient_credits"

    class _TimeoutCtx:
        def __init__(self, exc: Exception) -> None:
            self._exc = exc

        async def __aenter__(self) -> Any:
            raise self._exc

        async def __aexit__(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr(cbt_mod, "_SessionLease", lambda _t: _TimeoutCtx(asyncio.TimeoutError()))
    assert (await cbt_mod.CreditBalanceTracker.fetch_openrouter_credits())["status"] == "timeout"
    assert (await cbt_mod.CreditBalanceTracker.fetch_deepseek_balance("ds_key"))["status"] == "timeout"

    monkeypatch.setattr(cbt_mod, "_SessionLease", lambda _t: _TimeoutCtx(RuntimeError("boom")))
    assert (await cbt_mod.CreditBalanceTracker.fetch_openrouter_credits())["status"] == "error"
    assert (await cbt_mod.CreditBalanceTracker.fetch_deepseek_balance("ds_key"))["status"] == "error"

    # fetch_deepseek_balance 200 with empty balance_infos, 401, 402, 500
    for code, expected in [(200, "ok"), (401, "auth_error"), (402, "insufficient_balance"), (500, "http_500")]:
        monkeypatch.setattr(
            cbt_mod,
            "_SessionLease",
            lambda _t, c=code: _FakeSession(lambda *_a, c=c: _FakeResp(c, {"balance_infos": []})),
        )
        assert (await cbt_mod.CreditBalanceTracker.fetch_deepseek_balance("ds_key"))["status"] == expected

    # get_daily_quota_summary & get_monthly_expense_summary without session + unknown model + get_full_credit_report
    class _FakeDbExecSess:
        async def execute(self, _stmt: Any) -> Any:
            rows = [
                SimpleNamespace(
                    model_name="unknown-model-x",
                    call_count=2,
                    sum_tokens=10,
                    provider="google",
                    total_calls=2,
                    total_tokens=10,
                    cached_tokens=1,
                    total_cost=0.5,
                ),
            ]
            return SimpleNamespace(all=lambda: rows)

        async def __aenter__(self) -> _FakeDbExecSess:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr(cbt_mod, "get_session", lambda: _FakeDbExecSess())
    q_sum = await cbt_mod.CreditBalanceTracker.get_daily_quota_summary(session=None)
    assert "gemini-3.5-flash" in q_sum
    exp_sum = await cbt_mod.CreditBalanceTracker.get_monthly_expense_summary(session=None)
    assert exp_sum["total_month_calls"] == 2
    full_rep = await cbt_mod.CreditBalanceTracker.get_full_credit_report()
    assert "openrouter" in full_rep and "expenses" in full_rep

    # ------------------------------------------------------------------
    # http_retry.py
    # ------------------------------------------------------------------
    retry_mod._CIRCUIT_BREAKER.clear()
    retry_mod._CIRCUIT_BREAKER_FAILURES.clear()
    assert retry_mod.format_api_error_summary(400, "") == "HTTP 400"
    assert retry_mod.format_api_error_summary(400, json.dumps({"error": "str err"})) == "HTTP 400: str err"
    assert retry_mod.format_api_error_summary(400, json.dumps({"detail": "d1"})) == "HTTP 400: d1"
    assert retry_mod.format_api_error_summary(400, json.dumps({"message": "m1"})) == "HTTP 400: m1"
    assert retry_mod.format_api_error_summary(400, "[1, 2]") == "HTTP 400: [1, 2]"
    assert "..." in retry_mod.format_api_error_summary(400, "x" * 250)
    assert retry_mod._jitter_retry_after(0) == 0.0
    assert retry_mod._sanitize_url("https://e.com?api_key=abc&ok=1") == "https://e.com?api_key=%2A%2A%2A&ok=1"
    monkeypatch.setattr(retry_mod, "urlparse", lambda _u: (_ for _ in ()).throw(ValueError("bad url")))
    assert retry_mod._sanitize_url("bad") == "bad"
    monkeypatch.undo()

    # Circuit breaker OPEN
    retry_mod._CIRCUIT_BREAKER["api.test"] = retry_mod.time.time() + 100.0
    assert (await retry_mod.fetch_with_retry("https://api.test/x", return_error_info=True))["_status"] == 503
    retry_mod._CIRCUIT_BREAKER.clear()

    # Non-200 without return_error_info, 200 clearing breaker, 200 JSON fallback to text, invalid Retry-After, ClientError retry exhaustion
    orig_sleep = asyncio.sleep
    monkeypatch.setattr(retry_mod.asyncio, "sleep", lambda _s: orig_sleep(0))
    sess_404 = _FakeSession(lambda *_a: _FakeResp(404, text_val="nope"))
    assert await retry_mod.fetch_with_retry("https://api.test/x", session=sess_404, timeout=0) is None

    retry_mod._CIRCUIT_BREAKER["api.test"] = 0.0  # expired entry gets popped on 200
    sess_200_txt = _FakeSession(
        lambda *_a: _FakeResp(200, text_val="raw text", raise_json=True, headers={"Retry-After": "not_num"})
    )
    assert await retry_mod.fetch_with_retry("https://api.test/x", session=sess_200_txt) == "raw text"

    # 429 on final attempt (max_retries=1, raise_on_429=False) + raise_on_429 sets breaker
    sess_429 = _FakeSession(lambda *_a: _FakeResp(429, text_val="slow"))
    assert (
        await retry_mod.fetch_with_retry("https://api.test/x", session=sess_429, max_retries=1, raise_on_429=False)
        is None
    )
    with pytest.raises(retry_mod.RateLimitError):
        await retry_mod.fetch_with_retry("https://api.test/x", session=sess_429, raise_on_429=True)
    assert "api.test" in retry_mod._CIRCUIT_BREAKER
    retry_mod._CIRCUIT_BREAKER.clear()

    # Retry exhaustion with ClientError & token scrubbing
    def _err_sess(*_a: Any) -> Any:
        raise aiohttp.ClientError("bad api_key=secret123 sk-abc123")

    sess_ce = _FakeSession(_err_sess)
    res_exh = await retry_mod.fetch_with_retry(
        "https://api.test/x", session=sess_ce, max_retries=2, return_error_info=True
    )
    assert res_exh["_error"] is True and res_exh["_status"] == 0

    # Reload http_retry without certifi to cover fallback SSL context branch cleanly
    import importlib
    import sys

    saved_certifi = sys.modules.get("certifi")
    monkeypatch.setitem(sys.modules, "certifi", None)
    try:
        importlib.reload(retry_mod)
    finally:
        if saved_certifi is not None:
            sys.modules["certifi"] = saved_certifi
        else:
            sys.modules.pop("certifi", None)
        importlib.reload(retry_mod)

    # ------------------------------------------------------------------
    # streaming.py
    # ------------------------------------------------------------------
    fence = stream_mod.StreamWriterFence()
    tok = fence.claim()
    assert fence.generation() == tok and fence.is_current(tok) is True

    # Heartbeat monitor async touch, exception tolerance, deprecated stop(), astop() with error task
    monkeypatch.setattr(asyncio, "sleep", orig_sleep)
    touched: list[int] = []

    async def _async_touch() -> None:
        touched.append(1)

    hb = stream_mod.StreamingHeartbeatMonitor(interval=0.0, touch_fn=_async_touch)
    hb.start()
    for _ in range(5):
        await asyncio.sleep(0)
        if touched:
            break
    with pytest.warns(DeprecationWarning):
        hb.stop()
    await hb.astop()
    await hb.astop()  # second astop hits task is None
    with pytest.warns(DeprecationWarning):
        hb.stop()  # stop when _task is None

    # Sync touch_fn + _stopped toggled inside loop + touch_fn=None exit
    hb_sync = stream_mod.StreamingHeartbeatMonitor(interval=0.0, touch_fn=lambda: touched.append(2))
    hb_sync.start()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    await hb_sync.astop()
    hb_none = stream_mod.StreamingHeartbeatMonitor(interval=0.0, touch_fn=None)
    hb_none._stopped = True
    await hb_none._pulse_loop()
    hb_none._stopped = False
    pulses = {"n": 0}

    async def _stop_on_second_sleep(_secs: float) -> None:
        pulses["n"] += 1
        if pulses["n"] >= 2:
            hb_none._stopped = True

    monkeypatch.setattr(asyncio, "sleep", _stop_on_second_sleep)
    await hb_none._pulse_loop()
    monkeypatch.setattr(asyncio, "sleep", orig_sleep)
    assert touched

    hb_err = stream_mod.StreamingHeartbeatMonitor(
        interval=0.0, touch_fn=lambda: (_ for _ in ()).throw(RuntimeError("touch err"))
    )
    hb_err.start()
    await asyncio.sleep(0.02)
    await hb_err.astop()

    async def _raise_task() -> None:
        raise RuntimeError("hb task fail")

    hb._task = asyncio.create_task(_raise_task())
    await asyncio.sleep(0)
    await hb.astop()

    # consume_sse_stream branches: CRLF, comment keepalive, event: line, bad JSON, touch_callback exception, trailing EOF frame, buffer overflow, ClientError
    class _ChunkReader:
        def __init__(self, chunks: list[bytes], raise_err: Exception | None = None) -> None:
            self._chunks = list(chunks)
            self._err = raise_err

        async def read(self, _n: int) -> bytes:
            if not self._chunks:
                if self._err:
                    raise self._err
                return b""
            return self._chunks.pop(0)

    cfg = stream_mod.StreamConfig(idle_timeout=5.0, safety_timeout=5.0, first_chunk_timeout=5.0)
    resp_trailing = SimpleNamespace(
        content=_ChunkReader(
            [
                b'\r\n: keepalive\r\n\r\nevent: msg\r\nid: 1\r\ndata: {bad}\r\n\r\ndata: {"t": "a"}\r\n\r\n',
                b': tail_c\nid: 2\ndata: {bad2}\ndata: {"t": "b"}\n',  # trailing frame at EOF without \n\n
            ]
        )
    )
    out_items: list[str] = []
    res_s = await stream_mod.consume_sse_stream(
        resp_trailing,
        cfg,
        lambda c, _r: (out_items.append(c["t"]), False)[1],
        touch_callback=lambda: (_ for _ in ()).throw(RuntimeError("ignore")),
    )
    assert out_items == ["a", "b"] and res_s.chunks_received == 2

    # Incomplete UTF-8 bytes flushed at EOF + _sanitize_url + streaming_request
    resp_utf8_eof = SimpleNamespace(content=_ChunkReader([b"\xc3"]))
    await stream_mod.consume_sse_stream(resp_utf8_eof, cfg, lambda *_a: False)

    # Trailing [DONE] and parser->True
    resp_tdone = SimpleNamespace(content=_ChunkReader([b"data: [DONE]"]))
    await stream_mod.consume_sse_stream(resp_tdone, cfg, lambda *_a: False)
    resp_tpar = SimpleNamespace(content=_ChunkReader([b'data: {"ok": 1}']))
    await stream_mod.consume_sse_stream(resp_tpar, cfg, lambda *_a: True)

    # Stale fence return & safety timeout & buffer overflow & ClientError
    stale_fence = stream_mod.StreamWriterFence()
    t1 = stale_fence.claim()
    stale_fence.claim()
    resp_fence = SimpleNamespace(content=_ChunkReader([b'data: {"x":1}\n\n']))
    await stream_mod.consume_sse_stream(resp_fence, cfg, lambda *_a: False, fence=stale_fence, fence_token=t1)

    t_s = {"n": 0}
    monkeypatch.setattr(
        stream_mod.time, "monotonic", lambda: 0.0 if (t_s.__setitem__("n", t_s["n"] + 1) or t_s["n"] == 1) else 999.0
    )
    with pytest.raises(stream_mod.StreamSafetyTimeoutError):
        await stream_mod.consume_sse_stream(SimpleNamespace(content=_ChunkReader([b"x"])), cfg, lambda *_a: False)
    monkeypatch.setattr(stream_mod.time, "monotonic", lambda: 0.0)

    monkeypatch.setattr(stream_mod, "_MAX_SSE_BUFFER_CHARS", 5)
    with pytest.raises(stream_mod.IncompleteStreamError):
        await stream_mod.consume_sse_stream(
            SimpleNamespace(content=_ChunkReader([b"1234567890"])), cfg, lambda *_a: False
        )
    monkeypatch.setattr(stream_mod, "_MAX_SSE_BUFFER_CHARS", 16 * 1024 * 1024)

    with pytest.raises(stream_mod.IncompleteStreamError):
        await stream_mod.consume_sse_stream(
            SimpleNamespace(content=_ChunkReader([], raise_err=aiohttp.ClientError("drop"))), cfg, lambda *_a: False
        )

    # _sanitize_url & streaming_request 429 / non-200 / mocked ClientSession path
    assert "REDACTED" in stream_mod._sanitize_url("https://e.com?api_key=sec&ok=1")
    import urllib.parse as _up

    monkeypatch.setattr(_up, "urlparse", lambda _u: (_ for _ in ()).throw(ValueError("bad url")))
    assert stream_mod._sanitize_url("https://e.com?q=1").endswith("?[REDACTED]")
    monkeypatch.setattr(_up, "urlparse", retry_mod.urlparse)

    monkeypatch.setattr(
        stream_mod.aiohttp,
        "ClientSession",
        lambda **_kw: _FakeSession(lambda *_a: _FakeResp(429, text_val="rate limit")),
    )
    with pytest.raises(retry_mod.RateLimitError):
        await stream_mod.streaming_request("https://api.test/s", {}, {}, cfg, lambda *_a: True)

    monkeypatch.setattr(
        stream_mod.aiohttp,
        "ClientSession",
        lambda **_kw: _FakeSession(lambda *_a: _FakeResp(429, text_val="rate limit", headers={"Retry-After": "bad"})),
    )
    with pytest.raises(retry_mod.RateLimitError):
        await stream_mod.streaming_request("https://api.test/s", {}, {}, cfg, lambda *_a: True)

    monkeypatch.setattr(
        stream_mod.aiohttp,
        "ClientSession",
        lambda **_kw: _FakeSession(lambda *_a: _FakeResp(500, text_val="srv err")),
    )
    with pytest.raises(retry_mod.APIStatusError):
        await stream_mod.streaming_request("https://api.test/s", {}, {}, cfg, lambda *_a: True)

    monkeypatch.setattr(
        stream_mod.aiohttp,
        "ClientSession",
        lambda **_kw: _FakeSession(lambda *_a: _FakeResp(500, text_val="srv err", headers={"Retry-After": "bad"})),
    )
    with pytest.raises(retry_mod.APIStatusError) as ei_500_bad:
        await stream_mod.streaming_request("https://api.test/s", {}, {}, cfg, lambda *_a: True)
    assert ei_500_bad.value.retry_after is None

    monkeypatch.setattr(
        stream_mod.aiohttp,
        "ClientSession",
        lambda **_kw: _FakeSession(lambda *_a: _FakeResp(500, text_val="srv err", headers={"Retry-After": "3"})),
    )
    with pytest.raises(retry_mod.APIStatusError) as ei_500:
        await stream_mod.streaming_request("https://api.test/s", {}, {}, cfg, lambda *_a: True)
    assert ei_500.value.retry_after == 3.0
