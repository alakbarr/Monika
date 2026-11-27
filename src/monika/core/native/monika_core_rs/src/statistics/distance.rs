use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Dynamic Time Warping (DTW) Distance
// ============================================================================

pub fn dtw_distance(a: &[f64], b: &[f64], radius: usize) -> Result<f64> {
    if a.is_empty() || b.is_empty() {
        return Err(MonikaError::EmptyInput);
    }
    let mut dist = 0.0_f64;
    let code = monika_dtw_distance_f64(a.as_ptr(), a.len(), b.as_ptr(), b.len(), radius, &mut dist);
    if code != 0 {
        return Err(MonikaError::MathError("DTW distance calculation failed".into()));
    }
    Ok(dist)
}

#[no_mangle]
pub extern "C" fn monika_dtw_distance_f64(
    a_ptr: *const f64,
    a_len: usize,
    b_ptr: *const f64,
    b_len: usize,
    radius: usize,
    out_dist: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        let max_elems = (isize::MAX as usize) / std::mem::size_of::<f64>();
    if a_ptr.is_null()
        || b_ptr.is_null()
        || out_dist.is_null()
        || a_len == 0
        || b_len == 0
        || a_len > max_elems
        || b_len > max_elems
    {
        return -1;
    }

    let n = a_len;
    let m = b_len;
    let r = radius;

    let Some(n1) = n.checked_add(1) else {
        return -1;
    };
    let Some(stride) = m.checked_add(1) else {
        return -1;
    };
    let Some(dp_len) = n1.checked_mul(stride) else {
        return -1;
    };
    if dp_len > max_elems {
        return -1;
    }

    let a = unsafe { slice::from_raw_parts(a_ptr, a_len) };
    let b = unsafe { slice::from_raw_parts(b_ptr, b_len) };
    if !a.iter().all(|v| v.is_finite()) || !b.iter().all(|v| v.is_finite()) {
        return -1;
    }

    let mut dtw = vec![f64::INFINITY; dp_len];
    dtw[0] = 0.0;

    for i in 1..=n {
        let j_lo = if i > r { i - r } else { 1 };
        let j_hi = i.saturating_add(r).min(m);
        let a_val = a[i - 1];

        let row_curr = i * stride;
        let row_prev = (i - 1) * stride;

        for j in j_lo..=j_hi {
            let cost = (a_val - b[j - 1]).powi(2);
            let ins = dtw[row_prev + j];
            let del = dtw[row_curr + (j - 1)];
            let mch = dtw[row_prev + (j - 1)];

            let min_prev = ins.min(del).min(mch);
            dtw[row_curr + j] = cost + min_prev;
        }
    }

    let raw_dtw = dtw[n * stride + m];
    let norm = (raw_dtw.sqrt()) / (n.max(1) as f64).sqrt();
    if !norm.is_finite() {
        return -1;
    }
    unsafe {
        *out_dist = norm;
    }
    0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_dtw_identical_series() {
        let a = [1.0, 2.0, 3.0, 4.0, 5.0];
        let d = dtw_distance(&a, &a, 2).unwrap();
        assert!(d.abs() < 1e-12);
    }

    #[test]
    fn test_dtw_c_abi_fail_closed() {
        let a = [1.0, 2.0, 3.0];
        let b = [1.0, 2.5, 3.0];
        let mut out = 0.0;

        assert_eq!(monika_dtw_distance_f64(std::ptr::null(), 3, b.as_ptr(), 3, 2, &mut out), -1);
        assert_eq!(monika_dtw_distance_f64(a.as_ptr(), 3, std::ptr::null(), 3, 2, &mut out), -1);
        assert_eq!(monika_dtw_distance_f64(a.as_ptr(), 3, b.as_ptr(), 3, 2, std::ptr::null_mut()), -1);
        assert_eq!(monika_dtw_distance_f64(a.as_ptr(), 0, b.as_ptr(), 3, 2, &mut out), -1);
        assert_eq!(monika_dtw_distance_f64(a.as_ptr(), 3, b.as_ptr(), 0, 2, &mut out), -1);
        assert_eq!(monika_dtw_distance_f64(a.as_ptr(), usize::MAX, b.as_ptr(), 3, 2, &mut out), -1);
        assert_eq!(monika_dtw_distance_f64(a.as_ptr(), 3, b.as_ptr(), usize::MAX, 2, &mut out), -1);
        assert_eq!(monika_dtw_distance_f64(a.as_ptr(), 1 << 32, b.as_ptr(), 1 << 32, 2, &mut out), -1);

        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bad_a = [1.0, bad, 3.0];
            assert_eq!(monika_dtw_distance_f64(bad_a.as_ptr(), 3, b.as_ptr(), 3, 2, &mut out), -1);
            assert_eq!(monika_dtw_distance_f64(a.as_ptr(), 3, bad_a.as_ptr(), 3, 2, &mut out), -1);
            assert!(dtw_distance(&bad_a, &b, 2).is_err());
        }

        // Band unreachable when |n - m| > radius -> norm is Inf -> -1
        assert_eq!(monika_dtw_distance_f64(a.as_ptr(), 3, [1.0].as_ptr(), 1, 0, &mut out), -1);
        // Cost overflow to Inf -> -1
        assert_eq!(monika_dtw_distance_f64([1e200].as_ptr(), 1, [-1e200].as_ptr(), 1, 1, &mut out), -1);
        // Radius = usize::MAX saturating_add works
        assert_eq!(monika_dtw_distance_f64(a.as_ptr(), 3, b.as_ptr(), 3, usize::MAX, &mut out), 0);

        assert!(dtw_distance(&[], &b, 2).is_err());
        assert!(dtw_distance(&a, &[], 2).is_err());
    }
}
