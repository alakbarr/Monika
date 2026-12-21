"""Comprehensive branch-level coverage tests for monika.core.primitives."""

from __future__ import annotations

import asyncio
import builtins
import datetime as dt
import gc
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from typesafe_sdk._core.response_types import Usage

from monika.core.primitives import _decision_batch, compaction as compaction_mod, file_lock as file_lock_mod
from monika.core.primitives._decision_batch import classify_news_batch_with_decision_model
from monika.core.primitives._decision_builders_core import build_macro_bias_questions
from monika.core.primitives._decision_builders_risk import build_thinking_tier_questions
from monika.core.primitives.bounded_lru_cache import BoundedLRUCache
from monika.core.primitives.clock import clock
from monika.core.primitives.compaction import (
    CompactionRegistry,
    get_compaction_registry,
    infer_compression_profile,
    normalize_compression_profile,
)
from monika.core.primitives.content_distiller import ContentDistiller
from monika.core.primitives.currency_tags import extract_currency_tags
from monika.core.primitives.event_bus import (
    AppEvent,
    BarClosedEvent,
    EventBus,
    ServicePredicate,
    TickPriceEvent,
    get_event_bus,
    reset_event_bus,
)
from monika.core.primitives.file_lock import FileLockGuard
from monika.core.primitives.decision_primitives import (
    Choice,
    ChoiceAnswer,
    DecisionResponse,
    Noul,
    NoulAnswer,
    ScoreAnswer,
    decision_questions_to_schema,
    is_high_confidence,
    list_to_decision_questions,
    parse_decision_response_to_dict,
    schema_to_decision_questions,
)
from monika.core.primitives.prompt_primitives import _flatten_system_prompt, estimate_tokens
from monika.core.primitives.retry import _calculate_delay, retryable
from monika.core.primitives.tick_coalescer import TickCoalescer
from monika.core.primitives.turn_marker import TurnMarker, TurnMarkerManager
from monika.core.primitives.worktree import SubagentWorktree


class TestDecisionBatchAndBuilders:
    def test_builders_smoke(self) -> None:
        macro = build_macro_bias_questions()
        assert "bias_USD" in macro and "confidence" in macro
        tier = build_thinking_tier_questions("EURUSD")
        assert "complexity_tier" in tier and "reasoning_budget_tokens" in tier

    async def test_classify_news_batch_unwrapping_and_branches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        now_utc = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.UTC)

        class NoDecisionMethod:
            pass

        class NonNativeDecision:
            supports_native_decisions = False

        class RaisingGetClient:
            def _get_client(self) -> Any:
                raise RuntimeError("boom")

        assert await classify_news_batch_with_decision_model(NoDecisionMethod(), [], now_utc) is None
        assert await classify_news_batch_with_decision_model(NonNativeDecision(), [], now_utc) is None
        assert await classify_news_batch_with_decision_model(RaisingGetClient(), [], now_utc) is None

        class InnerClient:
            def __init__(self, responses: list[DecisionResponse]) -> None:
                self._responses = responses
                self._idx = 0

            async def decide(self, state: dict, questions: dict, timeout: float = 15.0) -> DecisionResponse:
                resp = self._responses[self._idx]
                self._idx += 1
                return resp

        class NestedWrapper:
            def __init__(self, target: Any) -> None:
                self._target = target

            def _get_client(self) -> Any:
                return self._target

        class OuterWrapper:
            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def _get_client(self) -> Any:
                return self._inner

        class FactoryClient:
            def __init__(self, inner: Any) -> None:
                self.primary = "p"
                self.role_config = {}
                self.factory = SimpleNamespace(_create_client_instance=lambda *a, **kw: inner)

        none_wrapper = OuterWrapper(NestedWrapper(None))
        assert await classify_news_batch_with_decision_model(none_wrapper, [], now_utc) is None

        empty_factory = FactoryClient(None)
        assert await classify_news_batch_with_decision_model(empty_factory, [], now_utc) is None

        null_first_wrapper = SimpleNamespace()
        assert await classify_news_batch_with_decision_model(OuterWrapper(None), [], now_utc) is None
        assert null_first_wrapper is not None

        u = Usage(input_tokens=1, output_tokens=0)
        responses = [
            DecisionResponse(
                model="jev",
                usage=u,
                answers={
                    "impact": ChoiceAnswer(choice="BREAKING", confidence=0.95, probabilities={"BREAKING": 0.95}),
                    "surprise_magnitude": ChoiceAnswer(choice="small", confidence=0.9, probabilities={"small": 0.9}),
                    "cb_stance": ChoiceAnswer(choice="dovish", confidence=0.9, probabilities={"dovish": 0.9}),
                    "inflation_impact": ChoiceAnswer(
                        choice="disinflationary", confidence=0.9, probabilities={"disinflationary": 0.9}
                    ),
                    "is_fresh_catalyst": NoulAnswer(noul=0.8),
                    "is_deescalation": NoulAnswer(noul=0.8),
                    "is_risk_off": NoulAnswer(noul=0.2),
                    "is_risk_on": NoulAnswer(noul=0.85),
                    "is_geopolitical_risk": NoulAnswer(noul=0.9),
                    "key_asset_classes": ChoiceAnswer(choice="forex", confidence=0.9, probabilities={"forex": 0.9}),
                    "bias_USD": ChoiceAnswer(choice="bullish", confidence=0.4, probabilities={"bullish": 0.4}),
                    "bias_EUR": ChoiceAnswer(choice="neutral", confidence=0.9, probabilities={"neutral": 0.9}),
                },
            ),
            DecisionResponse(
                model="jev",
                usage=u,
                answers={
                    "impact": ChoiceAnswer(choice="LOW", confidence=0.9, probabilities={"LOW": 0.9}),
                    "surprise_magnitude": ChoiceAnswer(choice="none", confidence=0.9, probabilities={"none": 0.9}),
                    "cb_stance": ChoiceAnswer(choice="none", confidence=0.9, probabilities={"none": 0.9}),
                    "inflation_impact": ChoiceAnswer(choice="none", confidence=0.9, probabilities={"none": 0.9}),
                    "is_fresh_catalyst": NoulAnswer(noul=0.1),
                    "is_deescalation": NoulAnswer(noul=0.1),
                    "is_risk_off": NoulAnswer(noul=0.1),
                    "is_risk_on": NoulAnswer(noul=0.1),
                    "is_geopolitical_risk": NoulAnswer(noul=0.1),
                    "key_asset_classes": ChoiceAnswer(choice="none", confidence=0.9, probabilities={"none": 0.9}),
                },
            ),
            DecisionResponse(
                model="jev",
                usage=u,
                answers={
                    "impact": ChoiceAnswer(choice="BREAKING", confidence=0.9, probabilities={"BREAKING": 0.9}),
                    "surprise_magnitude": ChoiceAnswer(choice="none", confidence=0.9, probabilities={"none": 0.9}),
                },
            ),
            DecisionResponse(model="jev", usage=u, answers={}),
        ]

        inner = InnerClient(responses)
        wrapped = OuterWrapper(NestedWrapper(inner))
        monkeypatch.setattr(_decision_batch, "extract_currency_tags", lambda _txt: "USD,USD,UNKNOWN,EUR")

        batch = [
            SimpleNamespace(
                id=1,
                title="USD CPI 3.5% vs 3.1% expected",
                summary="EUR also watches",
                fetched_at=now_utc - dt.timedelta(minutes=120),
            ),
            SimpleNamespace(
                id=2,
                title="Minor note",
                summary="Nothing special",
                fetched_at=now_utc - dt.timedelta(minutes=5),
            ),
            SimpleNamespace(
                id=3,
                title="Routine talk",
                summary="",
                fetched_at=now_utc - dt.timedelta(minutes=5),
            ),
            SimpleNamespace(
                id=4,
                title="Missing answers",
                summary="",
                fetched_at=now_utc,
            ),
            object(),  # Raises AttributeError outside try block in _classify_item
        ]
        res = await classify_news_batch_with_decision_model(
            wrapped,
            batch,
            now_utc,
            calendar_priors={2: "HIGH", 3: "LOW"},
            macro_context="macro",
            min_confidence=0.6,
        )
        assert res is not None and len(res) == 3
        assert res[0]["impact"] == "HIGH"
        assert "DOVISH" in res[0]["sentiments"]
        assert "DISINFLATIONARY" in res[0]["sentiments"]
        assert "RISK_ON" in res[0]["sentiments"]
        assert "3.5% vs 3.1% expected" in res[0]["reasoning"]
        assert res[1]["impact"] == "HIGH"
        assert res[1]["sentiments"] == ["NEUTRAL"]
        assert res[2]["impact"] == "MEDIUM"

        # Test FactoryClient unwrapping with all items failing -> returns None
        fail_inner = InnerClient([DecisionResponse(model="jev", usage=u, answers={})])
        fac = FactoryClient(fail_inner)
        assert await classify_news_batch_with_decision_model(fac, [batch[3]], now_utc) is None


