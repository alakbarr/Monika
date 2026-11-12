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
    if a_ptr.is_null() || b_ptr.is_null() || out_dist.is_null() || a_len == 0 || b_len == 0 {
        return -1;
    }

    let a = unsafe { slice::from_raw_parts(a_ptr, a_len) };
    let b = unsafe { slice::from_raw_parts(b_ptr, b_len) };

    let n = a_len;
    let m = b_len;
    let r = radius;

    let stride = m + 1;
    let mut dtw = vec![f64::INFINITY; (n + 1) * stride];
    dtw[0] = 0.0;

    for i in 1..=n {
        let j_lo = if i > r { i - r } else { 1 };
        let j_hi = (i + r).min(m);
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
    unsafe {
        *out_dist = norm;
    }
    0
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
}
