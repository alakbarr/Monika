"""
Statistical tests and multiple-testing corrections for backtest evaluation.
Implements Probabilistic Sharpe Ratio (PSR), Expected Maximum Sharpe,
and Deflated Sharpe Ratio (DSR) based on Bailey & López de Prado (2012, 2014).

Uses Python stdlib (math, statistics) for zero external dependencies.
"""

from dataclasses import dataclass, field
import itertools
import logging
import math
import statistics
from typing import Any, Dict, Generator, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

logger = logging.getLogger("TradingAgent.Backtest.StatisticalTests")

_NORMAL = statistics.NormalDist(0.0, 1.0)
_EULER_MASCHERONI = 0.5772156649015328606


def probabilistic_sharpe_ratio(
    observed_sr: float,
    benchmark_sr: float = 0.0,
    n_obs: int = 100,
    skew: float = 0.0,
    excess_kurt: float = 0.0,
) -> float:
    """
    Compute Probabilistic Sharpe Ratio (PSR).

    PSR calculates the probability that the true Sharpe Ratio exceeds benchmark_sr,
    adjusting for small sample size, return skewness, and non-normality (fat tails).

    Formula (Bailey & López de Prado, 2012):
        PSR(SR*) = Phi( (SR - SR*) * sqrt(T - 1) / sqrt(1 - skew*SR + ((excess_kurt + 2)/4)*SR^2) )
    """
    if n_obs < 3:
        return 0.5

    # Variance adjustment term for non-normal returns (Bailey & López de Prado 2012, eq. 6)
    # (gamma4 - 1)/4 = (excess_kurt + 2)/4 = excess_kurt/4 + 0.5
    var_term = 1.0 - (skew * observed_sr) + (((excess_kurt + 2.0) / 4.0) * (observed_sr**2))
    if var_term <= 1e-12:
        var_term = 1e-12

    se = math.sqrt(var_term / (n_obs - 1))
    if se < 1e-12:
        return 1.0 if observed_sr >= benchmark_sr else 0.0

    z = (observed_sr - benchmark_sr) / se
    # Clamp z to avoid extreme precision issues
    z = max(-10.0, min(10.0, z))
    return float(_NORMAL.cdf(z))


def expected_max_sharpe(
    n_trials: int,
    sr_std: float = 0.5,
) -> float:
    """
    Calculate Expected Maximum Sharpe Ratio across N independent strategy trials under H0.

    Approximation based on extreme value theory (Bailey & López de Prado, 2014):
        E[max_N] ≈ sr_std * [ (1 - gamma) * Phi^-1(1 - 1/N) + gamma * Phi^-1(1 - 1/(N*e)) ]
    """
    if n_trials <= 1:
        return 0.0

    if sr_std <= 0.0:
        return 0.0

    p1 = max(1e-12, min(1.0 - 1e-12, 1.0 - (1.0 / n_trials)))
    p2 = max(1e-12, min(1.0 - 1e-12, 1.0 - (1.0 / (n_trials * math.e))))

    z1 = _NORMAL.inv_cdf(p1)
    z2 = _NORMAL.inv_cdf(p2)

    e_max = sr_std * (((1.0 - _EULER_MASCHERONI) * z1) + (_EULER_MASCHERONI * z2))
    return float(max(0.0, e_max))


def deflated_sharpe_ratio(
    observed_sr: float,
    n_trials: int = 1,
    n_obs: int = 100,
    skew: float = 0.0,
    excess_kurt: float = 0.0,
    sr_std: float = 0.5,
) -> float:
    """
    Compute Deflated Sharpe Ratio (DSR).

    Answers: "Given that N strategy configurations/parameters were evaluated,
    is this observed Sharpe Ratio statistically significant, or is it merely
    the maximum of N random trials?"
    """
    if n_trials <= 1:
        return probabilistic_sharpe_ratio(
            observed_sr=observed_sr,
            benchmark_sr=0.0,
            n_obs=n_obs,
            skew=skew,
            excess_kurt=excess_kurt,
        )

    e_max = expected_max_sharpe(n_trials=n_trials, sr_std=sr_std)
    return probabilistic_sharpe_ratio(
        observed_sr=observed_sr,
        benchmark_sr=e_max,
        n_obs=n_obs,
        skew=skew,
        excess_kurt=excess_kurt,
    )


