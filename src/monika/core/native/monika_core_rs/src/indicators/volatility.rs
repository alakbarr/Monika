use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Average True Range (ATR)
// ============================================================================

pub fn atr(highs: &[f64], lows: &[f64], closes: &[f64], period: usize) -> Result<Vec<f64>> {
    let len = highs.len();
    if len != lows.len() || len != closes.len() || len < period || period == 0 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![0.0_f64; len];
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
    if highs_ptr.is_null() || lows_ptr.is_null() || closes_ptr.is_null() || out_ptr.is_null() || len < period || period == 0 {
        return -1;
    }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(period - 1) {
        out[i] = 0.0;
    }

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
                out[i] = prev_atr;
            }
        } else {
            prev_atr = (prev_atr * (p_f - 1.0) + tr) / p_f;
            out[i] = prev_atr;
        }
    }
    0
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
}

// ============================================================================
// Average Directional Index (ADX)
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
    if len != lows.len() || len != closes.len() || len == 0 || period < 1 || len < period * 2 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out_adx = vec![0.0_f64; len];
    let mut out_plus_di = vec![0.0_f64; len];
    let mut out_minus_di = vec![0.0_f64; len];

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
    if highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || out_adx_ptr.is_null()
        || out_plus_di_ptr.is_null()
        || out_minus_di_ptr.is_null()
        || len == 0
        || period < 1
        || len < period * 2
    {
        return -1;
    }

    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out_adx = unsafe { slice::from_raw_parts_mut(out_adx_ptr, len) };
    let out_plus_di = unsafe { slice::from_raw_parts_mut(out_plus_di_ptr, len) };
    let out_minus_di = unsafe { slice::from_raw_parts_mut(out_minus_di_ptr, len) };

    out_adx.fill(0.0);
    out_plus_di.fill(0.0);
    out_minus_di.fill(0.0);

    let n = len;
    let p_float = period as f64;
    let trs_len = n - (period - 1);

    let mut valid_dm = vec![0.0; n - 1];
    let mut pos = vec![0.0; n - 1];
    let mut neg = vec![0.0; n - 1];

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

    let mut trs = vec![0.0; trs_len];
    let mut dip = vec![0.0; trs_len];
    let mut din = vec![0.0; trs_len];

    let mut sum_dm = 0.0;
    let mut sum_pos = 0.0;
    let mut sum_neg = 0.0;
    for k in 0..period {
        sum_dm += valid_dm[k];
        sum_pos += pos[k];
        sum_neg += neg[k];
    }
    trs[0] = sum_dm;
    dip[0] = sum_pos;
    din[0] = sum_neg;

    if trs_len > 1 {
        for i in 1..(trs_len - 1) {
            let dm_val = valid_dm[period - 1 + i];
            trs[i] = trs[i - 1] - (trs[i - 1] / p_float) + dm_val;

            let pos_val = pos[period - 1 + i];
            dip[i] = dip[i - 1] - (dip[i - 1] / p_float) + pos_val;

            let neg_val = neg[period - 1 + i];
            din[i] = din[i - 1] - (din[i - 1] / p_float) + neg_val;
        }
    }

    let mut dx = vec![0.0; trs_len];
    for i in 0..trs_len {
        let (dip_pct, din_pct) = if trs[i] != 0.0 {
            (100.0 * (dip[i] / trs[i]), 100.0 * (din[i] / trs[i]))
        } else {
            (0.0, 0.0)
        };
        let sum_di = dip_pct + din_pct;
        dx[i] = if sum_di != 0.0 {
            100.0 * (dip_pct - din_pct).abs() / sum_di
        } else {
            0.0
        };
    }

    let mut adx_series = vec![0.0; trs_len];
    let mut sum_dx = 0.0;
    for k in 0..period {
        sum_dx += dx[k];
    }
    adx_series[period] = sum_dx / p_float;

    for i in (period + 1)..trs_len {
        adx_series[i] = ((adx_series[i - 1] * (p_float - 1.0)) + dx[i - 1]) / p_float;
    }

    for k in (period - 1)..n {
        out_adx[k] = adx_series[k - (period - 1)];
    }

    if trs_len > 1 {
        for i in 1..(trs_len - 1) {
            if trs[i] != 0.0 && (i + period) < n {
                out_plus_di[i + period] = 100.0 * (dip[i] / trs[i]);
                out_minus_di[i + period] = 100.0 * (din[i] / trs[i]);
            }
        }
    }

    0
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
        assert_eq!(res[0], 0.0);
        assert_eq!(res[1], 0.0);
        assert!(res[2] > 0.0);
    }

    #[test]
    fn test_bollinger_bands_basic() {
        let arr = [10.0, 12.0, 14.0, 16.0, 18.0];
        let res = bollinger_bands(&arr, 3, 2.0).unwrap();
        assert_eq!(res.middle[2], 12.0);
        assert!(res.upper[2] > res.middle[2]);
        assert!(res.lower[2] < res.middle[2]);
    }
}
