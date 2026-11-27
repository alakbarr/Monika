"""
Monika Enterprise Statistical & Econometric Calculators Package.

Exposes quantitative engines for volatility forecasting (GARCH), regime classification
(HMM), tail-risk modeling (EVT, Copula), time-series forecasting (TimesFM),
and confluence verification.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from monika.application.analysis.calculators.confluence_calculator import (
        calculate_confluence as calculate_confluence,
        calculate_priced_in_subscores as calculate_priced_in_subscores,
    )
    from monika.application.analysis.calculators.copula_tail_risk import (
        clayton_copula_cdf as clayton_copula_cdf,
        evaluate_joint_tail_risk as evaluate_joint_tail_risk,
        fit_clayton_copula as fit_clayton_copula,
        fit_copula_from_tau as fit_copula_from_tau,
        gumbel_copula_cdf as gumbel_copula_cdf,
    )
    from monika.application.analysis.calculators.evt_tail_calculator import (
        TailRiskProfile as TailRiskProfile,
        fit_evt_peaks_over_threshold as fit_evt_peaks_over_threshold,
        fit_gpd_tail as fit_gpd_tail,
    )
    from monika.application.analysis.calculators.garch_volatility import (
        GarchForecastResult as GarchForecastResult,
        GarchVolatilityEngine as GarchVolatilityEngine,
    )
    from monika.application.analysis.calculators.timesfm_alpha import (
        TimesFMAlphaCalculator as TimesFMAlphaCalculator,
    )
    from monika.application.backtest.statistical_tests import (
        ResidualValidationResult as ResidualValidationResult,
        TimesFMResidualValidator as TimesFMResidualValidator,
        combinatorial_purged_splits as combinatorial_purged_splits,
        deflated_sharpe_ratio as deflated_sharpe_ratio,
        probability_of_backtest_overfitting as probability_of_backtest_overfitting,
    )


def __getattr__(name: str) -> Any:
    if name in ("calculate_confluence", "calculate_priced_in_subscores"):
        from monika.application.analysis.calculators import confluence_calculator as mod

        return getattr(mod, name)
    if name in (
        "clayton_copula_cdf",
        "evaluate_joint_tail_risk",
        "fit_clayton_copula",
        "fit_copula_from_tau",
        "gumbel_copula_cdf",
    ):
        from monika.application.analysis.calculators import copula_tail_risk as mod

        return getattr(mod, name)
    if name in ("TailRiskProfile", "fit_evt_peaks_over_threshold", "fit_gpd_tail"):
        from monika.application.analysis.calculators import evt_tail_calculator as mod

        return getattr(mod, name)
    if name in ("GarchForecastResult", "GarchVolatilityEngine"):
        from monika.application.analysis.calculators import garch_volatility as mod

        return getattr(mod, name)
    if name == "TimesFMAlphaCalculator":
        from monika.application.analysis.calculators.timesfm_alpha import TimesFMAlphaCalculator

        return TimesFMAlphaCalculator
    if name in (
        "ResidualValidationResult",
        "TimesFMResidualValidator",
        "combinatorial_purged_splits",
        "deflated_sharpe_ratio",
        "probability_of_backtest_overfitting",
    ):
        from monika.application.backtest import statistical_tests as mod

        return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "calculate_confluence",
    "calculate_priced_in_subscores",
    "GarchVolatilityEngine",
    "GarchForecastResult",
    "TailRiskProfile",
    "fit_evt_peaks_over_threshold",
    "fit_gpd_tail",
    "fit_clayton_copula",
    "fit_copula_from_tau",
    "evaluate_joint_tail_risk",
    "clayton_copula_cdf",
    "gumbel_copula_cdf",
    "TimesFMAlphaCalculator",
    "TimesFMResidualValidator",
    "ResidualValidationResult",
    "deflated_sharpe_ratio",
    "probability_of_backtest_overfitting",
    "combinatorial_purged_splits",
]