def compute_sample_moments(returns: Sequence[float]) -> tuple[float, float, float, float]:
    """
    Compute sample mean, std, skewness, and excess kurtosis from a sequence of returns.
    Returns: (mean, std, skewness, excess_kurtosis)
    """
    n = len(returns)
    if n < 3:
        return 0.0, 0.0, 0.0, 0.0

    mean = sum(returns) / n
    diffs = [x - mean for x in returns]
    var = sum(d * d for d in diffs) / (n - 1)
    std = math.sqrt(var) if var > 0 else 0.0

    if std < 1e-12:
        return mean, 0.0, 0.0, 0.0

    # Skewness (Fisher-Pearson)
    m3 = sum(d**3 for d in diffs) / n
    skew = m3 / (std**3)

    # Excess kurtosis
    m4 = sum(d**4 for d in diffs) / n
    excess_kurt = (m4 / (std**4)) - 3.0

    return mean, std, skew, excess_kurt


def benjamini_hochberg(p_values: Sequence[float], alpha: float = 0.05) -> list[bool]:
    """
    Apply Benjamini-Hochberg False Discovery Rate (FDR) procedure for multiple hypothesis testing.
    Controls FDR at level alpha across m strategy or parameter tests.

    Returns:
        List of booleans where True indicates rejection of H0 (statistically significant discovery).
    """
    m = len(p_values)
    if m == 0:
        return []

    # Store original indices and sort by p-value
    indexed_p = sorted(enumerate(p_values), key=lambda x: x[1])

    # Find largest k such that P_(k) <= (k / m) * alpha (1-indexed rank)
    max_k = -1
    for rank, (orig_idx, p_val) in enumerate(indexed_p, start=1):
        threshold = (rank / m) * alpha
        if p_val <= threshold:
            max_k = rank

    # Any hypothesis with rank <= max_k is significant
    significant_orig_indices = set(orig_idx for orig_idx, _ in indexed_p[:max_k]) if max_k > 0 else set()
    return [i in significant_orig_indices for i in range(m)]


def benjamini_hochberg_adjusted_p(p_values: Sequence[float]) -> list[float]:
    """
    Computes FDR-adjusted q-values (Benjamini-Hochberg).
    q_(i) = min_(j >= i) (min(1.0, (m / j) * p_(j)))
    """
    m = len(p_values)
    if m == 0:
        return []
    indexed_p = sorted(enumerate(p_values), key=lambda x: x[1])
    q_vals = [0.0] * m
    cum_min = 1.0
    # Walk backwards from largest rank m down to 1
    for rank in range(m, 0, -1):
        orig_idx, p = indexed_p[rank - 1]
        adj = (m / rank) * p
        cum_min = min(cum_min, adj)
        q_vals[orig_idx] = float(min(1.0, max(0.0, cum_min)))
    return q_vals


