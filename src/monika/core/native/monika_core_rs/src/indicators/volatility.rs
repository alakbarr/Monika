use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Average True Range (ATR) — Canonical Wilder with NaN Warmup
// ============================================================================

pub fn atr(highs: &[f64], lows: &[f64], closes: &[f64], period: usize) -> Result<Vec<f64>> {
    let len = highs.len();
    if len != lows.len() || len != closes.len() || len < period || period == 0 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; len];
    let code = monika_atr_f64(
        highs.as_ptr(),
        lows.as_ptr(),
        closes.as_ptr(),
        len,
        period,
        out.as_mut_ptr(),
    );
    if code != 0 {
        return Err(MonikaError::MathError("ATR calculation failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_atr_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    period: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if highs_ptr.is_null() || lows_ptr.is_null() || closes_ptr.is_null() || out_ptr.is_null() || len < period || period == 0 {
            return -1;
        }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..len {
        out[i] = f64::NAN;
    }

    let mut tr_sum = 0.0_f64;
    let mut seed_valid = true;
    let mut prev_atr = f64::NAN;
    let p_f = period as f64;

    for i in 0..len {
        let h = highs[i];
        let l = lows[i];
        let bar_valid = h.is_finite() && l.is_finite() && (i == 0 || closes[i - 1].is_finite());
        let tr = if !bar_valid {
            f64::NAN
        } else if i == 0 {
            h - l
        } else {
            let cp = closes[i - 1];
            (h - l).max((h - cp).abs()).max((l - cp).abs())
        };

        if i < period {
            if !tr.is_finite() {
                seed_valid = false;
            } else {
                tr_sum += tr;
            }
            if i == period - 1 {
                if seed_valid {
                    prev_atr = tr_sum / p_f;
                    out[i] = prev_atr;
                } else {
                    prev_atr = f64::NAN;
                    out[i] = f64::NAN;
                }
            }
        } else {
            if !tr.is_finite() || !prev_atr.is_finite() {
                prev_atr = f64::NAN;
            } else {
                prev_atr = (prev_atr * (p_f - 1.0) + tr) / p_f;
            }
            out[i] = prev_atr;
        }
    }
    0
    })
}

// ============================================================================
// Bollinger Bands
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct BollingerBandsResult {
    pub middle: Vec<f64>,
    pub upper: Vec<f64>,
    pub lower: Vec<f64>,
}

pub fn bollinger_bands(
    arr: &[f64],
    period: usize,
    num_std: f64,
) -> Result<BollingerBandsResult> {
    let len = arr.len();
    if len < period || period == 0 || !num_std.is_finite() || num_std < 0.0 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out_mid = vec![f64::NAN; len];
    let mut out_upper = vec![f64::NAN; len];
    let mut out_lower = vec![f64::NAN; len];

    let code = monika_bollinger_bands_f64(
        arr.as_ptr(),
        len,
        period,
        num_std,
        out_mid.as_mut_ptr(),
        out_upper.as_mut_ptr(),
        out_lower.as_mut_ptr(),
    );
    if code != 0 {
        return Err(MonikaError::MathError("Bollinger Bands calculation failed".into()));
    }
    Ok(BollingerBandsResult {
        middle: out_mid,
        upper: out_upper,
        lower: out_lower,
    })
}

#[no_mangle]
pub extern "C" fn monika_bollinger_bands_f64(
    arr_ptr: *const f64,
    len: usize,
    period: usize,
    num_std: f64,
    out_mid_ptr: *mut f64,
    out_upper_ptr: *mut f64,
    out_lower_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if arr_ptr.is_null()
        || out_mid_ptr.is_null()
        || out_upper_ptr.is_null()
        || out_lower_ptr.is_null()
        || len < period
        || period == 0
        || !num_std.is_finite()
        || num_std < 0.0
    {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out_mid = unsafe { slice::from_raw_parts_mut(out_mid_ptr, len) };
    let out_upper = unsafe { slice::from_raw_parts_mut(out_upper_ptr, len) };
    let out_lower = unsafe { slice::from_raw_parts_mut(out_lower_ptr, len) };

    for i in 0..(period - 1) {
        out_mid[i] = f64::NAN;
        out_upper[i] = f64::NAN;
        out_lower[i] = f64::NAN;
    }

    let p_f = period as f64;

    for i in (period - 1)..len {
        let start = i + 1 - period;
        let mut sum = 0.0_f64;
        let mut has_nan = false;
        for k in start..=i {
            let v = arr[k];
            if !v.is_finite() {
                has_nan = true;
                break;
            }
            sum += v;
        }
        if has_nan {
            out_mid[i] = f64::NAN;
            out_upper[i] = f64::NAN;
            out_lower[i] = f64::NAN;
            continue;
        }
        let mean = sum / p_f;
        let mut sq_diff = 0.0_f64;
        for k in start..=i {
            let d = arr[k] - mean;
            sq_diff += d * d;
        }
        let std = (sq_diff / p_f).max(0.0).sqrt();

        out_mid[i] = mean;
        out_upper[i] = mean + num_std * std;
        out_lower[i] = mean - num_std * std;
    }
    0
    })
}

