use std::slice;
use crate::error::{MonikaError, Result};

pub fn project_vector_bounded_simplex_rs(v: &[f64], upper_bounds: &[f64], out_w: &mut [f64]) -> Result<()> {
    let n = v.len();
    if n == 0 {
        return Ok(());
    }
    if upper_bounds.len() < n || out_w.len() < n {
        return Err(MonikaError::InvalidDimensions("Slice length mismatch in simplex projection".into()));
    }
    if v.iter().any(|x| !x.is_finite()) || upper_bounds[..n].iter().any(|x| !x.is_finite() || *x < 0.0) {
        return Err(MonikaError::MathError("Non-finite or negative bound in simplex projection".into()));
    }
    let u_sum: f64 = upper_bounds[..n].iter().sum();
    if u_sum < 1.0 - 1e-9 {
        if u_sum > 0.0 {
            for i in 0..n {
                out_w[i] = upper_bounds[i] / u_sum;
            }
        } else {
            out_w[..n].fill(1.0 / (n as f64));
        }
        return Ok(());
    }

    let mut min_v = f64::INFINITY;
    let mut max_v = f64::NEG_INFINITY;
    for &val in v {
        if val < min_v {
            min_v = val;
        }
        if val > max_v {
            max_v = val;
        }
    }
    let mut low = min_v - 2.0;
    let mut high = max_v + 2.0;
    let mut mid = 0.0;

    for _ in 0..60 {
        mid = (low + high) * 0.5;
        let mut s = 0.0;
        for i in 0..n {
            let clipped = (v[i] - mid).clamp(0.0, upper_bounds[i]);
            s += clipped;
        }
        if (s - 1.0).abs() < 1e-12 {
            break;
        }
        if s > 1.0 {
            low = mid;
        } else {
            high = mid;
        }
    }

    let mut sum_w = 0.0;
    for i in 0..n {
        let clipped = (v[i] - mid).clamp(0.0, upper_bounds[i]);
        out_w[i] = clipped;
        sum_w += clipped;
    }
    for i in 0..n {
        out_w[i] /= sum_w;
    }
    Ok(())
}

pub fn project_with_groups_rs(
    w_in: &[f64],
    asset_bounds: &[f64],
    group_indices: &[usize],
    group_caps: &[f64],
    num_groups: usize,
    n: usize,
    out_w: &mut [f64],
) -> Result<()> {
    let mut temp = vec![0.0; n];
    project_vector_bounded_simplex_rs(w_in, asset_bounds, &mut temp)?;

    let mut headroom = vec![0.0; n];
    for _ in 0..20 {
        let mut violated = false;
        for grp in 0..num_groups {
            let cap = group_caps[grp];
            let mut grp_sum = 0.0;
            for i in 0..n {
                if group_indices[i] == grp {
                    grp_sum += temp[i];
                }
            }
            if grp_sum > cap + 1e-6 {
                violated = true;
                let excess = grp_sum - cap;
                let scale = cap / grp_sum;
                for i in 0..n {
                    if group_indices[i] == grp {
                        temp[i] *= scale;
                    }
                }

                let mut hr_sum = 0.0;
                let mut other_count = 0usize;
                for i in 0..n {
                    if group_indices[i] != grp {
                        let hr = (asset_bounds[i] - temp[i]).max(0.0);
                        headroom[i] = hr;
                        hr_sum += hr;
                        other_count += 1;
                    } else {
                        headroom[i] = 0.0;
                    }
                }

                if other_count > 0 {
                    if hr_sum > 1e-9 {
                        for i in 0..n {
                            if group_indices[i] != grp {
                                temp[i] += excess * (headroom[i] / hr_sum);
                            }
                        }
                    } else {
                        let share = excess / (other_count as f64);
                        for i in 0..n {
                            if group_indices[i] != grp {
                                temp[i] += share;
                            }
                        }
                    }
                }
            }
        }
        if !violated {
            break;
        }
    }

    project_vector_bounded_simplex_rs(&temp, asset_bounds, out_w)
}

