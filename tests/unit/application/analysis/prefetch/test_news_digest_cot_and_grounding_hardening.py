from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.prefetch.digest_slice_generator import DigestSliceGenerator
from monika.application.analysis.prefetch.news_digest import (
    _detect_digest_section_defect,
    _has_cot_or_prompt_leakage,
)
from monika.application.analysis.prefetch.news_digest.generation_helpers import _NewsDigestGenerationHelpersComponent
from monika.application.analysis.prefetch.news_digest.processor import NewsDigestProcessor


def test_cot_and_section_defect_detectors_zero_false_positives() -> None:
    assert _detect_digest_section_defect(None) == "empty_output"
    assert _detect_digest_section_defect("Too short macro", kind="macro") == "too_short (15<50)"
    assert (
        _detect_digest_section_defect("(Macro generation skipped due to error - placeholder text long)", kind="macro")
        == "error_placeholder"
    )

    # CoT / prompt echoes caught
    assert _has_cot_or_prompt_leakage("Thinking Process:\n\n1. **Understand the Goal**: synthesize") is not None
    assert _has_cot_or_prompt_leakage("**Strict Grounding Rules Check** passed") is not None
    assert _has_cot_or_prompt_leakage("Let me now write the actual response.") is not None
    assert _has_cot_or_prompt_leakage("Section 1 should cover USD inflation.") is not None
    assert _has_cot_or_prompt_leakage("The user wants me to summarize EUR news.") is not None

    # Excessive ungrounded numbers / tokens rejected
    assert (
        _detect_digest_section_defect(
            "USD moved [UNVERIFIED_NUM] [UNVERIFIED_NUM] [UNVERIFIED_NUM] [UNVERIFIED_NUM] today.",
            kind="currency",
            ungrounded_count=4,
        )
        is not None
    )

    # Normal analytical prose must NEVER false-positive
    clean_samples = [
        (
            "macro",
            "Traders are thinking about a slower Fed cutting path after payrolls cooled while ECB maintained steady guidance across bond markets.",
        ),
        (
            "currency",
            "The analysis shows USD remained resilient despite softer yields as positioning stayed defensive ahead of CPI.",
        ),
        (
            "priced_in",
            "[PRICED-IN SUMMARY]\nDominant narrative: Central bank pause.\nFully priced in: Hold | Weak PMIs\nNot yet priced in: CPI surprise\nNew trade priced-in risk: MEDIUM",
        ),
    ]
    for kind, sample in clean_samples:
        assert _has_cot_or_prompt_leakage(sample) is None
        assert _detect_digest_section_defect(sample, kind=kind) is None


def test_consistency_gate_state_covers_full_digest_and_flags_red_flags() -> None:
    long_macro = "USD macro paragraph. " * 400
    long_digest = (
        '```digest_metadata\n{"meta": 123}\n```\n\n'
        f"### MACRO OVERVIEW\n{long_macro}\n\n"
        "### BTC Nuances\n**[BTC]** Bitcoin saw [UNVERIFIED_NUM] resistance.\n\n"
        "[PRICED-IN SUMMARY]\nRisk: HIGH"
    )
    compact, flags = _NewsDigestGenerationHelpersComponent._build_consistency_gate_state(long_digest, max_chars=2500)
    assert "digest_metadata" not in compact
    assert "BTC" in compact
    assert "PRICED-IN SUMMARY" in compact
    assert "unverified_num_present" in flags
    assert len(compact) <= 2500

    _, leak_flags = _NewsDigestGenerationHelpersComponent._build_consistency_gate_state(
        "Thinking Process:\n1. secret CoT leaked"
    )
    assert any(f.startswith("cot_or_prompt_leakage") for f in leak_flags)