class TestBoundedLRUCache:
    def test_validation_and_lifecycle(self, monkeypatch: pytest.MonkeyPatch) -> None:
        with pytest.raises(ValueError):
            BoundedLRUCache(maxsize=0)
        with pytest.raises(ValueError):
            BoundedLRUCache(maxsize=5, default_ttl_seconds=0.0)

        now = [100.0]
        monkeypatch.setattr(time, "monotonic", lambda: now[0])

        cache: BoundedLRUCache[Any, Any] = BoundedLRUCache(maxsize=25, default_ttl_seconds=10.0)
        assert cache.stats["hit_ratio"] == 0.0
        assert cache.get("missing", "d") == "d"
        assert "missing" not in cache
        assert cache.invalidate("missing") is False

        cache.put("a", 1)
        assert len(cache) == 1
        assert "a" in cache
        assert cache.get("a") == 1
        cache.put("a", 2)
        assert cache.get("a") == 2
        assert cache.stats["hit_ratio"] > 0

        now[0] = 120.0
        assert cache.get("a", "exp") == "exp"
        cache.put("b", 3, ttl_seconds=5.0)
        now[0] = 130.0
        assert "b" not in cache

        # Proactive purge capped at 10 expired items
        cache_exp: BoundedLRUCache[str, int] = BoundedLRUCache(maxsize=12, default_ttl_seconds=5.0)
        now[0] = 200.0
        for i in range(12):
            cache_exp.put(f"k{i}", i)
        now[0] = 210.0
        cache_exp.put("new", 99)
        assert len(cache_exp) == 3

        # Proactive scan hitting idx >= 20 break with no expired entries
        now[0] = 300.0
        cache_full: BoundedLRUCache[str, int] = BoundedLRUCache(maxsize=22, default_ttl_seconds=50.0)
        for i in range(22):
            cache_full.put(f"u{i}", i)
        cache_full.put("u_extra", 100)
        assert len(cache_full) == 22

        # Small full cache with <20 unexpired entries -> popitem LRU eviction
        cache_small: BoundedLRUCache[Any, int] = BoundedLRUCache(maxsize=2, default_ttl_seconds=50.0)
        cache_small.put("pre_1", 1)
        cache_small.put("pre_2", 2)
        cache_small.put(123, 3)
        assert len(cache_small) == 2
        assert cache_small.invalidate_prefix("pre_") == 1
        assert cache_small.invalidate(123) is True

        cache_small.put("x", 1, ttl_seconds=1.0)
        now[0] = 305.0
        assert cache_small.reap_expired() == 1
        cache_small.put("y", 2)
        assert cache_small.clear() == 1


