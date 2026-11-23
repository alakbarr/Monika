import pytest
from unittest.mock import AsyncMock, MagicMock
from monika.application.analysis.subagent.adhoc_manager import AdHocSubagentManager, AdHocInvestigationVerdict


@pytest.mark.asyncio
async def test_adhoc_manager_verdict_caching():
    mgr = AdHocSubagentManager()
    # Cache a verdict directly
    verdict = AdHocInvestigationVerdict(
        investigation_id="test_inv_1",
        symbol="XAUUSD",
        topic="CPI Volatility Spike",
        anomaly_detected=True,
        confidence=0.85,
        recommendation="reduce_risk",
        findings="Massive spread expansion detected post-CPI.",
    )
    mgr._verdicts["XAUUSD"] = verdict

    cached = mgr.get_latest_verdict("XAUUSD", max_age_seconds=600)
    assert cached is not None
    assert cached.anomaly_detected is True
    assert cached.recommendation == "reduce_risk"
