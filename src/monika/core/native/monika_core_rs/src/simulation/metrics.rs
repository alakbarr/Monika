// ==============================================================================
// File: simulation/metrics.rs
// Description: High-performance quantitative performance and equity drawdown evaluator.
// ==============================================================================

use crate::error::MonikaError;

/// Quantitative summary metrics of a backtest or live trading run.
#[repr(C)]
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PerformanceSummaryMetrics {
    pub total_trades: i32,
    pub winning_trades: i32,
    pub losing_trades: i32,
    pub win_rate_pct: f64,
    pub profit_factor: f64,
    pub max_drawdown_pct: f64,
    pub total_pnl_pct: f64,
    pub calmar_ratio: f64,
    pub mean_return: f64,
    pub std_return: f64,
    pub per_trade_sharpe: f64,
}

impl Default for PerformanceSummaryMetrics {
    fn default() -> Self {
        Self {
            total_trades: 0,
            winning_trades: 0,
            losing_trades: 0,
            win_rate_pct: 0.0,
            profit_factor: 0.0,
            max_drawdown_pct: 0.0,
            total_pnl_pct: 0.0,
            calmar_ratio: 0.0,
            mean_return: 0.0,
            std_return: 0.0,
            per_trade_sharpe: 0.0,
        }
    }
}

/// Evaluates compound equity curve and returns maximum drawdown percentage.
pub fn compute_equity_and_drawdown(
    returns: &[f64],
    out_equity: &mut [f64],
    out_drawdown: &mut [f64],
) -> Result<f64, MonikaError> {
    let n = returns.len();
    if n == 0 || out_equity.len() != n || out_drawdown.len() != n {
        return Err(MonikaError::InvalidDimensions(
            "Array lengths must match and be non-empty".to_string(),
        ));
    }

    let mut equity = 1.0f64;
    let mut peak = 1.0f64;
    let mut max_dd = 0.0f64;

    for i in 0..n {
        let r = returns[i];
        if !r.is_finite() {
            return Err(MonikaError::InvalidDimensions("Returns must be finite (no NaN or Inf)".to_string()));
        }
        equity = (equity * (1.0 + r)).max(0.0);
        if !equity.is_finite() {
            return Err(MonikaError::MathError("Equity overflowed to non-finite".to_string()));
        }
        if equity > peak {
            peak = equity;
        }
        let dd = ((peak - equity) / peak) * 100.0;
        if dd > max_dd {
            max_dd = dd;
        }
        out_equity[i] = equity;
        out_drawdown[i] = dd;
    }

    Ok(max_dd)
}

/// Computes comprehensive quantitative summary metrics over an array of trade returns.
pub fn compute_performance_summary(
    returns: &[f64],
) -> Result<PerformanceSummaryMetrics, MonikaError> {
    let n = returns.len();
    if n == 0 {
        return Ok(PerformanceSummaryMetrics::default());
    }

    let mut winning_trades = 0i32;
    let mut losing_trades = 0i32;
    let mut sum_wins = 0.0f64;
    let mut sum_losses = 0.0f64;
    let mut sum_ret = 0.0f64;

    let mut equity = 1.0f64;
    let mut peak = 1.0f64;
    let mut max_dd = 0.0f64;

    for &r in returns {
        if !r.is_finite() {
            return Err(MonikaError::InvalidDimensions("Returns must be finite (no NaN or Inf)".to_string()));
        }
        sum_ret += r;
        if !sum_ret.is_finite() {
            return Err(MonikaError::MathError("Return sum overflowed to non-finite".to_string()));
        }
        if r > 0.0 {
            winning_trades += 1;
            sum_wins += r;
        } else if r < 0.0 {
            losing_trades += 1;
            sum_losses += r.abs();
        }

        equity = (equity * (1.0 + r)).max(0.0);
        if !equity.is_finite() {
            return Err(MonikaError::MathError("Equity overflowed to non-finite".to_string()));
        }
        if equity > peak {
            peak = equity;
        }
        let dd = ((peak - equity) / peak) * 100.0;
        if dd > max_dd {
            max_dd = dd;
        }
    }

    let total_trades = n as i32;
    let win_rate_pct = (winning_trades as f64 / total_trades as f64) * 100.0;
    let profit_factor = if sum_losses > 1e-9 {
        sum_wins / sum_losses
    } else if sum_wins > 0.0 {
        10.0
    } else {
        0.0
    };

    let mean_return = sum_ret / n as f64;
    let mut variance = 0.0f64;
    if n > 1 {
        for &r in returns {
            let diff = r - mean_return;
            variance += diff * diff;
        }
        variance /= (n - 1) as f64;
    }
    let std_ret = variance.sqrt();
    let (std_return, per_trade_sharpe) = if std_ret > 1e-12 {
        (std_ret, mean_return / std_ret)
    } else {
        (0.0, 0.0)
    };

    let total_pnl_pct = (equity - 1.0) * 100.0;
    let calmar_ratio = if max_dd > 0.01 {
        total_pnl_pct / max_dd
    } else if total_pnl_pct > 0.0 {
        10.0
    } else {
        0.0
    };

    Ok(PerformanceSummaryMetrics {
        total_trades,
        winning_trades,
        losing_trades,
        win_rate_pct,
        profit_factor,
        max_drawdown_pct: max_dd,
        total_pnl_pct,
        calmar_ratio,
        mean_return,
        std_return,
        per_trade_sharpe,
    })
}