class TestClock:
    async def test_clock_full_coverage(self, monkeypatch: pytest.MonkeyPatch) -> None:
        clock.reset_to_system_time()
        try:
            assert clock.is_simulated() is False
            assert clock.get_simulated_now() is None
            assert isinstance(clock.utc_now_iso(), str)
            assert clock.ensure_utc(None) is None

            fixed = dt.datetime(2026, 5, 1, 21, 0, tzinfo=dt.UTC)
            clock.set_simulated_now(fixed)
            assert clock.is_simulated() is True
            assert clock.get_simulated_now() == fixed

            with clock.simulated_clock(dt.datetime(2026, 5, 1, 21, 0, tzinfo=dt.UTC)):
                assert clock.get_eod_cutoff() == dt.datetime(2026, 5, 1, 21, 0, tzinfo=dt.UTC)

            async with clock.async_simulated_clock(dt.datetime(2026, 5, 2, 10, 0, tzinfo=dt.UTC)):
                assert clock.get_eod_cutoff() == dt.datetime(2026, 5, 1, 23, 59, 59, tzinfo=dt.UTC)

            async with clock.async_frozen_time(dt.datetime(2026, 5, 3, 20, 0, tzinfo=dt.UTC)):
                assert clock.now().day == 3

            clock_mod = sys.modules["monika.core.primitives.clock"]
            monkeypatch.setattr(clock_mod, "now", lambda: fixed)
            monkeypatch.setattr(clock_mod, "ensure_utc", lambda _x: "not-a-datetime")
            assert clock.get_eod_cutoff(fixed) == fixed
        finally:
            clock.reset_to_system_time()