def probability_of_backtest_overfitting(
    matrix_returns: Any,
    n_partitions: int = 16,
    max_combinations: int = 1000,
) -> dict[str, Any]:
    """
    Combinatorially Symmetric Cross-Validation (CSCV) for Probability of Backtest Overfitting (PBO)
    based on Bailey, Borwein, López de Prado, and Zhu (2017).

    Args:
        matrix_returns: Matrix of shape (T, N) where T = observations and N = trial strategies.
        n_partitions: Number of equal time partitions (must be even, e.g. 8, 12, 16).
        max_combinations: Maximum number of combinations to evaluate to bound computation.

    Returns:
        dict containing:
          - pbo: Probability of Backtest Overfitting in [0.0, 1.0] (PBO > 0.50 indicates severe overfitting)
          - is_overfit: True if pbo > 0.50
          - median_oos_rank: Median percentile rank of the IS-optimal strategy in OOS
          - n_combinations: Number of CSCV combinations evaluated
    """
    import itertools

    import numpy as np

    arr = np.asarray(matrix_returns, dtype=np.float64)
    if arr.ndim != 2:
        raise ValueError(f"matrix_returns must be 2-dimensional (T, N), got shape {arr.shape}")

    T, N = arr.shape
    if N < 2:
        return {"pbo": 0.0, "is_overfit": False, "median_oos_rank": 1.0, "n_combinations": 0}

    # Split T into n_partitions chunks
    s = min(n_partitions, T)
    if s % 2 != 0:
        s -= 1
    if s < 4:
        return {
            "pbo": 0.0,
            "is_overfit": None,
            "median_oos_rank": 0.5,
            "n_combinations": 0,
            "status": "insufficient_partitions",
        }

    indices = np.arange(T)
    chunks = np.array_split(indices, s)

    # Form combinations of size s // 2
    half_s = s // 2
    all_combos = list(itertools.combinations(range(s), half_s))

    if len(all_combos) > max_combinations:
        step = len(all_combos) / max_combinations
        selected_combos = [all_combos[int(i * step)] for i in range(max_combinations)]
    else:
        selected_combos = all_combos

    chunk_sums = np.zeros((s, N), dtype=np.float64)
    chunk_sq_sums = np.zeros((s, N), dtype=np.float64)
    chunk_counts = np.zeros(s, dtype=np.uintp)

    for i, c in enumerate(chunks):
        c_mat = arr[c, :]
        chunk_sums[i, :] = np.sum(c_mat, axis=0)
        chunk_sq_sums[i, :] = np.sum(c_mat * c_mat, axis=0)
        chunk_counts[i] = len(c)

    combos_arr = np.ascontiguousarray(selected_combos, dtype=np.uintp)

    from monika.core.native.rust_bridge import cscv_pbo_from_chunks_f64

    fast_cscv = cscv_pbo_from_chunks_f64(chunk_sums, chunk_sq_sums, chunk_counts, combos_arr)
    if fast_cscv is not None:
        underperforming_count, oos_ranks = fast_cscv
    else:
        underperforming_count = 0
        oos_ranks = []

        for is_indices in selected_combos:
            is_set = set(is_indices)
            oos_indices = [idx for idx in range(s) if idx not in is_set]

            is_rows = np.concatenate([chunks[i] for i in is_indices])
            oos_rows = np.concatenate([chunks[j] for j in oos_indices])

            is_mat = arr[is_rows, :]
            oos_mat = arr[oos_rows, :]

            is_mean = np.mean(is_mat, axis=0)
            is_std = np.std(is_mat, axis=0, ddof=1)
            with np.errstate(divide="ignore", invalid="ignore"):
                is_sr = np.where(is_std > 1e-12, is_mean / is_std, -np.inf)

            oos_mean = np.mean(oos_mat, axis=0)
            oos_std = np.std(oos_mat, axis=0, ddof=1)
            with np.errstate(divide="ignore", invalid="ignore"):
                oos_sr = np.where(oos_std > 1e-12, oos_mean / oos_std, -np.inf)

            best_is_strat = int(np.argmax(is_sr))
            oos_val = oos_sr[best_is_strat]
            valid_oos = oos_sr[~np.isnan(oos_sr) & ~np.isneginf(oos_sr)]
            if len(valid_oos) > 0:
                rank_oos = float(np.sum(valid_oos <= oos_val) / len(valid_oos))
            else:
                rank_oos = 0.5

            oos_ranks.append(rank_oos)
            if rank_oos <= 0.50:
                underperforming_count += 1

    total_eval = len(selected_combos)
    pbo = float(underperforming_count / total_eval) if total_eval > 0 else 0.0
    median_rank = float(np.median(oos_ranks)) if len(oos_ranks) > 0 else 0.5

    return {
        "pbo": round(pbo, 4),
        "is_overfit": pbo > 0.50,
        "median_oos_rank": round(median_rank, 4),
        "n_combinations": total_eval,
    }


# ==============================================================================
# E3: Rolling Factor IC & IC Information Ratio (Newey-West Adjusted)
# ==============================================================================


def _calc_ic_corr(a: pd.Series | np.ndarray, b: pd.Series | np.ndarray, method: str = "spearman") -> float:
    """Compute Spearman or Pearson correlation cleanly."""
    s_a = pd.Series(a) if not isinstance(a, pd.Series) else a
    s_b = pd.Series(b) if not isinstance(b, pd.Series) else b
    if method == "spearman":
        c = s_a.rank().corr(s_b.rank())
    else:
        c = s_a.corr(s_b)
    if c is None or not math.isfinite(float(c)):
        return 0.0
    return float(c)


