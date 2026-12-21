use std::slice;
use crate::error::{MonikaError, Result};

/// Solves Equal Risk Contribution (ERC) Risk Parity via Cyclical Coordinate Descent.
///
/// # Arguments
/// * `cov` - Flat n*n covariance matrix (row-major).
/// * `n` - Number of assets.
/// * `max_iter` - Maximum iterations (defaults to 100 if 0).
///
/// # Returns
/// Normalized portfolio weights `Vec<f64>` summing to 1.0.
pub fn solve_risk_parity(cov: &[f64], n: usize, max_iter: usize) -> Result<Vec<f64>> {
    if n == 0 {
        return Err(MonikaError::InvalidDimensions("Asset count n must be > 0".into()));
    }
    let Some(cov_len) = n.checked_mul(n) else {
        return Err(MonikaError::InvalidDimensions("n * n overflow".into()));
    };
    if cov.len() < cov_len {
        return Err(MonikaError::InvalidDimensions(format!(
            "Covariance matrix length {} < n*n {}",
            cov.len(),
            cov_len
        )));
    }
    if !cov[..cov_len].iter().all(|v| v.is_finite()) {
        return Err(MonikaError::MathError("Covariance matrix contains non-finite value".into()));
    }

    if n == 1 {
        return Ok(vec![1.0]);
    }

    let mut w = vec![1.0 / (n as f64); n];
    let b = 1.0 / (n as f64);
    let iters = if max_iter == 0 { 100 } else { max_iter };

    for _ in 0..iters {
        for i in 0..n {
            let mut cov_w_i = 0.0;
            let row_offset = i * n;
            for j in 0..n {
                cov_w_i += cov[row_offset + j] * w[j];
            }
            if !cov_w_i.is_finite() {
                return Err(MonikaError::MathError("Non-finite covariance product".into()));
            }

            let a = cov[row_offset + i];
            let big_b = cov_w_i - a * w[i];
            let disc = big_b * big_b + 4.0 * a * b;

            if disc >= 0.0 && disc.is_finite() && a > 1e-12 {
                w[i] = (-big_b + disc.sqrt()) / (2.0 * a);
            }
        }
    }

    let mut sum_w = 0.0;
    for i in 0..n {
        if w[i] < 1e-6 {
            w[i] = 1e-6;
        }
        sum_w += w[i];
    }

    let mut out_weights = vec![0.0; n];
    for i in 0..n {
        out_weights[i] = w[i] / sum_w;
    }
    Ok(out_weights)
}

/// Equal Risk Contribution (ERC) Risk Parity via Cyclical Coordinate Descent (C-ABI)
#[no_mangle]
pub extern "C" fn monika_solve_risk_parity_f64(
    cov_ptr: *const f64,
    n: usize,
    max_iter: usize,
    out_weights_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if cov_ptr.is_null() || out_weights_ptr.is_null() || n == 0 {
            return -1;
        }
        let Some(cov_len) = n.checked_mul(n) else {
            return -1;
        };

        let cov = unsafe { slice::from_raw_parts(cov_ptr, cov_len) };
        let out_weights = unsafe { slice::from_raw_parts_mut(out_weights_ptr, n) };

        match solve_risk_parity(cov, n, max_iter) {
            Ok(weights) => {
                out_weights.copy_from_slice(&weights);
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
    fn test_risk_parity_single_asset() {
        let cov = [0.04];
        let w = solve_risk_parity(&cov, 1, 100).unwrap();
        assert_eq!(w.len(), 1);
        assert!((w[0] - 1.0).abs() < 1e-9);
    }

    #[test]
    fn test_risk_parity_uncorrelated_assets() {
        // 2 assets: asset 1 vol 0.1 (var 0.01), asset 2 vol 0.2 (var 0.04)
        // ERC weights should be inversely proportional to volatility: w1 = 2/3, w2 = 1/3
        let cov = [
            0.01, 0.0,
            0.0, 0.04,
        ];
        let w = solve_risk_parity(&cov, 2, 500).unwrap();
        assert_eq!(w.len(), 2);
        assert!((w.iter().sum::<f64>() - 1.0).abs() < 1e-4);
        assert!((w[0] - 2.0 / 3.0).abs() < 1e-2);
        assert!((w[1] - 1.0 / 3.0).abs() < 1e-2);
    }

    #[test]
    fn test_risk_parity_c_abi() {
        let cov = [0.04, 0.0, 0.0, 0.04];
        let mut out = [0.0; 2];
        let rc = monika_solve_risk_parity_f64(cov.as_ptr(), 2, 100, out.as_mut_ptr());
        assert_eq!(rc, 0);
        assert!((out[0] - 0.5).abs() < 1e-4);
        assert!((out[1] - 0.5).abs() < 1e-4);

        // Zero max_iter defaults to 100
        let rc_zero_iter = monika_solve_risk_parity_f64(cov.as_ptr(), 2, 0, out.as_mut_ptr());
        assert_eq!(rc_zero_iter, 0);

        // Fail-closed C-ABI & Tier 1 tests
        assert_eq!(monika_solve_risk_parity_f64(std::ptr::null(), 2, 10, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_risk_parity_f64(cov.as_ptr(), 2, 10, std::ptr::null_mut()), -1);
        assert_eq!(monika_solve_risk_parity_f64(cov.as_ptr(), 0, 10, out.as_mut_ptr()), -1);
        assert_eq!(monika_solve_risk_parity_f64(cov.as_ptr(), usize::MAX, 10, out.as_mut_ptr()), -1);
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bad_cov = [0.04, bad, 0.0, 0.04];
            assert_eq!(monika_solve_risk_parity_f64(bad_cov.as_ptr(), 2, 10, out.as_mut_ptr()), -1);
            assert!(solve_risk_parity(&bad_cov, 2, 10).is_err());
        }
        assert!(solve_risk_parity(&cov, 0, 10).is_err());
        assert!(solve_risk_parity(&cov, usize::MAX, 10).is_err());
        assert!(solve_risk_parity(&[0.04], 2, 10).is_err());
        assert!(solve_risk_parity(&[0.0001, 1e308, 0.0, 0.0001], 2, 10).is_err());
        let zero_cov = [0.0; 4];
        let wz = solve_risk_parity(&zero_cov, 2, 10).unwrap();
        assert!((wz[0] - 0.5).abs() < 1e-12);
        // Huge variance disparity drives w[1] below 1e-6 floor
        let disp_cov = [1e-4, 0.0, 0.0, 1e14];
        let wd = solve_risk_parity(&disp_cov, 2, 100).unwrap();
        assert!(wd[0] > 0.9999 && wd[1] > 0.0);
    }
}
