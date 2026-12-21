use crate::error::ffi_guard_i32;
use crate::ffi_check::valid_ptr_len;

#[repr(C)]
#[derive(Debug, Clone, Copy)]
pub struct CWeeklyRobustnessOut {
    pub pf_lcb_95: f64,
    pub mc_var95_dd: f64,
    pub mc_var99_dd: f64,
    pub risk_of_ruin_prob: f64,
}

#[inline]
fn splitmix64(state: &mut u64) -> u64 {
    *state = state.wrapping_add(0x9E37_79B9_7F4A_7C15);
    let mut z = *state;
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    z ^ (z >> 31)
}

#[inline]
fn rand_bounded(state: &mut u64, n: usize) -> usize {
    ((splitmix64(state) as u128 * (n as u128)) >> 64) as usize
}

fn percentile_linear(sorted: &[f64], q_pct: f64) -> f64 {
    let n = sorted.len();
    if n == 0 {
        return 0.0;
    }
    if n == 1 {
        return sorted[0];
    }
    let pos = (q_pct / 100.0) * ((n - 1) as f64);
    let lo = pos.floor() as usize;
    let hi = (lo + 1).min(n - 1);
    let frac = pos - (lo as f64);
    if sorted[lo] == sorted[hi] {
        sorted[lo]
    } else {
        sorted[lo] * (1.0 - frac) + sorted[hi] * frac
    }
}

fn percentile_lower(sorted: &[f64], q_pct: f64) -> f64 {
    let n = sorted.len();
    if n == 0 {
        return 0.0;
    }
    let idx = (((q_pct / 100.0) * ((n - 1) as f64)).floor() as usize).min(n - 1);
    sorted[idx]
}

