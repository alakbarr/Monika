use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Tick-Rule Cumulative Volume Delta (CVD)
// ============================================================================

pub fn tick_rule_cvd(prices: &[f64], volumes: &[f64]) -> Result<Vec<f64>> {
    let len = prices.len();
    if len != volumes.len() || len == 0 {
        return Err(MonikaError::InvalidLength);
    }
    let mut out = vec![0.0_f64; len];
    let code = monika_tick_rule_cvd_f64(prices.as_ptr(), volumes.as_ptr(), len, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("Tick rule CVD calculation failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_tick_rule_cvd_f64(
    prices_ptr: *const f64,
    volumes_ptr: *const f64,
    len: usize,
    out_cvd_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if prices_ptr.is_null() || volumes_ptr.is_null() || out_cvd_ptr.is_null() || len == 0 {
            return -1;
        }
        let prices = unsafe { slice::from_raw_parts(prices_ptr, len) };
        let volumes = unsafe { slice::from_raw_parts(volumes_ptr, len) };
        let out_cvd = unsafe { slice::from_raw_parts_mut(out_cvd_ptr, len) };

        if !prices.iter().all(|v| v.is_finite())
            || !volumes.iter().all(|v| v.is_finite() && *v >= 0.0)
        {
            return -1;
        }

        let mut cvd = 0.0_f64;
        let mut prev_dir = 1.0_f64;
        for i in 0..len {
            let p = prices[i];
            let vol = volumes[i];
            let dir = if i == 0 {
                1.0
            } else if p > prices[i - 1] {
                1.0
            } else if p < prices[i - 1] {
                -1.0
            } else {
                prev_dir
            };
            prev_dir = dir;
            cvd += dir * vol;
            if !cvd.is_finite() {
                return -1;
            }
            out_cvd[i] = cvd;
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_tick_rule_cvd_basic() {
        let prices = [100.0, 101.0, 100.5, 100.5, 102.0];
        let volumes = [10.0, 20.0, 15.0, 5.0, 25.0];
        let res = tick_rule_cvd(&prices, &volumes).unwrap();
        assert_eq!(res, vec![10.0, 30.0, 15.0, 10.0, 35.0]);
    }

    #[test]
    fn test_tick_rule_cvd_fail_closed_c_abi_and_tier1() {
        let prices = [100.0, 101.0];
        let volumes = [10.0, 20.0];
        let mut out = [0.0; 2];

        assert_eq!(monika_tick_rule_cvd_f64(std::ptr::null(), volumes.as_ptr(), 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_tick_rule_cvd_f64(prices.as_ptr(), std::ptr::null(), 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_tick_rule_cvd_f64(prices.as_ptr(), volumes.as_ptr(), 2, std::ptr::null_mut()), -1);
        assert_eq!(monika_tick_rule_cvd_f64(prices.as_ptr(), volumes.as_ptr(), 0, out.as_mut_ptr()), -1);

        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bad_p = [100.0, bad];
            assert_eq!(monika_tick_rule_cvd_f64(bad_p.as_ptr(), volumes.as_ptr(), 2, out.as_mut_ptr()), -1);
            let bad_v = [10.0, bad];
            assert_eq!(monika_tick_rule_cvd_f64(prices.as_ptr(), bad_v.as_ptr(), 2, out.as_mut_ptr()), -1);
        }

        let neg_v = [10.0, -1.0];
        assert_eq!(monika_tick_rule_cvd_f64(prices.as_ptr(), neg_v.as_ptr(), 2, out.as_mut_ptr()), -1);

        let huge_v = [f64::MAX, f64::MAX];
        assert_eq!(monika_tick_rule_cvd_f64(prices.as_ptr(), huge_v.as_ptr(), 2, out.as_mut_ptr()), -1);

        assert!(tick_rule_cvd(&[], &[]).is_err());
        assert!(tick_rule_cvd(&[1.0, 2.0], &[1.0]).is_err());
        assert!(tick_rule_cvd(&[1.0, f64::NAN], &[1.0, 1.0]).is_err());
    }
}
