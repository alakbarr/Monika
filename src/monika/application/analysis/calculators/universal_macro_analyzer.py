# ==============================================================================
# File: analysis/calculators/universal_macro_analyzer.py
# ==============================================================================

"""
Universal Macroeconomic Decomposition & G10 Relative Divergence Engine (Async).
Performs granular component attribution, separates transitory noise from sticky persistent inflation,
analyzes labor market surveys and net payroll revisions, and synthesizes cross-report macroeconomic chains.
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.primitives import clock
from monika.infrastructure.database.models import (
    EconomicReportDecomposition,
    InterestRate,
    MacroLiquidityCreditMetric,
    TreasuryYield,
)

logger = logging.getLogger("TradingAgent.UniversalMacroAnalyzer")


class _DefaultMacroRouter:
    """Default no-op router adapter that can be mocked or replaced."""

    def __init__(self, session: Any = None):
        self.session = session

    async def ensure_report_available(self, **kwargs: Any) -> None:
        pass


class UniversalMacroAnalyzer:
    """Institutional macro analysis desk calculator."""

    def __init__(self, session: AsyncSession, router: Optional[Any] = None):
        self.session = session
        self.router = router if router is not None else _DefaultMacroRouter(session)

    async def decompose_report(
        self,
        report_type: str = "CPI",
        period: Optional[str] = None,
        country: str = "US",
        currency: str = "USD",
    ) -> Dict[str, Any]:
        """
        Decomposes macroeconomic releases into sub-components.
        Answers: What drove the surprise? Is it structural or transitory noise?
        """
        rtype = report_type.upper()
        rep_period = period or clock.now().strftime("%Y-%m")

        # JIT ensure available if router configured
        if self.router is not None:
            await self.router.ensure_report_available(
                report_type=rtype, period=rep_period, country=country, currency=currency
            )

        stmt = (
            select(EconomicReportDecomposition)
            .where(
                EconomicReportDecomposition.report_type == rtype,
                EconomicReportDecomposition.country == country,
                EconomicReportDecomposition.period == rep_period,
            )
            .order_by(EconomicReportDecomposition.id.asc())
        )
        records = (await self.session.execute(stmt)).scalars().all()

        if not records:
            return {
                "report_type": rtype,
                "period": rep_period,
                "status": "not_found",
                "message": f"No decomposition records available for {rtype} ({rep_period})",
            }

        headline_item = next((r for r in records if r.category == "headline"), records[0])
        core_item = next((r for r in records if r.category == "core" and "Headline" not in r.component_name), None)

        top_upside_drivers: List[Dict[str, Any]] = []
        top_downside_drivers: List[Dict[str, Any]] = []
        sticky_components: List[Dict[str, Any]] = []
        transitory_noise_components: List[Dict[str, Any]] = []

        total_noise_bps = 0.0
        total_sticky_bps = 0.0

        for r in records:
            if r.category == "headline":
                continue
            item = {
                "name": r.component_name,
                "category": r.category,
                "actual": r.value_actual,
                "forecast": r.value_forecast,
                "mom_change": r.mom_change,
                "contribution_bps": r.contribution_bps or 0.0,
                "is_noise": r.is_noise,
            }
            if (r.mom_change or 0.0) >= 0:
                top_upside_drivers.append(item)
            else:
                top_downside_drivers.append(item)

            if r.is_noise or r.category == "transitory":
                transitory_noise_components.append(item)
                total_noise_bps += abs(r.contribution_bps or 0.0)
            elif r.category in ("sticky", "core"):
                sticky_components.append(item)
                total_sticky_bps += abs(r.contribution_bps or 0.0)

        # Sort drivers by absolute contribution
        top_upside_drivers.sort(key=lambda x: abs(x["contribution_bps"]), reverse=True)
        top_downside_drivers.sort(key=lambda x: abs(x["contribution_bps"]), reverse=True)

        # Quantitative verdict: Is the headline surprise structural or transitory noise?
        is_structural = (total_sticky_bps > total_noise_bps) if (total_sticky_bps > 0 or total_noise_bps > 0) else False
        if total_noise_bps == 0.0 and total_sticky_bps == 0.0:
            verdict = "DATA_INSUFFICIENT"
            verdict_explanation = "Insufficient granular subcomponent contribution data to classify shock regime."
        elif total_noise_bps > total_sticky_bps * 1.5:
            verdict = "TRANSITORY_NOISE_ONLY"
            verdict_explanation = (
                f"Surprise primarily driven by volatile seasonal items ({', '.join([c['name'] for c in transitory_noise_components])}). "
                "Core persistent components remain stable or disinflating. Unlikely to alter central bank policy trajectory."
            )
        elif total_sticky_bps >= total_noise_bps:
            verdict = "STRUCTURAL_PERSISTENT_SHIFT"
            verdict_explanation = (
                f"Surprise driven by persistent sticky services and shelter ({', '.join([c['name'] for c in sticky_components[:2]])}). "
                "Represents genuine underlying pressure likely to anchor higher-for-longer monetary stance."
            )
        else:
            verdict = "MIXED_IMPACT"
            verdict_explanation = (
                "Balanced contribution between sticky core and volatile components. Monitor next revision."
            )

        return {
            "report_type": rtype,
            "country": country,
            "period": rep_period,
            "headline": {
                "actual": headline_item.value_actual,
                "forecast": headline_item.value_forecast,
                "previous": headline_item.value_previous,
                "mom": headline_item.mom_change,
                "yoy": headline_item.yoy_change,
            },
            "core": {
                "actual": core_item.value_actual if core_item else None,
                "forecast": core_item.value_forecast if core_item else None,
                "mom": core_item.mom_change if core_item else None,
                "yoy": core_item.yoy_change if core_item else None,
            }
            if core_item
            else None,
            "top_upside_drivers": top_upside_drivers[:3],
            "top_downside_drivers": top_downside_drivers[:3],
            "transitory_noise_attribution": {
                "noise_components": transitory_noise_components,
                "total_noise_bps": round(total_noise_bps, 1),
            },
            "sticky_core_attribution": {
                "sticky_components": sticky_components,
                "total_sticky_bps": round(total_sticky_bps, 1),
            },
            "institutional_verdict": {
                "classification": verdict,
                "is_structural_shift": is_structural,
                "rationale": verdict_explanation,
            },
        }

    async def decompose_labor_market(self, period: Optional[str] = None) -> Dict[str, Any]:
        """
        Decomposes US labor market reports (NFP, revisions, wages, household divergence).
        """
        rep_period = period or clock.now().strftime("%Y-%m")
        if self.router is not None:
            await self.router.ensure_report_available(report_type="NFP", period=rep_period)

        stmt = select(EconomicReportDecomposition).where(
            EconomicReportDecomposition.report_type == "NFP",
            EconomicReportDecomposition.period == rep_period,
        )
        records = (await self.session.execute(stmt)).scalars().all()

        nfp_data: Dict[str, float] = {}
        for r in records:
            if r.value_actual is not None:
                nfp_data[r.component_name] = float(r.value_actual)

        required_keys = ("Total Nonfarm Payroll", "Private Payrolls")
        if not records or not all(k in nfp_data for k in required_keys):
            return {
                "period": rep_period,
                "status": "data_unavailable",
                "fail_closed": True,
                "message": f"No NFP decomposition records available in DB for {rep_period}",
            }

        total_nfp = nfp_data["Total Nonfarm Payroll"]
        private = nfp_data["Private Payrolls"]
        gov = nfp_data.get("Government Payrolls", total_nfp - private)
        revisions_2m = nfp_data.get("2-Month Net Payroll Revision", 0.0)
        ahe = nfp_data.get("Average Hourly Earnings (MoM)")
        unrate = nfp_data.get("U-3 Unemployment Rate")

        real_underlying_headline = total_nfp + revisions_2m

        quality = (
            "HIGH_QUALITY" if private / max(total_nfp, 1.0) >= 0.8 and revisions_2m >= 0 else "LOW_QUALITY_DISTORTED"
        )

        return {
            "period": rep_period,
            "total_nonfarm_payroll": total_nfp,
            "private_payrolls": private,
            "government_payrolls": gov,
            "private_share_pct": round((private / max(total_nfp, 1.0)) * 100.0, 1),
            "net_2month_revisions": revisions_2m,
            "underlying_effective_payroll": real_underlying_headline,
            "wage_growth_mom": ahe,
            "unemployment_rate": unrate,
            "labor_quality_verdict": {
                "status": quality,
                "headline_vs_revision_drag": f"Headline announced +{total_nfp:,.0f}k, but net 2-month revision subtracted {abs(revisions_2m):,.0f}k, leaving real effective gain of +{real_underlying_headline:,.0f}k.",
                "wage_inflation_pressure": (
                    "UNKNOWN"
                    if ahe is None
                    else ("ELEVATED" if ahe >= 0.4 else ("BENIGN" if ahe <= 0.2 else "MODERATE"))
                ),
            },
        }

    async def analyze_cross_report_synthesis(self, currency: str = "USD", lookback_days: int = 30) -> Dict[str, Any]:
        """
        Synthesizes the complete macroeconomic pipeline:
        ISM Prices Paid -> PPI -> CPI -> Core PCE -> Wage Growth -> Fed Reaction & DXY.
        """
        cpi = await self.decompose_report("CPI")
        nfp = await self.decompose_labor_market()

        if cpi.get("status") == "not_found" and nfp.get("status") == "data_unavailable":
            return {
                "currency": currency,
                "status": "data_unavailable",
                "fail_closed": True,
                "message": "Both CPI and NFP decomposition records unavailable in DB.",
            }

        cpi_verdict = cpi.get("institutional_verdict", {}).get("classification", "DATA_INSUFFICIENT")
        wage_pressure = nfp.get("labor_quality_verdict", {}).get("wage_inflation_pressure", "UNKNOWN")

        # Determine macro regime chain
        if "STRUCTURAL" in cpi_verdict and wage_pressure == "ELEVATED":
            macro_bias = "HAWKISH_EXPANSION"
            fx_impact = "STRONG_USD_BULLISH"
            bond_impact = "YIELDS_HIGHER_BEAR_STEEPENER"
            playbook = "Long USD against EUR/JPY. Short gold on rate spikes. Favor cash/carry trades."
        elif "TRANSITORY" in cpi_verdict or wage_pressure == "BENIGN":
            macro_bias = "DISINFLATIONARY_SOFT_LANDING"
            fx_impact = "MILD_USD_PRESSURE_RISK_ON"
            bond_impact = "YIELDS_LOWER_BULL_STEEPENER"
            playbook = "Long EUR/USD and AUD/USD on rate cut expectations. Buy equity and risk dip."
        else:
            macro_bias = "DATA_DEPENDENT_STAGNATION"
            fx_impact = "RANGE_BOUND_DXY"
            bond_impact = "SIDEWAYS_CONSOLIDATION"
            playbook = "Trade range boundaries on major pairs. Keep position sizing conservative."

        return {
            "currency": currency,
            "pipeline_flow": f"CPI={cpi_verdict} -> LaborWagePressure={wage_pressure} -> Regime={macro_bias}",
            "macro_regime_classification": macro_bias,
            "projected_market_impact": {
                "fx_dollar_index": fx_impact,
                "sovereign_bond_yields": bond_impact,
                "institutional_playbook": playbook,
            },
            "cpi_summary": cpi.get("institutional_verdict", {}),
            "labor_summary": nfp.get("labor_quality_verdict", {}),
        }

    async def analyze_g10_macro_divergence(self, pair: str = "EURUSD") -> Dict[str, Any]:
        """
        Evaluates relative macro divergence between base and quote currency.
        Currencies trade on relative differentials (growth, inflation, interest rate trajectory).
        """
        pair_clean = pair.replace("/", "").upper()
        base = pair_clean[:3]
        quote = pair_clean[3:]

        # Strictly DB-backed G10 metrics (zero hardcoded rates/GDP/inflation)
        g10_metrics: Dict[str, Dict[str, float]] = {}

        # Dynamic GDP query from MacroLiquidityCreditMetric (primary) with TreasuryYield fallback
        def _derive_gdp_yoy_pct(
            series_obs: List[Tuple[Optional[datetime], Optional[float], Optional[str]]],
        ) -> Optional[float]:
            clean_obs: List[Tuple[Optional[datetime], float, str]] = []
            for dt, raw_val, raw_unit in series_obs:
                if raw_val is None:
                    continue
                try:
                    v = float(raw_val)
                except ValueError, TypeError:
                    continue
                u = str(raw_unit or "").strip().upper()
                clean_obs.append((dt, v, u))
            if not clean_obs:
                return None
            latest_dt, latest_v, latest_u = clean_obs[0]
            # Already reported as quarterly annualized / YoY percent change unless raw level (> 50 or non-% unit)
            if abs(latest_v) <= 50.0 and latest_u in ("", "PERCENT_CHANGE", "PCT", "%"):
                return round(latest_v, 2)
            if len(clean_obs) < 2 or latest_v <= 0:
                return None
            # Find prior observation closest to 365 +/- 30 days ago (or 4 quarters back if dates sparse)
            prior_v: Optional[float] = None
            if latest_dt is not None:
                best_diff = 9999
                for obs_dt, obs_v, _ in clean_obs[1:]:
                    if obs_dt is None or obs_v <= 0:
                        continue
                    age_days = abs((latest_dt - obs_dt).days - 365)
                    if age_days <= 45 and age_days < best_diff:
                        best_diff = age_days
                        prior_v = obs_v
            if prior_v is None and len(clean_obs) >= 5 and clean_obs[4][1] > 0:
                prior_v = clean_obs[4][1]
            if prior_v is None or prior_v <= 0:
                return None
            return round(((latest_v - prior_v) / prior_v) * 100.0, 2)

        try:
            gdp_series: Dict[str, List[Tuple[Optional[datetime], Optional[float], Optional[str]]]] = {
                "US_REAL_GDP": [],
                "EUROZONE_REAL_GDP": [],
            }
            stmt_macro_gdp = (
                select(
                    MacroLiquidityCreditMetric.metric_type,
                    MacroLiquidityCreditMetric.record_date,
                    MacroLiquidityCreditMetric.value,
                    MacroLiquidityCreditMetric.unit,
                )
                .where(MacroLiquidityCreditMetric.metric_type.in_(["US_REAL_GDP", "EUROZONE_REAL_GDP"]))
                .order_by(MacroLiquidityCreditMetric.record_date.desc())
                .limit(24)
            )
            for m_type, rec_dt, m_val, m_unit in (await self.session.execute(stmt_macro_gdp)).all():
                if m_type in gdp_series:
                    gdp_series[m_type].append((rec_dt, m_val, m_unit))

            if not gdp_series["US_REAL_GDP"] or not gdp_series["EUROZONE_REAL_GDP"]:
                stmt_gdp = (
                    select(TreasuryYield.tenor, TreasuryYield.date, TreasuryYield.yield_percent)
                    .where(TreasuryYield.tenor.in_(["US_REAL_GDP", "EUROZONE_REAL_GDP"]))
                    .order_by(TreasuryYield.date.desc())
                    .limit(24)
                )
                for tenor, rec_date, val in (await self.session.execute(stmt_gdp)).all():
                    if tenor in gdp_series and not gdp_series[tenor]:
                        rec_dt = (
                            datetime(rec_date.year, rec_date.month, rec_date.day, tzinfo=timezone.utc)
                            if rec_date is not None and not isinstance(rec_date, datetime)
                            else rec_date
                        )
                        unit_hint = "EUR_MILLIONS" if (val is not None and float(val) > 50.0) else "PERCENT_CHANGE"
                        gdp_series[tenor].append((rec_dt, val, unit_hint))

            us_gdp = _derive_gdp_yoy_pct(gdp_series["US_REAL_GDP"])
            if us_gdp is not None:
                g10_metrics.setdefault("USD", {})["gdp_growth"] = us_gdp
            eu_gdp = _derive_gdp_yoy_pct(gdp_series["EUROZONE_REAL_GDP"])
            if eu_gdp is not None:
                g10_metrics.setdefault("EUR", {})["gdp_growth"] = eu_gdp
        except Exception as e:
            logger.debug(f"Dynamic GDP query non-blocking fallback: {e}")

        # Dynamic interest rate query from InterestRate table
        try:
            stmt_rates = select(InterestRate.bank, InterestRate.rate_percent).order_by(
                InterestRate.effective_date.desc()
            )
            rate_rows = (await self.session.execute(stmt_rates)).all()
            bank_to_curr = {"FED": "USD", "ECB": "EUR", "BOE": "GBP", "BOJ": "JPY", "RBA": "AUD"}
            seen_banks = set()
            for bank, rate in rate_rows:
                if bank in bank_to_curr and bank not in seen_banks:
                    curr = bank_to_curr[bank]
                    if rate is not None:
                        g10_metrics.setdefault(curr, {})["terminal_rate"] = float(rate)
                    seen_banks.add(bank)
        except Exception as e:
            logger.debug(f"Dynamic rate query non-blocking fallback: {e}")

        m_base = g10_metrics.get(base)
        m_quote = g10_metrics.get(quote)
        if not m_base or not m_quote or "terminal_rate" not in m_base or "terminal_rate" not in m_quote:
            return {
                "pair": pair_clean,
                "base_currency": base,
                "quote_currency": quote,
                "status": "data_unavailable",
                "fail_closed": True,
                "message": f"Real central bank rate / macro data unavailable in DB for {base}/{quote}",
            }

        rate_diff = round(m_base["terminal_rate"] - m_quote["terminal_rate"], 3)
        growth_diff = (
            round(m_base["gdp_growth"] - m_quote["gdp_growth"], 2)
            if ("gdp_growth" in m_base and "gdp_growth" in m_quote)
            else 0.0
        )
        inflation_diff = (
            round(m_base["core_inflation"] - m_quote["core_inflation"], 2)
            if ("core_inflation" in m_base and "core_inflation" in m_quote)
            else 0.0
        )

        # Macro score: rate differential + growth differential
        relative_score = round(rate_diff * 0.6 + growth_diff * 0.4, 2)

        if relative_score > 0.5:
            bias = f"BULLISH_{base}"
            recommendation = f"Fundamental macro divergence favors {base} strength against {quote}."
        elif relative_score < -0.5:
            bias = f"BEARISH_{base}"
            recommendation = f"Fundamental macro divergence favors {quote} strength against {base}."
        else:
            bias = "NEUTRAL_BALANCED"
            recommendation = (
                f"Macro divergence between {base} and {quote} is compressed. Rely on technical price action."
            )

        return {
            "pair": pair_clean,
            "base_currency": base,
            "quote_currency": quote,
            "rate_differential_pct": rate_diff,
            "gdp_growth_differential_pct": growth_diff,
            "inflation_differential_pct": inflation_diff,
            "relative_macro_score": relative_score,
            "fundamental_bias": bias,
            "institutional_recommendation": recommendation,
        }
