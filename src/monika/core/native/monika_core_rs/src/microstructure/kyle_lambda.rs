use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Kyle's Lambda (Rolling OLS Price Impact)
// ============================================================================

pub fn kyle_lambda_ols(y: &[f64], x: &[f64], window: usize) -> Result<Vec<f64>> {
    let len = y.len();
    if len != x.len() || len < window || window < 3 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![0.0_f64; len];
    let code = monika_kyle_lambda_ols_f64(y.as_ptr(), x.as_ptr(), len, window, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("Kyle's Lambda calculation failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_kyle_lambda_ols_f64(
    y_ptr: *const f64,
    x_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if y_ptr.is_null() || x_ptr.is_null() || out_ptr.is_null() || len < window || window < 3 {
            return -1;
        }
    let y = unsafe { slice::from_raw_parts(y_ptr, len) };
    let x = unsafe { slice::from_raw_parts(x_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = 0.0;
    }

    let w_f = window as f64;
    for i in (window - 1)..len {
        let start = i - (window - 1);
        let y_sl = &y[start..=i];
        let x_sl = &x[start..=i];

        let mut x_sum = 0.0_f64;
        let mut y_sum = 0.0_f64;
        let mut all_finite = true;
        for k in 0..window {
            if !x_sl[k].is_finite() || !y_sl[k].is_finite() {
                all_finite = false;
                break;
            }
            x_sum += x_sl[k];
            y_sum += y_sl[k];
        }
        if !all_finite {
            out[i] = f64::NAN;
            continue;
        }
        let x_mean = x_sum / w_f;
        let y_mean = y_sum / w_f;

        let mut denom = 0.0_f64;
        let mut num = 0.0_f64;
        for k in 0..window {
            let x_dm = x_sl[k] - x_mean;
            let y_dm = y_sl[k] - y_mean;
            denom += x_dm * x_dm;
            num += x_dm * y_dm;
        }
        if !denom.is_finite() || !num.is_finite() {
            out[i] = f64::NAN;
        } else if denom < 1e-12 {
            out[i] = 0.0;
        } else {
            out[i] = num / denom;
        }
    }
    0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_kyle_lambda_basic_and_edges() {
        let y = [1.0, 2.0, 3.0, 4.0, 5.0];
        let x = [10.0, 20.0, 30.0, 40.0, 50.0];
        let res = kyle_lambda_ols(&y, &x, 3).unwrap();
        assert_eq!(res[0], 0.0);
        assert_eq!(res[1], 0.0);
        assert!((res[2] - 0.1).abs() < 1e-6);

        let flat_x = [5.0, 5.0, 5.0, 5.0];
        let y4 = [1.0, 2.0, 3.0, 4.0];
        let res_flat = kyle_lambda_ols(&y4, &flat_x, 3).unwrap();
        assert_eq!(res_flat[2], 0.0);

        let y_huge = [1e308, -1e308, 1e308];
        let x_huge = [1e308, -1e308, 1e308];
        let res_huge = kyle_lambda_ols(&y_huge, &x_huge, 3).unwrap();
        assert!(res_huge[2].is_nan());

        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let y_bad = [1.0, bad, 3.0, 4.0];
            let res_bad = kyle_lambda_ols(&y_bad, &y4, 3).unwrap();
            assert!(res_bad[2].is_nan());
        }
    }

    #[test]
    fn test_kyle_lambda_c_abi_fail_closed() {
        let y = [1.0, 2.0, 3.0];
        let x = [1.0, 2.0, 3.0];
        let mut out = [0.0; 3];

        assert_eq!(monika_kyle_lambda_ols_f64(std::ptr::null(), x.as_ptr(), 3, 3, out.as_mut_ptr()), -1);
        assert_eq!(monika_kyle_lambda_ols_f64(y.as_ptr(), std::ptr::null(), 3, 3, out.as_mut_ptr()), -1);
        assert_eq!(monika_kyle_lambda_ols_f64(y.as_ptr(), x.as_ptr(), 3, 3, std::ptr::null_mut()), -1);
        assert_eq!(monika_kyle_lambda_ols_f64(y.as_ptr(), x.as_ptr(), 0, 3, out.as_mut_ptr()), -1);
        assert_eq!(monika_kyle_lambda_ols_f64(y.as_ptr(), x.as_ptr(), 3, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_kyle_lambda_ols_f64(y.as_ptr(), x.as_ptr(), 2, 3, out.as_mut_ptr()), -1);
        assert_eq!(monika_kyle_lambda_ols_f64(y.as_ptr(), x.as_ptr(), 3, usize::MAX, out.as_mut_ptr()), -1);

        assert!(kyle_lambda_ols(&[1.0, 2.0], &[1.0, 2.0], 3).is_err());
        assert!(kyle_lambda_ols(&[1.0, 2.0, 3.0], &[1.0, 2.0], 3).is_err());
    }
}
