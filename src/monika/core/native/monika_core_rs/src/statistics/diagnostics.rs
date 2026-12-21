use crate::error::ffi_guard_i32;
use crate::ffi_check::{ranges_disjoint, valid_ptr_len};
use crate::statistics::garch::ln_gamma;
use std::f64::consts::{PI, SQRT_2};

const TAU_MIN_C: f64 = -18.83;
const TAU_MAX_C: f64 = 2.74;
const TAU_STAR_C: f64 = -1.61;
const TAU_C_SMALLP: [f64; 3] = [2.1659, 1.4412, 0.038269];
const TAU_C_LARGEP: [f64; 4] = [1.7339, 0.93202, -0.12745, -0.010368];

fn erfc_approx(x: f64) -> f64 {
    let ax = x.abs();
    let t = 1.0 / (1.0 + 0.3275911 * ax);
    let poly = t
        * (0.254829592
            + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429))));
    let erfc_pos = poly * (-ax * ax).exp();
    if x >= 0.0 {
        erfc_pos
    } else {
        2.0 - erfc_pos
    }
}

fn mackinnon_p_c(stat: f64) -> f64 {
    if stat > TAU_MAX_C {
        return 1.0;
    }
    if stat < TAU_MIN_C {
        return 0.0;
    }
    let poly = if stat <= TAU_STAR_C {
        TAU_C_SMALLP[0] + stat * (TAU_C_SMALLP[1] + stat * TAU_C_SMALLP[2])
    } else {
        TAU_C_LARGEP[0] + stat * (TAU_C_LARGEP[1] + stat * (TAU_C_LARGEP[2] + stat * TAU_C_LARGEP[3]))
    };
    (0.5 * erfc_approx(-poly / SQRT_2)).clamp(0.0, 1.0)
}

fn ols_qr(x_col_major: &mut [f64], y: &mut [f64], n: usize, k: usize) -> Option<(Vec<f64>, f64, f64)> {
    if n <= k || k == 0 {
        return None;
    }
    for j in 0..k {
        let col_off = j * n;
        let mut norm2 = 0.0;
        for i in j..n {
            let v = x_col_major[col_off + i];
            norm2 += v * v;
        }
        let norm = norm2.sqrt();
        if !norm.is_finite() || norm <= 1e-14 {
            return None;
        }
        let x0 = x_col_major[col_off + j];
        let alpha = if x0 >= 0.0 { -norm } else { norm };
        let v0 = x0 - alpha;
        let mut v_norm2 = v0 * v0;
        for i in (j + 1)..n {
            let v = x_col_major[col_off + i];
            v_norm2 += v * v;
        }
        let beta_h = 2.0 / v_norm2;
        x_col_major[col_off + j] = alpha;
        for c in (j + 1)..k {
            let c_off = c * n;
            let mut dot = v0 * x_col_major[c_off + j];
            for i in (j + 1)..n {
                dot += x_col_major[col_off + i] * x_col_major[c_off + i];
            }
            let scale = beta_h * dot;
            x_col_major[c_off + j] -= scale * v0;
            for i in (j + 1)..n {
                x_col_major[c_off + i] -= scale * x_col_major[col_off + i];
            }
        }
        let mut dot_y = v0 * y[j];
        for i in (j + 1)..n {
            dot_y += x_col_major[col_off + i] * y[i];
        }
        let scale_y = beta_h * dot_y;
        y[j] -= scale_y * v0;
        for i in (j + 1)..n {
            y[i] -= scale_y * x_col_major[col_off + i];
        }
    }

    let mut beta = vec![0.0; k];
    for j in (0..k).rev() {
        let mut rhs = y[j];
        for c in (j + 1)..k {
            rhs -= x_col_major[c * n + j] * beta[c];
        }
        let diag = x_col_major[j * n + j];
        beta[j] = rhs / diag;
    }

    let mut rss = 0.0;
    for &yi in &y[k..n] {
        rss += yi * yi;
    }

    let mut z = vec![0.0; k];
    for r in 0..k {
        let mut rhs = if r == 0 { 1.0 } else { 0.0 };
        for c in 0..r {
            rhs -= x_col_major[r * n + c] * z[c];
        }
        let diag = x_col_major[r * n + r];
        z[r] = rhs / diag;
    }
    let xtx_inv_00: f64 = z.iter().map(|v| v * v).sum();
    Some((beta, rss, xtx_inv_00))
}

