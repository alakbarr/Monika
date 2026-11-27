use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Time-Series Rank
// ============================================================================

pub fn ts_rank(arr: &[f64], window: usize) -> Result<Vec<f64>> {
    let len = arr.len();
    if len < window || window == 0 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; len];
    let code = monika_ts_rank_f64(arr.as_ptr(), len, window, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("TS rank calculation failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_ts_rank_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if arr_ptr.is_null() || out_ptr.is_null() || len < window || window == 0 {
            return -1;
        }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    let w_f = window as f64;
    for t in (window - 1)..len {
        let win_start = t + 1 - window;
        let last = arr[t];
        if !last.is_finite() {
            out[t] = f64::NAN;
            continue;
        }

        let mut has_nan = false;
        let mut count_less = 0usize;
        let mut count_eq = 0usize;

        for i in win_start..=t {
            let v = arr[i];
            if !v.is_finite() {
                has_nan = true;
                break;
            }
            if v < last {
                count_less += 1;
            } else if v == last {
                count_eq += 1;
            }
        }

        if has_nan {
            out[t] = f64::NAN;
        } else {
            out[t] = (count_less as f64 + 0.5 * (count_eq as f64 + 1.0)) / w_f;
        }
    }
    0
    })
}

// ============================================================================
// Decay Linear
// ============================================================================

pub fn decay_linear(arr: &[f64], window: usize) -> Result<Vec<f64>> {
    let len = arr.len();
    if len < window || window == 0 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; len];
    let code = monika_decay_linear_f64(arr.as_ptr(), len, window, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("Decay linear calculation failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_decay_linear_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if arr_ptr.is_null() || out_ptr.is_null() || len < window || window == 0 {
            return -1;
        }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    let w_f = window as f64;
    let sum_w = w_f * (w_f + 1.0) * 0.5;

    for t in (window - 1)..len {
        let win_start = t + 1 - window;
        let mut has_nan = false;
        let mut weighted_sum = 0.0_f64;

        for k in 0..window {
            let v = arr[win_start + k];
            if !v.is_finite() {
                has_nan = true;
                break;
            }
            let w = (k + 1) as f64;
            weighted_sum += v * w;
        }

        if has_nan {
            out[t] = f64::NAN;
        } else {
            out[t] = weighted_sum / sum_w;
        }
    }
    0
    })
}

// ============================================================================
// Rolling Correlation
// ============================================================================

pub fn rolling_corr(x: &[f64], y: &[f64], window: usize) -> Result<Vec<f64>> {
    let len = x.len();
    if len != y.len() || len < window || window < 2 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; len];
    let code = monika_rolling_corr_f64(x.as_ptr(), y.as_ptr(), len, window, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("Rolling corr calculation failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_rolling_corr_f64(
    x_ptr: *const f64,
    y_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if x_ptr.is_null() || y_ptr.is_null() || out_ptr.is_null() || len < window || window < 2 {
            return -1;
        }
    let x = unsafe { slice::from_raw_parts(x_ptr, len) };
    let y = unsafe { slice::from_raw_parts(y_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    let w_f = window as f64;
    let denom_deg = (window - 1) as f64;

    for t in (window - 1)..len {
        let win_start = t + 1 - window;
        let mut has_nan = false;
        let mut sum_x = 0.0_f64;
        let mut sum_y = 0.0_f64;

        for i in win_start..=t {
            let xi = x[i];
            let yi = y[i];
            if !xi.is_finite() || !yi.is_finite() {
                has_nan = true;
                break;
            }
            sum_x += xi;
            sum_y += yi;
        }

        if has_nan {
            out[t] = f64::NAN;
            continue;
        }

        let mean_x = sum_x / w_f;
        let mean_y = sum_y / w_f;

        let mut var_x = 0.0_f64;
        let mut var_y = 0.0_f64;
        let mut cov_xy = 0.0_f64;

        for i in win_start..=t {
            let dx = x[i] - mean_x;
            let dy = y[i] - mean_y;
            var_x += dx * dx;
            var_y += dy * dy;
            cov_xy += dx * dy;
        }

        let var_x_sample = var_x / denom_deg;
        let var_y_sample = var_y / denom_deg;

        if var_x_sample <= 1e-14 || var_y_sample <= 1e-14 {
            out[t] = f64::NAN;
        } else {
            let std_prod = (var_x_sample * var_y_sample).sqrt();
            let cov_sample = cov_xy / denom_deg;
            let corr = (cov_sample / std_prod).clamp(-1.0, 1.0);
            out[t] = corr;
        }
    }
    0
    })
}

// ============================================================================
// Rolling Argmax & Argmin
// ============================================================================

pub fn ts_argmax(arr: &[f64], window: usize) -> Result<Vec<f64>> {
    let len = arr.len();
    if len < window || window < 1 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; len];
    let code = monika_ts_argmax_f64(arr.as_ptr(), len, window, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("TS argmax calculation failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_ts_argmax_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if arr_ptr.is_null() || out_ptr.is_null() || len < window || window < 1 {
            return -1;
        }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    for i in (window - 1)..len {
        let start = i + 1 - window;
        let mut max_val = f64::NEG_INFINITY;
        let mut max_idx = 0usize;
        let mut has_nan = false;

        for offset in 0..window {
            let v = arr[start + offset];
            if !v.is_finite() {
                has_nan = true;
                break;
            }
            if v > max_val {
                max_val = v;
                max_idx = offset;
            }
        }
        out[i] = if has_nan { f64::NAN } else { max_idx as f64 };
    }
    0
    })
}