def compute_forward_returns(prices: pd.Series, horizon: int = 1) -> pd.Series:
    """Compute forward returns (P_{t+h} - P_t) / P_t with prices <= 0 guarded to NaN."""
    if horizon <= 0:
        raise ValueError(f"horizon must be > 0 (got {horizon})")
    safe_prices = prices.where(prices > 0)
    return pd.Series((safe_prices.shift(-horizon) - safe_prices) / safe_prices, index=prices.index)


def compute_factor_ic(
    factor: pd.Series,
    forward_returns: pd.Series,
    method: str = "spearman",
) -> float:
    """Compute point-in-time Factor Information Coefficient."""
    valid = factor.notna() & forward_returns.notna()
    if int(valid.sum()) < 5:
        return 0.0
    return _calc_ic_corr(factor[valid], forward_returns[valid], method=method)


def compute_rolling_factor_ic(
    factor: pd.Series,
    forward_returns: pd.Series,
    window: int = 30,
    method: str = "spearman",
) -> pd.Series:
    """Compute rolling Information Coefficient over a lookback window."""
    res = pd.Series(np.nan, index=factor.index, dtype=float)
    for i in range(window - 1, len(factor)):
        sl = slice(i - window + 1, i + 1)
        f_sub = factor.iloc[sl]
        r_sub = forward_returns.iloc[sl]
        sub_valid = f_sub.notna() & r_sub.notna()
        if int(sub_valid.sum()) >= 10:
            res.iloc[i] = _calc_ic_corr(f_sub[sub_valid], r_sub[sub_valid], method=method)
    return res