fn build_adf_system(series: &[f64], lag: usize, start_row: usize) -> (Vec<f64>, Vec<f64>, usize, usize) {
    let n_diff = series.len() - 1;
    let n = n_diff - start_row;
    let k = lag + 2;
    let mut x = vec![0.0; n * k];
    let mut y = vec![0.0; n];
    for idx in 0..n {
        let t = start_row + idx;
        y[idx] = series[t + 1] - series[t];
        x[idx] = series[t];
        for l in 1..=lag {
            x[l * n + idx] = series[t - l + 1] - series[t - l];
        }
        x[(lag + 1) * n + idx] = 1.0;
    }
    (x, y, n, k)
}

#[no_mangle]
pub extern "C" fn monika_adf_test_f64(
    series_ptr: *const f64,
    len: usize,
    max_lag: i32,
    autolag_mode: u32,
    out_stat_ptr: *mut f64,
    out_pvalue_ptr: *mut f64,
    out_used_lag_ptr: *mut i32,
) -> i32 {
    ffi_guard_i32(&mut || {
        if len < 5
            || autolag_mode > 2
            || !valid_ptr_len(series_ptr, len)
            || !valid_ptr_len(out_stat_ptr, 1)
            || !valid_ptr_len(out_pvalue_ptr, 1)
            || !valid_ptr_len(out_used_lag_ptr, 1)
        {
            return -1;
        }
        let s = unsafe { std::slice::from_raw_parts(series_ptr, len) };
        if s.iter().any(|v| !v.is_finite()) {
            return -1;
        }
        let max_allowed = (len / 2).saturating_sub(2);
        let p_max = if max_lag < 0 {
            let def = (12.0 * ((len as f64) / 100.0).powf(0.25)).ceil() as usize;
            def.min(max_allowed)
        } else {
            let req = max_lag as usize;
            if req > max_allowed {
                return -1;
            }
            req
        };

        let best_lag = if autolag_mode == 0 {
            p_max
        } else {
            let mut best_ic = f64::INFINITY;
            let mut chosen = 0usize;
            let mut any_ok = false;
            for p in 0..=p_max {
                let (mut x, mut y, n, k) = build_adf_system(s, p, p_max);
                if let Some((_beta, rss, _)) = ols_qr(&mut x, &mut y, n, k) {
                    let nf = n as f64;
                    let kf = k as f64;
                    let ll = -0.5 * nf * ((2.0 * PI).ln() + 1.0 + (rss.max(1e-300) / nf).ln());
                    let ic = if autolag_mode == 1 {
                        -2.0 * ll + 2.0 * kf
                    } else {
                        -2.0 * ll + nf.ln() * kf
                    };
                    if ic < best_ic {
                        best_ic = ic;
                        chosen = p;
                        any_ok = true;
                    }
                }
            }
            if !any_ok {
                return -1;
            }
            chosen
        };

        let (mut x, mut y, n, k) = build_adf_system(s, best_lag, best_lag);
        let Some((beta, rss, xtx_inv_00)) = ols_qr(&mut x, &mut y, n, k) else {
            return -1;
        };
        let dof = (n - k) as f64;
        let sigma2 = rss / dof;
        let se = (sigma2 * xtx_inv_00).sqrt();
        if !se.is_finite() || se <= 0.0 {
            return -1;
        }
        let t_stat = beta[0] / se;
        let pval = mackinnon_p_c(t_stat);
        unsafe {
            *out_stat_ptr = t_stat;
            *out_pvalue_ptr = pval;
            *out_used_lag_ptr = best_lag as i32;
        }
        0
    })
}