@pytest.mark.asyncio
async def test_consistency_gate_skips_decision_model_when_red_flags_present() -> None:
    class _Host(_NewsDigestGenerationHelpersComponent):
        def __init__(self) -> None:
            self.settings = {"news_classification": {"digest_decision_gate_enabled": True}}
            self._verifier = MagicMock(
                supports_native_decisions=True,
                classify_json=AsyncMock(
                    return_value={"has_contradictions": True, "contradictions": [{"severity": "material"}]}
                ),
            )

    host = _Host()
    res = await host._check_digest_internal_consistency("BTC fell to [UNVERIFIED_NUM] with strong bullish bias.")
    decision_calls = [c for c in host._verifier.classify_json.await_args_list if "decision_questions" in c.kwargs]
    assert len(decision_calls) == 0
    assert host._verifier.classify_json.await_count == 1
    assert "schema" in host._verifier.classify_json.await_args.kwargs
    assert res is not None and res["has_contradictions"] is True

    # Decision Model gate clean fast-path (_noul_probs) + empty-dict fallback + disabled gate
    clean_host = _Host()
    clean_host._verifier.classify_json = AsyncMock(
        return_value={"_noul_probs": {"has_contradictions": 0.1}, "contradiction_severity": "none"}
    )
    assert await clean_host._check_digest_internal_consistency("Clean macro text without red flags.") == {
        "has_contradictions": False,
        "contradictions": [],
    }
    clean_host._verifier.classify_json = AsyncMock(
        side_effect=[{}, {"has_contradictions": False, "contradictions": []}]
    )
    assert await clean_host._check_digest_internal_consistency("Another clean macro text.") == {
        "has_contradictions": False,
        "contradictions": [],
    }
    clean_host.settings = {"news_classification": {"digest_decision_gate_enabled": False}}
    clean_host._verifier.classify_json = AsyncMock(return_value={"has_contradictions": False, "contradictions": []})
    await clean_host._check_digest_internal_consistency("Clean text with gate off.")
    assert "decision_questions" not in clean_host._verifier.classify_json.await_args.kwargs


@pytest.mark.asyncio
async def test_news_digest_rejects_cot_and_removes_pink_elephant_numbers() -> None:
    captured_prompts: list[str] = []

    async def _macro_gen(prompt: str, system: str = "", **_kw: object) -> str:
        captured_prompts.append(system + "\n" + prompt)
        return "Thinking Process:\n\n1. **Understand the Goal**: fabricate $80,000"

    async def _currency_gen(prompt: str, system: str = "", **_kw: object) -> str:
        captured_prompts.append(system + "\n" + prompt)
        return "Thinking Process:\n1. BTC faces resistance at $80,000 and $78,800."

    class _DigestHost(NewsDigestProcessor):
        def __init__(self) -> None:
            self.settings = {}
            self._macro_synth = SimpleNamespace(generate=AsyncMock(side_effect=_macro_gen))
            self._digest_generator = SimpleNamespace(generate=AsyncMock(side_effect=_currency_gen))
            self._verifier = SimpleNamespace(
                supports_native_decisions=False,
                classify_json=AsyncMock(return_value={"has_contradictions": False, "contradictions": []}),
            )

        async def _cleanup_old_digests(self, _session: object) -> None:
            return None

        async def _should_use_cache(self, _session: object, cache_hours: float = 3.0) -> tuple[bool, None]:
            return False, None

        async def _compute_coverage_gaps(self, _session: object, _digest: str) -> str:
            return ""

        async def _build_structured_metadata(
            self, session: object, all_sig: object, metadata_dict: object = None
        ) -> str:
            return '```digest_metadata\n{"ok": true}\n```'

        async def _build_5day_macro_context(self, _session: object, _now: object) -> str:
            return "5d macro context baseline."

    host = _DigestHost()
    now = datetime.now(timezone.utc)
    btc_row = {
        "id": 1,
        "title": "Bitcoin trades sideways ahead of central bank minutes",
        "summary": "Digital assets consolidated cleanly on ETF inflows without specific target ranges.",
        "content": "Digital assets consolidated cleanly.",
        "currency_tags": "BTC",
        "sentiment": "neutral",
        "impact": "HIGH",
        "impact_reason": "ETF flow stability",
        "source": "Reuters",
        "published_at": now - timedelta(minutes=15),
        "fetched_at": now,
        "url": "https://example.com/btc",
        "news_type": "macro",
        "surprise_magnitude": "none",
        "theme": "CRYPTO_FLOW",
        "saturation_score": 1,
    }
    fake_macro = SimpleNamespace(
        get_news_items_window=AsyncMock(side_effect=[[btc_row], []]),
        get_latest_vix=AsyncMock(return_value={"close": 18.5}),
        get_latest_dxy=AsyncMock(return_value=[{"close": 104.0}, {"close": 103.5}]),
        get_fedwatch_probabilities=AsyncMock(return_value=[]),
        get_latest_news_digest_row=AsyncMock(return_value=None),
        save_news_digest=AsyncMock(),
    )
    fake_data = SimpleNamespace(
        get_latest_tick=AsyncMock(return_value=None),
        get_ohlcv_bars=AsyncMock(return_value=[]),
    )

    with (
        patch(
            "monika.application.analysis.prefetch.news_digest.generation.get_macro_data_port", return_value=fake_macro
        ),
        patch(
            "monika.application.analysis.prefetch.news_digest.generation.get_analysis_data_port", return_value=fake_data
        ),
    ):
        digest = await host.create_news_digest(None, hours_back=24)

    assert digest is not None
    joined_prompts = "\n".join(captured_prompts)
    assert "$80,000" not in joined_prompts
    assert "$78,800" not in joined_prompts
    assert "Thinking Process" not in digest
    assert "[PRICED-IN SUMMARY]" not in digest

    # Also test post-sanitization >=4 ungrounded numbers fallback on BOTH macro overview & currency digest
    async def _macro_ungrounded(_p: str, system: str = "", **_kw: object) -> str:
        return "Macro liquidity watched $81,000, $82,000, $83,000, and $84,000 levels smoothly today."

    async def _currency_ungrounded(_p: str, system: str = "", **_kw: object) -> str:
        return "BTC traded quietly near $81,000, $82,000, $83,000, and $84,000 across global exchanges."

    host._macro_synth = SimpleNamespace(generate=AsyncMock(side_effect=_macro_ungrounded))
    host._digest_generator = SimpleNamespace(generate=AsyncMock(side_effect=_currency_ungrounded))
    fake_macro2 = SimpleNamespace(
        get_news_items_window=AsyncMock(side_effect=[[btc_row], []]),
        get_latest_vix=AsyncMock(return_value={"close": 18.5}),
        get_latest_dxy=AsyncMock(return_value=[{"close": 104.0}, {"close": 103.5}]),
        get_fedwatch_probabilities=AsyncMock(return_value=[]),
        get_latest_news_digest_row=AsyncMock(return_value=None),
        save_news_digest=AsyncMock(),
    )
    with (
        patch(
            "monika.application.analysis.prefetch.news_digest.generation.get_macro_data_port", return_value=fake_macro2
        ),
        patch(
            "monika.application.analysis.prefetch.news_digest.generation.get_analysis_data_port", return_value=fake_data
        ),
    ):
        digest2 = await host.create_news_digest(None, hours_back=24)
    assert digest2 is not None
    assert "[UNVERIFIED_NUM]" not in digest2


