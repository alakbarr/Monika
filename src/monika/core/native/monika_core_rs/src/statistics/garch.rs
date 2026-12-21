use crate::error::ffi_guard_i32;
use crate::ffi_check::valid_ptr_len;
use std::f64::consts::PI;

#[repr(C)]
#[derive(Debug, Clone, Copy)]
pub struct CGarch11Result {
    pub mu: f64,
    pub omega: f64,
    pub alpha: f64,
    pub beta: f64,
    pub nu: f64,
    pub current_vol: f64,
    pub forecast_vol_1step: f64,
    pub vol_q25: f64,
    pub vol_q75: f64,
    pub vol_q90: f64,
    pub log_likelihood: f64,
    pub aic: f64,
    pub bic: f64,
    pub converged: i32,
}

pub(crate) fn ln_gamma(z: f64) -> f64 {
    const C: [f64; 9] = [
        0.99999999999980993,
        676.5203681218851,
        -1259.1392167224028,
        771.32342877765313,
        -176.61502916214059,
        12.507343278686905,
        -0.13857109526572012,
        9.9843695780195716e-6,
        1.5056327351493116e-7,
    ];
    let z = z - 1.0;
    let mut x = C[0];
    for (i, &c) in C.iter().enumerate().skip(1) {
        x += c / (z + i as f64);
    }
    let t = z + 7.5;
    0.5 * (2.0 * PI).ln() + (z + 0.5) * t.ln() - t + x.ln()
}

/// Digamma psi(z) = d/dz ln(Gamma(z)) via asymptotic expansion with shift z >= 8 (accuracy < 1e-14).
fn digamma(mut z: f64) -> f64 {
    let mut res = 0.0;
    while z < 8.0 {
        res -= 1.0 / z;
        z += 1.0;
    }
    let inv = 1.0 / z;
    let inv2 = inv * inv;
    res + z.ln()
        - 0.5 * inv
        - inv2 * (1.0 / 12.0 - inv2 * (1.0 / 120.0 - inv2 * (1.0 / 252.0 - inv2 / 240.0)))
}

fn logit(p: f64) -> f64 {
    let pc = p.clamp(1e-6, 1.0 - 1e-6);
    (pc / (1.0 - pc)).ln()
}

fn sigmoid(x: f64) -> f64 {
    if x >= 0.0 {
        1.0 / (1.0 + (-x).exp())
    } else {
        let ex = x.exp();
        ex / (1.0 + ex)
    }
}

fn unpack_params(theta: &[f64], is_t: bool, sample_var: f64) -> (f64, f64, f64, f64, f64) {
    let mu = theta[0];
    let om_hi = 10.0 * sample_var;
    let omega = theta[1].clamp(-30.0, 30.0).exp().clamp(1e-10, om_hi);
    let s1 = sigmoid(theta[2]);
    let s2 = sigmoid(theta[3]);
    let p = 0.9998 * s1;
    let alpha = p * s2;
    let beta = p - alpha;
    let nu = if is_t {
        (2.05 + theta[4].clamp(-20.0, 6.0).exp()).min(300.0)
    } else {
        f64::NAN
    };
    (mu, omega, alpha, beta, nu)
}

/// Exact EWMA backcast h_0 + derivative dh_0/dmu (matching `arch` default lambda=0.94).
fn ewma_backcast_and_dmu(returns: &[f64], mu: f64) -> (f64, f64) {
    let tau = returns.len().min(75);
    let mut w_sum = 0.0;
    let mut acc = 0.0;
    let mut dacc = 0.0;
    let mut pow = 1.0;
    for &r in returns.iter().take(tau) {
        let w = 0.06 * pow;
        let eps = r - mu;
        acc += w * eps * eps;
        dacc += -2.0 * w * eps;
        w_sum += w;
        pow *= 0.94;
    }
    let raw = acc / w_sum;
    if raw > 1e-12 {
        (raw, dacc / w_sum)
    } else {
        (1e-12, 0.0)
    }
}

