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
    let Some(mat_len) = num_simulations.checked_mul(n_trades) else {
        return Err(MonikaError::InvalidLength);
    };
    if sampled_matrix.len() != mat_len || num_simulations == 0 || n_trades == 0 {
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
    crate::error::ffi_guard(-1, || {
        if sampled_matrix_ptr.is_null()
        || out_max_dds_ptr.is_null()
        || out_final_eqs_ptr.is_null()
        || out_ruin_count_ptr.is_null()
        || num_simulations == 0
        || n_trades == 0
        || !initial_equity.is_finite()
        || initial_equity <= 0.0
        || !ruin_drawdown_pct.is_finite()
        || ruin_drawdown_pct < 0.0
        || ruin_drawdown_pct > 1.0
    {
        return -1;
    }
    let Some(mat_len) = num_simulations.checked_mul(n_trades) else {
        return -1;
    };
    let mat = unsafe { slice::from_raw_parts(sampled_matrix_ptr, mat_len) };
    let out_max_dds = unsafe { slice::from_raw_parts_mut(out_max_dds_ptr, num_simulations) };
    let out_final_eqs = unsafe { slice::from_raw_parts_mut(out_final_eqs_ptr, num_simulations) };

    if !mat.iter().all(|v| v.is_finite()) {
        return -1;
    }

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
            if !eq.is_finite() {
                return -1;
            }
            if eq > running_max {
                running_max = eq;
            }
            if eq < min_eq {
                min_eq = eq;
            }
            let dd = (running_max - eq) / running_max;
            if dd > max_dd {
                max_dd = dd;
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
    })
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

struct McPathTracker {
    eq: f64,
    running_max: f64,
    max_dd: f64,
    min_eq: f64,
    overflowed: bool,
    log_eq: f64,
    max_log_eq: f64,
}

impl McPathTracker {
    #[inline]
    fn new(initial_equity: f64) -> Self {
        Self {
            eq: initial_equity,
            running_max: initial_equity,
            max_dd: 0.0,
            min_eq: initial_equity,
            overflowed: false,
            log_eq: 0.0,
            max_log_eq: 0.0,
        }
    }

    #[inline]
    fn step(&mut self, r: f64) {
        let mult = (1.0 + r).max(0.0);
        if mult == 0.0 {
            self.eq = 0.0;
            self.min_eq = 0.0;
            self.max_dd = 1.0;
            self.overflowed = false;
            return;
        }
        if !self.overflowed {
            let next_eq = self.eq * mult;
            if next_eq.is_finite() {
                self.eq = next_eq;
                if self.eq > self.running_max {
                    self.running_max = self.eq;
                }
                if self.eq < self.min_eq {
                    self.min_eq = self.eq;
                }
                let dd = (self.running_max - self.eq) / self.running_max;
                if dd > self.max_dd {
                    self.max_dd = dd;
                }
                return;
            }
            self.overflowed = true;
            self.log_eq = self.eq.ln() + mult.ln();
            self.max_log_eq = self.running_max.ln().max(self.log_eq);
        } else {
            self.log_eq += mult.ln();
            if self.log_eq > self.max_log_eq {
                self.max_log_eq = self.log_eq;
            }
        }
        let dd = 1.0 - (self.log_eq - self.max_log_eq).exp();
        if dd > self.max_dd {
            self.max_dd = dd;
        }
        if self.log_eq < 709.78 {
            let cur_eq = self.log_eq.exp();
            if cur_eq < self.min_eq {
                self.min_eq = cur_eq;
            }
        }
    }

    #[inline]
    fn finish(&self) -> (f64, f64, f64) {
        let final_eq = if self.overflowed {
            if self.log_eq >= 709.78 {
                f64::MAX
            } else {
                self.log_eq.exp()
            }
        } else {
            self.eq
        };
        (final_eq, self.max_dd, self.min_eq)
    }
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
    crate::error::ffi_guard(-1, || {
        if returns_ptr.is_null()
        || out_max_dds_ptr.is_null()
        || out_final_eqs_ptr.is_null()
        || out_ruin_count_ptr.is_null()
        || n_trades == 0
        || num_simulations == 0
        || !initial_equity.is_finite()
        || initial_equity <= 0.0
        || !ruin_drawdown_pct.is_finite()
        || ruin_drawdown_pct < 0.0
        || ruin_drawdown_pct > 1.0
        || mode_code > 2
        || num_simulations.checked_mul(n_trades).is_none()
    {
        return -1;
    }
    let returns = unsafe { slice::from_raw_parts(returns_ptr, n_trades) };
    let out_max_dds = unsafe { slice::from_raw_parts_mut(out_max_dds_ptr, num_simulations) };
    let out_final_eqs = unsafe { slice::from_raw_parts_mut(out_final_eqs_ptr, num_simulations) };

    if !returns.iter().all(|v| v.is_finite()) {
        return -1;
    }

    let ruin_barrier = initial_equity * (1.0 - ruin_drawdown_pct);
    let b_size = block_size.max(2).min(n_trades);
    let n_threads = crate::parallel::resolve_thread_count(num_simulations, 64);
    let chunk = num_simulations.div_ceil(n_threads);
    let ruin_total = std::sync::atomic::AtomicUsize::new(0);

    std::thread::scope(|s| {
        for (ci, (dd_chunk, eq_chunk)) in out_max_dds
            .chunks_mut(chunk)
            .zip(out_final_eqs.chunks_mut(chunk))
            .enumerate()
        {
            let sim_base = ci * chunk;
            let ruin_ref = &ruin_total;
            s.spawn(move || {
                let mut buf = vec![0.0_f64; n_trades];
                let mut local_ruin = 0usize;
                for local_i in 0..dd_chunk.len() {
                    let sim = sim_base + local_i;
                    // Thread-count invariant per-path PRNG seed.
                    let mut rng = SplitMix64::new(
                        seed ^ 0xA5A5_5A5A_F0F0_0F0F ^ (sim as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15),
                    );
                    let mut tracker = McPathTracker::new(initial_equity);

                    if mode_code == 0 {
                        buf.copy_from_slice(returns);
                        for i in (1..n_trades).rev() {
                            let j = rng.next_usize(i + 1);
                            buf.swap(i, j);
                        }
                        for &r in &buf {
                            tracker.step(r);
                        }
                    } else if mode_code == 1 {
                        for _ in 0..n_trades {
                            tracker.step(returns[rng.next_usize(n_trades)]);
                        }
                    } else {
                        let mut generated = 0usize;
                        while generated < n_trades {
                            let start_idx = rng.next_usize(n_trades);
                            for b in 0..b_size {
                                if generated >= n_trades {
                                    break;
                                }
                                tracker.step(returns[(start_idx + b) % n_trades]);
                                generated += 1;
                            }
                        }
                    }

                    let (final_eq, max_dd, min_eq) = tracker.finish();
                    eq_chunk[local_i] = final_eq;
                    dd_chunk[local_i] = max_dd * 100.0;
                    if max_dd >= ruin_drawdown_pct || min_eq < ruin_barrier {
                        local_ruin += 1;
                    }
                }
                ruin_ref.fetch_add(local_ruin, std::sync::atomic::Ordering::Relaxed);
            });
        }
    });

    unsafe {
        *out_ruin_count_ptr = ruin_total.load(std::sync::atomic::Ordering::Relaxed);
    }
    0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_monte_carlo_positive_equity_all_modes() {
        let returns = [0.01, -0.005, 0.02, 0.015, -0.01];
        for mode in [0u32, 1, 2] {
            let res = monte_carlo_simulate(&returns, 10, 10000.0, 0.20, mode, 2, 42).unwrap();
            assert_eq!(res.final_equities.len(), 10);
            for &eq in &res.final_equities {
                assert!(eq > 0.0);
            }
        }
        // Ruin detection
        let crash = [-0.6, -0.6];
        let res_ruin = eval_equity_paths(&crash, 1, 2, 100.0, 0.5).unwrap();
        assert_eq!(res_ruin.ruin_count, 1);
    }

    #[test]
    fn test_monte_carlo_c_abi_fail_closed() {
        let returns = [0.01, -0.01, 0.02];
        let mut dds = [0.0; 2];
        let mut eqs = [0.0; 2];
        let mut ruin = 0usize;

        // eval_equity_paths nulls / len=0 / overflow / invalid params / NaN / +Inf / -Inf
        assert_eq!(monika_eval_equity_paths_f64(std::ptr::null(), 1, 3, 100.0, 0.5, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_eval_equity_paths_f64(returns.as_ptr(), 1, 3, 100.0, 0.5, std::ptr::null_mut(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_eval_equity_paths_f64(returns.as_ptr(), 1, 3, 100.0, 0.5, dds.as_mut_ptr(), std::ptr::null_mut(), &mut ruin), -1);
        assert_eq!(monika_eval_equity_paths_f64(returns.as_ptr(), 1, 3, 100.0, 0.5, dds.as_mut_ptr(), eqs.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_eval_equity_paths_f64(returns.as_ptr(), 0, 3, 100.0, 0.5, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_eval_equity_paths_f64(returns.as_ptr(), 1, 0, 100.0, 0.5, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_eval_equity_paths_f64(returns.as_ptr(), usize::MAX, 2, 100.0, 0.5, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_eval_equity_paths_f64(returns.as_ptr(), 1, 3, 0.0, 0.5, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_eval_equity_paths_f64(returns.as_ptr(), 1, 3, -10.0, 0.5, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_eval_equity_paths_f64(returns.as_ptr(), 1, 3, f64::NAN, 0.5, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_eval_equity_paths_f64(returns.as_ptr(), 1, 3, f64::INFINITY, 0.5, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        for bad_r in [-0.1, 1.1, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert_eq!(monika_eval_equity_paths_f64(returns.as_ptr(), 1, 3, 100.0, bad_r, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
            assert_eq!(monika_monte_carlo_simulate_f64(returns.as_ptr(), 3, 2, 100.0, bad_r, 0, 2, 42, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        }

        // monte_carlo_simulate nulls / len=0 / overflow / invalid mode / NaN / +Inf / -Inf
        assert_eq!(monika_monte_carlo_simulate_f64(std::ptr::null(), 3, 2, 100.0, 0.5, 0, 2, 42, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_monte_carlo_simulate_f64(returns.as_ptr(), 3, 2, 100.0, 0.5, 0, 2, 42, std::ptr::null_mut(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_monte_carlo_simulate_f64(returns.as_ptr(), 3, 2, 100.0, 0.5, 0, 2, 42, dds.as_mut_ptr(), std::ptr::null_mut(), &mut ruin), -1);
        assert_eq!(monika_monte_carlo_simulate_f64(returns.as_ptr(), 3, 2, 100.0, 0.5, 0, 2, 42, dds.as_mut_ptr(), eqs.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_monte_carlo_simulate_f64(returns.as_ptr(), 0, 2, 100.0, 0.5, 0, 2, 42, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_monte_carlo_simulate_f64(returns.as_ptr(), 3, 0, 100.0, 0.5, 0, 2, 42, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_monte_carlo_simulate_f64(returns.as_ptr(), 3, usize::MAX, 100.0, 0.5, 0, 2, 42, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_monte_carlo_simulate_f64(returns.as_ptr(), 3, 2, 0.0, 0.5, 0, 2, 42, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_monte_carlo_simulate_f64(returns.as_ptr(), 3, 2, f64::NAN, 0.5, 0, 2, 42, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_monte_carlo_simulate_f64(returns.as_ptr(), 3, 2, f64::INFINITY, 0.5, 0, 2, 42, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_monte_carlo_simulate_f64(returns.as_ptr(), 3, 2, 100.0, 0.5, 99, 2, 42, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);

        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bad_rets = [0.01, bad, 0.02];
            assert_eq!(monika_eval_equity_paths_f64(bad_rets.as_ptr(), 1, 3, 100.0, 0.5, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
            assert_eq!(monika_monte_carlo_simulate_f64(bad_rets.as_ptr(), 3, 2, 100.0, 0.5, 0, 2, 42, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        }

        // Eq overflow to Inf in eval_equity_paths_f64 -> -1; monte_carlo_simulate_f64 uses log-space overflow guard
        let huge_rets = [1e10, 1e10];
        assert_eq!(monika_eval_equity_paths_f64(huge_rets.as_ptr(), 1, 2, 1e300, 0.5, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), -1);
        assert_eq!(monika_monte_carlo_simulate_f64(huge_rets.as_ptr(), 2, 1, 1e300, 0.5, 0, 2, 42, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), 0);
        assert_eq!(eqs[0], f64::MAX);
        assert!(dds[0].is_finite());

        // Extreme compounding [0.99; 1000] and post-overflow drawdown + recovery below 709.78 + mult == 0 wipeout
        let extreme = [0.99; 1000];
        assert_eq!(monika_monte_carlo_simulate_f64(extreme.as_ptr(), extreme.len(), 2, 10000.0, 0.5, 0, 2, 7, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), 0);
        assert!(eqs.iter().all(|v| v.is_finite()) && dds.iter().all(|v| v.is_finite()));

        let overflow_recover = [1e10, 1e10, -0.5, -0.999999999999];
        let mut dds_ov = [0.0; 24];
        let mut eqs_ov = [0.0; 24];
        assert_eq!(monika_monte_carlo_simulate_f64(overflow_recover.as_ptr(), overflow_recover.len(), 24, 1e300, 0.5, 0, 2, 9, dds_ov.as_mut_ptr(), eqs_ov.as_mut_ptr(), &mut ruin), 0);
        // Deterministic McPathTracker unit assertions covering overflow, post-overflow step, recovery < 709.78, and wipeout
        let mut tracker = McPathTracker::new(1e300);
        tracker.step(1e10);
        tracker.step(1e10);
        tracker.step(-0.9999999999999999);
        tracker.step(-0.999999);
        let (rec_eq, rec_dd, rec_min) = tracker.finish();
        assert!(rec_eq.is_finite() && rec_eq < f64::MAX && rec_dd > 0.0 && rec_min < 1e300);

        let wipeout = [-1.0, 0.5];
        assert_eq!(monika_monte_carlo_simulate_f64(wipeout.as_ptr(), wipeout.len(), 1, 100.0, 0.5, 1, 2, 11, dds.as_mut_ptr(), eqs.as_mut_ptr(), &mut ruin), 0);
        assert_eq!(eqs[0], 0.0);
        assert!((dds[0] - 100.0).abs() < 1e-9);
        assert_eq!(ruin, 1);

        assert!(eval_equity_paths(&returns, usize::MAX, 2, 100.0, 0.5).is_err());
        assert!(eval_equity_paths(&returns, 0, 0, 100.0, 0.5).is_err());
        assert!(eval_equity_paths(&returns, 1, 3, -1.0, 0.5).is_err());
        // Cover drawdown & ruin inside eval_equity_paths (lines 111, 116-117, 124) plus non-ruin recovery path
        let dd_res = eval_equity_paths(&[-0.6, -0.5], 1, 2, 100.0, 0.5).unwrap();
        assert_eq!(dd_res.ruin_count, 1);
        assert!(dd_res.max_drawdowns[0] >= 50.0);
        let ok_res = eval_equity_paths(&[0.5, -0.1, 0.2], 1, 3, 100.0, 0.5).unwrap();
        assert_eq!(ok_res.ruin_count, 0);
        assert!(ok_res.final_equities[0] > 100.0);
        assert!(monte_carlo_simulate(&[], 2, 100.0, 0.5, 0, 2, 42).is_err());
        assert!(monte_carlo_simulate(&returns, 2, -1.0, 0.5, 0, 2, 42).is_err());
    }
}
