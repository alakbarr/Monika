use crate::error::ffi_guard_i32;
use crate::ffi_check::valid_ptr_len;

fn gpd_k(ys: &[f64], theta: f64) -> f64 {
    let mut sum = 0.0;
    for &y in ys {
        let ty = -theta * y;
        if ty <= -1.0 {
            return f64::NAN;
        }
        sum += ty.ln_1p();
    }
    -sum / (ys.len() as f64)
}

/// Exact Grimshaw (1993) profile score equation on scale-normalized y_i = x_i / x_max:
/// h(theta) = (1 - k(theta)) * (1/n) sum(1 / (1 - theta*y_i)) - 1 = 0.
fn gpd_h(ys: &[f64], theta: f64) -> f64 {
    let k = gpd_k(ys, theta);
    if !k.is_finite() {
        return f64::NAN;
    }
    let mut inv_sum = 0.0;
    for &y in ys {
        inv_sum += 1.0 / (1.0 - theta * y);
    }
    (1.0 - k) * (inv_sum / (ys.len() as f64)) - 1.0
}

fn gpd_ll(ys: &[f64], xi: f64, sigma: f64) -> f64 {
    if !xi.is_finite() || !sigma.is_finite() || sigma <= 1e-15 || !(-0.8..=1.5).contains(&xi) {
        return f64::NEG_INFINITY;
    }
    let n = ys.len() as f64;
    if xi.abs() < 1e-10 {
        let sum: f64 = ys.iter().sum();
        return -n * sigma.ln() - sum / sigma;
    }
    let mut acc = 0.0;
    for &y in ys {
        let u = 1.0 + xi * y / sigma;
        if u <= 0.0 {
            return f64::NEG_INFINITY;
        }
        acc += u.ln();
    }
    -n * sigma.ln() - (1.0 + 1.0 / xi) * acc
}

fn brent_root(
    mut a: f64,
    mut b: f64,
    tol: f64,
    max_iter: usize,
    f: &dyn Fn(f64) -> f64,
) -> Option<f64> {
    let mut fa = f(a);
    let mut fb = f(b);
    if !fa.is_finite() || !fb.is_finite() {
        return None;
    }
    if fa == 0.0 {
        return Some(a);
    }
    if fb == 0.0 {
        return Some(b);
    }
    if fa * fb > 0.0 {
        return None;
    }
    let mut c = a;
    let mut fc = fa;
    let mut d = b - a;
    let mut e = d;
    for _ in 0..max_iter {
        if fb * fc > 0.0 {
            c = a;
            fc = fa;
            d = b - a;
            e = d;
        }
        if fc.abs() < fb.abs() {
            a = b;
            b = c;
            c = a;
            fa = fb;
            fb = fc;
            fc = fa;
        }
        let tol1 = 2.0 * f64::EPSILON * b.abs() + 0.5 * tol;
        let xm = 0.5 * (c - b);
        if xm.abs() <= tol1 || fb == 0.0 {
            return Some(b);
        }
        if e.abs() >= tol1 && fa.abs() > fb.abs() {
            let s = fb / fa;
            let (p, q) = if a == c {
                (2.0 * xm * s, 1.0 - s)
            } else {
                let q0 = fa / fc;
                let r = fb / fc;
                (
                    s * (2.0 * xm * q0 * (q0 - r) - (b - a) * (r - 1.0)),
                    (q0 - 1.0) * (r - 1.0) * (s - 1.0),
                )
            };
            let (p, q) = if p > 0.0 { (p, -q) } else { (-p, q) };
            if 2.0 * p < (3.0 * xm * q - (tol1 * q).abs()).min((e * q).abs()) {
                e = d;
                d = p / q;
            } else {
                d = xm;
                e = d;
            }
        } else {
            d = xm;
            e = d;
        }
        a = b;
        fa = fb;
        b += if d.abs() > tol1 {
            d
        } else if xm >= 0.0 {
            tol1
        } else {
            -tol1
        };
        fb = f(b);
        if !fb.is_finite() {
            return None;
        }
    }
    Some(b)
}

