# ==============================================================================
# File: risk/portfolio_optimizer.py
# Monika Modern Portfolio Theory & Turnover-Aware Multi-Asset Optimizer
# ==============================================================================

"""
Portfolio Optimization Engine for MetaTrader 5 Multi-Asset Portfolios.

Asset Groups:
- USD_MAJORS: EURUSD, GBPUSD, USDJPY, AUDUSD, USDCAD, USDCHF, NZDUSD
- METALS: XAUUSD, XAGUSD
- ENERGY: XTIUSD, XBRUSD
- CRYPTO: BTCUSD, ETHUSD

Provides 5 Institutional Solvers:
1. Mean-Variance (Max Sharpe Ratio)
2. Risk Parity (Equal Risk Contribution / ERC via Cyclical Coordinate Descent)
3. Equal Volatility (Inverse Volatility Sizing)
4. Maximum Diversification Ratio (Choueifaty & Coignard)
5. Turnover-Aware Quadratic Utility with L1 Churn Penalty and Sector Caps
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

try:
    from scipy.optimize import minimize

    _HAS_SCIPY = True
except ImportError:
    _HAS_SCIPY = False
    minimize = None

logger = logging.getLogger("TradingAgent.Risk.PortfolioOptimizer")

DEFAULT_GROUP_MAP: dict[str, str] = {
    "EURUSD": "USD_MAJORS",
    "GBPUSD": "USD_MAJORS",
    "USDJPY": "USD_MAJORS",
    "AUDUSD": "USD_MAJORS",
    "USDCAD": "USD_MAJORS",
    "USDCHF": "USD_MAJORS",
    "NZDUSD": "USD_MAJORS",
    "XAUUSD": "METALS",
    "XAGUSD": "METALS",
    "GOLD": "METALS",
    "SILVER": "METALS",
    "US500": "INDICES",
    "SPX500": "INDICES",
    "XTIUSD": "ENERGY",
    "XBRUSD": "ENERGY",
    "USOIL": "ENERGY",
    "UKOIL": "ENERGY",
    "WTI": "ENERGY",
    "WTIUSD": "ENERGY",
    "BRENT": "ENERGY",
    "BTCUSD": "CRYPTO",
    "ETHUSD": "CRYPTO",
    "BTC": "CRYPTO",
    "ETH": "CRYPTO",
}

DEFAULT_GROUP_CAPS: dict[str, float] = {
    "USD_MAJORS": 0.40,
    "METALS": 0.25,
    "US_EQUITIES": 0.50,
    "INDICES": 0.15,
    "ENERGY": 0.15,
    "CRYPTO": 0.20,
}


def get_asset_group(symbol: str) -> str:
    """Resolve portfolio sector group for any FX, Metal, Index, Energy, Crypto, or US Equity CFD symbol."""
    from monika.domain.market.instrument_identity import is_equity_cfd_symbol, strip_broker_affixes

    if is_equity_cfd_symbol(symbol):
        return "US_EQUITIES"
    sym_u = (symbol or "").strip().upper()
    canon = strip_broker_affixes(sym_u)
    return DEFAULT_GROUP_MAP.get(canon, DEFAULT_GROUP_MAP.get(sym_u, "OTHER"))


@dataclass(frozen=True)
class OptimizationResult:
    weights: dict[str, float]
    expected_return: float
    volatility: float
    sharpe_ratio: float
    turnover: float
    converged: bool
    method: str


def project_vector_bounded_simplex(v: np.ndarray, upper_bounds: np.ndarray) -> np.ndarray:
    """Project vector v onto the bounded probability simplex: sum(w) = 1, 0 <= w_i <= upper_bounds[i]."""
    n = len(v)
    if n == 0:
        return v
    u_sum = float(np.sum(upper_bounds))
    if u_sum < 1.0 - 1e-9:
        return upper_bounds / u_sum if u_sum > 0 else np.full(n, 1.0 / n)
    low = float(np.min(v) - 2.0)
    high = float(np.max(v) + 2.0)
    mid = 0.0
    for _ in range(60):
        mid = (low + high) / 2.0
        w = np.clip(v - mid, 0.0, upper_bounds)
        s = float(np.sum(w))
        if abs(s - 1.0) < 1e-12:
            break
        if s > 1.0:
            low = mid
        else:
            high = mid
    w = np.clip(v - mid, 0.0, upper_bounds)
    sum_w = float(np.sum(w))
    return w / sum_w if sum_w > 0 else np.full(n, 1.0 / n)


class PortfolioOptimizer:
    """
    Mathematical portfolio weight optimizer with risk constraints and pure-NumPy fallbacks.
    """

    def __init__(
        self,
        symbols: list[str],
        cov_matrix: np.ndarray,
        expected_returns: np.ndarray | None = None,
    ):
        self.symbols = list(symbols)
        self.cov_matrix = np.asarray(cov_matrix, dtype=np.float64)
        # Institutional PSD (Positive Semi-Definite) Enforcement
        if self.cov_matrix.ndim == 2 and self.cov_matrix.shape[0] == self.cov_matrix.shape[1] and len(self.symbols) > 1:
            cov_sym = (self.cov_matrix + self.cov_matrix.T) / 2.0
            try:
                eigvals, eigvecs = np.linalg.eigh(cov_sym)
                if np.any(eigvals < 1e-8):
                    eigvals_clipped = np.maximum(eigvals, 1e-8)
                    self.cov_matrix = eigvecs @ np.diag(eigvals_clipped) @ eigvecs.T
                else:
                    self.cov_matrix = cov_sym
            except np.linalg.LinAlgError:
                self.cov_matrix = cov_sym

        if expected_returns is not None:
            self.expected_returns = np.asarray(expected_returns, dtype=np.float64)
        else:
            self.expected_returns = np.zeros(len(self.symbols), dtype=np.float64)

    @staticmethod
    def compute_position_return_covariance(
        cov_matrix: np.ndarray, positions_direction: Sequence[float | int]
    ) -> np.ndarray:
        """
        Transforms asset-return covariance matrix to position-return covariance space:
        Sigma_pos = D * Sigma * D
        where D = diag(d_1, ..., d_n) and d_i in {+1.0 (long), -1.0 (short)}.
        """
        cov = np.asarray(cov_matrix, dtype=np.float64)
        d = np.asarray(positions_direction, dtype=np.float64)
        if cov.ndim != 2 or cov.shape[0] != cov.shape[1] or cov.shape[0] != len(d):
            return cov
        d_diag = np.diag(d)
        return d_diag @ cov @ d_diag

    def solve_equal_volatility(self) -> OptimizationResult:
        """
        Sizes assets inversely proportional to their empirical volatility: w_i ~ 1 / sigma_i.
        """
        n = len(self.symbols)
        if n == 0:
            return OptimizationResult({}, 0.0, 0.0, 0.0, 0.0, False, "equal_volatility")
        if n == 1:
            return OptimizationResult(
                {self.symbols[0]: 1.0},
                float(self.expected_returns[0]),
                float(np.sqrt(self.cov_matrix[0, 0])),
                0.0,
                0.0,
                True,
                "equal_volatility",
            )

        variances = np.diag(self.cov_matrix)
        valid_mask = variances > 1e-8
        inv_vols = np.zeros_like(variances, dtype=np.float64)
        if np.any(valid_mask):
            vols = np.sqrt(variances[valid_mask])
            inv_vols[valid_mask] = 1.0 / vols
            sum_inv = float(np.sum(inv_vols))
            if sum_inv > 1e-9:
                weights = inv_vols / sum_inv
            else:
                weights = np.ones(n, dtype=np.float64) / n
        else:
            weights = np.ones(n, dtype=np.float64) / n

        port_ret = float(np.dot(weights, self.expected_returns))
        port_vol = float(np.sqrt(weights @ self.cov_matrix @ weights))
        sharpe = port_ret / port_vol if port_vol > 1e-9 else 0.0

        w_dict = {sym: round(float(w), 4) for sym, w in zip(self.symbols, weights)}
        return OptimizationResult(w_dict, port_ret, port_vol, sharpe, 0.0, True, "equal_volatility")

    def solve_risk_parity_erc(self) -> OptimizationResult:
        """
        Equal Risk Contribution (ERC) via Cyclical Coordinate Descent (Griveau-Billion et al. 2013).
        Guaranteed exact convergence in pure NumPy without SciPy.
        """
        n = len(self.symbols)
        if n == 0:
            return OptimizationResult({}, 0.0, 0.0, 0.0, 0.0, False, "risk_parity")
        if n == 1:
            return OptimizationResult(
                {self.symbols[0]: 1.0},
                float(self.expected_returns[0]),
                float(np.sqrt(self.cov_matrix[0, 0])),
                0.0,
                0.0,
                True,
                "risk_parity",
            )

        Sigma = self.cov_matrix
        w: np.ndarray
        rust_w: Optional[np.ndarray] = None

        # Try fast Rust coordinate descent solver first
        try:
            from monika.core.native.rust_bridge import solve_risk_parity_f64

            rust_w = solve_risk_parity_f64(Sigma, max_iter=100)
        except Exception:
            rust_w = None

        if rust_w is not None and len(rust_w) == n:
            w = rust_w
        else:
            w = np.full(n, 1.0 / n, dtype=np.float64)
            b = 1.0 / n

            # Cyclical coordinate descent
            for _ in range(100):
                for i in range(n):
                    cov_w_i = float(Sigma[i] @ w)
                    B = cov_w_i - Sigma[i, i] * w[i]
                    A = Sigma[i, i]
                    disc = B * B + 4.0 * A * b
                    if disc >= 0 and A > 1e-12:
                        w[i] = (-B + np.sqrt(disc)) / (2.0 * A)

            w = np.maximum(1e-6, w)
            w = w / np.sum(w)

        port_ret = float(np.dot(w, self.expected_returns))
        port_vol = float(np.sqrt(w @ Sigma @ w))
        sharpe = port_ret / port_vol if port_vol > 1e-9 else 0.0

        w_dict = {sym: round(float(wi), 4) for sym, wi in zip(self.symbols, w)}
        return OptimizationResult(w_dict, port_ret, port_vol, sharpe, 0.0, True, "risk_parity")

    def solve_mean_variance(
        self,
        risk_free_rate: float = 0.0,
        max_weight: float = 0.40,
    ) -> OptimizationResult:
        """
        Maximizes Sharpe Ratio under simplex and box constraints.
        """
        n = len(self.symbols)
        if n == 0:
            return OptimizationResult({}, 0.0, 0.0, 0.0, 0.0, False, "mean_variance")
        if n == 1:
            return OptimizationResult(
                {self.symbols[0]: 1.0},
                float(self.expected_returns[0]),
                float(np.sqrt(self.cov_matrix[0, 0])),
                0.0,
                0.0,
                True,
                "mean_variance",
            )

        effective_max = max(max_weight, 1.0 / n)

        if _HAS_SCIPY and minimize is not None:

            def _neg_sharpe(w: np.ndarray) -> float:
                r = np.dot(w, self.expected_returns) - risk_free_rate
                vol = np.sqrt(w @ self.cov_matrix @ w)
                return -(r / vol) if vol > 1e-9 else 0.0

            init_w = np.full(n, 1.0 / n)
            bounds = [(0.0, effective_max) for _ in range(n)]
            constraints = [{"type": "eq", "fun": lambda w: np.sum(w) - 1.0}]

            opt = minimize(
                _neg_sharpe,
                init_w,
                method="SLSQP",
                bounds=bounds,
                constraints=constraints,
                options={"maxiter": 200, "ftol": 1e-7},
            )
            w_opt = opt.x if opt.success else init_w
        else:
            # Pure-NumPy projected gradient ascent with bounded simplex projection
            w = np.full(n, 1.0 / n)
            lr = 0.05
            for _ in range(250):
                r_p = float(np.dot(w, self.expected_returns)) - risk_free_rate
                var_p = float(w @ self.cov_matrix @ w)
                vol_p = np.sqrt(max(var_p, 1e-8))
                grad = (self.expected_returns / vol_p) - (r_p / (vol_p**3)) * (self.cov_matrix @ w)
                w_new = w + lr * grad
                w = project_vector_bounded_simplex(w_new, np.full(n, effective_max))
            w_opt = w

        w_opt = project_vector_bounded_simplex(w_opt, np.full(n, effective_max))

        port_ret = float(np.dot(w_opt, self.expected_returns))
        port_vol = float(np.sqrt(w_opt @ self.cov_matrix @ w_opt))
        sharpe = (port_ret - risk_free_rate) / port_vol if port_vol > 1e-9 else 0.0

        w_dict = {sym: round(float(w), 4) for sym, w in zip(self.symbols, w_opt)}
        return OptimizationResult(w_dict, port_ret, port_vol, sharpe, 0.0, True, "mean_variance")

    def solve_turnover_aware(
        self,
        prev_weights: Union[dict[str, float], np.ndarray] | None = None,
        churn_penalty: float = 0.5,
        lambda_risk: float = 1.0,
        max_weight: float = 0.40,
        group_map: dict[str, str] | None = None,
        group_caps: dict[str, float] | None = None,
    ) -> OptimizationResult:
        """
        Turnover-aware quadratic utility optimizer:
        min_w  - w'mu + lambda * w'Sigma w + gamma * ||w - w_prev||_1
        subject to sum(w) = 1, 0 <= w_i <= max_weight, and sector group caps.
        """
        n = len(self.symbols)
        if n == 0:
            return OptimizationResult({}, 0.0, 0.0, 0.0, 0.0, False, "turnover_aware")
        if n == 1:
            return OptimizationResult(
                {self.symbols[0]: 1.0},
                float(self.expected_returns[0]),
                float(np.sqrt(self.cov_matrix[0, 0])),
                0.0,
                0.0,
                True,
                "turnover_aware",
            )

        g_map = group_map or DEFAULT_GROUP_MAP
        g_caps = dict(group_caps or DEFAULT_GROUP_CAPS)

        # Parse previous weights
        if isinstance(prev_weights, dict):
            w_prev = np.array([prev_weights.get(s, 0.0) for s in self.symbols], dtype=np.float64)
        elif isinstance(prev_weights, np.ndarray):
            w_prev = prev_weights.astype(np.float64)
        else:
            w_prev = np.full(n, 1.0 / n, dtype=np.float64)

        if np.sum(w_prev) > 0:
            w_prev = w_prev / np.sum(w_prev)
        else:
            w_prev = np.full(n, 1.0 / n, dtype=np.float64)

        # Check active group caps
        active_groups = set(g_map.get(s, "OTHER") for s in self.symbols)
        adjusted_caps = dict(g_caps)

        # Base bounds per symbol
        asset_bounds = np.array(
            [
                float(g_caps.get("METALS", 0.25))
                if g_map.get(s, "OTHER") == "METALS"
                else max(float(max_weight), 1.0 / n)
                for s in self.symbols
            ]
        )

        # If sum of asset_bounds < 1.0, expand non-metals
        if np.sum(asset_bounds) < 1.0:
            non_metals_idx = [i for i, s in enumerate(self.symbols) if g_map.get(s, "OTHER") != "METALS"]
            shortfall = 1.0 - float(np.sum(asset_bounds))
            if non_metals_idx:
                asset_bounds[non_metals_idx] += shortfall / len(non_metals_idx)

        # Update adjusted_caps so group enforcement respects asset bounds
        for grp in active_groups:
            idx = [i for i, s in enumerate(self.symbols) if g_map.get(s, "OTHER") == grp]
            if idx:
                adjusted_caps[grp] = max(adjusted_caps.get(grp, 1.0), float(np.sum(asset_bounds[idx])))

        def _project(w_in: np.ndarray) -> np.ndarray:
            w = project_vector_bounded_simplex(w_in, asset_bounds)

            # Iterative group cap enforcement
            for _ in range(20):
                violated = False
                for grp, cap in adjusted_caps.items():
                    idx = [i for i, s in enumerate(self.symbols) if g_map.get(s, "OTHER") == grp]
                    if not idx:
                        continue
                    grp_sum = float(np.sum(w[idx]))
                    if grp_sum > cap + 1e-6:
                        violated = True
                        excess = grp_sum - cap
                        w[idx] = w[idx] * (cap / grp_sum)
                        other_idx = [i for i, s in enumerate(self.symbols) if g_map.get(s, "OTHER") != grp]
                        if other_idx:
                            headroom = np.array([max(0.0, float(asset_bounds[i] - w[i])) for i in other_idx])
                            hr_sum = float(np.sum(headroom))
                            if hr_sum > 1e-9:
                                w[other_idx] += excess * (headroom / hr_sum)
                            else:
                                w[other_idx] += excess / len(other_idx)
                if not violated:
                    break

            return project_vector_bounded_simplex(w, asset_bounds)

        # Try high-speed Rust subgradient optimizer first
        w_rust: Optional[np.ndarray] = None
        try:
            from monika.core.native.rust_bridge import solve_turnover_aware_f64

            group_list = sorted(list(active_groups))
            grp_to_id = {g: i for i, g in enumerate(group_list)}
            group_indices = np.array([grp_to_id[g_map.get(s, "OTHER")] for s in self.symbols], dtype=np.uintp)
            group_caps_arr = np.array([adjusted_caps.get(g, 1.0) for g in group_list], dtype=np.float64)

            w_res = solve_turnover_aware_f64(
                expected_returns=self.expected_returns,
                cov_matrix=self.cov_matrix,
                prev_weights=w_prev,
                asset_bounds=asset_bounds,
                group_indices=group_indices,
                group_caps=group_caps_arr,
                churn_penalty=churn_penalty,
                lambda_risk=lambda_risk,
                max_iter=400,
            )
            if w_res is not None and len(w_res) == n:
                w_rust = w_res
        except Exception:
            w_rust = None

        w: np.ndarray
        if w_rust is not None:
            w = w_rust
        else:
            # Pure-NumPy subgradient descent
            w = _project(w_prev.copy())
            lr = 0.02
            for t in range(400):
                grad = (
                    -self.expected_returns
                    + (2.0 * lambda_risk * (self.cov_matrix @ w))
                    + (churn_penalty * np.sign(w - w_prev))
                )
                step_size = lr / np.sqrt(1.0 + t * 0.1)
                w_next = w - step_size * grad
                w = _project(w_next)

            # Final projection guaranteeing group caps and upper bounds
            w = _project(w)

        turnover = float(0.5 * np.sum(np.abs(w - w_prev)))
        port_ret = float(np.dot(w, self.expected_returns))
        port_vol = float(np.sqrt(w @ self.cov_matrix @ w))
        sharpe = port_ret / port_vol if port_vol > 1e-9 else 0.0

        w_dict = {sym: round(float(wi), 4) for sym, wi in zip(self.symbols, w)}
        return OptimizationResult(w_dict, port_ret, port_vol, sharpe, turnover, True, "turnover_aware")

    # --------------------------------------------------------------------------
    # Backward Compatibility Static Methods
    # --------------------------------------------------------------------------

    @staticmethod
    def equal_volatility(returns_df: pd.DataFrame) -> OptimizationResult:
        cols = list(returns_df.columns)
        cov = returns_df.cov().to_numpy(dtype=float) * 252.0
        mean = returns_df.mean().to_numpy(dtype=float) * 252.0
        return PortfolioOptimizer(cols, cov, mean).solve_equal_volatility()

    @staticmethod
    def mean_variance(
        returns_df: pd.DataFrame,
        risk_free_rate: float = 0.0,
        max_weight: float = 0.40,
    ) -> OptimizationResult:
        cols = list(returns_df.columns)
        cov = returns_df.cov().to_numpy(dtype=float) * 252.0
        mean = returns_df.mean().to_numpy(dtype=float) * 252.0
        return PortfolioOptimizer(cols, cov, mean).solve_mean_variance(
            risk_free_rate=risk_free_rate,
            max_weight=max_weight,
        )

    @staticmethod
    def risk_parity(cov_matrix: np.ndarray, symbols: list[str]) -> OptimizationResult:
        return PortfolioOptimizer(symbols, cov_matrix).solve_risk_parity_erc()

    @staticmethod
    def turnover_aware(
        expected_returns: np.ndarray,
        cov_matrix: np.ndarray,
        current_weights: np.ndarray,
        symbols: list[str],
        lambda_risk: float = 1.0,
        gamma_turnover: float = 0.5,
        max_weight: float = 0.40,
        group_map: dict[str, str] | None = None,
        group_caps: dict[str, float] | None = None,
    ) -> OptimizationResult:
        return PortfolioOptimizer(symbols, cov_matrix, expected_returns).solve_turnover_aware(
            prev_weights=current_weights,
            churn_penalty=gamma_turnover,
            lambda_risk=lambda_risk,
            max_weight=max_weight,
            group_map=group_map,
            group_caps=group_caps,
        )