fn gamma_q(a: f64, x: f64) -> f64 {
    if x <= 0.0 {
        return 1.0;
    }
    let gln = ln_gamma(a);
    if x < a + 1.0 {
        let mut ap = a;
        let mut sum = 1.0 / a;
        let mut del = sum;
        for _ in 0..300 {
            ap += 1.0;
            del *= x / ap;
            sum += del;
            if del.abs() < sum.abs() * 1e-14 {
                break;
            }
        }
        let p = sum * (-x + a * x.ln() - gln).exp();
        (1.0 - p).clamp(0.0, 1.0)
    } else {
        let mut b = x + 1.0 - a;
        let mut c = 1.0 / 1e-30;
        let mut d = 1.0 / b;
        let mut h = d;
        for i in 1..=300 {
            let an = -(i as f64) * ((i as f64) - a);
            b += 2.0;
            d = an * d + b;
            d = 1.0 / d;
            c = b + an / c;
            let del = d * c;
            h *= del;
            if (del - 1.0).abs() < 1e-14 {
                break;
            }
        }
        ((-x + a * x.ln() - gln).exp() * h).clamp(0.0, 1.0)
    }
}

#[no_mangle]
pub extern "C" fn monika_ljung_box_f64(
    residuals_ptr: *const f64,
    len: usize,
    lags_ptr: *const usize,
    n_lags: usize,
    out_q_ptr: *mut f64,
    out_pvals_ptr: *mut f64,
    out_cap: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if len < 3
            || n_lags == 0
            || out_cap < n_lags
            || !valid_ptr_len(residuals_ptr, len)
            || !valid_ptr_len(lags_ptr, n_lags)
            || !valid_ptr_len(out_q_ptr, out_cap)
            || !valid_ptr_len(out_pvals_ptr, out_cap)
            || !ranges_disjoint(residuals_ptr, len, out_q_ptr, out_cap)
            || !ranges_disjoint(residuals_ptr, len, out_pvals_ptr, out_cap)
            || !ranges_disjoint(out_q_ptr, out_cap, out_pvals_ptr, out_cap)
        {
            return -1;
        }
        let r = unsafe { std::slice::from_raw_parts(residuals_ptr, len) };
        let lags = unsafe { std::slice::from_raw_parts(lags_ptr, n_lags) };
        if r.iter().any(|v| !v.is_finite()) {
            return -1;
        }
        let mut max_lag = 0usize;
        for &l in lags {
            if l == 0 || l >= len {
                return -1;
            }
            if l > max_lag {
                max_lag = l;
            }
        }
        let mean = r.iter().sum::<f64>() / (len as f64);
        let denom: f64 = r.iter().map(|&v| (v - mean) * (v - mean)).sum();
        if !denom.is_finite() || denom <= 0.0 {
            return -1;
        }
        let mut acf = vec![0.0; max_lag + 1];
        for k in 1..=max_lag {
            let mut num = 0.0;
            for t in k..len {
                num += (r[t] - mean) * (r[t - k] - mean);
            }
            acf[k] = num / denom;
        }
        let nf = len as f64;
        let out_q = unsafe { std::slice::from_raw_parts_mut(out_q_ptr, out_cap) };
        let out_p = unsafe { std::slice::from_raw_parts_mut(out_pvals_ptr, out_cap) };
        for (i, &lag) in lags.iter().enumerate() {
            let mut sum = 0.0;
            for k in 1..=lag {
                sum += (acf[k] * acf[k]) / (nf - k as f64);
            }
            let q = nf * (nf + 2.0) * sum;
            out_q[i] = q;
            out_p[i] = gamma_q(0.5 * (lag as f64), 0.5 * q);
        }
        0
    })
}