/// Evaluate exact negative log-likelihood and analytical gradient wrt unconstrained theta.
fn nll_and_grad(
    returns: &[f64],
    theta: &[f64],
    is_t: bool,
    sample_var: f64,
    grad: &mut [f64],
) -> f64 {
    let (mu, omega, alpha, beta, nu) = unpack_params(theta, is_t, sample_var);
    let (mut h, mut dh_dmu) = ewma_backcast_and_dmu(returns, mu);
    let mut dh_dom = 0.0;
    let mut dh_dal = 0.0;
    let mut dh_dbe = 0.0;

    let mut nll = 0.0;
    let mut g_mu = 0.0;
    let mut g_om = 0.0;
    let mut g_al = 0.0;
    let mut g_be = 0.0;
    let mut g_nu = 0.0;

    if !is_t {
        let c = 0.5 * (2.0 * PI).ln();
        for &r in returns {
            let eps = r - mu;
            let eps2 = eps * eps;
            let inv_h = 1.0 / h;
            nll += c + 0.5 * (h.ln() + eps2 * inv_h);
            let dnll_dh = 0.5 * inv_h * (1.0 - eps2 * inv_h);
            g_mu += -eps * inv_h + dnll_dh * dh_dmu;
            g_om += dnll_dh * dh_dom;
            g_al += dnll_dh * dh_dal;
            g_be += dnll_dh * dh_dbe;
            let next_h = omega + alpha * eps2 + beta * h;
            if next_h > 1e-12 {
                dh_dmu = -2.0 * alpha * eps + beta * dh_dmu;
                dh_dom = 1.0 + beta * dh_dom;
                dh_dal = eps2 + beta * dh_dal;
                dh_dbe = h + beta * dh_dbe;
                h = next_h;
            } else {
                h = 1e-12;
                dh_dmu = 0.0;
                dh_dom = 0.0;
                dh_dal = 0.0;
                dh_dbe = 0.0;
            }
        }
    } else {
        let half_nu = 0.5 * nu;
        let half_nu_p1 = 0.5 * (nu + 1.0);
        let nm2 = nu - 2.0;
        let const_term = ln_gamma(half_nu_p1) - ln_gamma(half_nu) - 0.5 * (PI * nm2).ln();
        let dconst_dnu = 0.5 * digamma(half_nu_p1) - 0.5 * digamma(half_nu) - 0.5 / nm2;
        for &r in returns {
            let eps = r - mu;
            let eps2 = eps * eps;
            let inv_h = 1.0 / h;
            let z2 = eps2 * inv_h;
            let denom = 1.0 + z2 / nm2;
            let ln_denom = denom.ln();
            nll += -const_term + 0.5 * h.ln() + half_nu_p1 * ln_denom;
            let factor = half_nu_p1 / (nm2 * denom);
            let dnll_dh = 0.5 * inv_h - factor * (z2 * inv_h);
            let dnll_dmu_dir = -2.0 * factor * (eps * inv_h);
            g_mu += dnll_dmu_dir + dnll_dh * dh_dmu;
            g_om += dnll_dh * dh_dom;
            g_al += dnll_dh * dh_dal;
            g_be += dnll_dh * dh_dbe;
            g_nu += -dconst_dnu + 0.5 * ln_denom - factor * (z2 / nm2);
            let next_h = omega + alpha * eps2 + beta * h;
            if next_h > 1e-12 {
                dh_dmu = -2.0 * alpha * eps + beta * dh_dmu;
                dh_dom = 1.0 + beta * dh_dom;
                dh_dal = eps2 + beta * dh_dal;
                dh_dbe = h + beta * dh_dbe;
                h = next_h;
            } else {
                h = 1e-12;
                dh_dmu = 0.0;
                dh_dom = 0.0;
                dh_dal = 0.0;
                dh_dbe = 0.0;
            }
        }
    }

    if !nll.is_finite() {
        grad.fill(0.0);
        return 1e30;
    }

    let s1 = sigmoid(theta[2]);
    let s2 = sigmoid(theta[3]);
    let dp_dt2 = 0.9998 * s1 * (1.0 - s1);
    let ds2_dt3 = s2 * (1.0 - s2);
    let p = 0.9998 * s1;

    grad[0] = g_mu;
    let om_raw = theta[1].clamp(-30.0, 30.0).exp();
    grad[1] = if om_raw > 1e-10 && om_raw < 10.0 * sample_var {
        g_om * omega
    } else {
        0.0
    };
    grad[2] = g_al * (dp_dt2 * s2) + g_be * (dp_dt2 * (1.0 - s2));
    grad[3] = (g_al - g_be) * (p * ds2_dt3);
    if is_t {
        let e4 = theta[4].clamp(-20.0, 6.0).exp();
        grad[4] = if 2.05 + e4 < 300.0 { g_nu * e4 } else { 0.0 };
    }
    nll
}