#[no_mangle]
pub extern "C" fn monika_gpd_fit_mle_f64(
    exceedances_ptr: *const f64,
    len: usize,
    out_xi_ptr: *mut f64,
    out_sigma_ptr: *mut f64,
    out_converged_ptr: *mut i32,
) -> i32 {
    ffi_guard_i32(&mut || {
        if len < 8
            || !valid_ptr_len(exceedances_ptr, len)
            || !valid_ptr_len(out_xi_ptr, 1)
            || !valid_ptr_len(out_sigma_ptr, 1)
            || !valid_ptr_len(out_converged_ptr, 1)
        {
            return -1;
        }
        let xs = unsafe { std::slice::from_raw_parts(exceedances_ptr, len) };
        if xs.iter().any(|v| !v.is_finite() || *v < 0.0) {
            return -1;
        }
        let mut x_max = 0.0_f64;
        for &x in xs {
            if x > x_max {
                x_max = x;
            }
        }
        if x_max <= 0.0 {
            return -1;
        }
        let mut ys = Vec::with_capacity(len);
        let mut y_min = f64::INFINITY;
        let mut y_sum = 0.0;
        for &x in xs {
            let y = x / x_max;
            if y < y_min {
                y_min = y;
            }
            y_sum += y;
            ys.push(y);
        }
        let y_bar = y_sum / (len as f64);

        let mut best_xi = 0.0_f64;
        let mut best_sigma_y = y_bar;
        let mut best_ll = gpd_ll(&ys, best_xi, best_sigma_y);

        let theta_neg_max = if y_min > 1e-12 && y_min < y_bar {
            (2.0 * (y_bar - y_min) / (y_min * y_min)).clamp(1.0, 1e8)
        } else {
            1e6
        };
        let mut neg_pts = Vec::with_capacity(65);
        let log_lo = 1e-6_f64.ln();
        let log_hi = theta_neg_max.ln();
        for i in 0..=64 {
            let t = i as f64 / 64.0;
            neg_pts.push(-(log_hi * (1.0 - t) + log_lo * t).exp());
        }

        let mut pos_pts = Vec::with_capacity(65);
        for i in 0..=32 {
            let t = i as f64 / 32.0;
            pos_pts.push((1e-6_f64.ln() * (1.0 - t) + 0.5_f64.ln() * t).exp());
        }
        for i in 1..=32 {
            let t = i as f64 / 32.0;
            let gap = (0.5_f64.ln() * (1.0 - t) + 1e-9_f64.ln() * t).exp();
            pos_pts.push(1.0 - gap);
        }

        let eval_h = |th: f64| gpd_h(&ys, th);
        let mut check_brackets = |pts: &[f64]| {
            for w in pts.windows(2) {
                let (a, b) = (w[0], w[1]);
                let fa = eval_h(a);
                let fb = eval_h(b);
                if fa.is_finite() && fb.is_finite() && fa * fb <= 0.0 {
                    brent_root(a, b, 1e-12, 100, &eval_h).into_iter().for_each(|root| {
                        let k = gpd_k(&ys, root);
                        let xi = -k;
                        let sigma_y = k / root;
                        let sigma_orig = sigma_y * x_max;
                        if sigma_orig > 1e-8 {
                            let ll = gpd_ll(&ys, xi, sigma_y);
                            if ll > best_ll {
                                best_ll = ll;
                                best_xi = xi;
                                best_sigma_y = sigma_y;
                            }
                        }
                    });
                }
            }
        };
        check_brackets(&neg_pts);
        check_brackets(&pos_pts);

        let final_sigma = best_sigma_y * x_max;
        if final_sigma <= 1e-8 || !final_sigma.is_finite() {
            return -1;
        }
        unsafe {
            *out_xi_ptr = best_xi;
            *out_sigma_ptr = final_sigma;
            *out_converged_ptr = 1;
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_gpd_fit_fat_and_bounded_and_guards() {
        // Fat-tail exceedances
        let fat: Vec<f64> = (1..=60)
            .map(|i| {
                let u = (i as f64) / 61.0;
                ((1.0 - u).powf(-0.4) - 1.0) / 0.4
            })
            .collect();
        let (mut xi, mut sigma, mut conv) = (0.0, 0.0, 0);
        assert_eq!(monika_gpd_fit_mle_f64(fat.as_ptr(), fat.len(), &mut xi, &mut sigma, &mut conv), 0);
        assert!(xi > 0.1 && sigma > 0.5 && conv == 1);

        // Bounded-tail exceedances (true xi = -0.30, within [-0.8, 1.5])
        let bnd: Vec<f64> = (1..=60)
            .map(|i| {
                let u = (i as f64) / 61.0;
                (1.0 - (1.0 - u).powf(0.30)) / 0.30
            })
            .collect();
        assert_eq!(monika_gpd_fit_mle_f64(bnd.as_ptr(), bnd.len(), &mut xi, &mut sigma, &mut conv), 0);
        assert!(xi < -0.1 && xi > -0.7 && sigma > 0.5 && conv == 1);

        // Fail-closed guards
        assert_eq!(monika_gpd_fit_mle_f64(fat.as_ptr(), 4, &mut xi, &mut sigma, &mut conv), -1);
        assert_eq!(monika_gpd_fit_mle_f64(core::ptr::null(), 10, &mut xi, &mut sigma, &mut conv), -1);
        assert_eq!(monika_gpd_fit_mle_f64([-1.0; 10].as_ptr(), 10, &mut xi, &mut sigma, &mut conv), -1);
        assert_eq!(monika_gpd_fit_mle_f64([0.0; 10].as_ptr(), 10, &mut xi, &mut sigma, &mut conv), -1);
        assert_eq!(monika_gpd_fit_mle_f64([1e-12; 10].as_ptr(), 10, &mut xi, &mut sigma, &mut conv), -1);

        // Cover helper edge branches: ty <= -1, non-finite k, u <= 0, invalid xi/sigma, brent_root edges
        assert!(gpd_h(&[2.0], 0.5).is_nan());
        assert!(gpd_h(&[1.0, 2.0], 0.6).is_nan());
        assert!(gpd_k(&[1.0, 2.0], 0.6).is_nan());
        assert!(gpd_ll(&[1.0, 2.0], 0.0, 0.0).is_infinite());
        assert!(gpd_ll(&[1.0, 2.0], -0.6, 1.0).is_infinite());
        assert!(gpd_ll(&[1.0, 2.0], 0.1, 1.0).is_finite());
        assert!(gpd_ll(&[1.0, 2.0], 0.0, 1.0).is_finite());
        assert!(brent_root(0.0, 2.0, 1e-6, 10, &|x| if x < 0.5 { f64::NAN } else { x - 1.0 }).is_none());
        assert_eq!(brent_root(0.0, 1.0, 1e-6, 10, &|x| x), Some(0.0));
        assert_eq!(brent_root(0.0, 1.0, 1e-6, 10, &|x| x - 1.0), Some(1.0));
        assert!(brent_root(0.0, 1.0, 1e-6, 10, &|x| x * x + 1.0).is_none());
        assert!(brent_root(0.0, 3.0, 1e-15, 2, &|x| x.cos()).is_some());
        assert!(brent_root(0.0, 2.0, 1e-12, 20, &|x| if (x - 1.0).abs() < 1e-6 { f64::NAN } else { x - 1.0 }).is_none());
        // Smooth nonlinear curve exercises Brent inverse quadratic / secant step (d = p / q)
        let cube_root = brent_root(0.0, 2.0, 1e-12, 50, &|x| x * x * x - 0.5).unwrap();
        assert!((cube_root - 0.5_f64.cbrt()).abs() < 1e-9);
        // Constant positive exceedances hit converged=true baseline with zero improving bracket
        assert_eq!(monika_gpd_fit_mle_f64([1.0; 12].as_ptr(), 12, &mut xi, &mut sigma, &mut conv), 0);
        assert_eq!(conv, 1);
        // Bimodal / steep input hits ll <= best_ll; tiny scale hits sigma_orig <= 1e-8
        let tiny_mix = [1e-9, 1e-9, 1e-9, 1e-9, 1e-9, 1e-9, 1e-9, 1.0];
        assert_eq!(monika_gpd_fit_mle_f64(tiny_mix.as_ptr(), tiny_mix.len(), &mut xi, &mut sigma, &mut conv), 0);
        let const_eps = [1e-9, 1e-9, 1e-9, 1e-9, 1e-9, 1e-9, 1e-9, 1e-8, 1e-8, 1e-8];
        assert_eq!(monika_gpd_fit_mle_f64(const_eps.as_ptr(), const_eps.len(), &mut xi, &mut sigma, &mut conv), -1);
    }
}
