# ==============================================================================
# File: tests/analysis/test_news_digest_boundary_negation.py
# Description: Unit tests for negation-aware HIGH/MEDIUM contradiction reconciliation.
# ==============================================================================

import pytest
from unittest.mock import AsyncMock, MagicMock
from monika.application.analysis.prefetch.news_digest.processor import NewsDigestProcessor
from monika.infrastructure.database.models import NewsItem


@pytest.mark.asyncio
async def test_high_medium_boundary_negation_prevents_false_upgrade():
    """Verify that a reason citing absence of tier-1 data ('without fresh central bank policy shocks or tier-1 data release')

    does NOT falsely upgrade a MEDIUM news item to HIGH.
    """
    processor = NewsDigestProcessor(settings={})
    mock_session = AsyncMock()

    item1 = NewsItem(
        id=101,
        title="U.S. Treasury Yields Fall But Direction for Long-End Remains Unclear",
        impact="MEDIUM",
    )
    dummy2 = NewsItem(id=102, title="Dummy item 2", impact="MEDIUM")
    dummy3 = NewsItem(id=103, title="Dummy item 3", impact="MEDIUM")
    items = [item1, dummy2, dummy3]

    mock_llm_response = [
        {
            "index": 1,
            "target_impact": "MEDIUM",
            "reason": "Analytical bond market commentary without fresh central bank policy shocks or tier-1 data release.",
        },
        {"index": 2, "target_impact": "MEDIUM", "reason": "Routine news"},
        {"index": 3, "target_impact": "HIGH", "reason": "Major event"},
    ]
    processor._classification_verifier = MagicMock()
    processor._classification_verifier.classify_json = AsyncMock(return_value=mock_llm_response)

    await processor._verify_high_medium_boundary(mock_session, news_items=items)

    # The impact must remain MEDIUM, NOT upgraded to HIGH
    assert item1.impact == "MEDIUM"


@pytest.mark.asyncio
async def test_high_medium_boundary_positive_trigger_upgrades_to_high():
    """Verify that a reason genuinely citing a tier-1 data release upgrades a MEDIUM item to HIGH."""
    processor = NewsDigestProcessor(settings={})
    mock_session = AsyncMock()

    item1 = NewsItem(
        id=102,
        title="US CPI Jumps 0.6% in Massive Inflation Surge",
        impact="MEDIUM",
    )
    dummy2 = NewsItem(id=103, title="Dummy item 2", impact="MEDIUM")
    dummy3 = NewsItem(id=104, title="Dummy item 3", impact="MEDIUM")
    items = [item1, dummy2, dummy3]

    mock_llm_response = [
        {
            "index": 1,
            "target_impact": "MEDIUM",
            "reason": "Major tier-1 data release with unexpected CPI shock moving bond yields.",
        },
        {"index": 2, "target_impact": "MEDIUM", "reason": "Routine news"},
        {"index": 3, "target_impact": "HIGH", "reason": "Major event"},
    ]
    processor._classification_verifier = MagicMock()
    processor._classification_verifier.classify_json = AsyncMock(return_value=mock_llm_response)

    await processor._verify_high_medium_boundary(mock_session, news_items=items)

    assert item1.impact == "HIGH"


@pytest.mark.asyncio
async def test_high_medium_boundary_downgrades_high_with_routine_commentary():
    """Verify that a HIGH item with routine commentary reason is downgraded to MEDIUM."""
    processor = NewsDigestProcessor(settings={})
    mock_session = AsyncMock()

    item1 = NewsItem(
        id=103,
        title="Morning Coffee Commentary on FX",
        impact="HIGH",
    )
    dummy2 = NewsItem(id=104, title="Dummy item 2", impact="MEDIUM")
    dummy3 = NewsItem(id=105, title="Dummy item 3", impact="HIGH")
    items = [item1, dummy2, dummy3]

    mock_llm_response = [
        {
            "index": 1,
            "target_impact": "HIGH",
            "reason": "Routine commentary only without new catalyst or price driver.",
        },
        {"index": 2, "target_impact": "MEDIUM", "reason": "Routine news"},
        {"index": 3, "target_impact": "HIGH", "reason": "Major event"},
    ]
    processor._classification_verifier = MagicMock()
    processor._classification_verifier.classify_json = AsyncMock(return_value=mock_llm_response)

    await processor._verify_high_medium_boundary(mock_session, news_items=items)

    assert item1.impact == "MEDIUM"