// -----------------------------------------------------------------------------
// Tier 2: C-ABI Foreign Function Interface (ctypes)
// -----------------------------------------------------------------------------

#[no_mangle]
pub extern "C" fn monika_sim_performance_summary_f64(
    returns: *const f64,
    len: usize,
    out_metrics: *mut PerformanceSummaryMetrics,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if returns.is_null()
            || out_metrics.is_null()
            || len == 0
            || len > (i32::MAX as usize)
            || len > (isize::MAX as usize) / std::mem::size_of::<f64>()
        {
            return -1;
        }

        let ret_slice = unsafe { std::slice::from_raw_parts(returns, len) };

        match compute_performance_summary(ret_slice) {
            Ok(metrics) => {
                unsafe {
                    *out_metrics = metrics;
                }
                0
            }
            Err(_) => -1,
        }
    })
}

#[no_mangle]
pub extern "C" fn monika_sim_equity_and_drawdown_f64(
    returns: *const f64,
    len: usize,
    out_equity: *mut f64,
    out_drawdown: *mut f64,
    out_max_dd: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if returns.is_null()
            || out_equity.is_null()
            || out_drawdown.is_null()
            || out_max_dd.is_null()
            || len == 0
            || len > (isize::MAX as usize) / std::mem::size_of::<f64>()
        {
            return -1;
        }

        let ret_slice = unsafe { std::slice::from_raw_parts(returns, len) };
        let eq_slice = unsafe { std::slice::from_raw_parts_mut(out_equity, len) };
        let dd_slice = unsafe { std::slice::from_raw_parts_mut(out_drawdown, len) };

        match compute_equity_and_drawdown(ret_slice, eq_slice, dd_slice) {
            Ok(max_dd) => {
                unsafe {
                    *out_max_dd = max_dd;
                }
                0
            }
            Err(_) => -1,
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_compute_performance_summary() {
        let returns = vec![0.02, -0.01, 0.03, -0.01, 0.02];
        let summary = compute_performance_summary(&returns).unwrap();

        assert_eq!(summary.total_trades, 5);
        assert_eq!(summary.winning_trades, 3);
        assert_eq!(summary.losing_trades, 2);
        assert!((summary.win_rate_pct - 60.0).abs() < 1e-4);
        assert!((summary.profit_factor - (0.07 / 0.02)).abs() < 1e-4);
        assert!(summary.total_pnl_pct > 0.0);
    }

    #[test]
    fn test_compute_equity_and_drawdown() {
        let returns = vec![0.10, -0.05, -0.10, 0.20];
        let mut eq = vec![0.0; 4];
        let mut dd = vec![0.0; 4];

        let max_dd = compute_equity_and_drawdown(&returns, &mut eq, &mut dd).unwrap();
        // Bar 0: eq = 1.10, peak = 1.10, dd = 0.0
        // Bar 1: eq = 1.10 * 0.95 = 1.045, peak = 1.10, dd = (0.055 / 1.10) * 100 = 5.0%
        // Bar 2: eq = 1.045 * 0.90 = 0.9405, peak = 1.10, dd = (0.1595 / 1.10) * 100 = 14.5%
        // Bar 3: eq = 0.9405 * 1.20 = 1.1286, peak = 1.1286, dd = 0.0
        assert!((max_dd - 14.5).abs() < 1e-3);
    }

    #[test]
    fn test_monika_sim_performance_summary_c_abi_fail_closed() {
        let rets = [0.02, -0.01, 0.03];
        let mut metrics = PerformanceSummaryMetrics::default();

        assert_eq!(monika_sim_performance_summary_f64(std::ptr::null(), 3, &mut metrics), -1);
        assert_eq!(monika_sim_performance_summary_f64(rets.as_ptr(), 3, std::ptr::null_mut()), -1);
        assert_eq!(monika_sim_performance_summary_f64(rets.as_ptr(), 0, &mut metrics), -1);
        assert_eq!(monika_sim_performance_summary_f64(rets.as_ptr(), (i32::MAX as usize) + 1, &mut metrics), -1);
        assert_eq!(monika_sim_performance_summary_f64(rets.as_ptr(), 3, &mut metrics), 0);
        assert_eq!(metrics.total_trades, 3);
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY, f64::MAX, 1e200] {
            let bad_arr = [bad, bad];
            assert_eq!(monika_sim_performance_summary_f64(bad_arr.as_ptr(), 2, &mut metrics), -1);
        }

        // Empty, single all-win, all-zero, all-loss branches
        assert_eq!(compute_performance_summary(&[]).unwrap().total_trades, 0);
        let single = compute_performance_summary(&[0.05]).unwrap();
        assert_eq!(single.profit_factor, 10.0);
        assert_eq!(single.std_return, 0.0);
        assert_eq!(single.per_trade_sharpe, 0.0);
        assert_eq!(compute_performance_summary(&[0.0, 0.0]).unwrap().profit_factor, 0.0);
        assert!((compute_performance_summary(&[-0.05, -0.05]).unwrap().calmar_ratio + 1.0).abs() < 1e-12);
        assert_eq!(compute_performance_summary(&[-0.00005]).unwrap().calmar_ratio, 0.0);
    }

    #[test]
    fn test_monika_sim_equity_and_drawdown_c_abi_fail_closed() {
        let rets = [0.02, -0.01, 0.03];
        let mut eq = [0.0; 3];
        let mut dd = [0.0; 3];
        let mut max_dd = 0.0;

        assert_eq!(monika_sim_equity_and_drawdown_f64(std::ptr::null(), 3, eq.as_mut_ptr(), dd.as_mut_ptr(), &mut max_dd), -1);
        assert_eq!(monika_sim_equity_and_drawdown_f64(rets.as_ptr(), 3, std::ptr::null_mut(), dd.as_mut_ptr(), &mut max_dd), -1);
        assert_eq!(monika_sim_equity_and_drawdown_f64(rets.as_ptr(), 3, eq.as_mut_ptr(), std::ptr::null_mut(), &mut max_dd), -1);
        assert_eq!(monika_sim_equity_and_drawdown_f64(rets.as_ptr(), 3, eq.as_mut_ptr(), dd.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_sim_equity_and_drawdown_f64(rets.as_ptr(), 0, eq.as_mut_ptr(), dd.as_mut_ptr(), &mut max_dd), -1);
        assert_eq!(monika_sim_equity_and_drawdown_f64(rets.as_ptr(), 3, eq.as_mut_ptr(), dd.as_mut_ptr(), &mut max_dd), 0);
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY, f64::MAX] {
            let bad_arr = [bad, bad];
            assert_eq!(monika_sim_equity_and_drawdown_f64(bad_arr.as_ptr(), 2, eq.as_mut_ptr(), dd.as_mut_ptr(), &mut max_dd), -1);
        }
        assert!(compute_equity_and_drawdown(&[], &mut [], &mut []).is_err());
        assert!(compute_equity_and_drawdown(&rets, &mut [0.0; 2], &mut dd).is_err());
        assert!(compute_equity_and_drawdown(&[f64::MAX, f64::MAX], &mut [0.0; 2], &mut [0.0; 2]).is_err());
        let mut eq0 = [0.0; 2];
        let mut dd0 = [0.0; 2];
        assert!(compute_equity_and_drawdown(&[-1.0, 0.0], &mut eq0, &mut dd0).is_ok());
        assert_eq!(dd0[1], 100.0);
    }
}