def summarize_factor_ic(ic_series: pd.Series, horizon: int = 1) -> Dict[str, float]:
    """Aggregate rolling IC series with Newey-West autocorrelation-adjusted SE."""
    clean_ic = ic_series.dropna()
    n = len(clean_ic)
    if n < 5:
        return {
            "ic_mean": 0.0,
            "ic_std": 0.0,
            "ic_ir": 0.0,
            "t_stat": 0.0,
            "p_value": 1.0,
            "positive_ratio": 0.5,
        }

    arr = np.asarray(clean_ic, dtype=float)
    mean = float(np.mean(arr))
    std = max(1e-9, float(np.std(arr, ddof=1)))
    ir = mean / std

    # Newey-West HAC variance of the mean to prevent overlapping-horizon t-stat inflation
    centered = arr - mean
    gamma_0 = float(np.dot(centered, centered)) / n
    max_lag = min(max(1, horizon - 1) if horizon > 1 else 1, max(1, n // 4))
    hac_var = gamma_0
    for lag in range(1, max_lag + 1):
        weight = 1.0 - (lag / (max_lag + 1.0))
        gamma_l = float(np.dot(centered[lag:], centered[:-lag])) / n
        hac_var += 2.0 * weight * gamma_l
    se_nw = math.sqrt(max(1e-12, hac_var / n))
    t_stat = mean / se_nw
    p_val = float(math.erfc(abs(t_stat) / math.sqrt(2.0)))
    pos_ratio = float((clean_ic > 0).mean())

    return {
        "ic_mean": round(mean, 4),
        "ic_std": round(std, 4),
        "ic_ir": round(ir, 4),
        "t_stat": round(t_stat, 3),
        "p_value": round(p_val, 5),
        "positive_ratio": round(pos_ratio, 3),
    }


def calculate_spearman_rank_ic(factor: pd.Series, forward_returns: pd.Series) -> float:
    """Public helper for Spearman Rank IC."""
    return compute_factor_ic(factor, forward_returns, method="spearman")


def evaluate_factor_predictive_power(
    factor: pd.Series,
    prices: pd.Series,
    forward_bars: int = 1,
) -> Dict[str, float]:
    """Evaluate predictive power of a factor series against prices."""
    fwd = compute_forward_returns(prices, horizon=forward_bars)
    rolling_ic = compute_rolling_factor_ic(factor, fwd, window=min(30, max(10, len(factor) // 2)))
    return summarize_factor_ic(rolling_ic, horizon=forward_bars)


# ==============================================================================
# E4: Combinatorial Purged Cross-Validation (CPCV) & VaR Backtesting
# ==============================================================================


def combinatorial_purged_splits(
    n_samples: int,
    n_splits: int = 6,
    n_test_splits: int = 2,
    embargo_pct: float = 0.01,
    purge_bars: Optional[int] = None,
) -> Generator[Tuple[np.ndarray, np.ndarray], None, None]:
    """Generate train/test index splits with symmetric pre-test Purging and post-test Embargo."""
    indices = np.arange(n_samples)
    split_size = n_samples // n_splits
    splits = [
        indices[i * split_size : (i + 1) * split_size if i < n_splits - 1 else n_samples] for i in range(n_splits)
    ]
    embargo_bars = int(n_samples * embargo_pct)
    eff_purge = embargo_bars if purge_bars is None else max(0, int(purge_bars))

    for test_fold_ids in itertools.combinations(range(n_splits), n_test_splits):
        test_indices = np.concatenate([splits[i] for i in test_fold_ids])
        test_indices.sort()

        train_mask = np.ones(n_samples, dtype=bool)
        for fold_id in test_fold_ids:
            start_idx = max(0, int(splits[fold_id][0]) - eff_purge)
            end_idx = min(n_samples, int(splits[fold_id][-1]) + 1 + embargo_bars)
            train_mask[start_idx:end_idx] = False

        train_indices = indices[train_mask]
        yield train_indices, test_indices


def detect_boundary_leakage(train_idx: np.ndarray, test_idx: np.ndarray, max_horizon: int = 5) -> bool:
    """Return True if any training bar falls within max_horizon bars of test set boundary."""
    if len(train_idx) == 0 or len(test_idx) == 0:
        return False
    train_set = set(train_idx)
    for t in test_idx:
        for offset in range(-max_horizon, max_horizon + 1):
            if (t + offset) in train_set:
                return True
    return False


@dataclass(frozen=True, slots=True)
class KupiecPOFResult:
    n_observations: int
    n_exceptions: int
    expected_exceptions: float
    lr_stat: float
    p_value: float
    reject_null: bool


def _chi2_1df_pvalue(x: float) -> float:
    if x <= 0.0:
        return 1.0
    return float(math.erfc(math.sqrt(x / 2.0)))


def kupiec_pof_test(
    exceptions: int,
    total_observations: int,
    target_alpha: float = 0.01,
    significance_level: float = 0.05,
) -> KupiecPOFResult:
    """Kupiec Proportion of Failures (POF) unconditional coverage likelihood-ratio test."""
    if total_observations <= 0:
        raise ValueError(f"total_observations must be > 0 (got {total_observations})")
    if not (0.0 < target_alpha < 1.0):
        raise ValueError(f"target_alpha must be in (0, 1) (got {target_alpha})")
    if exceptions < 0 or exceptions > total_observations:
        raise ValueError(f"exceptions must be in [0, {total_observations}] (got {exceptions})")

    p_hat = exceptions / total_observations
    p = target_alpha
    expected = total_observations * target_alpha

    if exceptions == 0:
        lr = -2.0 * (total_observations * math.log(1.0 - p))
    elif exceptions == total_observations:
        lr = -2.0 * (total_observations * math.log(p))
    else:
        log_num = (total_observations - exceptions) * math.log(1.0 - p) + exceptions * math.log(p)
        log_den = (total_observations - exceptions) * math.log(1.0 - p_hat) + exceptions * math.log(p_hat)
        lr = -2.0 * (log_num - log_den)

    lr = max(float(lr), 0.0)
    p_val = _chi2_1df_pvalue(lr)
    return KupiecPOFResult(
        n_observations=total_observations,
        n_exceptions=exceptions,
        expected_exceptions=expected,
        lr_stat=lr,
        p_value=p_val,
        reject_null=p_val < significance_level,
    )


@dataclass(frozen=True, slots=True)
class ChristoffersenResult:
    lr_ind_stat: float
    p_value: float
    reject_null: bool


def _safe_n_log_p(count: int, prob: float) -> float:
    return count * math.log(prob) if (count > 0 and prob > 0.0) else 0.0


def christoffersen_test(exception_series: np.ndarray, significance_level: float = 0.05) -> ChristoffersenResult:
    """Christoffersen test for independence of consecutive VaR exceptions (handles 0*log(0)=0)."""
    arr = (np.asarray(exception_series, dtype=int) > 0).astype(int)
    if len(arr) < 2:
        return ChristoffersenResult(lr_ind_stat=0.0, p_value=1.0, reject_null=False)

    pairs = list(zip(arr[:-1], arr[1:]))
    n00 = sum(1 for a, b in pairs if a == 0 and b == 0)
    n01 = sum(1 for a, b in pairs if a == 0 and b == 1)
    n10 = sum(1 for a, b in pairs if a == 1 and b == 0)
    n11 = sum(1 for a, b in pairs if a == 1 and b == 1)

    pi0 = n01 / (n00 + n01) if (n00 + n01) > 0 else 0.0
    pi1 = n11 / (n10 + n11) if (n10 + n11) > 0 else 0.0
    pi = (n01 + n11) / len(pairs)

    if pi <= 0.0 or pi >= 1.0:
        return ChristoffersenResult(lr_ind_stat=0.0, p_value=1.0, reject_null=False)

    l_null = _safe_n_log_p(n00 + n10, 1.0 - pi) + _safe_n_log_p(n01 + n11, pi)
    l_alt = (
        _safe_n_log_p(n00, 1.0 - pi0)
        + _safe_n_log_p(n01, pi0)
        + _safe_n_log_p(n10, 1.0 - pi1)
        + _safe_n_log_p(n11, pi1)
    )
    lr = max(0.0, float(-2.0 * (l_null - l_alt)))
    p_val = _chi2_1df_pvalue(lr)
    return ChristoffersenResult(lr_ind_stat=lr, p_value=p_val, reject_null=p_val < significance_level)


def _binom_cdf(k: int, n: int, p: float) -> float:
    """Log-space binomial CDF via math.lgamma to avoid overflow for large n."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0
    log_n_fact = math.lgamma(n + 1)
    log_p = math.log(p)
    log_q = math.log(1.0 - p)
    total = 0.0
    for i in range(k + 1):
        log_pmf = log_n_fact - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * log_p + (n - i) * log_q
        total += math.exp(log_pmf)
    return min(1.0, float(total))


def basel_traffic_light(exceptions: int, n_observations: int = 250, target_alpha: float = 0.01) -> str:
    """Basel Committee traffic light framework (Green / Yellow / Red)."""
    if n_observations == 250 and target_alpha == 0.01:
        if exceptions <= 4:
            return "GREEN"
        elif exceptions <= 9:
            return "YELLOW"
        else:
            return "RED"

    cdf_val = _binom_cdf(exceptions, n_observations, target_alpha)
    if cdf_val < 0.95:
        return "GREEN"
    elif cdf_val < 0.9999:
        return "YELLOW"
    else:
        return "RED"


# ==============================================================================
# E5: TimesFM Residual Analysis & White Noise Validation (Fail-Closed)
# ==============================================================================


@dataclass
class ResidualValidationResult:
    status: str  # "SUCCESS", "ERROR"
    sample_size: int
    mean_error_bias: float
    rmse: float
    mae: float
    durbin_watson_stat: float
    dw_verdict: str
    ljung_box_pvalues: Dict[int, float] = field(default_factory=dict)
    is_white_noise: bool = False
    exploitable_alpha_remaining: bool = False
    skewness: float = 0.0
    kurtosis: float = 0.0
    recommendation: str = ""
    notes: str = ""


class TimesFMResidualValidator:
    """Evaluates forecast residuals of TimesFM models (fail-closed on diagnostic failure)."""

    @classmethod
    def validate_residuals(
        cls,
        actual_series: Union[List[float], np.ndarray, pd.Series],
        predicted_series: Union[List[float], np.ndarray, pd.Series],
        lags: Optional[List[int]] = None,
        alpha_significance: float = 0.05,
    ) -> ResidualValidationResult:
        from monika.core.native.rust_bridge import durbin_watson_f64, ljung_box_f64

        y_true = np.asarray(actual_series, dtype=float)
        y_pred = np.asarray(predicted_series, dtype=float)

        if len(y_true) != len(y_pred):
            return cls._create_error_result("Lengths of actual and predicted series do not match.")

        valid_mask = np.isfinite(y_true) & np.isfinite(y_pred)
        y_true = y_true[valid_mask]
        y_pred = y_pred[valid_mask]
        n = len(y_true)
        if n < 15:
            return cls._create_error_result(
                "Insufficient sample size (minimum 15 points required for residual testing)."
            )

        residuals = y_true - y_pred
        mean_err = float(np.mean(residuals))
        mae = float(np.mean(np.abs(residuals)))
        rmse = float(math.sqrt(float(np.mean(residuals**2))))

        rust_dw = durbin_watson_f64(residuals)
        if rust_dw is not None:
            dw_val = rust_dw
        else:
            from statsmodels.stats.stattools import durbin_watson

            dw_val = float(durbin_watson(residuals))
        if not math.isfinite(dw_val):
            return cls._create_error_result("Durbin-Watson statistic returned non-finite value.")
        if dw_val < 1.4:
            dw_verdict = "POSITIVE_AUTOCORRELATION"
        elif dw_val > 2.6:
            dw_verdict = "NEGATIVE_AUTOCORRELATION"
        else:
            dw_verdict = "NO_AUTOCORRELATION"

        test_lags = lags or [1, 3, 5, 10]
        valid_lags = [lag for lag in test_lags if lag < n // 2]
        if not valid_lags:
            valid_lags = [max(1, min(5, n // 3))]

        lb_pvals: Dict[int, float] = {}
        try:
            rust_lb = ljung_box_f64(residuals, valid_lags)
            if rust_lb is not None:
                _qs, pvals = rust_lb
                for lag_idx, pval_raw in zip(valid_lags, pvals):
                    pval = float(pval_raw)
                    if not math.isfinite(pval):
                        return cls._create_error_result("Ljung-Box p-value returned non-finite value.")
                    lb_pvals[int(lag_idx)] = round(pval, 5)
            else:
                from statsmodels.stats.diagnostic import acorr_ljungbox

                lb_res = acorr_ljungbox(residuals, lags=valid_lags, return_df=True)
                for row in lb_res.itertuples():
                    lag_idx = int(getattr(row, "Index", 1))
                    pval = float(getattr(row, "lb_pvalue", 0.0))
                    if not math.isfinite(pval):
                        return cls._create_error_result("Ljung-Box p-value returned non-finite value.")
                    lb_pvals[lag_idx] = round(pval, 5)
        except Exception as e:
            logger.warning("Ljung-Box test failed closed: %s", e)
            return cls._create_error_result(f"Ljung-Box test failed closed: {e}")

        if not lb_pvals:
            return cls._create_error_result("Ljung-Box test produced no lag p-values.")

        is_wn = all(pval >= alpha_significance for pval in lb_pvals.values()) and (dw_verdict == "NO_AUTOCORRELATION")
        has_alpha = not is_wn

        res_series = pd.Series(residuals)
        raw_skew = float(np.asarray(res_series.skew(), dtype=float).item())
        raw_kurt = float(np.asarray(res_series.kurtosis(), dtype=float).item())
        skew = round(raw_skew, 3) if math.isfinite(raw_skew) else 0.0
        kurt = round(raw_kurt, 3) if math.isfinite(raw_kurt) else 0.0

        if is_wn:
            rec = "PASS: Model residuals conform to white noise. No significant unharvested linear structure detected."
        elif dw_verdict == "POSITIVE_AUTOCORRELATION":
            rec = f"ACTIONABLE ALPHA DETECTED: Forecast residuals display significant positive serial correlation (DW = {dw_val:.2f})."
        else:
            rec = (
                f"ACTIONABLE ALPHA DETECTED: Forecast residuals show negative autocorrelation (DW = {dw_val:.2f}) or "
                f"Ljung-Box rejection (p-values: {lb_pvals})."
            )

        return ResidualValidationResult(
            status="SUCCESS",
            sample_size=n,
            mean_error_bias=round(mean_err, 5),
            rmse=round(rmse, 5),
            mae=round(mae, 5),
            durbin_watson_stat=round(dw_val, 3),
            dw_verdict=dw_verdict,
            ljung_box_pvalues=lb_pvals,
            is_white_noise=is_wn,
            exploitable_alpha_remaining=has_alpha,
            skewness=skew,
            kurtosis=kurt,
            recommendation=rec,
            notes=f"Evaluated on {n} bars. Skew: {skew}, Kurtosis: {kurt}.",
        )

    @staticmethod
    def _create_error_result(error_msg: str) -> ResidualValidationResult:
        return ResidualValidationResult(
            status="ERROR",
            sample_size=0,
            mean_error_bias=0.0,
            rmse=0.0,
            mae=0.0,
            durbin_watson_stat=0.0,
            dw_verdict="ERROR",
            is_white_noise=False,
            exploitable_alpha_remaining=False,
            recommendation=error_msg,
            notes=error_msg,
        )