class TestCompactionDistillerTagsPromptRetryCoalescerMarker:
    def test_compaction_and_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert infer_compression_profile(None) == "trading"
        msgs = [
            {
                "tool_calls": [
                    {"function": {"name": "read_file"}},
                    SimpleNamespace(function=SimpleNamespace(name="get_price")),
                    {"function": {"name": "other_tool"}},
                ],
                "content": "pytest failed at https://example.com with ATR_14",
            },
            {"tool_calls": "not-a-list", "content": {"nested": "ignored"}},
        ]
        assert infer_compression_profile(msgs) == "general_coding_research"
        assert normalize_compression_profile(None) == "trading"
        assert normalize_compression_profile("coding") == "general_coding_research"
        assert normalize_compression_profile("auto", msgs) == "general_coding_research"
        assert normalize_compression_profile("custom_unknown") == "trading"

        class GoodTarget:
            def compact(self, tier: int) -> int:
                return 3

        class NonIntTarget:
            def compact(self, tier: int) -> Any:
                return None

        class BadTarget:
            def compact(self, tier: int) -> int:
                raise RuntimeError("fail")

        reg = CompactionRegistry()
        g = GoodTarget()
        reg.register(g)
        reg.register(g)
        reg.register(NonIntTarget())
        reg.register(BadTarget())
        assert reg.compact_all(1) == 3
        reg.unregister(g)
        reg.unregister(g)

        monkeypatch.setattr(compaction_mod, "_GLOBAL_COMPACTION_REGISTRY", None)
        r1 = get_compaction_registry()
        r2 = get_compaction_registry()
        assert r1 is r2

    def test_content_distiller(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        d = ContentDistiller(max_chars=120, spill_dir=tmp_path / "spill")
        assert d.defuse_binaries("") == ""
        blob = "data:image/png;base64," + ("A" * 120) + " " + (("B" * 90 + "\n") * 3)
        defused = d.defuse_binaries(blob)
        assert "[INLINE_IMAGE_BLOB_DEFUSED]" in defused
        assert "[BINARY_DATA_BLOB_DEFUSED]" in defused

        small = d.distill("hello")
        assert small["spilled"] is False

        narrative_only = "word " * 80
        res_plain = d.distill(narrative_only, title="Doc")
        assert res_plain["spilled"] is True
        assert "### Key Structured Data:" not in res_plain["distilled_text"]

        with_table = ("prose " * 40) + "\n| a | b |\n| 1 | 2 |\n" + ("tail " * 20)
        res_table = d.distill(with_table, url="https://x.test")
        assert "### Key Structured Data:" in res_table["distilled_text"]

        real_open = builtins.open

        def failing_open(*args: Any, **kwargs: Any) -> Any:
            if len(args) > 0 and str(args[0]).endswith(".txt"):
                raise OSError("disk full")
            return real_open(*args, **kwargs)

        monkeypatch.setattr(builtins, "open", failing_open)
        res_err = d.distill(narrative_only + "extra", title="ErrDoc")
        assert res_err["spilled"] is True

    def test_currency_tags_and_prompt_primitives(self) -> None:
        assert extract_currency_tags("") is None
        assert extract_currency_tags("Fed raises rates while Gold rallies") == "USD,XAU"
        assert extract_currency_tags("unrelated gardening tips") is None

        assert _flatten_system_prompt(None) == ""
        assert _flatten_system_prompt([{"text": " a "}, " b ", ""]) == "a\n\nb"
        assert _flatten_system_prompt({"text": " c "}) == "c"
        assert _flatten_system_prompt("raw") == "raw"
        assert estimate_tokens("") == 0
        assert estimate_tokens("a") == 1
        assert estimate_tokens("abcdefgh") == 2

    async def test_retry_sync_and_async(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert _calculate_delay(0, 0.0, 10.0, 2.0, True) == 0.0
        monkeypatch.setattr(time, "sleep", lambda _s: None)

        async def fast_sleep(_s: float) -> None:
            return None

        monkeypatch.setattr(asyncio, "sleep", fast_sleep)

        def bad_cb(_e: BaseException, _a: int, _d: float) -> None:
            raise RuntimeError("cb fail")

        calls = [0]

        @retryable(max_retries=1, base_delay=0.01, retryable_exceptions=(ValueError,), on_retry_callback=bad_cb)
        async def fail_async() -> None:
            calls[0] += 1
            raise ValueError("boom")

        with pytest.raises(ValueError):
            await fail_async()
        assert calls[0] == 2

        @retryable(max_retries=1, retryable_exceptions=(BaseException,))
        async def cancel_async() -> None:
            raise asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await cancel_async()

        @retryable(max_retries=1, base_delay=0.01, retryable_exceptions=(ValueError,), on_retry_callback=bad_cb)
        def fail_sync() -> None:
            raise ValueError("sync boom")

        with pytest.raises(ValueError):
            fail_sync()

        @retryable(max_retries=1, retryable_exceptions=(BaseException,))
        def kbd_sync() -> None:
            raise KeyboardInterrupt()

        with pytest.raises(KeyboardInterrupt):
            kbd_sync()

        @retryable(max_retries=-1)
        async def noop_async() -> str:
            return "never"

        @retryable(max_retries=-1)
        def noop_sync() -> str:
            return "never"

        assert await noop_async() is None
        assert noop_sync() is None

    def test_tick_coalescer_prune_and_reset(self) -> None:
        tc = TickCoalescer(debounce_seconds=1.0)
        assert tc.should_emit("") is False
        for i in range(500):
            assert tc.should_emit(f"SYM{i}", now_mono=1.0) is True
        assert tc.should_emit("FRESH", now_mono=99.0) is True
        assert tc.should_emit("TRIGGER_PRUNE", now_mono=100.0) is True
        assert "FRESH" in tc._last_emitted and "SYM0" not in tc._last_emitted
        tc.reset(None)
        assert tc._last_emitted == {}

    def test_turn_marker_edge_cases(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("monika.core.paths.get_data_dir", lambda: tmp_path / "app_data")
        default_mgr = TurnMarkerManager()
        assert default_mgr.marker_dir == tmp_path / "app_data" / "markers"

        default_mgr.clear()  # file does not exist yet
        marker = TurnMarker(session_id="s1", task_type="chat_turn", symbol=None, stage="s", started_at=time.time())

        monkeypatch.setattr(os, "replace", lambda _s, _d: (_ for _ in ()).throw(OSError("replace failed")))
        default_mgr.record_start(marker)

        monkeypatch.setattr(Path, "unlink", lambda _self: (_ for _ in ()).throw(OSError("unlink failed")))
        default_mgr.record_start(marker)
        default_mgr.marker_file.write_text("{corrupt", encoding="utf-8")
        default_mgr.clear()

        monkeypatch.undo()
        mgr2 = TurnMarkerManager(marker_dir=tmp_path / "m2")
        mgr2.marker_file.write_text("{corrupt", encoding="utf-8")
        assert mgr2.check_interrupted() is None
        assert not mgr2.marker_file.exists()

        monkeypatch.setattr(builtins, "open", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("open failed")))
        mgr2.record_start(marker)


class TestFileLock:
    def test_file_lock_windows_and_linux(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        lock_file = tmp_path / "test.lock"
        guard_unused = FileLockGuard(lock_file, timeout=0.05)
        guard_unused.__exit__(None, None, None)

        if sys.platform == "win32":
            import msvcrt

            with FileLockGuard(lock_file, timeout=0.2) as g1:
                with pytest.raises(TimeoutError):
                    with FileLockGuard(lock_file, timeout=0.06):
                        pass
                monkeypatch.setattr(msvcrt, "locking", lambda *_a: (_ for _ in ()).throw(OSError("unlock fail")))
                assert g1._fd is not None
            monkeypatch.undo()
        else:
            locked_fds: set[int] = set()
            fail_win_unlock = [False]
            fake_msvcrt: Any = ModuleType("msvcrt")
            fake_msvcrt.LK_NBLCK = 2
            fake_msvcrt.LK_UNLCK = 0

            def fake_locking(fd: int, mode: int, _nbytes: int) -> None:
                if mode == 2:
                    if locked_fds:
                        raise OSError("locked")
                    locked_fds.add(fd)
                elif fail_win_unlock[0]:
                    raise OSError("unlock fail")
                else:
                    locked_fds.discard(fd)

            fake_msvcrt.locking = fake_locking
            monkeypatch.setattr(sys, "platform", "win32")
            monkeypatch.setattr(time, "sleep", lambda _s: None)
            monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
            with FileLockGuard(lock_file, timeout=0.2) as g1:
                with pytest.raises(TimeoutError):
                    with FileLockGuard(lock_file, timeout=0.0):
                        pass
                fail_win_unlock[0] = True
                assert g1._fd is not None
            monkeypatch.undo()

        # Linux OFD branch
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(time, "sleep", lambda _s: None)
        fake_ofd: Any = ModuleType("fcntl")
        fake_ofd.F_OFD_SETLK = 37
        fake_ofd.F_WRLCK = 1
        fake_ofd.F_UNLCK = 2
        fail_unlock = [False]

        def fake_fcntl(_fd: int, _cmd: int, _data: bytes) -> None:
            if fail_unlock[0]:
                raise OSError("unlock err")

        fake_ofd.fcntl = fake_fcntl
        monkeypatch.setitem(sys.modules, "fcntl", fake_ofd)

        with FileLockGuard(tmp_path / "linux_ofd.lock", timeout=0.05):
            fail_unlock[0] = True

        # Linux flock fallback branch + timeout
        fake_flock: Any = ModuleType("fcntl")
        fake_flock.LOCK_EX = 2
        fake_flock.LOCK_NB = 4
        fake_flock.LOCK_UN = 8
        flock_calls = [0]

        def fake_flock_fn(_fd: int, op: int) -> None:
            flock_calls[0] += 1
            if op == 8:
                raise OSError("flock unlock fail")

        fake_flock.flock = fake_flock_fn
        monkeypatch.setitem(sys.modules, "fcntl", fake_flock)
        with FileLockGuard(tmp_path / "linux_flock.lock", timeout=0.05):
            pass
        assert flock_calls[0] == 2

        fake_flock.flock = lambda _fd, _op: (_ for _ in ()).throw(BlockingIOError("busy"))
        with pytest.raises(TimeoutError):
            with FileLockGuard(tmp_path / "linux_timeout.lock", timeout=0.0):
                pass
        assert file_lock_mod is not None


class TestDecisionPrimitives:
    def test_schema_list_reverse_and_parse(self) -> None:
        bad_schema: Any = "not-dict"
        assert schema_to_decision_questions(bad_schema) == {}
        obj_schema = {"type": "object", "flag": {"type": "boolean"}, "bad": "skip"}
        assert "flag" in schema_to_decision_questions(obj_schema)

        arr_schema = {
            "type": "array",
            "items": {
                "properties": {
                    "bad_prop": "skip",
                    "big_num": {"type": "integer", "minimum": 0, "maximum": 100},
                    "is_valid_input": {"type": "string"},
                    "notes": {"type": "string"},
                }
            },
        }
        q_arr = schema_to_decision_questions(arr_schema)
        assert isinstance(q_arr["big_num"], Noul)
        assert isinstance(q_arr["is_valid_input"], Noul)
        assert isinstance(q_arr["notes"], Noul)

        bad_questions: Any = "bad"
        assert decision_questions_to_schema(bad_questions) == {"type": "object", "properties": {}, "required": []}
        rev = decision_questions_to_schema(
            {
                "c": {"type": "choice", "options": {"a": "A", "b": "B"}},
                "s": {"type": "score", "range": [1, 4]},
                "n": {"type": "noul"},
                "ignored": "raw",
            }
        )
        assert rev["properties"]["c"]["enum"] == ["a", "b"]
        assert rev["properties"]["s"]["maximum"] == 4
        assert rev["properties"]["n"]["type"] == "boolean"
        assert "ignored" not in rev["properties"]

        bad_list: Any = "not-list"
        assert list_to_decision_questions(bad_list) == {}
        lq = list_to_decision_questions(
            [
                "not-dict",
                {"type": "noul"},
                {"name": "c_list", "type": "choice", "options": ["x", "y"]},
                {"name": "c_dict", "type": "choice", "criteria": {"p": "P"}},
            ]
        )
        assert isinstance(lq["c_list"], Choice) and isinstance(lq["c_dict"], Choice)

        schema = {
            "properties": {
                "yn": {"type": "string", "enum": ["YES", "NO"]},
                "flt": {"type": "float"},
                "sc_int": {"type": "integer"},
                "sc_num": {"type": "number"},
            }
        }
        u = Usage(input_tokens=1, output_tokens=0)
        legend = {1: "low", 5: "high"}
        resp = DecisionResponse(
            model="m",
            usage=u,
            answers={
                "yn": NoulAnswer(noul=0.8),
                "yn_no": NoulAnswer(noul=0.2),
                "flt": NoulAnswer(noul=0.3),
                "plain": NoulAnswer(noul=0.9),
                "plain_no": NoulAnswer(noul=0.1),
                "sc_int": ScoreAnswer(score=3.6, confidence=0.8, legend=legend, probabilities={4: 0.8}),
                "sc_num": ScoreAnswer(score=2.5, confidence=0.8, legend=legend, probabilities={2: 0.5, 3: 0.5}),
                "bias_USD": ChoiceAnswer(choice="bullish", confidence=0.9, probabilities={"bullish": 0.9}),
                "agreement_pct": ScoreAnswer(score=85.0, confidence=0.9, legend=legend, probabilities={5: 0.9}),
            },
        )
        schema["properties"]["yn_no"] = {"type": "string", "enum": ["YES", "NO"]}
        parsed = parse_decision_response_to_dict(resp, schema=schema)
        assert parsed["yn"] == "YES"
        assert parsed["yn_no"] == "NO"
        assert parsed["flt"] == 0.3
        assert parsed["plain"] == "YES"
        assert parsed["plain_no"] == "NO"
        assert parsed["sc_int"] == 4
        assert parsed["sc_num"] == 2.5
        assert parsed["agreement_pct"] == 85.0

        empty_resp = DecisionResponse(model="m", usage=u, answers={})
        parsed_empty = parse_decision_response_to_dict(empty_resp)
        assert parsed_empty["_confidence"] == 0.0

        unknown_ans_resp: Any = SimpleNamespace(model="m", answers={"other": object()})
        assert parse_decision_response_to_dict(unknown_ans_resp)["_confidence"] == 0.0

        bad_res: Any = "not-dict"
        assert is_high_confidence(bad_res) is False
        assert is_high_confidence({"_confidence": 0.8}, min_confidence=0.7) is True
        assert is_high_confidence({}, min_confidence=0.7) is True


class TestEventBusFullCoverage:
    async def test_event_bus_subscriptions_and_dispatch(self) -> None:
        bus = EventBus()

        bad_type: Any = int
        bad_evt: Any = "not-event"
        with pytest.raises(TypeError):
            bus.subscribe(bad_type, lambda e: None)
        with pytest.raises(TypeError):
            await bus.publish(bad_evt)
        with pytest.raises(TypeError):
            await bus.publish_waterfall(bad_evt)
        with pytest.raises(TypeError):
            await bus.publish_bail(bad_evt)

        assert bus.unsubscribe(TickPriceEvent, lambda e: None) is False

        class BadSigCallable:
            @property
            def __signature__(self) -> Any:
                raise ValueError("no sig")

            def __call__(self, evt: AppEvent) -> None:
                return None

        class SlottedListener:
            __slots__ = ("seen",)

            def __init__(self) -> None:
                self.seen: list[str] = []

            def on_evt(self, evt: AppEvent) -> None:
                self.seen.append("slotted")

        bad_sig = BadSigCallable()
        slotted = SlottedListener()
        bus.subscribe(TickPriceEvent, bad_sig)
        bus.subscribe(TickPriceEvent, slotted.on_evt)
        assert bus.get_subscribers(BarClosedEvent) == []
        bus.subscribe(AppEvent, slotted.on_evt)
        ver_before = bus._dispatch_version
        subs_first = bus.get_subscribers(TickPriceEvent)
        subs_cached = bus.get_subscribers(TickPriceEvent)
        assert len(subs_first) == 2
        assert [s.handler for s in subs_first] == [s.handler for s in subs_cached]
        assert bus._dispatch_version == ver_before
        assert bus.unsubscribe(TickPriceEvent, bad_sig) is True
        assert bus._dispatch_version > ver_before
        assert bus.unsubscribe(TickPriceEvent, lambda _e: None) is False

        # Weakref dying before and during dispatch
        class WeakSub:
            def handle(self, evt: AppEvent) -> str:
                return "alive"

        bus_weak = EventBus()
        weak_obj: WeakSub | None = WeakSub()
        bus_weak.subscribe(BarClosedEvent, weak_obj.handle, priority=0)
        del weak_obj
        gc.collect()
        assert bus_weak.get_subscribers(BarClosedEvent) == []

        # Weakref dying mid-publish, mid-waterfall, mid-bail via priority=10 killer
        victim_holder: list[Any] = [WeakSub()]

        def killer(_evt: AppEvent, payload: Any = None) -> str:
            victim_holder.clear()
            gc.collect()
            return "killed"

        bus2 = EventBus()
        bus2.subscribe(TickPriceEvent, killer, priority=10)
        bus2.subscribe(TickPriceEvent, victim_holder[0].handle, priority=0)
        res = await bus2.publish(TickPriceEvent(symbol="EURUSD"))
        assert "killed" in res and None in res

        victim_holder2: list[Any] = [WeakSub()]

        def killer2(_evt: AppEvent, payload: Any = None) -> str:
            victim_holder2.clear()
            gc.collect()
            return "killed"

        bus3 = EventBus()
        bus3.subscribe(TickPriceEvent, killer2, priority=10)
        bus3.subscribe(TickPriceEvent, victim_holder2[0].handle, priority=0)
        wf_res = await bus3.publish_waterfall(TickPriceEvent(symbol="EURUSD"), initial_payload=1)
        assert wf_res == "killed"

        def noop_killer(_evt: AppEvent) -> None:
            victim_holder3.clear()
            gc.collect()
            return None

        victim_holder3: list[Any] = [WeakSub()]
        bus4 = EventBus()
        bus4.subscribe(TickPriceEvent, noop_killer, priority=10)
        bus4.subscribe(TickPriceEvent, victim_holder3[0].handle, priority=0)
        assert await bus4.publish_bail(TickPriceEvent(symbol="EURUSD")) is None

        # Sync returning awaitable + raising handlers across publish/waterfall/bail
        def sync_awaitable(_evt: AppEvent, payload: Any = None) -> Any:
            async def _inner() -> str:
                return "awaited"

            return _inner()

        async def async_one_arg(_evt: AppEvent) -> str:
            return "one"

        def boom(_evt: AppEvent, _payload: Any = None) -> None:
            raise RuntimeError("handler boom")

        def sync_one(_evt: AppEvent) -> str:
            return "sync_one"

        bus5 = EventBus()
        bus5.subscribe(TickPriceEvent, sync_awaitable, priority=3)
        bus5.subscribe(TickPriceEvent, async_one_arg, priority=2)
        bus5.subscribe(TickPriceEvent, sync_one, priority=2)
        bus5.subscribe(TickPriceEvent, boom, priority=1)
        pub_res = await bus5.publish(TickPriceEvent(symbol="EURUSD"))
        assert "awaited" in pub_res and isinstance(pub_res[-1], RuntimeError)
        assert await bus5.publish_waterfall(TickPriceEvent(symbol="EURUSD")) in ("one", "sync_one")
        assert await bus5.publish_bail(TickPriceEvent(symbol="EURUSD")) == "awaited"

        bus6 = EventBus()
        bus6.subscribe(TickPriceEvent, boom, priority=1)
        assert await bus6.publish_bail(TickPriceEvent(symbol="EURUSD")) is None

    async def test_nowait_threadsafe_buffered_worker_and_proxies(self) -> None:
        bus = EventBus()
        # > 256 pending tasks cleanup in publish_nowait
        for _ in range(260):
            t = bus.publish_nowait(TickPriceEvent(symbol="X"))
            assert t is not None
        await asyncio.sleep(0)

        def fail_sync(_e: AppEvent) -> None:
            raise RuntimeError("nowait fail")

        bus.subscribe(TickPriceEvent, fail_sync)
        t_ok = bus.publish_nowait(TickPriceEvent(symbol="X"))
        assert t_ok is not None
        await t_ok

        # Cancelled task path in _handle_done
        async def slow(_e: AppEvent) -> None:
            await asyncio.sleep(5)

        bus.subscribe(BarClosedEvent, slow)
        t_cancel = bus.publish_nowait(BarClosedEvent(symbol="X"))
        assert t_cancel is not None
        t_cancel.cancel()
        await asyncio.sleep(0)

        # publish_nowait and publish_threadsafe without running loop
        no_loop_res: list[Any] = []

        def run_in_thread() -> None:
            no_loop_res.append(bus.publish_nowait(TickPriceEvent(symbol="T")))
            no_loop_res.append(bus.publish_threadsafe(TickPriceEvent(symbol="T")))

        th = threading.Thread(target=run_in_thread)
        th.start()
        th.join()
        assert no_loop_res == [None, None]

        # publish_threadsafe with active loop
        loop = asyncio.get_running_loop()
        fut_holder: list[Any] = []
        th2 = threading.Thread(
            target=lambda: fut_holder.append(bus.publish_threadsafe(TickPriceEvent(symbol="T"), loop))
        )
        th2.start()
        th2.join()
        await asyncio.wrap_future(fut_holder[0])

        # publish_buffered edge cases: QueueEmpty and QueueFull defensive paths + invalid mode
        class RacyQueue(asyncio.Queue):
            def __init__(self, raise_empty: bool = False, raise_full: bool = False) -> None:
                super().__init__(maxsize=1)
                self._raise_empty = raise_empty
                self._raise_full = raise_full
                self._full_once = raise_empty

            def full(self) -> bool:
                if self._full_once:
                    self._full_once = False
                    return True
                return super().full()

            def get_nowait(self) -> Any:
                if self._raise_empty:
                    raise asyncio.QueueEmpty()
                return super().get_nowait()

            def put_nowait(self, item: Any) -> None:
                if self._raise_full:
                    raise asyncio.QueueFull()
                super().put_nowait(item)

        bus._queues["race_empty"] = RacyQueue(raise_empty=True, raise_full=False)
        assert await bus.publish_buffered(TickPriceEvent(symbol="E"), queue_name="race_empty") is True

        bus._queues["race_full"] = RacyQueue(raise_empty=False, raise_full=True)
        assert await bus.publish_buffered(TickPriceEvent(symbol="F"), queue_name="race_full") is False

        with pytest.raises(ValueError):
            await bus.publish_buffered(TickPriceEvent(symbol="Bad"), backpressure_mode="invalid")

        # publish_nowait task failing (non-AppEvent triggers TypeError inside publish)
        bad_nowait: Any = "not-event"
        t_fail = bus.publish_nowait(bad_nowait)
        assert t_fail is not None
        await asyncio.sleep(0)

        # start_queue_worker + duplicate call + worker error + clean stop + cancel mid-publish + clear
        w1 = bus.start_queue_worker("wq")
        w2 = bus.start_queue_worker("wq")
        assert w1 is w2
        q = bus.get_or_create_queue("wq")
        q.put_nowait("not-an-app-event")
        await asyncio.sleep(0.02)

        def stop_running(_e: AppEvent) -> None:
            bus_stop._running = False

        bus_stop = EventBus()
        bus_stop.subscribe(TickPriceEvent, stop_running)
        w_stop = bus_stop.start_queue_worker("stopq")
        await bus_stop.publish_buffered(TickPriceEvent(symbol="STOP"), queue_name="stopq")
        await w_stop
        bus_stop.stop_workers()  # worker already done

        started_slow = asyncio.Event()

        async def blocking_handler(_e: AppEvent) -> None:
            started_slow.set()
            await asyncio.sleep(5)

        bus_cancel = EventBus()
        bus_cancel.subscribe(BarClosedEvent, blocking_handler)
        w_cancel = bus_cancel.start_queue_worker("cancelq")
        await bus_cancel.publish_buffered(BarClosedEvent(symbol="C"), queue_name="cancelq")
        await started_slow.wait()
        bus_cancel.stop_workers()
        with pytest.raises(asyncio.CancelledError):
            await w_cancel

        done_task = asyncio.create_task(asyncio.sleep(0))
        await done_task
        bus._pending_tasks.add(done_task)
        bus.subscribe(BarClosedEvent, slow)
        bus.publish_nowait(BarClosedEvent(symbol="P"))
        bus.clear()
        await asyncio.sleep(0)

        # Default bus proxies + ServicePredicate error
        EventBus._default_instance = None
        assert get_event_bus() is EventBus.get_default_bus()
        seen: list[str] = []

        def sub_fn(evt: TickPriceEvent) -> None:
            seen.append(evt.symbol)

        EventBus.subscribe_default(TickPriceEvent, sub_fn)
        await EventBus.publish_default(TickPriceEvent(symbol="DEF"))
        assert seen == ["DEF"]
        assert EventBus.unsubscribe_default(TickPriceEvent, sub_fn) is True
        reset_event_bus()

        ServicePredicate.reset()
        ServicePredicate.register("broken", lambda: (_ for _ in ()).throw(RuntimeError("svc err")))
        assert ServicePredicate.check("broken") is False
        ServicePredicate.reset()


class TestWorktreeFullCoverage:
    def _init_git_repo(self, repo: Path) -> None:
        repo.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True, capture_output=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True, capture_output=True)
        (repo / "tracked.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "tracked.py"], cwd=str(repo), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    def test_non_git_and_validation(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        wt_default = SubagentWorktree(base_dir=tmp_path, use_git=False, auto_cleanup=False)
        assert wt_default.subagent_id.startswith("sub_")
        assert wt_default.get_diff() == ""
        assert wt_default.land_changes()["status"] == "no_changes"
        wt_default.cleanup()

        with wt_default as ws:
            assert wt_default.setup() == ws
            assert wt_default.get_diff() == ""
            assert wt_default.land_changes()["status"] == "no_changes"
            (ws / "subdir").mkdir()
            (ws / "hello.txt").write_text("hi", encoding="utf-8")
            assert "hello.txt" in wt_default.get_diff()
            saved = wt_default.land_changes()
            assert saved["status"] == "patch_saved"
        assert wt_default.worktree_dir.exists()

        monkeypatch.setattr(Path, "rglob", lambda _s, _p: (_ for _ in ()).throw(OSError("walk fail")))
        assert wt_default.get_diff() == ""
        monkeypatch.undo()

        monkeypatch.setattr(Path, "is_relative_to", lambda _s, _o: False)
        with pytest.raises(ValueError):
            SubagentWorktree(subagent_id="bad_escape", base_dir=tmp_path)
        monkeypatch.undo()

        monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("no git")))
        wt_no_git = SubagentWorktree(subagent_id="fallback_exc", base_dir=tmp_path, use_git=True)
        assert wt_no_git._is_in_git_repo() is False
        wt_no_git.setup()
        assert wt_no_git._is_git_worktree is False

    def test_git_worktree_lifecycle_and_landing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        repo = tmp_path / "repo"
        self._init_git_repo(repo)

        wt = SubagentWorktree(subagent_id="worker1", base_dir=repo, use_git=True, auto_cleanup=True)
        with wt as wdir:
            assert wt._is_git_worktree is True
            assert wt.get_diff() == ""
            assert wt.land_changes()["status"] == "no_changes"

            # Non-python file only + apply=False
            (wdir / "notes.txt").write_text("note\n", encoding="utf-8")
            (wdir / "tracked.py").write_text("x = 2\n", encoding="utf-8")
            assert "Untracked files created:" in wt.get_diff()
            saved = wt.land_changes(apply=False)
            assert saved["status"] == "patch_saved"

            # Syntax error -> py_compile fails
            (wdir / "tracked.py").write_text("def broken(:\n", encoding="utf-8")
            failed_compile = wt.land_changes(require_clean_checks=True)
            assert failed_compile["status"] == "check_failed"
            assert "py_compile failed" in failed_compile["check_output"]

            # Lint error -> ruff check fails (F821 undefined name)
            (wdir / "tracked.py").write_text("y = undefined_symbol\n", encoding="utf-8")
            failed_ruff = wt.land_changes(require_clean_checks=True)
            assert failed_ruff["status"] == "check_failed"
            assert "ruff check failed" in failed_ruff["check_output"]

            # Custom check runner failure
            (wdir / "tracked.py").write_text("x = 2\n", encoding="utf-8")
            failed_custom = wt.land_changes(check_runner=lambda _p, _f: (False, "custom fail"))
            assert failed_custom["status"] == "check_failed"

            # Conflict on git apply --check
            (repo / "tracked.py").write_text("x = 999\n", encoding="utf-8")
            conflict_dry = wt.land_changes(require_clean_checks=False)
            assert conflict_dry["status"] == "apply_conflict"

            # Restore base file and trigger conflict on actual git apply (dry passes, apply fails)
            (repo / "tracked.py").write_text("x = 1\n", encoding="utf-8")
            real_run = subprocess.run

            def _git_subcmd(cmd: list[str]) -> list[str]:
                if not cmd or cmd[0] != "git":
                    return cmd
                idx = 1
                while idx + 1 < len(cmd) and cmd[idx] == "-c":
                    idx += 2
                return cmd[idx:]

            def fail_real_apply(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
                if _git_subcmd(cmd) == ["apply", "-"]:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="apply failed")
                return real_run(cmd, *args, **kwargs)

            monkeypatch.setattr(subprocess, "run", fail_real_apply)
            conflict_apply = wt.land_changes(require_clean_checks=False)
            assert conflict_apply["status"] == "apply_conflict"
            monkeypatch.undo()

            # Check non-py only _run_targeted_checks
            assert wt._run_targeted_checks(["notes.txt"]) == (True, "")

        # Clean apply on a fresh worktree (after triggering apply failure with clean dry-run)
        wt_clean = SubagentWorktree(subagent_id="clean_apply", base_dir=repo, use_git=True, auto_cleanup=True)
        with wt_clean as wclean:
            (wclean / "tracked.py").write_text("x = 2\n", encoding="utf-8")
            real_run = subprocess.run

            def fail_git_apply_only(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
                if _git_subcmd(cmd) == ["apply", "-"]:
                    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="apply failed")
                return real_run(cmd, *args, **kwargs)

            monkeypatch.setattr(subprocess, "run", fail_git_apply_only)
            assert wt_clean.land_changes(require_clean_checks=False)["status"] == "apply_conflict"
            monkeypatch.undo()

            applied = wt_clean.land_changes(require_clean_checks=True)
            assert applied["status"] == "applied"
            assert (repo / "tracked.py").read_text(encoding="utf-8") == "x = 2\n"

        # git worktree add raising exception falls back to directory workspace
        real_run_wt = subprocess.run

        def raise_on_add(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
            if _git_subcmd(cmd)[:2] == ["worktree", "add"]:
                raise OSError("worktree add err")
            return real_run_wt(cmd, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", raise_on_add)
        wt_add_exc = SubagentWorktree(subagent_id="add_exc", base_dir=repo, use_git=True)
        wt_add_exc.setup()
        assert wt_add_exc._is_git_worktree is False
        wt_add_exc.cleanup()
        monkeypatch.undo()

        # Duplicate branch causes git worktree add failure -> fallback dir copy
        wt_dup = SubagentWorktree(subagent_id="dup", base_dir=repo, use_git=True)
        wt_dup.setup()
        wt_dup2 = SubagentWorktree(subagent_id="dup", base_dir=repo, use_git=True)
        wt_dup2.worktree_dir = repo / ".worktrees" / "subagent-dup-copy"
        wt_dup2.setup()
        assert wt_dup2._is_git_worktree is False
        wt_dup.cleanup()
        wt_dup2.cleanup()

        # Error branches in get_diff, land_changes empty diff, cleanup
        wt_err = SubagentWorktree(subagent_id="errcase", base_dir=repo, use_git=True)
        wt_err.setup()
        real_run = subprocess.run

        def raise_on_diff(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
            if _git_subcmd(cmd)[:1] == ["diff"]:
                raise OSError("diff err")
            return real_run(cmd, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", raise_on_diff)
        assert wt_err.get_diff() == ""
        monkeypatch.undo()

        # Empty git diff text (e.g. git diff returns failure)
        (wt_err.worktree_dir / "tracked.py").write_text("x = 9\n", encoding="utf-8")

        def empty_diff_proc(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
            if _git_subcmd(cmd) == ["diff", "HEAD", "--no-color"]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="err")
            return real_run(cmd, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", empty_diff_proc)
        assert wt_err.land_changes()["status"] == "no_changes"
        monkeypatch.undo()

        # Cleanup exceptions (subprocess raises, rmtree raises)
        import shutil

        def raise_on_remove(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
            if _git_subcmd(cmd)[:1] == ["worktree"]:
                raise OSError("remove err")
            return real_run(cmd, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", raise_on_remove)
        monkeypatch.setattr(shutil, "rmtree", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("rmtree err")))
        wt_err.cleanup()
        monkeypatch.undo()
        wt_err._is_git_worktree = True
        wt_err._created = True
        wt_err.cleanup()