// ============================================================================
// Average Directional Index (ADX) — Canonical Wilder without Off-By-One & NaN Warmup
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct AdxResult {
    pub adx: Vec<f64>,
    pub plus_di: Vec<f64>,
    pub minus_di: Vec<f64>,
}

pub fn adx(
    highs: &[f64],
    lows: &[f64],
    closes: &[f64],
    period: usize,
) -> Result<AdxResult> {
    let len = highs.len();
    let Some(min_len) = period.checked_mul(2) else {
        return Err(MonikaError::InvalidWindow);
    };
    if len != lows.len() || len != closes.len() || len == 0 || period < 1 || len < min_len {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out_adx = vec![f64::NAN; len];
    let mut out_plus_di = vec![f64::NAN; len];
    let mut out_minus_di = vec![f64::NAN; len];

    let code = monika_adx_f64(
        highs.as_ptr(),
        lows.as_ptr(),
        closes.as_ptr(),
        len,
        period,
        out_adx.as_mut_ptr(),
        out_plus_di.as_mut_ptr(),
        out_minus_di.as_mut_ptr(),
    );
    if code != 0 {
        return Err(MonikaError::MathError("ADX calculation failed".into()));
    }
    Ok(AdxResult {
        adx: out_adx,
        plus_di: out_plus_di,
        minus_di: out_minus_di,
    })
}

#[no_mangle]
pub extern "C" fn monika_adx_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    period: usize,
    out_adx_ptr: *mut f64,
    out_plus_di_ptr: *mut f64,
    out_minus_di_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        let Some(min_len) = period.checked_mul(2) else {
            return -1;
        };
    if highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || out_adx_ptr.is_null()
        || out_plus_di_ptr.is_null()
        || out_minus_di_ptr.is_null()
        || len == 0
        || period < 1
        || len < min_len
    {
        return -1;
    }

    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out_adx = unsafe { slice::from_raw_parts_mut(out_adx_ptr, len) };
    let out_plus_di = unsafe { slice::from_raw_parts_mut(out_plus_di_ptr, len) };
    let out_minus_di = unsafe { slice::from_raw_parts_mut(out_minus_di_ptr, len) };

    out_adx.fill(f64::NAN);
    out_plus_di.fill(f64::NAN);
    out_minus_di.fill(f64::NAN);

    if !highs.iter().all(|v| v.is_finite())
        || !lows.iter().all(|v| v.is_finite())
        || !closes.iter().all(|v| v.is_finite())
    {
        return -1;
    }

    let n = len;
    let p_float = period as f64;
    let m = n - period; // Valid DI/DX count covering bars [period .. n - 1]

    let mut valid_dm = vec![0.0_f64; n - 1];
    let mut pos = vec![0.0_f64; n - 1];
    let mut neg = vec![0.0_f64; n - 1];

    for k in 0..(n - 1) {
        let h = highs[k + 1];
        let l = lows[k + 1];
        let c_prev = closes[k];

        let pdm = h.max(c_prev);
        let pdn = l.min(c_prev);
        valid_dm[k] = pdm - pdn;

        let diff_up = highs[k + 1] - highs[k];
        let diff_down = lows[k] - lows[k + 1];

        pos[k] = if diff_up > diff_down && diff_up > 0.0 { diff_up } else { 0.0 };
        neg[k] = if diff_down > diff_up && diff_down > 0.0 { diff_down } else { 0.0 };
    }

    let mut trs = vec![0.0_f64; m];
    let mut dip = vec![0.0_f64; m];
    let mut din = vec![0.0_f64; m];

    let mut sum_dm = 0.0_f64;
    let mut sum_pos = 0.0_f64;
    let mut sum_neg = 0.0_f64;
    for k in 0..period {
        sum_dm += valid_dm[k];
        sum_pos += pos[k];
        sum_neg += neg[k];
    }
    trs[0] = sum_dm;
    dip[0] = sum_pos;
    din[0] = sum_neg;

    for i in 1..m {
        let k_idx = period - 1 + i;
        trs[i] = trs[i - 1] - (trs[i - 1] / p_float) + valid_dm[k_idx];
        dip[i] = dip[i - 1] - (dip[i - 1] / p_float) + pos[k_idx];
        din[i] = din[i - 1] - (din[i - 1] / p_float) + neg[k_idx];
    }

    let mut dx = vec![0.0_f64; m];
    for i in 0..m {
        let (pdi, ndi) = if trs[i] > 0.0 {
            (100.0 * (dip[i] / trs[i]), 100.0 * (din[i] / trs[i]))
        } else {
            (0.0, 0.0)
        };
        out_plus_di[period + i] = pdi;
        out_minus_di[period + i] = ndi;

        let sum_di = pdi + ndi;
        dx[i] = if sum_di > 0.0 {
            100.0 * (pdi - ndi).abs() / sum_di
        } else {
            0.0
        };
    }

    let mut sum_dx = 0.0_f64;
    for k in 0..period {
        sum_dx += dx[k];
    }
    let mut adx_curr = sum_dx / p_float;
    out_adx[2 * period - 1] = adx_curr;

    for i in period..m {
        adx_curr = ((adx_curr * (p_float - 1.0)) + dx[i]) / p_float;
        out_adx[period + i] = adx_curr;
    }

    0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_atr_basic() {
        let highs = [10.0, 11.0, 12.0, 11.5, 13.0];
        let lows = [9.0, 9.5, 10.0, 10.5, 11.0];
        let closes = [9.5, 10.5, 11.0, 11.0, 12.5];
        let res = atr(&highs, &lows, &closes, 3).unwrap();
        assert!(res[0].is_nan());
        assert!(res[1].is_nan());
        assert!(res[2] > 0.0);
        assert!(res[4] > 0.0);
    }

    #[test]
    fn test_adx_warmup_nan_and_bounds() {
        let n = 40;
        let highs: Vec<f64> = (0..n).map(|i| 101.0 + (i as f64) * 0.5).collect();
        let lows: Vec<f64> = (0..n).map(|i| 99.0 + (i as f64) * 0.5).collect();
        let closes: Vec<f64> = (0..n).map(|i| 100.0 + (i as f64) * 0.5).collect();
        let res = adx(&highs, &lows, &closes, 14).unwrap();
        assert!(res.plus_di[..14].iter().all(|v| v.is_nan()));
        assert!(res.plus_di[14..].iter().all(|v| v.is_finite()));
        assert!(res.adx[..27].iter().all(|v| v.is_nan()));
        assert!(res.adx[27..].iter().all(|v| v.is_finite()));
    }

    #[test]
    fn test_bollinger_bands_basic() {
        let arr = [10.0, 12.0, 14.0, 16.0, 18.0];
        let res = bollinger_bands(&arr, 3, 2.0).unwrap();
        assert_eq!(res.middle[2], 12.0);
        assert!(res.upper[2] > res.middle[2]);
        assert!(res.lower[2] < res.middle[2]);
    }

    #[test]
    fn test_monika_atr_c_abi_fail_closed() {
        let h = [11.0, 12.0, 13.0, 14.0, 15.0, 16.0];
        let l = [9.0, 10.0, 11.0, 12.0, 13.0, 14.0];
        let c = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0];
        let mut out1 = [0.0; 6];

        assert_eq!(monika_atr_f64(std::ptr::null(), l.as_ptr(), c.as_ptr(), 6, 3, out1.as_mut_ptr()), -1);
        assert_eq!(monika_atr_f64(h.as_ptr(), std::ptr::null(), c.as_ptr(), 6, 3, out1.as_mut_ptr()), -1);
        assert_eq!(monika_atr_f64(h.as_ptr(), l.as_ptr(), std::ptr::null(), 6, 3, out1.as_mut_ptr()), -1);
        assert_eq!(monika_atr_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 6, 3, std::ptr::null_mut()), -1);
        assert_eq!(monika_atr_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 0, 3, out1.as_mut_ptr()), -1);
        assert_eq!(monika_atr_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 6, 0, out1.as_mut_ptr()), -1);
        assert_eq!(monika_atr_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 2, 3, out1.as_mut_ptr()), -1);
        assert!(atr(&h, &[9.0], &c, 3).is_err());
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bad_h = [bad, 11.0, 12.0, 13.0, 14.0, 15.0];
            let res = atr(&bad_h, &l, &c, 3).unwrap();
            assert!(res[2].is_nan() && res[3].is_nan());
        }
    }

    #[test]
    fn test_monika_bollinger_bands_c_abi_fail_closed() {
        let c = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0];
        let mut out1 = [0.0; 6];
        let mut out2 = [0.0; 6];
        let mut out3 = [0.0; 6];

        assert_eq!(monika_bollinger_bands_f64(std::ptr::null(), 6, 3, 2.0, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_bollinger_bands_f64(c.as_ptr(), 6, 3, 2.0, std::ptr::null_mut(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_bollinger_bands_f64(c.as_ptr(), 6, 3, 2.0, out1.as_mut_ptr(), std::ptr::null_mut(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_bollinger_bands_f64(c.as_ptr(), 6, 3, 2.0, out1.as_mut_ptr(), out2.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_bollinger_bands_f64(c.as_ptr(), 0, 3, 2.0, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_bollinger_bands_f64(c.as_ptr(), 6, 0, 2.0, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_bollinger_bands_f64(c.as_ptr(), 2, 3, 2.0, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_bollinger_bands_f64(c.as_ptr(), 6, 3, -1.0, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_bollinger_bands_f64(c.as_ptr(), 6, 3, f64::NAN, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_bollinger_bands_f64(c.as_ptr(), 6, 3, f64::INFINITY, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert!(bollinger_bands(&c, 0, 2.0).is_err());
        let bb_nan = bollinger_bands(&[f64::NAN, 10.0, 12.0, 14.0], 2, 2.0).unwrap();
        assert!(bb_nan.middle[1].is_nan() && bb_nan.middle[2].is_finite());
    }

    #[test]
    fn test_monika_adx_c_abi_fail_closed() {
        let h = [11.0, 12.0, 13.0, 14.0, 15.0, 16.0];
        let l = [9.0, 10.0, 11.0, 12.0, 13.0, 14.0];
        let c = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0];
        let mut out1 = [0.0; 6];
        let mut out2 = [0.0; 6];
        let mut out3 = [0.0; 6];
        assert_eq!(monika_adx_f64(std::ptr::null(), l.as_ptr(), c.as_ptr(), 6, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_adx_f64(h.as_ptr(), std::ptr::null(), c.as_ptr(), 6, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_adx_f64(h.as_ptr(), l.as_ptr(), std::ptr::null(), 6, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_adx_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 6, 2, std::ptr::null_mut(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_adx_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 6, 2, out1.as_mut_ptr(), std::ptr::null_mut(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_adx_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 6, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_adx_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 0, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_adx_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 6, 0, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_adx_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 3, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_adx_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 6, usize::MAX / 2 + 1, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert!(adx(&h, &l, &c, usize::MAX).is_err());

        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let mut bh = h;
            bh[2] = bad;
            assert_eq!(monika_adx_f64(bh.as_ptr(), l.as_ptr(), c.as_ptr(), 6, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
            let mut bl = l;
            bl[2] = bad;
            assert_eq!(monika_adx_f64(h.as_ptr(), bl.as_ptr(), c.as_ptr(), 6, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
            let mut bc = c;
            bc[2] = bad;
            assert_eq!(monika_adx_f64(h.as_ptr(), l.as_ptr(), bc.as_ptr(), 6, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        }

        let flat = [10.0; 6];
        let flat_adx = adx(&flat, &flat, &flat, 2).unwrap();
        assert_eq!(flat_adx.adx[3], 0.0);
    }
}