#[no_mangle]
pub extern "C" fn monika_weekly_bootstrap_and_mc_f64(
    weekly_rets_ptr: *const f64,
    n_weeks: usize,
    trade_rets_ptr: *const f64,
    n_trades: usize,
    bootstrap_iters: usize,
    mc_iters: usize,
    ruin_dd_pct: f64,
    seed: u64,
    out_ptr: *mut CWeeklyRobustnessOut,
) -> i32 {
    ffi_guard_i32(&mut || {
        if n_weeks == 0
            || n_trades == 0
            || !ruin_dd_pct.is_finite()
            || !valid_ptr_len(weekly_rets_ptr, n_weeks)
            || !valid_ptr_len(trade_rets_ptr, n_trades)
            || !valid_ptr_len(out_ptr, 1)
        {
            return -1;
        }
        let weekly = unsafe { std::slice::from_raw_parts(weekly_rets_ptr, n_weeks) };
        let trades = unsafe { std::slice::from_raw_parts(trade_rets_ptr, n_trades) };
        if weekly.iter().any(|v| !v.is_finite()) || trades.iter().any(|v| !v.is_finite()) {
            return -1;
        }
        let mut rng = seed ^ 0xA076_1D64_78BD_642F;
        let n_boot = bootstrap_iters.max(1);
        let mut boot_pfs = Vec::with_capacity(n_boot);
        for _ in 0..n_boot {
            let mut pos = 0.0;
            let mut neg = 0.0;
            for _ in 0..n_weeks {
                let r = weekly[rand_bounded(&mut rng, n_weeks)];
                if r > 0.0 {
                    pos += r;
                } else if r < 0.0 {
                    neg += r.abs();
                }
            }
            let pf = if neg > 1e-12 {
                pos / neg
            } else if pos > 0.0 {
                f64::INFINITY
            } else {
                0.0
            };
            boot_pfs.push(pf);
        }
        boot_pfs.sort_by(f64::total_cmp);
        let pf_lcb_95 = percentile_lower(&boot_pfs, 5.0);

        let n_mc = mc_iters.max(1);
        let mut perm = trades.to_vec();
        let mut max_dds = Vec::with_capacity(n_mc);
        let mut ruin_hits = 0usize;
        for _ in 0..n_mc {
            for i in (1..n_trades).rev() {
                let j = rand_bounded(&mut rng, i + 1);
                perm.swap(i, j);
            }
            let mut eq = 1.0_f64;
            let mut peak = 1.0_f64;
            let mut max_dd = 0.0_f64;
            for &r in &perm {
                eq *= (1.0 + r).max(0.01);
                if eq > peak {
                    peak = eq;
                }
                let dd = ((peak - eq) / peak) * 100.0;
                if dd > max_dd {
                    max_dd = dd;
                }
            }
            if max_dd >= ruin_dd_pct {
                ruin_hits += 1;
            }
            max_dds.push(max_dd);
        }
        max_dds.sort_by(f64::total_cmp);
        let res = CWeeklyRobustnessOut {
            pf_lcb_95,
            mc_var95_dd: percentile_linear(&max_dds, 95.0),
            mc_var99_dd: percentile_linear(&max_dds, 99.0),
            risk_of_ruin_prob: (ruin_hits as f64) / (n_mc as f64),
        };
        unsafe { *out_ptr = res };
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_weekly_bootstrap_and_guards() {
        let weekly = [0.02, -0.01, 0.03, 0.015, -0.005, 0.01];
        let trades = [0.01, -0.02, 0.03, -0.01, 0.015, 0.005];
        let mut out = CWeeklyRobustnessOut {
            pf_lcb_95: 0.0,
            mc_var95_dd: 0.0,
            mc_var99_dd: 0.0,
            risk_of_ruin_prob: 0.0,
        };
        assert_eq!(
            monika_weekly_bootstrap_and_mc_f64(
                weekly.as_ptr(), weekly.len(), trades.as_ptr(), trades.len(), 200, 200, 15.0, 42, &mut out
            ),
            0
        );
        assert!(out.pf_lcb_95 > 0.0 && out.mc_var99_dd >= out.mc_var95_dd);
        let all_pos = [0.02, 0.01, 0.03];
        assert_eq!(
            monika_weekly_bootstrap_and_mc_f64(
                all_pos.as_ptr(), 3, trades.as_ptr(), trades.len(), 50, 50, 10.0, 7, &mut out
            ),
            0
        );
        assert!(out.pf_lcb_95.is_infinite());
        assert_eq!(
            monika_weekly_bootstrap_and_mc_f64(
                core::ptr::null(), 0, trades.as_ptr(), trades.len(), 50, 50, 10.0, 7, &mut out
            ),
            -1
        );
        // Cover quantile n=0/n=1/tie, mean n=0, NaN guard, negative-only weekly returns (pf=0), ruin hit
        assert_eq!(percentile_linear(&[], 50.0), 0.0);
        assert_eq!(percentile_linear(&[3.0], 50.0), 3.0);
        assert_eq!(percentile_linear(&[2.0, 2.0, 2.0], 50.0), 2.0);
        assert_eq!(percentile_lower(&[], 50.0), 0.0);
        let nan_w = [0.01, f64::NAN];
        assert_eq!(
            monika_weekly_bootstrap_and_mc_f64(
                nan_w.as_ptr(), 2, trades.as_ptr(), trades.len(), 10, 10, 10.0, 7, &mut out
            ),
            -1
        );
        let all_neg = [-0.2, -0.3, -0.1];
        assert_eq!(
            monika_weekly_bootstrap_and_mc_f64(
                all_neg.as_ptr(), 3, all_neg.as_ptr(), 3, 50, 50, 10.0, 7, &mut out
            ),
            0
        );
        assert_eq!(out.pf_lcb_95, 0.0);
        assert!(out.risk_of_ruin_prob > 0.0);
        // Zero weekly returns hit r==0 branch and pos==0&&neg==0 PF=0 branch
        let zeros = [0.0, 0.0, 0.0];
        assert_eq!(
            monika_weekly_bootstrap_and_mc_f64(
                zeros.as_ptr(), 3, trades.as_ptr(), trades.len(), 10, 10, 10.0, 7, &mut out
            ),
            0
        );
        assert_eq!(out.pf_lcb_95, 0.0);
    }
}
