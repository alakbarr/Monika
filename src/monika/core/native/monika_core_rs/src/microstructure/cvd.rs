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
    if prices_ptr.is_null() || volumes_ptr.is_null() || out_cvd_ptr.is_null() || len == 0 {
        return -1;
    }
    let prices = unsafe { slice::from_raw_parts(prices_ptr, len) };
    let volumes = unsafe { slice::from_raw_parts(volumes_ptr, len) };
    let out_cvd = unsafe { slice::from_raw_parts_mut(out_cvd_ptr, len) };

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
        out_cvd[i] = cvd;
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_tick_rule_cvd_basic() {
        let prices = [100.0, 101.0, 100.5, 100.5, 102.0];
        let volumes = [10.0, 20.0, 15.0, 5.0, 25.0];
        let res = tick_rule_cvd(&prices, &volumes).unwrap();
        // 0: +10 = 10
        // 1: p > prev -> +20 -> 30
        // 2: p < prev -> -15 -> 15
        // 3: p == prev -> -5 -> 10
        // 4: p > prev -> +25 -> 35
        assert_eq!(res, vec![10.0, 30.0, 15.0, 10.0, 35.0]);
    }
}