fn bfgs_minimize(
    returns: &[f64],
    x0: &[f64],
    is_t: bool,
    sample_var: f64,
    max_iter: usize,
) -> (Vec<f64>, f64, bool) {
    let d = x0.len();
    let mut x = x0.to_vec();
    let mut g = vec![0.0; d];
    let mut f = nll_and_grad(returns, &x, is_t, sample_var, &mut g);

    let mut h_inv = vec![0.0; d * d];
    for i in 0..d {
        h_inv[i * d + i] = 1.0;
    }
    let mut dir = vec![0.0; d];
    let mut x_new = vec![0.0; d];
    let mut g_new = vec![0.0; d];
    let mut s = vec![0.0; d];
    let mut y = vec![0.0; d];
    let mut hy = vec![0.0; d];
    let mut converged = false;

    for _ in 0..max_iter {
        let gnorm = g.iter().map(|v| v * v).sum::<f64>().sqrt();
        if !gnorm.is_finite() {
            break;
        }
        if gnorm < 1e-6 {
            converged = true;
            break;
        }
        for i in 0..d {
            let mut acc = 0.0;
            for j in 0..d {
                acc += h_inv[i * d + j] * g[j];
            }
            dir[i] = -acc;
        }
        let mut g_dot_d: f64 = g.iter().zip(dir.iter()).map(|(&a, &b)| a * b).sum();
        if !g_dot_d.is_finite() || g_dot_d >= 0.0 {
            h_inv.fill(0.0);
            for i in 0..d {
                h_inv[i * d + i] = 1.0;
                dir[i] = -g[i];
            }
            g_dot_d = -gnorm * gnorm;
        }
        let dnorm = dir.iter().map(|v| v * v).sum::<f64>().sqrt();
        let mut step = if dnorm > 5.0 { 5.0 / dnorm } else { 1.0 };
        let mut accepted = false;
        let mut f_new = f;
        for _ in 0..25 {
            for i in 0..d {
                x_new[i] = x[i] + step * dir[i];
            }
            f_new = nll_and_grad(returns, &x_new, is_t, sample_var, &mut g_new);
            if f_new <= f + 1e-4 * step * g_dot_d {
                accepted = true;
                break;
            }
            step *= 0.5;
        }
        if !accepted {
            converged = gnorm < 1e-3;
            break;
        }
        let df = (f - f_new).abs();
        let mut sy = 0.0;
        let mut ss = 0.0;
        for i in 0..d {
            s[i] = x_new[i] - x[i];
            y[i] = g_new[i] - g[i];
            sy += s[i] * y[i];
            ss += s[i] * s[i];
        }
        x.copy_from_slice(&x_new);
        g.copy_from_slice(&g_new);
        f = f_new;
        if df < 1e-10 && ss.sqrt() < 1e-7 {
            converged = true;
            break;
        }
        if sy > 1e-12 {
            let rho = 1.0 / sy;
            for i in 0..d {
                let mut acc = 0.0;
                for j in 0..d {
                    acc += h_inv[i * d + j] * y[j];
                }
                hy[i] = acc;
            }
            let yhy: f64 = y.iter().zip(hy.iter()).map(|(&a, &b)| a * b).sum();
            let coeff = (1.0 + rho * yhy) * rho;
            for i in 0..d {
                for j in 0..d {
                    h_inv[i * d + j] += coeff * s[i] * s[j] - rho * (s[i] * hy[j] + hy[i] * s[j]);
                }
            }
        }
    }
    (x, f, converged)
}

fn sorted_quantile(sorted: &[f64], q: f64) -> f64 {
    let n = sorted.len();
    if n == 0 {
        return 0.0;
    }
    if n == 1 {
        return sorted[0];
    }
    let pos = q * ((n - 1) as f64);
    let lo = pos.floor() as usize;
    let hi = (lo + 1).min(n - 1);
    let frac = pos - (lo as f64);
    sorted[lo] * (1.0 - frac) + sorted[hi] * frac
}