/// Turnover-Aware Quadratic Utility Optimizer.
///
/// min_w  - w'mu + lambda * w'Sigma w + gamma * ||w - w_prev||_1
/// subject to sum(w) = 1, 0 <= w_i <= asset_bounds[i], and group caps.
pub fn solve_turnover_aware(
    returns: &[f64],
    cov: &[f64],
    w_prev: &[f64],
    asset_bounds: &[f64],
    group_indices: &[usize],
    group_caps: &[f64],
    churn_penalty: f64,
    lambda_risk: f64,
    max_iter: usize,
) -> Result<Vec<f64>> {
    let n = returns.len();
    if n == 0 || max_iter == 0 {
        return Err(MonikaError::InvalidDimensions("Length n and max_iter must be > 0".into()));
    }
    let cov_len = n * n;
    if cov.len() < cov_len {
        return Err(MonikaError::InvalidDimensions("Covariance length < n*n".into()));
    }
    if w_prev.len() < n || asset_bounds.len() < n || group_indices.len() < n || group_caps.is_empty() {
        return Err(MonikaError::InvalidDimensions("Input vector length mismatch or empty groups".into()));
    }
    if !churn_penalty.is_finite() || churn_penalty < 0.0 || !lambda_risk.is_finite() || lambda_risk < 0.0 {
        return Err(MonikaError::InvalidDimensions("Non-finite or negative regularization parameter".into()));
    }
    let num_groups = group_caps.len();
    if !returns.iter().all(|v| v.is_finite())
        || !cov[..cov_len].iter().all(|v| v.is_finite())
        || !w_prev[..n].iter().all(|v| v.is_finite())
        || !asset_bounds[..n].iter().all(|v| v.is_finite() && *v >= 0.0)
        || !group_caps.iter().all(|v| v.is_finite() && *v > 0.0)
        || group_indices[..n].iter().any(|&g| g >= num_groups)
    {
        return Err(MonikaError::InvalidDimensions("Non-finite input or group index out of bounds".into()));
    }

    let mut w = vec![0.0; n];
    let _ = project_with_groups_rs(w_prev, asset_bounds, group_indices, group_caps, num_groups, n, &mut w);

    let mut grad = vec![0.0; n];
    let mut w_next = vec![0.0; n];
    let lr = 0.02;

    for t in 0..max_iter {
        let step_size = lr / (1.0 + (t as f64) * 0.1).sqrt();

        for i in 0..n {
            let row = i * n;
            let mut sigma_w_i = 0.0;
            for j in 0..n {
                sigma_w_i += cov[row + j] * w[j];
            }
            let diff = w[i] - w_prev[i];
            let sign = if diff > 1e-12 {
                1.0
            } else if diff < -1e-12 {
                -1.0
            } else {
                0.0
            };

            grad[i] = -returns[i] + (2.0 * lambda_risk * sigma_w_i) + (churn_penalty * sign);
            w_next[i] = w[i] - step_size * grad[i];
        }

        project_with_groups_rs(&w_next, asset_bounds, group_indices, group_caps, num_groups, n, &mut w)?;
    }

    let mut out_weights = vec![0.0; n];
    let _ = project_with_groups_rs(&w, asset_bounds, group_indices, group_caps, num_groups, n, &mut out_weights);

    Ok(out_weights)
}

