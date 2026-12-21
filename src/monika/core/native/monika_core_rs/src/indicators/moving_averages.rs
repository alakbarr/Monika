use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Simple Moving Average (SMA)
// ============================================================================

/// Safe idiomatic Rust API for Simple Moving Average.
pub fn sma(arr: &[f64], period: usize) -> Result<Vec<f64>> {
    let mut out = vec![f64::NAN; arr.len()];
    if monika_sma_f64(arr.as_ptr(), arr.len(), period, out.as_mut_ptr()) != 0 {
        return Err(MonikaError::InvalidWindow);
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
    crate::error::ffi_guard(-1, || {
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
    })
}

// ============================================================================
// Exponential Moving Average (EMA)
// ============================================================================

/// Safe idiomatic Rust API for canonical SMA-seeded Exponential Moving Average.
pub fn ema(arr: &[f64], period: usize) -> Result<Vec<f64>> {
    let mut out = vec![f64::NAN; arr.len()];
    if monika_ema_f64(arr.as_ptr(), arr.len(), period, out.as_mut_ptr()) != 0 {
        return Err(MonikaError::InvalidWindow);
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
    crate::error::ffi_guard(-1, || {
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
    })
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
    let code = monika_donchian_f64(
        highs.as_ptr(),
        lows.as_ptr(),
        len,
        window,
        upper.as_mut_ptr(),
        lower.as_mut_ptr(),
        middle.as_mut_ptr(),
    );
    if code != 0 {
        return Err(MonikaError::MathError("Donchian calculation failed".into()));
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
    crate::error::ffi_guard(-1, || {
        if highs_ptr.is_null()
        || lows_ptr.is_null()
        || out_upper_ptr.is_null()
        || out_lower_ptr.is_null()
        || out_mid_ptr.is_null()
        || len == 0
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

    if !highs.iter().all(|v| v.is_finite()) || !lows.iter().all(|v| v.is_finite()) {
        return -1;
    }

    for i in 0..(window - 1) {
        out_upper[i] = f64::NAN;
        out_lower[i] = f64::NAN;
        out_mid[i] = f64::NAN;
    }

    for i in (window - 1)..len {
        let start = i - (window - 1);
        let mut max_h = f64::NEG_INFINITY;
        let mut min_l = f64::INFINITY;

        for k in start..=i {
            let h = highs[k];
            let l = lows[k];
            if h > max_h {
                max_h = h;
            }
            if l < min_l {
                min_l = l;
            }
        }

        let mid = (max_h + min_l) / 2.0;
        if !mid.is_finite() {
            return -1;
        }
        out_upper[i] = max_h;
        out_lower[i] = min_l;
        out_mid[i] = mid;
    }
    0
    })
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
    crate::error::ffi_guard(-1, || {
        if highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || out_st_ptr.is_null()
        || out_dir_ptr.is_null()
        || len == 0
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

    if !highs.iter().all(|v| v.is_finite())
        || !lows.iter().all(|v| v.is_finite())
        || !closes.iter().all(|v| v.is_finite())
    {
        return -1;
    }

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
    })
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
    fn test_supertrend_basic_and_branches() {
        let highs = [12.0, 13.0, 14.0, 13.5, 11.0, 10.5, 13.0, 15.0];
        let lows = [10.0, 11.0, 12.0, 11.5, 9.0, 8.5, 11.0, 13.0];
        let closes = [11.0, 12.5, 13.5, 12.0, 9.5, 9.0, 12.5, 14.5];
        let res = supertrend(&highs, &lows, &closes, 3, 2.0).unwrap();
        assert!(res.supertrend[0].is_nan());
        assert!(res.supertrend[1].is_nan());
        assert!(res.supertrend[2..].iter().all(|v| v.is_finite()));
        assert!(res.direction.iter().all(|&d| d == 1 || d == -1));

        // Flip branches: start bullish (close > upper), dip to bearish, rally back to bullish
        let highs2 = [10.0, 12.0, 14.0, 12.0, 10.0, 9.0, 16.0, 18.0];
        let lows2 = [9.0, 10.0, 11.0, 9.0, 7.0, 6.0, 12.0, 15.0];
        let closes2 = [9.5, 11.5, 13.9, 9.1, 7.2, 6.5, 15.9, 17.8];
        let res2 = supertrend(&highs2, &lows2, &closes2, 2, 0.5).unwrap();
        assert!(res2.direction.contains(&1));
        assert!(res2.direction.contains(&-1));
    }

    #[test]
    fn test_monika_sma_c_abi_fail_closed() {
        let arr = [1.0, 2.0, 3.0, 4.0];
        let mut out = [0.0; 4];
        assert_eq!(monika_sma_f64(std::ptr::null(), 4, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_sma_f64(arr.as_ptr(), 4, 2, std::ptr::null_mut()), -1);
        assert_eq!(monika_sma_f64(arr.as_ptr(), 0, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_sma_f64(arr.as_ptr(), 4, 0, out.as_mut_ptr()), -1);
        assert_eq!(monika_sma_f64(arr.as_ptr(), 2, 3, out.as_mut_ptr()), -1);
        assert!(sma(&arr, 0).is_err());
        assert!(sma(&[1.0], 2).is_err());
        let sma_nan = sma(&[f64::NAN, 2.0, 3.0, f64::INFINITY, 5.0], 2).unwrap();
        assert!(sma_nan[1].is_nan() && sma_nan[3].is_nan());
    }

    #[test]
    fn test_monika_ema_c_abi_fail_closed() {
        let arr = [1.0, 2.0, 3.0, 4.0];
        let mut out = [0.0; 4];
        assert_eq!(monika_ema_f64(std::ptr::null(), 4, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_ema_f64(arr.as_ptr(), 4, 2, std::ptr::null_mut()), -1);
        assert_eq!(monika_ema_f64(arr.as_ptr(), 0, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_ema_f64(arr.as_ptr(), 4, 0, out.as_mut_ptr()), -1);
        assert_eq!(monika_ema_f64(arr.as_ptr(), 2, 3, out.as_mut_ptr()), -1);
        assert!(ema(&arr, 0).is_err());
        let ema_nan = ema(&[f64::NAN, 2.0, 3.0, 4.0], 2).unwrap();
        assert!(ema_nan[1].is_nan() && ema_nan[2].is_nan());
    }

    #[test]
    fn test_monika_donchian_c_abi_fail_closed() {
        let arr = [1.0, 2.0, 3.0, 4.0];
        let mut out = [0.0; 4];
        let mut out2 = [0.0; 4];
        let mut out3 = [0.0; 4];
        assert_eq!(monika_donchian_f64(std::ptr::null(), arr.as_ptr(), 4, 2, out.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_donchian_f64(arr.as_ptr(), std::ptr::null(), 4, 2, out.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_donchian_f64(arr.as_ptr(), arr.as_ptr(), 4, 2, std::ptr::null_mut(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_donchian_f64(arr.as_ptr(), arr.as_ptr(), 4, 2, out.as_mut_ptr(), std::ptr::null_mut(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_donchian_f64(arr.as_ptr(), arr.as_ptr(), 4, 2, out.as_mut_ptr(), out2.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_donchian_f64(arr.as_ptr(), arr.as_ptr(), 0, 2, out.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_donchian_f64(arr.as_ptr(), arr.as_ptr(), 4, 1, out.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_donchian_f64(arr.as_ptr(), arr.as_ptr(), 2, 3, out.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert!(donchian_channels(&arr, &[1.0, 2.0], 2).is_err());
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bad_arr = [1.0, bad, 3.0, 4.0];
            assert_eq!(monika_donchian_f64(bad_arr.as_ptr(), arr.as_ptr(), 4, 2, out.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
            assert_eq!(monika_donchian_f64(arr.as_ptr(), bad_arr.as_ptr(), 4, 2, out.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
            assert!(donchian_channels(&bad_arr, &arr, 2).is_err());
        }
    }

    #[test]
    fn test_monika_supertrend_c_abi_fail_closed() {
        let arr = [1.0, 2.0, 3.0, 4.0];
        let mut out = [0.0; 4];
        let mut out_dir = [0i32; 4];
        assert_eq!(monika_supertrend_f64(std::ptr::null(), arr.as_ptr(), arr.as_ptr(), 4, 2, 3.0, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
        assert_eq!(monika_supertrend_f64(arr.as_ptr(), std::ptr::null(), arr.as_ptr(), 4, 2, 3.0, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
        assert_eq!(monika_supertrend_f64(arr.as_ptr(), arr.as_ptr(), std::ptr::null(), 4, 2, 3.0, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
        assert_eq!(monika_supertrend_f64(arr.as_ptr(), arr.as_ptr(), arr.as_ptr(), 4, 2, 3.0, std::ptr::null_mut(), out_dir.as_mut_ptr()), -1);
        assert_eq!(monika_supertrend_f64(arr.as_ptr(), arr.as_ptr(), arr.as_ptr(), 4, 2, 3.0, out.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_supertrend_f64(arr.as_ptr(), arr.as_ptr(), arr.as_ptr(), 0, 2, 3.0, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
        assert_eq!(monika_supertrend_f64(arr.as_ptr(), arr.as_ptr(), arr.as_ptr(), 4, 1, 3.0, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
        assert_eq!(monika_supertrend_f64(arr.as_ptr(), arr.as_ptr(), arr.as_ptr(), 2, 3, 3.0, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
        assert_eq!(monika_supertrend_f64(arr.as_ptr(), arr.as_ptr(), arr.as_ptr(), 4, 2, 0.0, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
        assert_eq!(monika_supertrend_f64(arr.as_ptr(), arr.as_ptr(), arr.as_ptr(), 4, 2, -1.0, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
        assert_eq!(monika_supertrend_f64(arr.as_ptr(), arr.as_ptr(), arr.as_ptr(), 4, 2, f64::NAN, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
        assert_eq!(monika_supertrend_f64(arr.as_ptr(), arr.as_ptr(), arr.as_ptr(), 4, 2, f64::INFINITY, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
        assert!(supertrend(&arr, &[1.0, 2.0], &arr, 2, 3.0).is_err());
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bad_arr = [1.0, bad, 3.0, 4.0];
            assert_eq!(monika_supertrend_f64(bad_arr.as_ptr(), arr.as_ptr(), arr.as_ptr(), 4, 2, 3.0, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
            assert_eq!(monika_supertrend_f64(arr.as_ptr(), bad_arr.as_ptr(), arr.as_ptr(), 4, 2, 3.0, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
            assert_eq!(monika_supertrend_f64(arr.as_ptr(), arr.as_ptr(), bad_arr.as_ptr(), 4, 2, 3.0, out.as_mut_ptr(), out_dir.as_mut_ptr()), -1);
            assert!(supertrend(&bad_arr, &arr, &arr, 2, 3.0).is_err());
        }
        // Donchian mid overflow + bearish start in supertrend
        let huge = [1e308, 1e308, 1e308, 1e308];
        assert!(donchian_channels(&huge, &huge, 2).is_err());
        let dn_h = [10.0, 9.0, 8.0, 7.0, 6.0];
        let dn_l = [9.0, 8.0, 7.0, 6.0, 5.0];
        let dn_c = [9.2, 8.1, 7.1, 6.1, 5.1];
        assert!(supertrend(&dn_h, &dn_l, &dn_c, 2, 0.5).is_ok());
        // Bullish start where close > final_upper
        let up_h = [10.0, 11.0, 12.0, 13.0, 14.0];
        let up_l = [9.0, 10.0, 11.0, 12.0, 13.0];
        let up_c = [9.5, 13.0, 12.0, 13.0, 14.0];
        let st = supertrend(&up_h, &up_l, &up_c, 2, 0.5).unwrap();
        assert_eq!(st.direction[1], 1);
    }
}
