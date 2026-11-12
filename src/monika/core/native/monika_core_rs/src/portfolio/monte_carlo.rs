use super::prng::SplitMix64;
use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Equity Paths Evaluator
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct EquityPathsResult {
    pub max_drawdowns: Vec<f64>,
    pub final_equities: Vec<f64>,
    pub ruin_count: usize,
}

pub fn eval_equity_paths(
    sampled_matrix: &[f64],
    num_simulations: usize,
    n_trades: usize,
    initial_equity: f64,
    ruin_drawdown_pct: f64,
) -> Result<EquityPathsResult> {
    if sampled_matrix.len() != num_simulations * n_trades || num_simulations == 0 || n_trades == 0 {
        return Err(MonikaError::InvalidLength);
    }
    let mut out_max_dds = vec![0.0_f64; num_simulations];
    let mut out_final_eqs = vec![0.0_f64; num_simulations];
    let mut out_ruin_count = 0usize;

    let code = monika_eval_equity_paths_f64(
        sampled_matrix.as_ptr(),
        num_simulations,
        n_trades,
        initial_equity,
        ruin_drawdown_pct,
        out_max_dds.as_mut_ptr(),
        out_final_eqs.as_mut_ptr(),
        &mut out_ruin_count,
    );
    if code != 0 {
        return Err(MonikaError::MathError("Eval equity paths failed".into()));
    }
    Ok(EquityPathsResult {
        max_drawdowns: out_max_dds,
        final_equities: out_final_eqs,
        ruin_count: out_ruin_count,
    })
}

#[no_mangle]
pub extern "C" fn monika_eval_equity_paths_f64(
    sampled_matrix_ptr: *const f64,
    num_simulations: usize,
    n_trades: usize,
    initial_equity: f64,
    ruin_drawdown_pct: f64,
    out_max_dds_ptr: *mut f64,
    out_final_eqs_ptr: *mut f64,
    out_ruin_count_ptr: *mut usize,
) -> i32 {
    if sampled_matrix_ptr.is_null()
        || out_max_dds_ptr.is_null()
        || out_final_eqs_ptr.is_null()
        || out_ruin_count_ptr.is_null()
        || num_simulations == 0
        || n_trades == 0
    {
        return -1;
    }
    let mat = unsafe { slice::from_raw_parts(sampled_matrix_ptr, num_simulations * n_trades) };
    let out_max_dds = unsafe { slice::from_raw_parts_mut(out_max_dds_ptr, num_simulations) };
    let out_final_eqs = unsafe { slice::from_raw_parts_mut(out_final_eqs_ptr, num_simulations) };

    let ruin_barrier = initial_equity * (1.0 - ruin_drawdown_pct);
    let mut ruin_count: usize = 0;

    for sim in 0..num_simulations {
        let row = &mat[sim * n_trades..(sim + 1) * n_trades];
        let mut eq = initial_equity;
        let mut running_max = initial_equity;
        let mut max_dd = 0.0_f64;
        let mut min_eq = initial_equity;

        for &r in row {
            let mult = (1.0 + r).max(0.0);
            eq *= mult;
            if eq > running_max {
                running_max = eq;
            }
            if eq < min_eq {
                min_eq = eq;
            }
            if running_max > 0.0 {
                let dd = (running_max - eq) / running_max;
                if dd > max_dd {
                    max_dd = dd;
                }
            }
        }

        out_final_eqs[sim] = eq;
        out_max_dds[sim] = max_dd * 100.0;
        if max_dd >= ruin_drawdown_pct || min_eq < ruin_barrier {
            ruin_count += 1;
        }
    }

    unsafe {
        *out_ruin_count_ptr = ruin_count;
    }
    0
}

// ============================================================================
// Monte Carlo Simulation
// ============================================================================

pub fn monte_carlo_simulate(
    returns: &[f64],
    num_simulations: usize,
    initial_equity: f64,
    ruin_drawdown_pct: f64,
    mode_code: u32,
    block_size: usize,
    seed: u64,
) -> Result<EquityPathsResult> {
    let n_trades = returns.len();
    if n_trades == 0 || num_simulations == 0 {
        return Err(MonikaError::InvalidLength);
    }
    let mut out_max_dds = vec![0.0_f64; num_simulations];
    let mut out_final_eqs = vec![0.0_f64; num_simulations];
    let mut out_ruin_count = 0usize;

    let code = monika_monte_carlo_simulate_f64(
        returns.as_ptr(),
        n_trades,
        num_simulations,
        initial_equity,
        ruin_drawdown_pct,
        mode_code,
        block_size,
        seed,
        out_max_dds.as_mut_ptr(),
        out_final_eqs.as_mut_ptr(),
        &mut out_ruin_count,
    );
    if code != 0 {
        return Err(MonikaError::MathError("Monte Carlo simulation failed".into()));
    }
    Ok(EquityPathsResult {
        max_drawdowns: out_max_dds,
        final_equities: out_final_eqs,
        ruin_count: out_ruin_count,
    })
}

