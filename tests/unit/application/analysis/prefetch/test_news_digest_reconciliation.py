"""Comprehensive unit tests for NewsDigest surgical JSON-patch reconciliation and anchor grounding."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.prefetch.news_digest import NewsDigestProcessor
from monika.application.analysis.prefetch.news_digest.reconciliation import (
    PatchApplicationResult,
    apply_surgical_digest_patches,
    build_numbered_editable_digest,
    extract_json_payload,
    find_section_line_range,
    format_currency_signal_anchor,
    normalize_with_span_map,
    protected_line_indices,
    replace_normalized_span,
    select_unresolved_contradictions,
)
from tests.conftest import create_mock_async_session

_SAMPLE_DIGEST = """```digest_metadata
{
  "generated_at": "2026-12-04T17:20:55Z",
  "items_analyzed": 46
}
```

### CURRENCY SIGNAL SUMMARY (Structured, Impact-Weighted)
| Currency | Dominant Signal | Confidence | Weighted Score | Key Driver |
|----------|----------------|------------|-----------------|------------|
| EUR | MIXED/NEUTRAL | LOW | -1 | ECB speaker mixed |
| USD | BULLISH | HIGH | +6 | Fed hawkish |

### MACRO OVERVIEW
**[MACRO REGIME]**
Global markets are risk-off on hawkish Fed expectations and sticky core inflation.

### CURRENCY-SPECIFIC NUANCES
### EUR Nuances
1. **Current Bias**: Bearish. Euro faces downside pressure from weak manufacturing data.
2. **Key Nuances**: Services remain mixed across core economies. ECB speakers remain split on pace.

### USD Nuances
1. **Current Bias**: Bullish backed by rising real yields. Dollar demand remains firm into payrolls.

