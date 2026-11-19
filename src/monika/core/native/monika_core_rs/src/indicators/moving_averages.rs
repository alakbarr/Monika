use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Simple Moving Average (SMA)
// ============================================================================

/// Safe idiomatic Rust API for Simple Moving Average.
pub fn sma(arr: &[f64], period: usize) -> Result<Vec<f64>> {
    if period == 0 || arr.len() < period {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; arr.len()];
    let code = monika_sma_f64(arr.as_ptr(), arr.len(), period, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("SMA calculation failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_sma_f64(
    arr_ptr: *const f64,
    len: usize,
    period: usize,
    out_ptr: *mut f64,
) -> i32 {
    if arr_ptr.is_null() || out_ptr.is_null() || len < period || period == 0 {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(period - 1) {
        out[i] = f64::NAN;
    }

    let p_f = period as f64;
    let mut sum = 0.0_f64;
    let mut bad_count: usize = 0;

    for i in 0..period {
        let v = arr[i];
        if v.is_finite() {
            sum += v;
        } else {
            bad_count += 1;
        }
    }
    out[period - 1] = if bad_count == 0 { sum / p_f } else { f64::NAN };

    for i in period..len {
        let add_v = arr[i];
        if add_v.is_finite() {
            sum += add_v;
        } else {
            bad_count += 1;
        }
        let sub_v = arr[i - period];
        if sub_v.is_finite() {
            sum -= sub_v;
        } else {
            bad_count -= 1;
        }
        out[i] = if bad_count == 0 { sum / p_f } else { f64::NAN };
    }
    0
}

// ============================================================================
// Exponential Moving Average (EMA)
// ============================================================================

/// Safe idiomatic Rust API for canonical SMA-seeded Exponential Moving Average.
pub fn ema(arr: &[f64], period: usize) -> Result<Vec<f64>> {
    if period == 0 || arr.len() < period {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; arr.len()];
    let code = monika_ema_f64(arr.as_ptr(), arr.len(), period, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("EMA calculation failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_ema_f64(
    arr_ptr: *const f64,
    len: usize,
    period: usize,
    out_ptr: *mut f64,
) -> i32 {
    if arr_ptr.is_null() || out_ptr.is_null() || len < period || period == 0 {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(period - 1) {
        out[i] = f64::NAN;
    }

    let p_f = period as f64;
    let alpha = 2.0_f64 / (p_f + 1.0_f64);

    // Canonical SMA seed on the first `period` finite bars; propagate NaN strictly on non-finite input.
    let mut seed_sum = 0.0_f64;
    let mut seed_valid = true;
    for i in 0..period {
        let v = arr[i];
        if !v.is_finite() {
            seed_valid = false;
            break;
        }
        seed_sum += v;
    }

    let mut curr = if seed_valid { seed_sum / p_f } else { f64::NAN };
    out[period - 1] = curr;

    for t in period..len {
        let v = arr[t];
        if !v.is_finite() || !curr.is_finite() {
            curr = f64::NAN;
        } else {
            curr = alpha * v + (1.0_f64 - alpha) * curr;
        }
        out[t] = curr;
    }
    0
}

// ============================================================================
// Donchian Channels
// ============================================================================

/// Output structure for Donchian Channels.
#[derive(Debug, Clone, PartialEq)]
pub struct DonchianChannels {
    pub upper: Vec<f64>,
    pub lower: Vec<f64>,
    pub middle: Vec<f64>,
}

pub fn donchian_channels(highs: &[f64], lows: &[f64], window: usize) -> Result<DonchianChannels> {
    if highs.len() != lows.len() || highs.len() < window || window < 2 {
        return Err(MonikaError::InvalidWindow);
    }
    let len = highs.len();
    let mut upper = vec![f64::NAN; len];
    let mut lower = vec![f64::NAN; len];
    let mut middle = vec![f64::NAN; len];

    for i in (window - 1)..len {
        let start = i + 1 - window;
        let mut max_h = f64::NEG_INFINITY;
        let mut min_l = f64::INFINITY;
        let mut has_nan = false;

        for k in start..=i {
            let h = highs[k];
            let l = lows[k];
            if h.is_nan() || l.is_nan() {
                has_nan = true;
                break;
            }
            if h > max_h {
                max_h = h;
            }
            if l < min_l {
                min_l = l;
            }
        }

        if !has_nan {
            upper[i] = max_h;
            lower[i] = min_l;
            middle[i] = (max_h + min_l) / 2.0;
        }
    }
    Ok(DonchianChannels { upper, lower, middle })
}

#[no_mangle]
pub extern "C" fn monika_donchian_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    len: usize,
    window: usize,
    out_upper_ptr: *mut f64,
    out_lower_ptr: *mut f64,
    out_mid_ptr: *mut f64,
) -> i32 {
    if highs_ptr.is_null()
        || lows_ptr.is_null()
        || out_upper_ptr.is_null()
        || out_lower_ptr.is_null()
        || out_mid_ptr.is_null()
        || len < window
        || window < 2
    {
        return -1;
    }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let out_upper = unsafe { slice::from_raw_parts_mut(out_upper_ptr, len) };
    let out_lower = unsafe { slice::from_raw_parts_mut(out_lower_ptr, len) };
    let out_mid = unsafe { slice::from_raw_parts_mut(out_mid_ptr, len) };

    for i in 0..(window - 1) {
        out_upper[i] = f64::NAN;
        out_lower[i] = f64::NAN;
        out_mid[i] = f64::NAN;
    }

    for i in (window - 1)..len {
        let start = i + 1 - window;
        let mut max_h = f64::NEG_INFINITY;
        let mut min_l = f64::INFINITY;
        let mut has_nan = false;

        for k in start..=i {
            let h = highs[k];
            let l = lows[k];
            if h.is_nan() || l.is_nan() {
                has_nan = true;
                break;
            }
            if h > max_h {
                max_h = h;
            }
            if l < min_l {
                min_l = l;
            }
        }

        if has_nan {
            out_upper[i] = f64::NAN;
            out_lower[i] = f64::NAN;
            out_mid[i] = f64::NAN;
        } else {
            out_upper[i] = max_h;
            out_lower[i] = min_l;
            out_mid[i] = (max_h + min_l) / 2.0;
        }
    }
    0
}

// ============================================================================
// Supertrend
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct SupertrendResult {
    pub supertrend: Vec<f64>,
    pub direction: Vec<i32>,
}

pub fn supertrend(
    highs: &[f64],
    lows: &[f64],
    closes: &[f64],
    period: usize,
    multiplier: f64,
) -> Result<SupertrendResult> {
    let len = highs.len();
    if len != lows.len()
        || len != closes.len()
        || len < period
        || period < 2
        || !multiplier.is_finite()
        || multiplier <= 0.0
    {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out_st = vec![f64::NAN; len];
    let mut out_dir = vec![1i32; len];

    let code = monika_supertrend_f64(
        highs.as_ptr(),
        lows.as_ptr(),
        closes.as_ptr(),
        len,
        period,
        multiplier,
        out_st.as_mut_ptr(),
        out_dir.as_mut_ptr(),
    );
    if code != 0 {
        return Err(MonikaError::MathError("Supertrend calculation failed".into()));
    }
    Ok(SupertrendResult {
        supertrend: out_st,
        direction: out_dir,
    })
}

#[no_mangle]
pub extern "C" fn monika_supertrend_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    period: usize,
    multiplier: f64,
    out_st_ptr: *mut f64,
    out_dir_ptr: *mut i32,
) -> i32 {
    if highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || out_st_ptr.is_null()
        || out_dir_ptr.is_null()
        || len < period
        || period < 2
        || !multiplier.is_finite()
        || multiplier <= 0.0
    {
        return -1;
    }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out_st = unsafe { slice::from_raw_parts_mut(out_st_ptr, len) };
    let out_dir = unsafe { slice::from_raw_parts_mut(out_dir_ptr, len) };

    // Compute ATR via Wilder's smoothing
    let mut atr = vec![0.0_f64; len];
    let mut tr_sum = 0.0_f64;
    let mut prev_atr = 0.0_f64;
    let p_f = period as f64;

    for i in 0..len {
        let h = highs[i];
        let l = lows[i];
        let tr = if i == 0 {
            h - l
        } else {
            let cp = closes[i - 1];
            (h - l).max((h - cp).abs()).max((l - cp).abs())
        };

        if i < period {
            tr_sum += tr;
            if i == period - 1 {
                prev_atr = tr_sum / p_f;
                atr[i] = prev_atr;
            }
        } else {
            prev_atr = (prev_atr * (p_f - 1.0) + tr) / p_f;
            atr[i] = prev_atr;
        }
    }

    let start_idx = period - 1;
    for i in 0..start_idx {
        out_st[i] = f64::NAN;
        out_dir[i] = 1;
    }

    let mut final_upper = vec![0.0_f64; len];
    let mut final_lower = vec![0.0_f64; len];

    let hl2_0 = (highs[start_idx] + lows[start_idx]) / 2.0;
    let bu_0 = hl2_0 + multiplier * atr[start_idx];
    let bl_0 = hl2_0 - multiplier * atr[start_idx];
    final_upper[start_idx] = bu_0;
    final_lower[start_idx] = bl_0;

    if closes[start_idx] <= final_upper[start_idx] {
        out_st[start_idx] = final_upper[start_idx];
        out_dir[start_idx] = -1;
    } else {
        out_st[start_idx] = final_lower[start_idx];
        out_dir[start_idx] = 1;
    }

    for i in (start_idx + 1)..len {
        let hl2 = (highs[i] + lows[i]) / 2.0;
        let bu = hl2 + multiplier * atr[i];
        let bl = hl2 - multiplier * atr[i];

        if bu < final_upper[i - 1] || closes[i - 1] > final_upper[i - 1] {
            final_upper[i] = bu;
        } else {
            final_upper[i] = final_upper[i - 1];
        }

        if bl > final_lower[i - 1] || closes[i - 1] < final_lower[i - 1] {
            final_lower[i] = bl;
        } else {
            final_lower[i] = final_lower[i - 1];
        }

        let prev_st = out_st[i - 1];
        let prev_fu = final_upper[i - 1];

        if prev_st == prev_fu {
            if closes[i] <= final_upper[i] {
                out_st[i] = final_upper[i];
                out_dir[i] = -1;
            } else {
                out_st[i] = final_lower[i];
                out_dir[i] = 1;
            }
        } else {
            if closes[i] >= final_lower[i] {
                out_st[i] = final_lower[i];
                out_dir[i] = 1;
            } else {
                out_st[i] = final_upper[i];
                out_dir[i] = -1;
            }
        }
    }

    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_sma_basic() {
        let data = [1.0, 2.0, 3.0, 4.0, 5.0];
        let res = sma(&data, 3).unwrap();
        assert!(res[0].is_nan());
        assert!(res[1].is_nan());
        assert_eq!(res[2], 2.0);
        assert_eq!(res[3], 3.0);
        assert_eq!(res[4], 4.0);
    }

    #[test]
    fn test_ema_basic() {
        let data = [10.0, 11.0, 12.0, 13.0, 14.0];
        let res = ema(&data, 3).unwrap();
        assert!(res[0].is_nan());
        assert!(res[1].is_nan());
        // SMA-seeded: mean(10, 11, 12) = 11.0 at index 2
        assert!((res[2] - 11.0).abs() < 1e-12);
        // index 3: 0.5 * 13 + 0.5 * 11 = 12.0
        assert!((res[3] - 12.0).abs() < 1e-12);
    }

    #[test]
    fn test_donchian_basic() {
        let highs = [10.0, 12.0, 11.0, 15.0, 14.0];
        let lows = [8.0, 9.0, 7.0, 10.0, 11.0];
        let res = donchian_channels(&highs, &lows, 3).unwrap();
        assert_eq!(res.upper[2], 12.0);
        assert_eq!(res.lower[2], 7.0);
        assert_eq!(res.middle[2], 9.5);
    }

    #[test]
    fn test_invalid_parameters() {
        assert_eq!(monika_sma_f64(std::ptr::null(), 0, 0, std::ptr::null_mut()), -1);
        assert_eq!(monika_ema_f64(std::ptr::null(), 0, 0, std::ptr::null_mut()), -1);
    }
}