#[no_mangle]
pub extern "C" fn monika_monte_carlo_simulate_f64(
    returns_ptr: *const f64,
    n_trades: usize,
    num_simulations: usize,
    initial_equity: f64,
    ruin_drawdown_pct: f64,
    mode_code: u32,
    block_size: usize,
    seed: u64,
    out_max_dds_ptr: *mut f64,
    out_final_eqs_ptr: *mut f64,
    out_ruin_count_ptr: *mut usize,
) -> i32 {
    if returns_ptr.is_null()
        || out_max_dds_ptr.is_null()
        || out_final_eqs_ptr.is_null()
        || out_ruin_count_ptr.is_null()
        || n_trades == 0
        || num_simulations == 0
    {
        return -1;
    }
    let returns = unsafe { slice::from_raw_parts(returns_ptr, n_trades) };
    let out_max_dds = unsafe { slice::from_raw_parts_mut(out_max_dds_ptr, num_simulations) };
    let out_final_eqs = unsafe { slice::from_raw_parts_mut(out_final_eqs_ptr, num_simulations) };

    let mut rng = SplitMix64::new(seed ^ 0xA5A5_5A5A_F0F0_0F0F);
    let mut buf = returns.to_vec();
    let ruin_barrier = initial_equity * (1.0 - ruin_drawdown_pct);
    let mut ruin_count: usize = 0;
    let b_size = block_size.max(2);

    for sim in 0..num_simulations {
        let mut eq = initial_equity;
        let mut running_max = initial_equity;
        let mut max_dd = 0.0_f64;
        let mut min_eq = initial_equity;

        if mode_code == 0 {
            // Permutation (Fisher-Yates in-place shuffle)
            for i in (1..n_trades).rev() {
                let j = rng.next_usize(i + 1);
                buf.swap(i, j);
            }
            for &r in &buf {
                let mult = (1.0 + r).max(0.0);
                eq *= mult;
                if eq > running_max {
                    running_max = eq;
                }
                if eq < min_eq {
                    min_eq = eq;
                }
                if running_max > 0.0 {
                    let dd = (running_max - eq) / running_max;
                    if dd > max_dd {
                        max_dd = dd;
                    }
                }
            }
        } else if mode_code == 1 {
            // Bootstrap with replacement
            for _ in 0..n_trades {
                let r = returns[rng.next_usize(n_trades)];
                let mult = (1.0 + r).max(0.0);
                eq *= mult;
                if eq > running_max {
                    running_max = eq;
                }
                if eq < min_eq {
                    min_eq = eq;
                }
                if running_max > 0.0 {
                    let dd = (running_max - eq) / running_max;
                    if dd > max_dd {
                        max_dd = dd;
                    }
                }
            }
        } else {
            // Circular Block Bootstrap
            let mut generated = 0usize;
            while generated < n_trades {
                let start_idx = rng.next_usize(n_trades);
                for b in 0..b_size {
                    if generated >= n_trades {
                        break;
                    }
                    let r = returns[(start_idx + b) % n_trades];
                    let mult = (1.0 + r).max(0.0);
                    eq *= mult;
                    if eq > running_max {
                        running_max = eq;
                    }
                    if eq < min_eq {
                        min_eq = eq;
                    }
                    if running_max > 0.0 {
                        let dd = (running_max - eq) / running_max;
                        if dd > max_dd {
                            max_dd = dd;
                        }
                    }
                    generated += 1;
                }
            }
        }

        out_final_eqs[sim] = eq;
        out_max_dds[sim] = max_dd * 100.0;
        if max_dd >= ruin_drawdown_pct || min_eq < ruin_barrier {
            ruin_count += 1;
        }
    }

    unsafe {
        *out_ruin_count_ptr = ruin_count;
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_monte_carlo_positive_equity() {
        let returns = [0.01, -0.005, 0.02, 0.015, -0.01];
        let res = monte_carlo_simulate(&returns, 10, 10000.0, 0.20, 0, 2, 42).unwrap();
        assert_eq!(res.final_equities.len(), 10);
        for &eq in &res.final_equities {
            assert!(eq > 0.0);
        }
    }
}