pub fn ts_argmin(arr: &[f64], window: usize) -> Result<Vec<f64>> {
    let len = arr.len();
    if len < window || window < 1 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; len];
    let code = monika_ts_argmin_f64(arr.as_ptr(), len, window, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("TS argmin calculation failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_ts_argmin_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if arr_ptr.is_null() || out_ptr.is_null() || len < window || window < 1 {
            return -1;
        }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    for i in (window - 1)..len {
        let start = i + 1 - window;
        let mut min_val = f64::INFINITY;
        let mut min_idx = 0usize;
        let mut has_nan = false;

        for offset in 0..window {
            let v = arr[start + offset];
            if !v.is_finite() {
                has_nan = true;
                break;
            }
            if v < min_val {
                min_val = v;
                min_idx = offset;
            }
        }
        out[i] = if has_nan { f64::NAN } else { min_idx as f64 };
    }
    0
    })
}

// ============================================================================
// Time-Series Mean & Sum
// ============================================================================

pub fn ts_mean(arr: &[f64], window: usize) -> Result<Vec<f64>> {
    let len = arr.len();
    if len < window || window == 0 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; len];
    let code = monika_ts_mean_f64(arr.as_ptr(), len, window, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("TS mean failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_ts_mean_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if arr_ptr.is_null() || out_ptr.is_null() || len < window || window < 1 {
            return -1;
        }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    let w_f = window as f64;
    for i in (window - 1)..len {
        let start = i + 1 - window;
        let mut sum = 0.0;
        let mut has_nan = false;
        for offset in 0..window {
            let v = arr[start + offset];
            if !v.is_finite() {
                has_nan = true;
                break;
            }
            sum += v;
        }
        out[i] = if has_nan { f64::NAN } else { sum / w_f };
    }
    0
    })
}

pub fn ts_sum(arr: &[f64], window: usize) -> Result<Vec<f64>> {
    let len = arr.len();
    if len < window || window == 0 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; len];
    let code = monika_ts_sum_f64(arr.as_ptr(), len, window, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("TS sum failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_ts_sum_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if arr_ptr.is_null() || out_ptr.is_null() || len < window || window < 1 {
            return -1;
        }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    for i in (window - 1)..len {
        let start = i + 1 - window;
        let mut sum = 0.0;
        let mut has_nan = false;
        for offset in 0..window {
            let v = arr[start + offset];
            if !v.is_finite() {
                has_nan = true;
                break;
            }
            sum += v;
        }
        out[i] = if has_nan { f64::NAN } else { sum };
    }
    0
    })
}

// ============================================================================
// Time-Series Standard Deviation (ddof=1)
// ============================================================================

pub fn ts_std(arr: &[f64], window: usize) -> Result<Vec<f64>> {
    let len = arr.len();
    if len < window || window < 2 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; len];
    let code = monika_ts_std_f64(arr.as_ptr(), len, window, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("TS std failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_ts_std_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if arr_ptr.is_null() || out_ptr.is_null() || len < window || window < 2 {
            return -1;
        }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    let w_f = window as f64;
    for i in (window - 1)..len {
        let start = i + 1 - window;
        let mut sum = 0.0;
        let mut has_nan = false;
        for offset in 0..window {
            let v = arr[start + offset];
            if !v.is_finite() {
                has_nan = true;
                break;
            }
            sum += v;
        }
        if has_nan {
            out[i] = f64::NAN;
            continue;
        }
        let mean = sum / w_f;
        let mut sq_diff = 0.0;
        for offset in 0..window {
            let diff = arr[start + offset] - mean;
            sq_diff += diff * diff;
        }
        out[i] = (sq_diff / (w_f - 1.0)).sqrt();
    }
    0
    })
}

