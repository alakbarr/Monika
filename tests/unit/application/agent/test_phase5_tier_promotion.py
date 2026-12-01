"""Phase 5 tests: deterministic provider-agnostic hybrid & multi-symbol tier promotion."""

from __future__ import annotations

import pytest

from monika.application.agent.chat.coordinator import ChatAgent


@pytest.mark.asyncio
async def test_deterministic_hybrid_and_multi_symbol_tier_promotion() -> None:
    """Hybrid coding+trading and multi-symbol queries promote deterministically without calling LLM classifier."""
    agent = ChatAgent(settings={"paper_trading": {"enabled": True}}, user_id="u_tier", is_admin=True)
    agent._client_intent = None
    agent._client_lite = None

    # Hybrid coding + market -> complex
    assert (
        await agent._classify_query_complexity("Cek risk_gate.py dan bandingkan dengan harga XAUUSD sekarang")
        == "complex"
    )

    # Multi-symbol -> medium (plain) or complex (analytical comparison)
    assert await agent._classify_query_complexity("cek harga US500 dan US100") == "medium"
    assert await agent._classify_query_complexity("bandingkan prospek US500 dan US100 hari ini") == "complex"

    # Analytical single-symbol query -> never downgraded to 'simple' (medium or complex)
    assert await agent._classify_query_complexity("prediksi XAUUSD hari ini") in ("medium", "complex")

    # Simple status/greeting still stays simple
    assert await agent._classify_query_complexity("halo") == "simple"
    assert await agent._classify_query_complexity("status akun") == "simple"
