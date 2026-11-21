"""Compositional per-asset analysis pipeline replacing deep mixin inheritance."""

from typing import Any, Dict, Optional

from monika.application.analysis.stages.per_asset.evaluation_context import AssetEvaluationContext


class PerAssetPipeline:
    """Compositional coordinator delegating stage-2 steps to focused services."""

    def __init__(self, runner: Any) -> None:
        self._runner = runner

    def create_context(self, session: Any, symbol: str) -> AssetEvaluationContext:
        """Create a fresh typed evaluation context for a symbol cycle."""
        return AssetEvaluationContext(
            symbol=symbol,
            session=session,
            settings=getattr(self._runner, "settings", {}) or {},
        )

    async def run_one(self, session: Any, symbol: str, **kwargs: Any) -> Dict[str, Any]:
        """Run single-asset evaluation via the runner's composed services."""
        return await self._runner.run_one(session, symbol, **kwargs)

    async def run_all(self, session: Any, **kwargs: Any) -> Dict[str, Any]:
        """Run full universe batch evaluation via the runner's batch orchestrator."""
        return await self._runner.run_all(session, **kwargs)