#[no_mangle]
pub extern "C" fn monika_durbin_watson_f64(
    residuals_ptr: *const f64,
    len: usize,
    out_dw_ptr: *mut f64,
) -> i32 {
    ffi_guard_i32(&mut || {
        if len < 2 || !valid_ptr_len(residuals_ptr, len) || !valid_ptr_len(out_dw_ptr, 1) {
            return -1;
        }
        let r = unsafe { std::slice::from_raw_parts(residuals_ptr, len) };
        if r.iter().any(|v| !v.is_finite()) {
            return -1;
        }
        let denom: f64 = r.iter().map(|&v| v * v).sum();
        if !denom.is_finite() || denom <= 0.0 {
            return -1;
        }
        let mut num = 0.0;
        for i in 1..len {
            let d = r[i] - r[i - 1];
            num += d * d;
        }
        unsafe { *out_dw_ptr = num / denom };
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_adf_ljung_box_dw_and_guards() {
        let mut st: u64 = 42;
        let mut x = 0.0_f64;
        let mut mr = Vec::with_capacity(120);
        for _ in 0..120 {
            st = st.wrapping_add(0x9E37_79B9_7F4A_7C15);
            let mut z = st;
            z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            let u = ((z ^ (z >> 31)) >> 11) as f64 / ((1u64 << 53) as f64);
            x = 0.4 * x + (u - 0.5) * 2.0;
            mr.push(x);
        }
        let (mut stat, mut pval, mut lag) = (0.0, 0.0, 0);
        assert_eq!(monika_adf_test_f64(mr.as_ptr(), mr.len(), -1, 1, &mut stat, &mut pval, &mut lag), 0);
        assert!(stat < -3.0 && pval < 0.05);
        assert_eq!(monika_adf_test_f64(mr.as_ptr(), mr.len(), 2, 0, &mut stat, &mut pval, &mut lag), 0);
        assert_eq!(lag, 2);
        assert_eq!(monika_adf_test_f64(mr.as_ptr(), mr.len(), -1, 2, &mut stat, &mut pval, &mut lag), 0);
        assert_eq!(monika_adf_test_f64(mr.as_ptr(), mr.len(), 99, 0, &mut stat, &mut pval, &mut lag), -1);
        assert_eq!(monika_adf_test_f64(mr.as_ptr(), 3, 0, 0, &mut stat, &mut pval, &mut lag), -1);
        assert_eq!(monika_adf_test_f64(mr.as_ptr(), mr.len(), 0, 9, &mut stat, &mut pval, &mut lag), -1);
        assert_eq!(mackinnon_p_c(5.0), 1.0);
        assert_eq!(mackinnon_p_c(-25.0), 0.0);
        assert!(mackinnon_p_c(0.0) > 0.5);

        let lags = [1usize, 3, 5];
        let mut qs = [0.0; 3];
        let mut ps = [0.0; 3];
        assert_eq!(monika_ljung_box_f64(mr.as_ptr(), mr.len(), lags.as_ptr(), 3, qs.as_mut_ptr(), ps.as_mut_ptr(), 3), 0);
        assert!(qs[0] > 0.0 && ps[0] >= 0.0 && ps[0] <= 1.0);
        assert_eq!(monika_ljung_box_f64(mr.as_ptr(), mr.len(), [0usize].as_ptr(), 1, qs.as_mut_ptr(), ps.as_mut_ptr(), 3), -1);
        assert_eq!(monika_ljung_box_f64([1.0; 10].as_ptr(), 10, lags.as_ptr(), 1, qs.as_mut_ptr(), ps.as_mut_ptr(), 3), -1);
        assert_eq!(gamma_q(1.0, 0.0), 1.0);
        assert!(gamma_q(1.0, 10.0) < 0.001);

        let mut dw = 0.0;
        let pos_ac: Vec<f64> = (0..40).map(|i| (i as f64 * 0.2).sin()).collect();
        assert_eq!(monika_durbin_watson_f64(pos_ac.as_ptr(), pos_ac.len(), &mut dw), 0);
        assert!(dw < 0.5);
        assert_eq!(monika_durbin_watson_f64([0.0; 5].as_ptr(), 5, &mut dw), -1);
        assert_eq!(monika_durbin_watson_f64([1.0].as_ptr(), 1, &mut dw), -1);

        // Cover ols_qr edge branches, gamma_q series branch (x < a + 1), ADF/LB/DW NaN/error branches
        let mut x_small = [1.0, 2.0];
        let mut y_small = [1.0, 2.0];
        assert!(ols_qr(&mut x_small, &mut y_small, 2, 2).is_none());
        let mut x_zero = [0.0; 6];
        let mut y_zero = [1.0, 2.0, 3.0];
        assert!(ols_qr(&mut x_zero, &mut y_zero, 3, 2).is_none());
        let mut x_dep = [1.0, 2.0, 3.0, 2.0, 4.0, 6.0]; // col1 = 2 * col0 (column-major)
        assert!(ols_qr(&mut x_dep, &mut y_zero, 3, 2).is_none());
        let mut x_eye = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0]; // hits v_norm2 <= 1e-30 branch
        assert!(ols_qr(&mut x_eye, &mut y_zero, 3, 2).is_some());
        assert!(gamma_q(5.0, 1.0) > 0.9);
        assert!(gamma_q(2.5, 0.5) > 0.8);

        let nan_s = [1.0, f64::NAN, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0];
        assert_eq!(monika_adf_test_f64(nan_s.as_ptr(), nan_s.len(), 0, 0, &mut stat, &mut pval, &mut lag), -1);
        let const_s = [5.0; 30];
        assert_eq!(monika_adf_test_f64(const_s.as_ptr(), const_s.len(), 0, 0, &mut stat, &mut pval, &mut lag), -1);
        assert_eq!(monika_adf_test_f64(const_s.as_ptr(), const_s.len(), -1, 1, &mut stat, &mut pval, &mut lag), -1);
        assert_eq!(monika_ljung_box_f64(core::ptr::null(), 10, lags.as_ptr(), 1, qs.as_mut_ptr(), ps.as_mut_ptr(), 1), -1);
        assert_eq!(monika_ljung_box_f64(nan_s.as_ptr(), nan_s.len(), lags.as_ptr(), 1, qs.as_mut_ptr(), ps.as_mut_ptr(), 1), -1);
        assert_eq!(monika_durbin_watson_f64(nan_s.as_ptr(), nan_s.len(), &mut dw), -1);
        // Ljung-Box unordered lags hits l > max_lag branch + gamma_q extreme small x/a clamping
        assert_eq!(monika_ljung_box_f64(mr.as_ptr(), mr.len(), [5usize, 1usize, 3usize].as_ptr(), 3, qs.as_mut_ptr(), ps.as_mut_ptr(), 3), 0);
        assert!(gamma_q(1.0, 2.0).is_finite());
        assert!(gamma_q(0.5, 100.0).is_finite());
        // Singular R diagonal on second back-sub / forward-sub in ols_qr + dof==0 / se==0 in ADF
        let mut x_col1_zero = [1.0, 0.0, 0.0, 0.0, 0.0, 0.0];
        assert!(ols_qr(&mut x_col1_zero, &mut y_zero, 3, 2).is_none());
        let short_adf = [1.0, 2.0, 1.5, 2.5];
        assert_eq!(monika_adf_test_f64(short_adf.as_ptr(), short_adf.len(), 2, 0, &mut stat, &mut pval, &mut lag), -1);
        let exact_lin = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0];
        assert_eq!(monika_adf_test_f64(exact_lin.as_ptr(), exact_lin.len(), 0, 0, &mut stat, &mut pval, &mut lag), -1);
    }
}