#[no_mangle]
pub extern "C" fn monika_garch11_fit_f64(
    returns_ptr: *const f64,
    len: usize,
    dist_code: u32,
    out_ptr: *mut CGarch11Result,
) -> i32 {
    ffi_guard_i32(&mut || {
        if len < 25
            || dist_code > 1
            || !valid_ptr_len(returns_ptr, len)
            || !valid_ptr_len(out_ptr, 1)
        {
            return -1;
        }
        let returns = unsafe { std::slice::from_raw_parts(returns_ptr, len) };
        if returns.iter().any(|v| !v.is_finite()) {
            return -1;
        }
        let mean = returns.iter().sum::<f64>() / (len as f64);
        let sample_var =
            returns.iter().map(|&r| (r - mean) * (r - mean)).sum::<f64>() / (len as f64);
        if !sample_var.is_finite() || sample_var < 1e-12 {
            return -1;
        }

        let is_t = dist_code == 1;
        let starts = [(0.05_f64, 0.90_f64), (0.10, 0.85), (0.02, 0.95)];

        let mut best_th = Vec::new();
        let mut best_nll = f64::INFINITY;
        let mut any_conv = false;

        for (a0, b0) in starts {
            let p0 = a0 + b0;
            let om0 = (sample_var * (1.0 - p0)).max(1e-8);
            let mut x0 = vec![mean, om0.ln(), logit(p0 / 0.9998), logit(a0 / p0)];
            if is_t {
                x0.push((8.0_f64 - 2.05).ln());
            }
            let (th, nll, conv) = bfgs_minimize(returns, &x0, is_t, sample_var, 120);
            if nll < best_nll {
                best_nll = nll;
                best_th = th;
                any_conv = conv;
            }
        }

        let (mu, omega, alpha, beta, nu) = unpack_params(&best_th, is_t, sample_var);
        let (mut h, _) = ewma_backcast_and_dmu(returns, mu);
        let mut cond_vols = Vec::with_capacity(len);
        let mut last_h = h;
        let mut last_eps = 0.0;
        for &r in returns {
            last_h = h;
            cond_vols.push(h.sqrt());
            last_eps = r - mu;
            h = (omega + alpha * last_eps * last_eps + beta * h).max(1e-12);
        }
        let forecast_h = (omega + alpha * last_eps * last_eps + beta * last_h).max(1e-12);
        cond_vols.sort_by(f64::total_cmp);
        let vol_q25 = sorted_quantile(&cond_vols, 0.25);
        let vol_q75 = sorted_quantile(&cond_vols, 0.75);
        let vol_q90 = sorted_quantile(&cond_vols, 0.90);

        let ll = -best_nll;
        let k = if is_t { 5.0 } else { 4.0 };
        let res = CGarch11Result {
            mu,
            omega,
            alpha,
            beta,
            nu,
            current_vol: last_h.sqrt(),
            forecast_vol_1step: forecast_h.sqrt(),
            vol_q25,
            vol_q75,
            vol_q90,
            log_likelihood: ll,
            aic: -2.0 * ll + 2.0 * k,
            bic: -2.0 * ll + (len as f64).ln() * k,
            converged: if any_conv { 1 } else { 0 },
        };
        unsafe { *out_ptr = res };
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn synthetic_returns(n: usize) -> Vec<f64> {
        let mut state: u64 = 0x1234_5678_9ABC_DEF0;
        let mut h = 1.0_f64;
        let mut out = Vec::with_capacity(n);
        for _ in 0..n {
            state = state.wrapping_add(0x9E37_79B9_7F4A_7C15);
            let mut z = state;
            z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            let u = ((z ^ (z >> 31)) >> 11) as f64 / ((1u64 << 53) as f64);
            let eps = (u - 0.5) * 3.4641 * h.sqrt();
            out.push(eps);
            h = 0.08 + 0.12 * eps * eps + 0.80 * h;
        }
        out
    }

    #[test]
    fn test_garch11_normal_and_student_t_and_guards() {
        let rets = synthetic_returns(250);
        let mut out = CGarch11Result {
            mu: 0.0,
            omega: 0.0,
            alpha: 0.0,
            beta: 0.0,
            nu: 0.0,
            current_vol: 0.0,
            forecast_vol_1step: 0.0,
            vol_q25: 0.0,
            vol_q75: 0.0,
            vol_q90: 0.0,
            log_likelihood: 0.0,
            aic: 0.0,
            bic: 0.0,
            converged: 0,
        };
        assert_eq!(monika_garch11_fit_f64(rets.as_ptr(), rets.len(), 0, &mut out), 0);
        assert!(out.nu.is_nan());
        assert!(out.alpha + out.beta < 1.0 && out.current_vol > 0.0 && out.forecast_vol_1step > 0.0);
        assert!(out.vol_q25 <= out.vol_q75 && out.vol_q75 <= out.vol_q90);

        assert_eq!(monika_garch11_fit_f64(rets.as_ptr(), rets.len(), 1, &mut out), 0);
        assert!(out.nu.is_finite() && out.nu >= 2.05 && out.nu <= 300.0);
        assert!(out.aic.is_finite() && out.bic.is_finite());

        // Guards: short, bad dist, null, NaN, zero var
        assert_eq!(monika_garch11_fit_f64(rets.as_ptr(), 10, 0, &mut out), -1);
        assert_eq!(monika_garch11_fit_f64(rets.as_ptr(), rets.len(), 2, &mut out), -1);
        assert_eq!(monika_garch11_fit_f64(core::ptr::null(), rets.len(), 0, &mut out), -1);
        assert_eq!(monika_garch11_fit_f64(rets.as_ptr(), rets.len(), 0, core::ptr::null_mut()), -1);
        let mut nan_r = rets.clone();
        nan_r[3] = f64::NAN;
        assert_eq!(monika_garch11_fit_f64(nan_r.as_ptr(), nan_r.len(), 0, &mut out), -1);
        let flat = vec![0.01; 40];
        assert_eq!(monika_garch11_fit_f64(flat.as_ptr(), flat.len(), 0, &mut out), -1);

        // Helper edge checks
        assert_eq!(sorted_quantile(&[], 0.5), 0.0);
        assert_eq!(sorted_quantile(&[2.5], 0.5), 2.5);
        assert!(digamma(1.0) < 0.0 && digamma(10.0) > 2.0);
        assert!(sigmoid(-10.0) > 0.0 && sigmoid(10.0) < 1.0);
        assert_eq!(ewma_backcast_and_dmu(&[0.0; 10], 0.0).0, 1e-12);

        // Cover non-finite / floor branches in nll_and_grad
        let mut g4 = [0.0; 4];
        let mut g5 = [0.0; 5];
        let extreme = [1e150, -1e150, 1e150, -1e150];
        let _ = nll_and_grad(&extreme, &[0.0, -30.0, 0.0, 0.0], false, 1.0, &mut g4);
        let _ = nll_and_grad(&[f64::NAN, 1.0], &[0.0, -2.0, 0.0, 0.0], false, 0.1, &mut g4);
        let _ = nll_and_grad(&extreme, &[0.0, -30.0, 0.0, 0.0, 0.0], true, 1.0, &mut g5);
        let _ = nll_and_grad(&[f64::NAN, 1.0], &[0.0, -2.0, 0.0, 0.0, 0.0], true, 0.1, &mut g5);
        // Exercise bfgs_minimize non-finite gnorm, non-descent reset, and rejected line-search break
        let _ = bfgs_minimize(&extreme, &[0.0, 0.0, 0.0, 0.0], false, 1.0, 5);
        let _ = bfgs_minimize(&[f64::NAN, 1.0, 2.0, 3.0], &[0.0, 0.0, 0.0, 0.0], false, 1.0, 5);
        let _ = bfgs_minimize(&[0.01, -0.02, 0.015, -0.01, 0.02, -0.015], &[0.0, 0.0, 0.0, 0.0], false, 1e-4, 2);
        let _ = bfgs_minimize(&[0.01, -0.02, 0.015, -0.01, 0.02, -0.015], &[0.0, -50.0, 50.0, -50.0], false, 1e-4, 3);
        let _ = bfgs_minimize(&[1.0, -1.0, 2.0, -2.0, 1.5, -1.5], &[0.0, -12.0, -12.0, 12.0], false, 1.0, 80);
        let _ = bfgs_minimize(&[1e200, -1e200, 1e200, -1e200], &[0.0, 0.0, 0.0, 0.0, 0.0], true, 1e300, 5);
        // k=13 spike with exp(-22) omega drives grad[2] ~ -5.38e158 while nll stays finite -> gnorm = Inf (line 254)
        let mut gnorm_inf_r = vec![0.0; 14];
        gnorm_inf_r[13] = 1e100;
        let _ = bfgs_minimize(&gnorm_inf_r, &[0.0, -22.0, -30.0, -30.0], false, 1.0, 5);
        // Non-descent reset path (g_dot_d >= 0 / !is_finite) on lines 269-274
        let _ = bfgs_minimize(&[0.0, 1e100, 0.0, -1e100], &[0.0, -22.0, -30.0, -30.0], false, 1.0, 5);
        // Alternating massive spikes with Student-t & Normal prevent convergence (any_conv == 0 / !accepted)
        let mut spike_r = vec![0.0; 40];
        for i in (1..40).step_by(4) {
            spike_r[i] = if i % 8 == 1 { 1e100 } else { -1e100 };
        }
        assert_eq!(monika_garch11_fit_f64(spike_r.as_ptr(), spike_r.len(), 0, &mut out), 0);
        // Tiny returns near machine precision also hit !accepted line-search termination
        let tiny_osc: Vec<f64> = (0..40).map(|i| if i % 2 == 0 { 1e-4 } else { -1e-4 }).collect();
        let _ = bfgs_minimize(&tiny_osc, &[0.0, -22.0, 2.0, 2.0], false, 1e-8, 200);
        let _ = monika_garch11_fit_f64(tiny_osc.as_ptr(), tiny_osc.len(), 1, &mut out);
    }
}