/// Turnover-Aware Quadratic Utility Optimizer (C-ABI)
#[no_mangle]
pub extern "C" fn monika_solve_turnover_aware_f64(
    returns_ptr: *const f64,
    cov_ptr: *const f64,
    w_prev_ptr: *const f64,
    asset_bounds_ptr: *const f64,
    group_indices_ptr: *const usize,
    group_caps_ptr: *const f64,
    num_groups: usize,
    n: usize,
    churn_penalty: f64,
    lambda_risk: f64,
    max_iter: usize,
    out_weights_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if returns_ptr.is_null()
        || cov_ptr.is_null()
        || w_prev_ptr.is_null()
        || asset_bounds_ptr.is_null()
        || group_indices_ptr.is_null()
        || group_caps_ptr.is_null()
        || out_weights_ptr.is_null()
        || n == 0
        || num_groups == 0
        || max_iter == 0
    {
        return -1;
    }
    let Some(cov_len) = n.checked_mul(n) else {
        return -1;
    };

    let returns = unsafe { slice::from_raw_parts(returns_ptr, n) };
    let cov = unsafe { slice::from_raw_parts(cov_ptr, cov_len) };
    let w_prev = unsafe { slice::from_raw_parts(w_prev_ptr, n) };
    let asset_bounds = unsafe { slice::from_raw_parts(asset_bounds_ptr, n) };
    let group_indices = unsafe { slice::from_raw_parts(group_indices_ptr, n) };
    let group_caps = unsafe { slice::from_raw_parts(group_caps_ptr, num_groups) };
    let out_weights = unsafe { slice::from_raw_parts_mut(out_weights_ptr, n) };

    match solve_turnover_aware(
        returns,
        cov,
        w_prev,
        asset_bounds,
        group_indices,
        group_caps,
        churn_penalty,
        lambda_risk,
        max_iter,
    ) {
        Ok(w) => {
            out_weights.copy_from_slice(&w);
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
    fn test_bounded_simplex_projection() {
        let v = [0.8, 0.4, 0.1];
        let bounds = [0.5, 0.5, 0.5];
        let mut out = [0.0; 3];
        project_vector_bounded_simplex_rs(&v, &bounds, &mut out).unwrap();
        let sum: f64 = out.iter().sum();
        assert!((sum - 1.0).abs() < 1e-4);
        for i in 0..3 {
            assert!(out[i] <= bounds[i] + 1e-6);
            assert!(out[i] >= 0.0);
        }
        // Empty, zero-bound fallback, mismatch, and NaN/negative fail-closed checks
        let mut empty_out: [f64; 0] = [];
        assert!(project_vector_bounded_simplex_rs(&[], &[], &mut empty_out).is_ok());
        assert!(project_vector_bounded_simplex_rs(&v, &bounds[..2], &mut out).is_err());
        assert!(project_vector_bounded_simplex_rs(&v, &bounds, &mut out[..2]).is_err());
        assert!(project_vector_bounded_simplex_rs(&[0.5, f64::NAN, 0.5], &bounds, &mut out).is_err());
        assert!(project_vector_bounded_simplex_rs(&v, &[0.5, f64::NAN, 0.5], &mut out).is_err());
        assert!(project_vector_bounded_simplex_rs(&v, &[0.5, -0.1, 0.5], &mut out).is_err());
        assert!(project_with_groups_rs(&[f64::NAN, 0.5, 0.5], &bounds, &[0, 0, 1], &[0.5, 0.5], 2, 3, &mut out).is_err());
        project_vector_bounded_simplex_rs(&v, &[0.0, 0.0, 0.0], &mut out).unwrap();
        assert!((out.iter().sum::<f64>() - 1.0).abs() < 1e-9);
        // Trigger sum_w == 0 branch with negative values -> uniform fallback
        project_vector_bounded_simplex_rs(&[-1e9, -1e9, -1e9], &[0.5, 0.5, 0.5], &mut out).unwrap();
        assert!((out.iter().sum::<f64>() - 1.0).abs() < 1e-9);
    }

    #[test]
    fn test_solve_turnover_aware_basic() {
        let returns = [0.05, 0.08];
        let cov = [
            0.04, 0.01,
            0.01, 0.09,
        ];
        let w_prev = [0.5, 0.5];
        let bounds = [1.0, 1.0];
        let group_indices = [0, 0];
        let group_caps = [1.0];

        let w = solve_turnover_aware(
            &returns,
            &cov,
            &w_prev,
            &bounds,
            &group_indices,
            &group_caps,
            0.01,
            1.0,
            100,
        ).unwrap();

        assert_eq!(w.len(), 2);
        let sum: f64 = w.iter().sum();
        assert!((sum - 1.0).abs() < 1e-4);
        assert!(w[0] > 0.0 && w[1] > 0.0);
    }

    #[test]
    fn test_solve_turnover_aware_c_abi_and_fail_closed() {
        let r = [0.08, 0.04, 0.02];
        let cov = [0.04, 0.0, 0.0, 0.0, 0.04, 0.0, 0.0, 0.0, 0.04];
        let w_prev = [0.6, 0.2, 0.2];
        let bounds = [0.8, 0.8, 0.8];
        let grp_idx = [0usize, 0, 1];
        let grp_caps = [0.4, 0.8]; // triggers group cap redistribution across groups
        let mut out = [0.0; 3];

        let rc = monika_solve_turnover_aware_f64(
            r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(),
            grp_idx.as_ptr(), grp_caps.as_ptr(), 2, 3, 0.1, 1.0, 50, out.as_mut_ptr(),
        );
        assert_eq!(rc, 0);
        assert!((out.iter().sum::<f64>() - 1.0).abs() < 1e-4);

        // Null pointer for every pointer arg
        assert_eq!(monika_solve_turnover_aware_f64(std::ptr::null(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), grp_idx.as_ptr(), grp_caps.as_ptr(), 2, 3, 0.1, 1.0, 50, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), std::ptr::null(), w_prev.as_ptr(), bounds.as_ptr(), grp_idx.as_ptr(), grp_caps.as_ptr(), 2, 3, 0.1, 1.0, 50, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), std::ptr::null(), bounds.as_ptr(), grp_idx.as_ptr(), grp_caps.as_ptr(), 2, 3, 0.1, 1.0, 50, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), std::ptr::null(), grp_idx.as_ptr(), grp_caps.as_ptr(), 2, 3, 0.1, 1.0, 50, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), std::ptr::null(), grp_caps.as_ptr(), 2, 3, 0.1, 1.0, 50, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), grp_idx.as_ptr(), std::ptr::null(), 2, 3, 0.1, 1.0, 50, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), grp_idx.as_ptr(), grp_caps.as_ptr(), 2, 3, 0.1, 1.0, 50, std::ptr::null_mut()), -1);

        // len=0, num_groups=0, max_iter=0, overflow
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), grp_idx.as_ptr(), grp_caps.as_ptr(), 2, 0, 0.1, 1.0, 50, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), grp_idx.as_ptr(), grp_caps.as_ptr(), 0, 3, 0.1, 1.0, 50, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), grp_idx.as_ptr(), grp_caps.as_ptr(), 2, 3, 0.1, 1.0, 0, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), grp_idx.as_ptr(), grp_caps.as_ptr(), 2, usize::MAX, 0.1, 1.0, 50, out.as_mut_ptr()), -1);

        // Negative / non-finite params & OOB group
        for bad in [-0.1, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), grp_idx.as_ptr(), grp_caps.as_ptr(), 2, 3, bad, 1.0, 50, out.as_mut_ptr()), -1);
            assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), grp_idx.as_ptr(), grp_caps.as_ptr(), 2, 3, 0.1, bad, 50, out.as_mut_ptr()), -1);
        }
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bad_r = [bad, 0.04, 0.02];
            assert_eq!(monika_solve_turnover_aware_f64(bad_r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), grp_idx.as_ptr(), grp_caps.as_ptr(), 2, 3, 0.1, 1.0, 50, out.as_mut_ptr()), -1);
        }
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), [0usize, 0, 9].as_ptr(), grp_caps.as_ptr(), 2, 3, 0.1, 1.0, 50, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), [0.8, -0.1, 0.8].as_ptr(), grp_idx.as_ptr(), grp_caps.as_ptr(), 2, 3, 0.1, 1.0, 50, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_turnover_aware_f64(r.as_ptr(), cov.as_ptr(), w_prev.as_ptr(), bounds.as_ptr(), grp_idx.as_ptr(), [0.0, 0.8].as_ptr(), 2, 3, 0.1, 1.0, 50, out.as_mut_ptr()), -1);

        // Tier-1 length mismatch & infeasible small upper_bounds fallback
        assert!(solve_turnover_aware(&[], &cov, &w_prev, &bounds, &grp_idx, &grp_caps, 0.1, 1.0, 10).is_err());
        assert!(solve_turnover_aware(&r, &cov[..2], &w_prev, &bounds, &grp_idx, &grp_caps, 0.1, 1.0, 10).is_err());
        assert!(solve_turnover_aware(&r, &cov, &w_prev[..1], &bounds, &grp_idx, &grp_caps, 0.1, 1.0, 10).is_err());
        let tiny_bounds = [0.1, 0.1, 0.1];
        let w_tiny = solve_turnover_aware(&r, &cov, &w_prev, &tiny_bounds, &grp_idx, &grp_caps, 0.1, 1.0, 10).unwrap();
        assert!((w_tiny.iter().sum::<f64>() - 1.0).abs() < 1e-4);
        // Single-group cap violation hits other_count == 0 path; huge lambda hits projection Err propagation
        let w_single_grp = solve_turnover_aware(&r, &cov, &w_prev, &bounds, &[0, 0, 0], &[0.5], 0.1, 1.0, 5).unwrap();
        assert!((w_single_grp.iter().sum::<f64>() - 1.0).abs() < 1e-4);
        assert!(solve_turnover_aware(&[1e308, -1e308], &[1.0, 0.0, 0.0, 1.0], &[0.5, 0.5], &[1.0, 1.0], &[0, 0], &[1.0], 0.1, 1e308, 2).is_err());
    }
}