@pytest.mark.asyncio
async def test_digest_slice_generator_bounds_concurrency_and_blocks_cot() -> None:
    gen = DigestSliceGenerator(settings={})
    in_flight = 0
    max_in_flight = 0

    async def _bounded_gen(prompt: str, **_kw: object) -> str:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        await asyncio.sleep(0.02)
        in_flight -= 1
        if "USD" in prompt:
            return "Thinking Process:\n\n1. **Understand the Goal**: USD leaked"
        if "GBP" in prompt:
            return "GBP traded steady on quiet bond yields matching $91,000 levels smoothly."
        return "EUR held gains with 4 ungrounded numbers $91,000 $92,000 $93,000 $94,000 today."

    gen._macro_synth = SimpleNamespace(generate=AsyncMock(side_effect=_bounded_gen))
    gen._digest_generator = SimpleNamespace(generate=AsyncMock(side_effect=_bounded_gen))

    now = datetime.now(timezone.utc)
    items = [
        {
            "id": i,
            "title": f"{cur} headline #{i} drives market movement",
            "summary": "Calm policy commentary.",
            "content": "Calm policy commentary.",
            "currency_tags": cur,
            "impact_reason": "rate guidance",
            "sentiment": f"BULLISH_{cur}",
            "impact": "HIGH",
            "source": "Reuters",
            "url": f"https://example.com/{i}",
            "published_at": now - timedelta(minutes=10),
            "fetched_at": now,
            "category": "MACRO",
            "news_type": "macro",
            "surprise_magnitude": "none",
            "theme": "POLICY",
            "saturation_score": 1,
        }
        for i, cur in enumerate(["USD", "EUR", "GBP", "XAU"], start=1)
    ]
    fake_macro = SimpleNamespace(
        get_news_items_window=AsyncMock(return_value=items),
        get_news_items_between=AsyncMock(return_value=items),
        save_news_digest_slice=AsyncMock(side_effect=lambda payload: {"id": 99, **payload}),
        get_news_digest_slices=AsyncMock(
            return_value=[
                {
                    "id": 99,
                    "period_start": now - timedelta(hours=2),
                    "period_end": now,
                    "trigger": "scheduled",
                    "items_processed": 4,
                    "breaking_count": 0,
                    "high_count": 4,
                    "currency_sections": '{"USD": "USD held firm on yields."}',
                    "metadata_json": '{"weighted_scores": {"USD": 4}, "theme_counts": {"POLICY": 2}}',
                    "macro_summary": None,
                }
            ]
        ),
        get_latest_vix=AsyncMock(return_value={"close": 16.0}),
        get_latest_dxy=AsyncMock(return_value=[{"close": 104.0}, {"close": 103.5}]),
        count_high_impact_news_since=AsyncMock(return_value=1),
        save_news_digest=AsyncMock(),
    )

    with patch(
        "monika.application.analysis.prefetch.digest_slice_generator.get_macro_data_port", return_value=fake_macro
    ):
        sl = await gen.generate_slice(MagicMock(), now - timedelta(hours=2), now)
        assert max_in_flight <= 2
        assert "Thinking Process" not in sl.currency_sections
        import json

        slice_map = json.loads(sl.currency_sections)
        assert "[UNVERIFIED_NUM]" in slice_map["GBP"]
        assert "[UNVERIFIED_NUM]" not in slice_map["EUR"]
        assert "[UNVERIFIED_NUM]" not in slice_map["USD"]

        # Assemble 12h with CoT leakage in macro overview -> deterministic fallback
        gen._macro_synth = SimpleNamespace(
            generate=AsyncMock(return_value="Thinking Process:\n\n1. **Understand the Goal**: macro")
        )
        assembled = await gen.assemble_12h_digest(MagicMock(), hours_back=12)
    assert assembled is not None
    assert "Thinking Process" not in assembled
    assert "Deterministic Macro Summary" in assembled

    # Assemble 12h with >=4 ungrounded numbers in macro overview -> sanitized & deterministic slice fallback
    gen._macro_synth = SimpleNamespace(
        generate=AsyncMock(
            return_value="Macro liquidity tracked levels near $81,000, $82,000, $83,000, and $84,000 comfortably today."
        )
    )
    with patch(
        "monika.application.analysis.prefetch.digest_slice_generator.get_macro_data_port", return_value=fake_macro
    ):
        assembled2 = await gen.assemble_12h_digest(MagicMock(), hours_back=12)
    assert assembled2 is not None
    assert "Deterministic Macro Summary" in assembled2

    # Assemble 12h with <4 ungrounded numbers in macro overview -> sanitized and kept cleanly
    gen._macro_synth = SimpleNamespace(
        generate=AsyncMock(
            return_value="Global macro liquidity monitored near $91,000 smoothly across major asset sessions today."
        )
    )
    with patch(
        "monika.application.analysis.prefetch.digest_slice_generator.get_macro_data_port", return_value=fake_macro
    ):
        assembled3 = await gen.assemble_12h_digest(MagicMock(), hours_back=12)
    assert assembled3 is not None
    assert "[UNVERIFIED_NUM]" in assembled3

    # Assemble 12h with macro port absent (None) handles 423->435 cleanly
    stub_sl = SimpleNamespace(
        id=2,
        items_processed=1,
        breaking_count=0,
        high_count=0,
        trigger="on_demand",
        metadata_json=None,
        macro_summary="Clean deterministic summary",
        currency_sections=None,
        period_start=now - timedelta(hours=2),
        period_end=now,
    )
    with (
        patch("monika.application.analysis.prefetch.digest_slice_generator.get_macro_data_port", return_value=None),
        patch.object(gen, "generate_slice", AsyncMock(return_value=stub_sl)),
    ):
        assembled_none = await gen.assemble_12h_digest(MagicMock(), hours_back=12)
    assert assembled_none is not None