// ============================================================================
// Time-Series Max & Min
// ============================================================================

pub fn ts_max(arr: &[f64], window: usize) -> Result<Vec<f64>> {
    let len = arr.len();
    if len < window || window == 0 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; len];
    let code = monika_ts_max_f64(arr.as_ptr(), len, window, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("TS max failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_ts_max_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if arr_ptr.is_null() || out_ptr.is_null() || len < window || window < 1 {
            return -1;
        }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    for i in (window - 1)..len {
        let start = i + 1 - window;
        let mut max_val = f64::NEG_INFINITY;
        let mut has_nan = false;
        for offset in 0..window {
            let v = arr[start + offset];
            if !v.is_finite() {
                has_nan = true;
                break;
            }
            if v > max_val {
                max_val = v;
            }
        }
        out[i] = if has_nan { f64::NAN } else { max_val };
    }
    0
    })
}

pub fn ts_min(arr: &[f64], window: usize) -> Result<Vec<f64>> {
    let len = arr.len();
    if len < window || window == 0 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; len];
    let code = monika_ts_min_f64(arr.as_ptr(), len, window, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("TS min failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_ts_min_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if arr_ptr.is_null() || out_ptr.is_null() || len < window || window < 1 {
            return -1;
        }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    for i in (window - 1)..len {
        let start = i + 1 - window;
        let mut min_val = f64::INFINITY;
        let mut has_nan = false;
        for offset in 0..window {
            let v = arr[start + offset];
            if !v.is_finite() {
                has_nan = true;
                break;
            }
            if v < min_val {
                min_val = v;
            }
        }
        out[i] = if has_nan { f64::NAN } else { min_val };
    }
    0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_ts_rank_basic() {
        let arr = [1.0, 3.0, 2.0, 5.0, 4.0];
        let res = ts_rank(&arr, 3).unwrap();
        assert!(res[0].is_nan());
        assert!(res[1].is_nan());
        assert!(res[2].is_finite());
    }

    #[test]
    fn test_ts_argmax_argmin() {
        let arr = [10.0, 50.0, 30.0];
        let argmax = ts_argmax(&arr, 3).unwrap();
        let argmin = ts_argmin(&arr, 3).unwrap();
        assert_eq!(argmax[2], 1.0);
        assert_eq!(argmin[2], 0.0);
    }

    #[test]
    fn test_ts_mean_and_sum() {
        let arr = [1.0, 2.0, 3.0, 4.0];
        let mean = ts_mean(&arr, 2).unwrap();
        let sum = ts_sum(&arr, 2).unwrap();
        assert!(mean[0].is_nan());
        assert_eq!(mean[1], 1.5);
        assert_eq!(mean[2], 2.5);
        assert_eq!(mean[3], 3.5);

        assert!(sum[0].is_nan());
        assert_eq!(sum[1], 3.0);
        assert_eq!(sum[2], 5.0);
        assert_eq!(sum[3], 7.0);
    }

    #[test]
    fn test_ts_std_and_extrema() {
        let arr = [10.0, 20.0, 30.0];
        let std = ts_std(&arr, 3).unwrap();
        let max = ts_max(&arr, 2).unwrap();
        let min = ts_min(&arr, 2).unwrap();
        assert!(std[0].is_nan() && std[1].is_nan());
        assert_eq!(std[2], 10.0);

        assert!(max[0].is_nan());
        assert_eq!(max[1], 20.0);
        assert_eq!(max[2], 30.0);

        assert!(min[0].is_nan());
        assert_eq!(min[1], 10.0);
        assert_eq!(min[2], 20.0);
    }

    fn assert_rolling_kernel_c_abi(
        name: &str,
        f: extern "C" fn(*const f64, usize, usize, *mut f64) -> i32,
        min_w: usize,
    ) {
        let arr = [1.0, 2.0, 2.0, 4.0];
        let mut out = [0.0; 4];
        assert_eq!(f(std::ptr::null(), 4, 2, out.as_mut_ptr()), -1, "{name}");
        assert_eq!(f(arr.as_ptr(), 4, 2, std::ptr::null_mut()), -1, "{name}");
        assert_eq!(f(arr.as_ptr(), 0, 2, out.as_mut_ptr()), -1, "{name}");
        assert_eq!(f(arr.as_ptr(), 4, min_w - 1, out.as_mut_ptr()), -1, "{name}");
        assert_eq!(f(arr.as_ptr(), 1, 2, out.as_mut_ptr()), -1, "{name}");
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bad_arr = [1.0, bad, 3.0, 4.0];
            assert_eq!(f(bad_arr.as_ptr(), 4, 2, out.as_mut_ptr()), 0, "{name}");
            assert!(out[1].is_nan() && out[2].is_nan(), "{name} failed to emit NaN on {bad}");
        }
    }

    #[test]
    fn test_monika_ts_rank_c_abi_fail_closed() {
        assert_rolling_kernel_c_abi("ts_rank", monika_ts_rank_f64, 1);
        assert!(ts_rank(&[1.0, 2.0], 0).is_err());
    }

    #[test]
    fn test_monika_decay_linear_c_abi_fail_closed() {
        let arr = [1.0, 2.0, 2.0, 4.0];
        assert!(decay_linear(&arr, 2).unwrap()[1].is_finite());
        assert_rolling_kernel_c_abi("decay_linear", monika_decay_linear_f64, 1);
        assert!(decay_linear(&arr, 0).is_err());
    }

    #[test]
    fn test_monika_ts_argmax_c_abi_fail_closed() {
        assert_rolling_kernel_c_abi("ts_argmax", monika_ts_argmax_f64, 1);
        assert!(ts_argmax(&[1.0, 2.0], 0).is_err());
    }

    #[test]
    fn test_monika_ts_argmin_c_abi_fail_closed() {
        assert_rolling_kernel_c_abi("ts_argmin", monika_ts_argmin_f64, 1);
        assert!(ts_argmin(&[1.0, 2.0], 0).is_err());
    }

    #[test]
    fn test_monika_ts_mean_c_abi_fail_closed() {
        assert_rolling_kernel_c_abi("ts_mean", monika_ts_mean_f64, 1);
        assert!(ts_mean(&[1.0, 2.0], 0).is_err());
    }

    #[test]
    fn test_monika_ts_sum_c_abi_fail_closed() {
        assert_rolling_kernel_c_abi("ts_sum", monika_ts_sum_f64, 1);
        assert!(ts_sum(&[1.0, 2.0], 0).is_err());
    }

    #[test]
    fn test_monika_ts_std_c_abi_fail_closed() {
        assert_rolling_kernel_c_abi("ts_std", monika_ts_std_f64, 2);
        assert!(ts_std(&[1.0, 2.0], 1).is_err());
    }

    #[test]
    fn test_monika_ts_max_c_abi_fail_closed() {
        assert_rolling_kernel_c_abi("ts_max", monika_ts_max_f64, 1);
        assert!(ts_max(&[1.0, 2.0], 0).is_err());
    }

    #[test]
    fn test_monika_ts_min_c_abi_fail_closed() {
        assert_rolling_kernel_c_abi("ts_min", monika_ts_min_f64, 1);
        assert!(ts_min(&[1.0, 2.0], 0).is_err());
    }

    #[test]
    fn test_monika_rolling_corr_c_abi_fail_closed() {
        let arr = [1.0, 2.0, 2.0, 4.0];
        let y = [2.0, 4.0, 6.0, 8.0];
        let mut out = [0.0; 4];

        assert!(rolling_corr(&arr, &y, 2).unwrap()[1].is_finite());
        assert!(rolling_corr(&[1.0, 1.0, 1.0], &y[..3], 2).unwrap()[1].is_nan());
        assert!(rolling_corr(&arr, &y[..2], 2).is_err());

        assert_eq!(monika_rolling_corr_f64(std::ptr::null(), y.as_ptr(), 4, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_rolling_corr_f64(arr.as_ptr(), std::ptr::null(), 4, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_rolling_corr_f64(arr.as_ptr(), y.as_ptr(), 4, 2, std::ptr::null_mut()), -1);
        assert_eq!(monika_rolling_corr_f64(arr.as_ptr(), y.as_ptr(), 0, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_rolling_corr_f64(arr.as_ptr(), y.as_ptr(), 4, 1, out.as_mut_ptr()), -1);
        assert_eq!(monika_rolling_corr_f64(arr.as_ptr(), y.as_ptr(), 1, 2, out.as_mut_ptr()), -1);
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bad_arr = [1.0, bad, 3.0, 4.0];
            assert_eq!(monika_rolling_corr_f64(bad_arr.as_ptr(), y.as_ptr(), 4, 2, out.as_mut_ptr()), 0);
            assert!(out[1].is_nan() && out[2].is_nan());
        }
    }
}