[PRICED-IN SUMMARY]
Dominant narrative: Hawkish Fed repricing dominates global FX flows.
New trade priced-in risk: HIGH
[END PRICED-IN SUMMARY]"""


def test_reconciliation_helpers_and_span_replacer_edge_cases() -> None:
    lines = _SAMPLE_DIGEST.splitlines()
    prot = protected_line_indices(lines)
    assert 0 in prot and 5 in prot and 7 not in prot

    norm, idx_map = normalize_with_span_map("  **Hello**   world!  ")
    assert norm == "hello world!"
    assert idx_map[0] == 4

    assert replace_normalized_span("abc", "", "xyz") is None
    assert replace_normalized_span("a ** b", "**", "-") is None
    assert replace_normalized_span("**short** line", "short ", "xyz") is None
    assert replace_normalized_span("exact text here", "exact text", "new text") == "new text here"
    # Strips bold wrappers around matched span while keeping trailing sentence intact
    replaced = replace_normalized_span(
        "1. **Current Bias**: Bearish. Euro faces downside pressure. Extra tail sentence.",
        "1. Current Bias: Bearish. Euro faces downside pressure.",
        "1. **Current Bias**: Neutral. Euro faces mixed pressure.",
    )
    assert replaced is not None
    assert "Extra tail sentence." in replaced
    assert "Neutral." in replaced
    # Exact fast-path preserves outer wrappers; normalized path strips adjacent bold markers
    assert (
        replace_normalized_span("**bold sentence inside** keep me", "bold sentence inside", "updated")
        == "**updated** keep me"
    )
    assert (
        replace_normalized_span("**bold  sentence inside** keep me", "bold sentence inside", "updated")
        == "updated keep me"
    )
    # Duplicate exact or normalized match on same line fails closed
    assert replace_normalized_span("repeated phrase and repeated phrase", "repeated phrase", "one") is None
    assert replace_normalized_span("repeated  phrase and repeated phrase", "repeated phrase", "one") is None
    assert replace_normalized_span("alpha beta gamma", "completely absent phrase", "x") is None

    assert extract_json_payload("no braces") is None
    assert extract_json_payload("```json\n[1, 2, 3]\n```") is None
    assert extract_json_payload('```json\n{bad json}\n```\n{"ok": 1}') == {"ok": 1}

    assert find_section_line_range(lines, "") == (0, len(lines))
    assert find_section_line_range(lines, "EUR Nuance")[0] < find_section_line_range(lines, "USD Nuances")[0]
    assert find_section_line_range(lines, "NONEXISTENT_SECTION_XYZ") == (0, len(lines))

    full_num = build_numbered_editable_digest(_SAMPLE_DIGEST)
    assert "[PROTECTED METADATA BLOCK OMITTED — DO NOT EDIT]" in full_num
    assert '"items_analyzed"' not in full_num
    scoped_num = build_numbered_editable_digest(_SAMPLE_DIGEST, section_hints=("EUR Nuances",))
    assert "EUR Nuances" in scoped_num and "USD Nuances" not in scoped_num
    fallback_num = build_numbered_editable_digest(_SAMPLE_DIGEST, section_hints=("NO_SUCH_SEC",))
    assert "USD Nuances" in fallback_num
    assert "Quantitative Signal Anchor: | EUR |" in format_currency_signal_anchor("EUR", _SAMPLE_DIGEST)
    assert format_currency_signal_anchor("CAD", _SAMPLE_DIGEST) == ""


def test_apply_surgical_digest_patches_all_tiers_and_security_guards() -> None:
    lines = _SAMPLE_DIGEST.splitlines()
    eur_idx = next(i for i, ln in enumerate(lines) if "Euro faces downside pressure" in ln)
    usd_idx = next(i for i, ln in enumerate(lines) if "Dollar demand remains firm" in ln)
    priced_idx = next(i for i, ln in enumerate(lines) if "New trade priced-in risk: HIGH" in ln)

    # Empty / non-str / empty edits / non-dict / empty-or-noop
    assert apply_surgical_digest_patches(_SAMPLE_DIGEST, None).reason == "empty_or_non_string"
    assert apply_surgical_digest_patches(_SAMPLE_DIGEST, '{"ok": 1}').reconciled_text is None
    assert apply_surgical_digest_patches(_SAMPLE_DIGEST, '{"edits": []}').reason == "json_patch_empty_edits"
    assert apply_surgical_digest_patches(
        _SAMPLE_DIGEST,
        json.dumps({"edits": ["bad", {"find": "x", "replace": ""}, {"find": "same", "replace": "same"}]}),
    ).reason.startswith("json_patch_zero_applied")

    # Protected line rejection + ungrounded number sanitization + line-shift immunity + off-by-1 + multiline
    payload = json.dumps(
        {
            "edits": [
                {"line_id": "L002", "find": '"items_analyzed": 46', "replace": '"items_analyzed": 99'},
                {
                    "contradiction_index": 1,
                    "line_id": f"L{eur_idx + 2}",  # off by +1 + inserts newline + ungrounded 98765
                    "section": "EUR Nuances",
                    "find": "1. Current Bias: Bearish. Euro faces downside pressure",
                    "replace": "1. **Current Bias**: Mixed/Neutral near 98765.\n   (Aligned with signal table.)",
                },
                {
                    "contradiction_index": 2,
                    "line_id": usd_idx + 1,  # integer line_id unaffected by edit[1]'s newline!
                    "replace": "1. **Current Bias**: Bullish backed by rising real yields and sticky inflation. Dollar demand stays firm.",
                },
                {
                    "contradiction_index": 3,
                    "section": "PRICED-IN SUMMARY",
                    "find": "New trade priced-in risk: HIGH",
                    "replace": "New trade priced-in risk: MEDIUM",
                },
                {
                    "find": "Services remain mixed across core economies. ECB speakers remain split on pace.",
                    "replace": "Services remain mixed across core economies.\nECB speakers remain split on pace.",
                },
            ],
            "summary": "Resolved EUR, USD, and priced-in alignment.",
        }
    )
    res = apply_surgical_digest_patches(_SAMPLE_DIGEST, f"```json\n{payload}\n```", material_count=3)
    assert res.reconciled_text is not None
    assert res.applied_count == 4
    assert '"items_analyzed": 46' in res.reconciled_text
    assert "[UNVERIFIED_NUM]" in res.reconciled_text and "98765" not in res.reconciled_text
    assert "New trade priced-in risk: MEDIUM" in res.reconciled_text
    assert "[RECONCILED: 4 material contradictions resolved" in res.reconciled_text

    # Full-line similarity fallback when line_id matches >=0.80 and find_str spans >=0.75 of line
    sim_payload = json.dumps(
        {
            "edits": [
                {
                    "line_id": f"L{usd_idx + 1}",
                    "find": "1. **Current Bias**: Bullish backed by rising real yields. Dollar demand remain firm into payrolls!",
                    "replace": "1. **Current Bias**: Neutral pending payrolls data. Dollar demand remains balanced into payrolls.",
                }
            ]
        }
    )
    res_sim = apply_surgical_digest_patches(_SAMPLE_DIGEST, sim_payload)
    assert res_sim.reconciled_text is not None and "balanced into payrolls" in res_sim.reconciled_text

    # Tier 2 fallback from section_hint to document-wide when section doesn't contain target
    doc_wide_payload = json.dumps(
        {
            "edits": [
                {
                    "line_id": True,  # bool ignored -> falls through to Tier 2
                    "section": "EUR Nuances",
                    "find": "New trade priced-in risk: HIGH",
                    "replace": "New trade priced-in risk: LOW",
                }
            ]
        }
    )
    res_dw = apply_surgical_digest_patches(_SAMPLE_DIGEST, doc_wide_payload)
    assert res_dw.reconciled_text is not None and "New trade priced-in risk: LOW" in res_dw.reconciled_text

    # Ambiguous match in Tier 2 fails closed
    dup_doc = "### A\nRepeated statement across sections.\n### B\nRepeated statement across sections.\n"
    res_amb = apply_surgical_digest_patches(
        dup_doc,
        json.dumps(
            {
                "edits": [
                    {
                        "line_id": "invalid",
                        "find": "Repeated statement across sections.",
                        "replace": "Updated statement across sections.",
                    }
                ]
            }
        ),
    )
    assert res_amb.reconciled_text is None and "ambiguous_match" in res_amb.reason

    # Unmatched multiline, boundary line_id probes, Tier 1->Tier 2 fallthrough, short shrink rejection, valid multiline
    assert (
        apply_surgical_digest_patches(
            _SAMPLE_DIGEST,
            json.dumps(
                {
                    "edits": [
                        {"line_id": f"L{priced_idx}", "replace": "Too short"},  # line_id hits blank line
                        {"line_id": "L7", "find": "Missing near protected block"},  # empty replace rejected earlier
                        {"line_id": "L7", "find": "Missing near protected", "replace": "Replacement text"},
                        {
                            "line_id": f"L{len(lines)}",
                            "find": "Missing at bottom edge line",
                            "replace": "Replacement text at bottom",
                        },
                        {
                            "line_id": "bad",
                            "section": "PRICED-IN SUMMARY",
                            "find": "New trade priced-in risk: HIGH",
                            "replace": "risk: M",  # Tier 2 single hit rejected for <0.35x length shrink
                        },
                        {
                            "find": "First nonexistent line\nSecond nonexistent line",
                            "replace": "Replacement text\nLine 2",
                        },
                        {"line_id": "L999", "find": "Absent sentence over twelve chars", "replace": "Replacement"},
                    ]
                }
            ),
        ).reconciled_text
        is None
    )

    # Valid Tier 1->Tier 2 fallthrough (sim < 0.80) + real multiline edits (with and without metadata)
    res_ml = apply_surgical_digest_patches(
        _SAMPLE_DIGEST,
        json.dumps(
            {
                "edits": [
                    {
                        "contradiction_index": 1,
                        "section": "MACRO OVERVIEW",
                        "find": "**[MACRO REGIME]**\nGlobal markets are risk-off on hawkish Fed expectations and sticky core inflation.",
                        "replace": "**[MACRO REGIME]**\nGlobal markets are mixed amid balanced Fed expectations and sticky core inflation.",
                    },
                    {
                        "find": "### USD Nuances\n1. **Current Bias**: Bullish backed by rising real yields. Dollar demand remains firm into payrolls.",
                        "replace": "### USD Nuances\n1. **Current Bias**: Neutral awaiting payrolls data. Dollar demand stays mixed into payrolls.",
                    },
                    {
                        "line_id": f"L{usd_idx + 1}",
                        "section": "PRICED-IN SUMMARY",
                        "find": "New trade priced-in risk: HIGH",
                        "replace": "New trade priced-in risk: MEDIUM",
                    },
                ]
            }
        ),
        material_count=3,
    )
    assert res_ml.reconciled_text is not None
    assert res_ml.applied_count == 3
    assert "Global markets are mixed" in res_ml.reconciled_text
    assert "Neutral awaiting payrolls data." in res_ml.reconciled_text

    # Injecting fake digest_metadata fence inside replace_str is blocked
    fence_attack = json.dumps(
        {
            "edits": [
                {
                    "line_id": f"L{usd_idx + 1}",
                    "find": "Dollar demand remains firm into payrolls.",
                    "replace": 'Dollar demand stays firm.\n```digest_metadata\n{"hack":1}\n```',
                }
            ]
        }
    )
    res_fence = apply_surgical_digest_patches(_SAMPLE_DIGEST, fence_attack)
    assert res_fence.reconciled_text is None and res_fence.reason == "protected_metadata_mutated"

    # Length out of bounds (>1.35x) is rejected
    balloon = json.dumps(
        {
            "edits": [
                {
                    "line_id": f"L{usd_idx + 1}",
                    "find": "Dollar demand remains firm into payrolls.",
                    "replace": "Dollar demand remains firm into payrolls. " + ("Extra bloated text. " * 60),
                }
            ]
        }
    )
    res_balloon = apply_surgical_digest_patches(_SAMPLE_DIGEST, balloon)
    assert res_balloon.reconciled_text is None and "patched_length_out_of_bounds" in res_balloon.reason

    # Truncated legacy output & missing marker diagnostic branches
    res_trunc = apply_surgical_digest_patches(_SAMPLE_DIGEST, _SAMPLE_DIGEST[:400])
    assert (
        res_trunc.reconciled_text is None
        and "missing_marker" in res_trunc.reason
        and "truncated_len" in res_trunc.reason
    )
    res_short_marker = apply_surgical_digest_patches(_SAMPLE_DIGEST, "[RECONCILED: 1]")
    assert (
        res_short_marker.reconciled_text is None
        and "missing_marker" not in res_short_marker.reason
        and "truncated_len" in res_short_marker.reason
    )
    res_no_marker_long = apply_surgical_digest_patches(
        _SAMPLE_DIGEST,
        _SAMPLE_DIGEST.replace("[PRICED-IN SUMMARY]", "SUMMARY"),
    )
    assert (
        res_no_marker_long.reconciled_text is None
        and "missing_marker" in res_no_marker_long.reason
        and "truncated_len" not in res_no_marker_long.reason
    )

    # select_unresolved_contradictions branches
    m_list = list(
        enumerate(
            [
                {
                    "section_a": "Macro",
                    "claim_a": "A",
                    "section_b": "EUR Nuances",
                    "claim_b": "B",
                    "severity": "material",
                },
                {
                    "section_a": "Macro",
                    "claim_a": "C",
                    "section_b": "USD Nuances",
                    "claim_b": "D",
                    "severity": "material",
                },
            ],
            1,
        )
    )
    assert (
        len(
            select_unresolved_contradictions(
                m_list, PatchApplicationResult(None, None, 0, 1, (), (), True, False, "", "")
            )
        )
        == 2
    )
    assert (
        len(
            select_unresolved_contradictions(
                m_list, PatchApplicationResult("b", "r", 1, 1, (1,), (), True, False, "", "")
            )
        )
        == 1
    )
    assert (
        select_unresolved_contradictions(
            m_list, PatchApplicationResult("b", "r", 1, 1, (), ("EUR Nuances",), True, False, "", "")
        )[0][1]["section_b"]
        == "USD Nuances"
    )


@pytest.mark.asyncio
async def test_reconcile_digest_attempt2_retry_partial_and_currency_anchor() -> None:
    processor = NewsDigestProcessor({})
    lines = _SAMPLE_DIGEST.splitlines()
    eur_idx = next(i for i, ln in enumerate(lines) if "Euro faces downside pressure" in ln)
    usd_idx = next(i for i, ln in enumerate(lines) if "Dollar demand remains firm" in ln)
    contradictions = [
        {
            "section_a": "CURRENCY SIGNAL SUMMARY",
            "claim_a": "EUR MIXED",
            "section_b": "EUR Nuances",
            "claim_b": "EUR Bearish",
            "severity": "material",
        },
        {
            "section_a": "MACRO OVERVIEW",
            "claim_a": "USD strong",
            "section_b": "USD Nuances",
            "claim_b": "USD weak",
            "severity": "material",
        },
    ]

    # 1. Attempt 1 resolves 1/2 -> Attempt 2 targeted retry resolves 2/2 cleanly!
    processor._macro_synth.generate = AsyncMock(
        side_effect=[
            json.dumps(
                {
                    "edits": [
                        {
                            "contradiction_index": 1,
                            "line_id": f"L{eur_idx + 1}",
                            "section": "EUR Nuances",
                            "find": "Euro faces downside pressure",
                            "replace": "Euro shows mixed near-term pressure",
                        }
                    ],
                    "summary": "Fixed EUR first.",
                }
            ),
            json.dumps(
                {
                    "edits": [
                        {
                            "contradiction_index": 2,
                            "line_id": f"L{usd_idx + 1}",
                            "section": "USD Nuances",
                            "find": "Dollar demand remains firm into payrolls.",
                            "replace": "Dollar demand remains supported into payrolls.",
                        }
                    ],
                    "summary": "Resolved both EUR and USD.",
                }
            ),
        ]
    )
    out_two_pass = await processor._reconcile_digest_contradictions(_SAMPLE_DIGEST, contradictions)
    assert out_two_pass is not None
    assert "Euro shows mixed near-term pressure" in out_two_pass
    assert "Dollar demand remains supported into payrolls." in out_two_pass
    assert "[RECONCILED: 2 material contradictions resolved — Resolved both EUR and USD.]" in out_two_pass

    # 2. Attempt 1 resolves 1/2, Attempt 2 fails -> keeps valid edit + passive note for remaining contradiction ONLY
    processor._macro_synth.generate = AsyncMock(
        side_effect=[
            json.dumps(
                {
                    "edits": [
                        {
                            "contradiction_index": 1,
                            "line_id": f"L{eur_idx + 1}",
                            "section": "EUR Nuances",
                            "find": "Euro faces downside pressure",
                            "replace": "Euro shows mixed near-term pressure",
                        }
                    ]
                }
            ),
            json.dumps({"edits": [{"line_id": "L999", "find": "Missing line over twelve", "replace": "Nope"}]}),
        ]
    )
    out_partial = await processor._reconcile_digest_contradictions(_SAMPLE_DIGEST, contradictions)
    assert out_partial is not None
    assert "[RECONCILED: 1/2 material contradictions resolved]" in out_partial
    assert "USD weak" in out_partial and "EUR Bearish" not in out_partial

    # 3. Attempt 1 zero applied with JSON payload -> Attempt 2 recovers from 0!
    processor._macro_synth.generate = AsyncMock(
        side_effect=[
            json.dumps({"edits": []}),
            json.dumps(
                {
                    "edits": [
                        {
                            "contradiction_index": 1,
                            "line_id": f"L{eur_idx + 1}",
                            "section": "EUR Nuances",
                            "find": "Euro faces downside pressure",
                            "replace": "Euro faces neutral pressure",
                        },
                        {
                            "contradiction_index": 2,
                            "line_id": f"L{usd_idx + 1}",
                            "section": "USD Nuances",
                            "find": "Dollar demand remains firm into payrolls.",
                            "replace": "Dollar demand stays firm into payrolls.",
                        },
                    ]
                }
            ),
        ]
    )
    out_rec = await processor._reconcile_digest_contradictions(_SAMPLE_DIGEST, contradictions)
    assert out_rec is not None and "Euro faces neutral pressure" in out_rec

    # 4. Attempt 1 & Attempt 2 both 0 applied -> None
    processor._macro_synth.generate = AsyncMock(return_value=json.dumps({"edits": []}))
    assert await processor._reconcile_digest_contradictions(_SAMPLE_DIGEST, contradictions) is None

    # 5. Quantitative Signal Anchor injected into fetch_currency_digest prompt
    prompts_seen: list[str] = []

    async def _capture_gen(prompt: str, **_kw):
        prompts_seen.append(prompt)
        return "1. **Current Bias**: Mixed/Neutral supported by balanced catalysts across Eurozone."

    processor._macro_synth.generate = AsyncMock(side_effect=_capture_gen)
    processor._digest_generator.generate = AsyncMock(side_effect=_capture_gen)
    processor._verifier.classify_json = AsyncMock(return_value={"has_contradictions": False, "contradictions": []})
    mock_session = create_mock_async_session()
    mock_result = SimpleNamespace(scalar_one_or_none=lambda: None, scalars=lambda: SimpleNamespace(all=lambda: []))
    mock_session.execute = AsyncMock(return_value=mock_result)

    # Invoke create_news_digest with mocked macro_port to verify Quantitative Signal Anchor presence
    from datetime import datetime, timezone
    from monika.domain.ports import macro_data_port
    from monika.domain.ports.macro_data_port import register_macro_data_port_factory

    now_utc = datetime.now(timezone.utc)
    eur_item = {
        "id": 99,
        "source": "rss",
        "title": "ECB holds policy steady",
        "summary": "Mixed data",
        "impact": "HIGH",
        "currency_tags": "EUR",
        "sentiment": "BULLISH_EUR",
        "fetched_at": now_utc,
        "published_at": now_utc,
    }

    class _AnchorPort:
        async def get_latest_news_digest_row(self, since=None, end_time=None):
            return None

        async def get_news_items_window(self, **_kw):
            return [eur_item]

        async def get_latest_vix(self):
            return None

        async def get_latest_dxy(self, limit=5):
            return []

        async def get_fedwatch_probabilities(self, limit=5, as_of=None):
            return []

        async def count_news_items_by_impact(self, **_kw):
            return 0

        async def count_high_breaking_news_by_currency(self, **_kw):
            return {"USD": 1, "EUR": 1, "GBP": 1, "JPY": 1, "AUD": 1, "XAU": 1, "XTI": 1, "BTC": 1}

        async def get_recent_breaking_news_items(self, **_kw):
            return []

        async def get_economic_calendar(self, **_kw):
            return []

        async def get_latest_fundamental_brief(self, as_of=None):
            return None

        async def get_latest_breaking_news_item(self):
            return None

        async def save_news_digest(self, _p):
            return None

        async def delete_old_news_digests(self, _c):
            return None

    prev_factory = macro_data_port._MACRO_DATA_PORT_FACTORY
    register_macro_data_port_factory(lambda _s: _AnchorPort())
    try:
        await processor.create_news_digest(mock_session)
        eur_prompts = [p for p in prompts_seen if 'currency="EUR"' in p]
        assert eur_prompts and "Quantitative Signal Anchor: | EUR |" in eur_prompts[0]
    finally:
        register_macro_data_port_factory(prev_factory)
