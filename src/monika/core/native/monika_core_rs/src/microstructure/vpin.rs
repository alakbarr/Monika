use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Volume-Synchronized Probability of Informed Trading (VPIN)
// ============================================================================

pub fn vpin_fractional(
    prices: &[f64],
    volumes: &[f64],
    bucket_volume: f64,
    n_buckets: usize,
) -> Result<f64> {
    if prices.len() != volumes.len()
        || prices.len() < 2
        || bucket_volume <= 0.0
        || !bucket_volume.is_finite()
        || n_buckets == 0
    {
        return Err(MonikaError::InvalidLength);
    }
    let res = monika_vpin_fractional_f64(
        prices.as_ptr(),
        volumes.as_ptr(),
        prices.len(),
        bucket_volume,
        n_buckets,
    );
    if res.is_nan() {
        return Err(MonikaError::MathError("VPIN computation returned NaN".into()));
    }
    Ok(res)
}

#[no_mangle]
pub extern "C" fn monika_vpin_fractional_f64(
    prices_ptr: *const f64,
    volumes_ptr: *const f64,
    len: usize,
    bucket_volume: f64,
    n_buckets: usize,
) -> f64 {
    crate::error::ffi_guard(f64::NAN, || {
        if prices_ptr.is_null() || volumes_ptr.is_null() || len < 2 || bucket_volume <= 0.0 || !bucket_volume.is_finite() || n_buckets == 0 {
            return f64::NAN;
        }
    let prices = unsafe { slice::from_raw_parts(prices_ptr, len) };
    let volumes = unsafe { slice::from_raw_parts(volumes_ptr, len) };

    if !prices.iter().all(|v| v.is_finite()) || !volumes.iter().all(|v| v.is_finite() && *v >= 0.0) {
        return f64::NAN;
    }

    let mut bucket_buys: Vec<f64> = Vec::with_capacity(n_buckets.max(64));
    let mut bucket_sells: Vec<f64> = Vec::with_capacity(n_buckets.max(64));

    let mut curr_b = 0.0_f64;
    let mut curr_s = 0.0_f64;
    let mut rem_space = bucket_volume;

    for i in 0..len {
        let tot_v = volumes[i];
        if !(tot_v > 0.0) || !tot_v.is_finite() || !prices[i].is_finite() {
            continue;
        }
        let dp = if i == 0 { 0.0 } else { prices[i] - prices[i - 1] };
        let buy_pct = if dp > 0.0 {
            1.0
        } else if dp < 0.0 {
            0.0
        } else {
            0.5
        };
        let mut b_left = tot_v * buy_pct;
        let mut s_left = tot_v * (1.0 - buy_pct);
        let mut v_left = tot_v;

        while v_left >= rem_space {
            let frac = rem_space / v_left;
            curr_b += b_left * frac;
            curr_s += s_left * frac;
            bucket_buys.push(curr_b);
            bucket_sells.push(curr_s);

            b_left -= b_left * frac;
            s_left -= s_left * frac;
            let next_v = v_left - rem_space;
            if next_v >= v_left {
                return f64::NAN;
            }
            v_left = next_v;

            curr_b = 0.0;
            curr_s = 0.0;
            rem_space = bucket_volume;
        }

        if v_left > 0.0 {
            curr_b += b_left;
            curr_s += s_left;
            rem_space -= v_left;
        }
    }

    let min_req = if n_buckets < 10 { n_buckets } else { 10 };
    if bucket_buys.len() < min_req || min_req == 0 {
        return f64::NAN;
    }

    let start = bucket_buys.len().saturating_sub(n_buckets);
    let mut sum_imb = 0.0_f64;
    let mut denom = 0.0_f64;
    for idx in start..bucket_buys.len() {
        let b = bucket_buys[idx];
        let s = bucket_sells[idx];
        sum_imb += (b - s).abs();
        denom += b + s;
    }

    if denom <= 1e-12 {
        return f64::NAN;
    }
    (sum_imb / denom).clamp(0.0, 1.0)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_vpin_basic() {
        let prices = [100.0, 101.0, 102.0, 101.5, 103.0, 104.0, 103.0, 105.0, 106.0, 107.0, 108.0, 109.0];
        let volumes = [10.0, 20.0, 15.0, 25.0, 30.0, 20.0, 15.0, 25.0, 30.0, 20.0, 15.0, 25.0];
        let res = vpin_fractional(&prices, &volumes, 20.0, 5).unwrap();
        assert!(res >= 0.0 && res <= 1.0);
    }

    #[test]
    fn test_vpin_invalid_inputs_and_zero_volume_fail_closed() {
        let prices = [100.0; 20];
        let vols = [10.0; 20];
        assert!(monika_vpin_fractional_f64(std::ptr::null(), vols.as_ptr(), 20, 10.0, 5).is_nan());
        assert!(monika_vpin_fractional_f64(prices.as_ptr(), std::ptr::null(), 20, 10.0, 5).is_nan());
        assert!(monika_vpin_fractional_f64(prices.as_ptr(), vols.as_ptr(), 0, 10.0, 5).is_nan());
        assert!(monika_vpin_fractional_f64(prices.as_ptr(), vols.as_ptr(), 1, 10.0, 5).is_nan());
        assert!(monika_vpin_fractional_f64(prices.as_ptr(), vols.as_ptr(), 20, 0.0, 5).is_nan());
        assert!(monika_vpin_fractional_f64(prices.as_ptr(), vols.as_ptr(), 20, -1.0, 5).is_nan());
        assert!(monika_vpin_fractional_f64(prices.as_ptr(), vols.as_ptr(), 20, f64::NAN, 5).is_nan());
        assert!(monika_vpin_fractional_f64(prices.as_ptr(), vols.as_ptr(), 20, f64::INFINITY, 5).is_nan());
        assert!(monika_vpin_fractional_f64(prices.as_ptr(), vols.as_ptr(), 20, 10.0, 0).is_nan());

        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let mut bad_p = prices;
            bad_p[3] = bad;
            assert!(monika_vpin_fractional_f64(bad_p.as_ptr(), vols.as_ptr(), 20, 10.0, 5).is_nan());
            let mut bad_v = vols;
            bad_v[3] = bad;
            assert!(monika_vpin_fractional_f64(prices.as_ptr(), bad_v.as_ptr(), 20, 10.0, 5).is_nan());
        }

        let mut neg_v = vols;
        neg_v[2] = -0.1;
        assert!(monika_vpin_fractional_f64(prices.as_ptr(), neg_v.as_ptr(), 20, 10.0, 5).is_nan());

        let zero_vols = [0.0; 20];
        assert!(vpin_fractional(&prices, &zero_vols, 10.0, 10).is_err());
        assert!(vpin_fractional(&[1.0, 2.0], &[1.0], 10.0, 1).is_err());
        assert!(vpin_fractional(&[1.0, 2.0], &[1.0, 1.0], 10.0, 0).is_err());
        assert!(monika_vpin_fractional_f64(prices.as_ptr(), zero_vols.as_ptr(), 20, 10.0, 10).is_nan());

        // Huge volume vs tiny bucket_volume underflows v_left - rem_space == v_left -> fails closed without hang
        let two_p = [100.0, 101.0];
        let two_v = [1e30, 1e30];
        assert!(monika_vpin_fractional_f64(two_p.as_ptr(), two_v.as_ptr(), 2, 1.0, 2).is_nan());
        assert!(monika_vpin_fractional_f64(two_p.as_ptr(), [1e-13, 1e-13].as_ptr(), 2, 1e-13, 1).is_nan());
    }
}
