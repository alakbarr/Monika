use crate::error::ffi_guard_i32;
use crate::ffi_check::{ranges_disjoint, valid_ptr_len};

fn project_bounded_simplex(v: &[f64], upper: f64, out: &mut [f64]) {
    let n = v.len();
    let u = upper.max(1.0 / (n as f64));
    let mut lo = f64::INFINITY;
    let mut hi = f64::NEG_INFINITY;
    for &x in v {
        let a = x - u;
        if a < lo {
            lo = a;
        }
        if x > hi {
            hi = x;
        }
    }
    lo -= 1.0;
    hi += 1.0;
    for _ in 0..60 {
        let mid = 0.5 * (lo + hi);
        let mut s = 0.0;
        for &x in v {
            s += (x - mid).clamp(0.0, u);
        }
        if s > 1.0 {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    let tau = 0.5 * (lo + hi);
    let mut s = 0.0;
    for i in 0..n {
        out[i] = (v[i] - tau).clamp(0.0, u);
        s += out[i];
    }
    for x in out.iter_mut() {
        *x /= s;
    }
}

fn matvec(cov: &[f64], w: &[f64], out: &mut [f64], n: usize) {
    for i in 0..n {
        let row = &cov[i * n..(i + 1) * n];
        let mut s = 0.0;
        for j in 0..n {
            s += row[j] * w[j];
        }
        out[i] = s;
    }
}

fn dot(a: &[f64], b: &[f64]) -> f64 {
    a.iter().zip(b.iter()).map(|(&x, &y)| x * y).sum()
}

#[no_mangle]
pub extern "C" fn monika_solve_max_sharpe_f64(
    cov_ptr: *const f64,
    mu_ptr: *const f64,
    n: usize,
    risk_free_rate: f64,
    max_weight: f64,
    max_iter: usize,
    out_weights_ptr: *mut f64,
    out_cap: usize,
    out_converged_ptr: *mut i32,
) -> i32 {
    ffi_guard_i32(&mut || {
        let Some(nn) = n.checked_mul(n) else {
            return -1;
        };
        if n == 0
            || out_cap < n
            || !risk_free_rate.is_finite()
            || !max_weight.is_finite()
            || max_weight <= 0.0
            || !valid_ptr_len(cov_ptr, nn)
            || !valid_ptr_len(mu_ptr, n)
            || !valid_ptr_len(out_weights_ptr, out_cap)
            || !valid_ptr_len(out_converged_ptr, 1)
            || !ranges_disjoint(cov_ptr, nn, out_weights_ptr, out_cap)
            || !ranges_disjoint(mu_ptr, n, out_weights_ptr, out_cap)
        {
            return -1;
        }
        let cov = unsafe { std::slice::from_raw_parts(cov_ptr, nn) };
        let mu = unsafe { std::slice::from_raw_parts(mu_ptr, n) };
        if cov.iter().any(|v| !v.is_finite()) || mu.iter().any(|v| !v.is_finite()) {
            return -1;
        }
        let out = unsafe { std::slice::from_raw_parts_mut(out_weights_ptr, n) };
        if n == 1 {
            out[0] = 1.0;
            unsafe { *out_converged_ptr = 1 };
            return 0;
        }

        let effective_max = max_weight.max(1.0 / (n as f64));
        // Only minimize variance when ALL excess returns are identically ~0 (NOT when negative!).
        let min_var_mode = mu.iter().all(|&m| (m - risk_free_rate).abs() <= 1e-12);

        let eval_obj_grad = |w: &[f64], cov_w: &mut [f64], grad: &mut [f64]| -> f64 {
            matvec(cov, w, cov_w, n);
            let var = dot(w, cov_w).max(0.0);
            if min_var_mode {
                grad.copy_from_slice(cov_w);
                0.5 * var
            } else {
                let vol = var.sqrt();
                let r = dot(w, mu) - risk_free_rate;
                if vol > 1e-9 {
                    let inv_vol = 1.0 / vol;
                    let r_inv_v3 = r / (vol * vol * vol);
                    for i in 0..n {
                        grad[i] = -mu[i] * inv_vol + r_inv_v3 * cov_w[i];
                    }
                    -(r * inv_vol)
                } else {
                    grad.fill(0.0);
                    0.0
                }
            }
        };

        let mut w = vec![1.0 / (n as f64); n];
        let mut cov_w = vec![0.0; n];
        let mut grad = vec![0.0; n];
        let mut w_new = vec![0.0; n];
        let mut grad_new = vec![0.0; n];
        let mut cand = vec![0.0; n];

        let mut f_val = eval_obj_grad(&w, &mut cov_w, &mut grad);
        let mut f_hist = [f_val; 8];
        let mut alpha = 1.0_f64;
        let mut converged = false;
        let iters = max_iter.max(1);

        for k in 0..iters {
            for i in 0..n {
                cand[i] = w[i] - grad[i];
            }
            project_bounded_simplex(&cand, effective_max, &mut w_new);
            let mut pg_norm2 = 0.0;
            for i in 0..n {
                let d = w_new[i] - w[i];
                pg_norm2 += d * d;
            }
            if pg_norm2.sqrt() < 1e-9 {
                converged = true;
                break;
            }

            let f_ref = f_hist.iter().copied().fold(f64::NEG_INFINITY, f64::max);
            let mut step = alpha.clamp(1e-10, 1e6);
            let mut accepted = false;
            let mut f_try = f_val;
            for _ in 0..40 {
                for i in 0..n {
                    cand[i] = w[i] - step * grad[i];
                }
                project_bounded_simplex(&cand, effective_max, &mut w_new);
                let mut g_dot_d = 0.0;
                for i in 0..n {
                    g_dot_d += grad[i] * (w_new[i] - w[i]);
                }
                f_try = eval_obj_grad(&w_new, &mut cov_w, &mut grad_new);
                if f_try <= f_ref + 1e-4 * g_dot_d + 1e-14 {
                    accepted = true;
                    break;
                }
                step *= 0.5;
            }
            if !accepted {
                converged = pg_norm2.sqrt() < 1e-6;
                break;
            }

            let mut s_dot_s = 0.0;
            let mut s_dot_y = 0.0;
            for i in 0..n {
                let si = w_new[i] - w[i];
                let yi = grad_new[i] - grad[i];
                s_dot_s += si * si;
                s_dot_y += si * yi;
            }
            let f_prev = f_val;
            w.copy_from_slice(&w_new);
            grad.copy_from_slice(&grad_new);
            f_val = f_try;
            f_hist[k % 8] = f_val;

            if s_dot_s.sqrt() < 1e-10 && (f_prev - f_val).abs() < 1e-10 {
                converged = true;
                break;
            }
            alpha = if s_dot_y > 1e-14 {
                (s_dot_s / s_dot_y).clamp(1e-8, 1e4)
            } else {
                1.0
            };
        }

        out.copy_from_slice(&w);
        unsafe { *out_converged_ptr = if converged { 1 } else { 0 } };
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_max_sharpe_modes_and_guards() {
        let cov = [0.04, 0.005, 0.005, 0.09];
        let mu = [0.10, 0.05];
        let mut w = [0.0; 2];
        let mut conv = 0;
        assert_eq!(
            monika_solve_max_sharpe_f64(cov.as_ptr(), mu.as_ptr(), 2, 0.0, 0.8, 200, w.as_mut_ptr(), 2, &mut conv),
            0
        );
        assert!((w[0] + w[1] - 1.0).abs() < 1e-9 && w[0] > w[1] && conv == 1);

        // Equal excess returns -> min-var mode
        let eq_mu = [0.0, 0.0];
        assert_eq!(
            monika_solve_max_sharpe_f64(cov.as_ptr(), eq_mu.as_ptr(), 2, 0.0, 1.0, 200, w.as_mut_ptr(), 2, &mut conv),
            0
        );
        assert!(w[0] > 0.65 && (w[0] + w[1] - 1.0).abs() < 1e-9);

        // All negative excess returns MUST still maximize Sharpe (not min-var!)
        let neg_mu = [-0.02, -0.20];
        assert_eq!(
            monika_solve_max_sharpe_f64(cov.as_ptr(), neg_mu.as_ptr(), 2, 0.0, 1.0, 200, w.as_mut_ptr(), 2, &mut conv),
            0
        );
        assert!(w[0] > 0.90);

        // n == 1 and fail-closed guards
        let mut w1 = [0.0; 1];
        assert_eq!(
            monika_solve_max_sharpe_f64([0.04].as_ptr(), [0.1].as_ptr(), 1, 0.0, 1.0, 10, w1.as_mut_ptr(), 1, &mut conv),
            0
        );
        assert_eq!(w1[0], 1.0);
        assert_eq!(
            monika_solve_max_sharpe_f64(cov.as_ptr(), mu.as_ptr(), 0, 0.0, 0.8, 10, w.as_mut_ptr(), 2, &mut conv),
            -1
        );
        assert_eq!(
            monika_solve_max_sharpe_f64(cov.as_ptr(), mu.as_ptr(), 2, f64::NAN, 0.8, 10, w.as_mut_ptr(), 2, &mut conv),
            -1
        );
        assert_eq!(
            monika_solve_max_sharpe_f64(cov.as_ptr(), mu.as_ptr(), 2, 0.0, 0.0, 10, w.as_mut_ptr(), 2, &mut conv),
            -1
        );
        assert_eq!(
            monika_solve_max_sharpe_f64(cov.as_ptr(), mu.as_ptr(), 2, 0.0, 0.8, 10, w.as_mut_ptr(), 1, &mut conv),
            -1
        );

        // Overflow, NaN inputs, zero-variance cov, tiny cap, and low max_iter
        assert_eq!(
            monika_solve_max_sharpe_f64(cov.as_ptr(), mu.as_ptr(), usize::MAX, 0.0, 0.8, 10, w.as_mut_ptr(), 2, &mut conv),
            -1
        );
        let nan_cov = [f64::NAN, 0.0, 0.0, 0.04];
        assert_eq!(
            monika_solve_max_sharpe_f64(nan_cov.as_ptr(), mu.as_ptr(), 2, 0.0, 0.8, 10, w.as_mut_ptr(), 2, &mut conv),
            -1
        );
        let zero_cov = [0.0; 4];
        assert_eq!(
            monika_solve_max_sharpe_f64(zero_cov.as_ptr(), mu.as_ptr(), 2, 0.0, 0.8, 10, w.as_mut_ptr(), 2, &mut conv),
            0
        );
        let cov3 = [0.04, 0.01, 0.0, 0.01, 0.09, 0.02, 0.0, 0.02, 0.16];
        let mu3 = [0.15, 0.08, 0.03];
        let mut w3 = [0.0; 3];
        assert_eq!(
            monika_solve_max_sharpe_f64(cov3.as_ptr(), mu3.as_ptr(), 3, 0.0, 0.5, 50, w3.as_mut_ptr(), 3, &mut conv),
            0
        );
        assert_eq!(
            monika_solve_max_sharpe_f64(cov3.as_ptr(), mu3.as_ptr(), 3, 0.0, 0.34, 1, w3.as_mut_ptr(), 3, &mut conv),
            0
        );
        // Ill-conditioned covariance exercises backtracking step halving and small-step convergence
        let ill_cov = [1e-6, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1e6];
        let ill_mu = [1.0, 0.01, -1.0];
        assert_eq!(
            monika_solve_max_sharpe_f64(ill_cov.as_ptr(), ill_mu.as_ptr(), 3, 0.0, 0.8, 200, w3.as_mut_ptr(), 3, &mut conv),
            0
        );
        // Ultra-low-variance boundary exercises line-search step halving and !accepted break
        let tiny_cov = [1e-18, 0.0, 0.0, 1e-18];
        let tiny_mu = [1.0, 0.0];
        assert_eq!(
            monika_solve_max_sharpe_f64(tiny_cov.as_ptr(), tiny_mu.as_ptr(), 2, 0.0, 1.0, 50, w.as_mut_ptr(), 2, &mut conv),
            0
        );
        let tiny_cov2 = [1e-18, 0.0, 0.0, 1.0];
        assert_eq!(
            monika_solve_max_sharpe_f64(tiny_cov2.as_ptr(), tiny_mu.as_ptr(), 2, 0.0, 0.6, 50, w.as_mut_ptr(), 2, &mut conv),
            0
        );
        // Near-singular negatively correlated pair triggers full 40-step backtracking reject
        let rej_cov = [1.0, -0.99999999, -0.99999999, 1.0];
        let rej_mu = [100.0, -1.0];
        assert_eq!(
            monika_solve_max_sharpe_f64(rej_cov.as_ptr(), rej_mu.as_ptr(), 2, 0.0, 0.9, 200, w.as_mut_ptr(), 2, &mut conv),
            0
        );
    }
}
