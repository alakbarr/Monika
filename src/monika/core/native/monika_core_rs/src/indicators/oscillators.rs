use crate::error::{MonikaError, Result};
use std::slice;

#[inline]
fn rsi_from_avgs(avg_up: f64, avg_dn: f64) -> f64 {
    if !avg_up.is_finite() || !avg_dn.is_finite() {
        f64::NAN
    } else if avg_up == 0.0 && avg_dn == 0.0 {
        // Perfectly flat market -> neutral 50.0 (never 100.0 overbought)
        50.0
    } else if avg_dn == 0.0 {
        100.0
    } else if avg_up == 0.0 {
        0.0
    } else {
        let rs = avg_up / avg_dn;
        100.0 - (100.0 / (1.0 + rs))
    }
}

fn sma_seeded_ema_slice(arr: &[f64], period: usize) -> Vec<f64> {
    let len = arr.len();
    let mut out = vec![f64::NAN; len];
    if period == 0 || len < period {
        return out;
    }
    let p_f = period as f64;
    let alpha = 2.0_f64 / (p_f + 1.0_f64);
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
    out
}

// ============================================================================
// Relative Strength Index (RSI) — Canonical Wilder SMA-Seeded
// ============================================================================

pub fn rsi(arr: &[f64], period: usize) -> Result<Vec<f64>> {
    let Some(min_len) = period.checked_add(1) else {
        return Err(MonikaError::InvalidWindow);
    };
    if period == 0 || arr.len() < min_len {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; arr.len()];
    let code = monika_rsi_f64(arr.as_ptr(), arr.len(), period, out.as_mut_ptr());
    if code != 0 {
        return Err(MonikaError::MathError("RSI calculation failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_rsi_f64(
    arr_ptr: *const f64,
    len: usize,
    period: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        let Some(min_len) = period.checked_add(1) else {
            return -1;
        };
    if arr_ptr.is_null() || out_ptr.is_null() || len < min_len || period == 0 {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..len {
        out[i] = f64::NAN;
    }

    let p_f = period as f64;
    let mut sum_up = 0.0_f64;
    let mut sum_dn = 0.0_f64;
    let mut seed_valid = arr[0].is_finite();

    for t in 1..=period {
        if !arr[t].is_finite() || !arr[t - 1].is_finite() {
            seed_valid = false;
            break;
        }
        let diff = arr[t] - arr[t - 1];
        if diff > 0.0 {
            sum_up += diff;
        } else if diff < 0.0 {
            sum_dn -= diff;
        }
    }

    let mut curr_up = if seed_valid { sum_up / p_f } else { f64::NAN };
    let mut curr_dn = if seed_valid { sum_dn / p_f } else { f64::NAN };
    out[period] = rsi_from_avgs(curr_up, curr_dn);

    for t in (period + 1)..len {
        if !arr[t].is_finite() || !arr[t - 1].is_finite() || !curr_up.is_finite() || !curr_dn.is_finite() {
            curr_up = f64::NAN;
            curr_dn = f64::NAN;
            out[t] = f64::NAN;
            continue;
        }
        let diff = arr[t] - arr[t - 1];
        let up = if diff > 0.0 { diff } else { 0.0 };
        let dn = if diff < 0.0 { -diff } else { 0.0 };
        curr_up = (curr_up * (p_f - 1.0) + up) / p_f;
        curr_dn = (curr_dn * (p_f - 1.0) + dn) / p_f;
        out[t] = rsi_from_avgs(curr_up, curr_dn);
    }
    0
    })
}

// ============================================================================
// Stochastic Oscillator
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct StochasticResult {
    pub k: Vec<f64>,
    pub d: Vec<f64>,
}

pub fn stochastic(
    highs: &[f64],
    lows: &[f64],
    closes: &[f64],
    k_period: usize,
    d_period: usize,
) -> Result<StochasticResult> {
    let len = highs.len();
    if len != lows.len() || len != closes.len() || len < k_period || k_period == 0 || d_period == 0 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out_k = vec![f64::NAN; len];
    let mut out_d = vec![f64::NAN; len];
    let code = monika_stochastic_f64(
        highs.as_ptr(),
        lows.as_ptr(),
        closes.as_ptr(),
        len,
        k_period,
        d_period,
        out_k.as_mut_ptr(),
        out_d.as_mut_ptr(),
    );
    if code != 0 {
        return Err(MonikaError::MathError("Stochastic calculation failed".into()));
    }
    Ok(StochasticResult { k: out_k, d: out_d })
}

#[no_mangle]
pub extern "C" fn monika_stochastic_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    k_period: usize,
    d_period: usize,
    out_k_ptr: *mut f64,
    out_d_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || out_k_ptr.is_null()
        || out_d_ptr.is_null()
        || len < k_period
        || k_period == 0
        || d_period == 0
    {
        return -1;
    }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out_k = unsafe { slice::from_raw_parts_mut(out_k_ptr, len) };
    let out_d = unsafe { slice::from_raw_parts_mut(out_d_ptr, len) };

    for i in 0..len {
        out_k[i] = f64::NAN;
        out_d[i] = f64::NAN;
    }

    for i in (k_period - 1)..len {
        let mut min_l = f64::INFINITY;
        let mut max_h = f64::NEG_INFINITY;
        let mut has_nan = false;
        for j in (i + 1 - k_period)..=i {
            if !lows[j].is_finite() || !highs[j].is_finite() || !closes[j].is_finite() {
                has_nan = true;
                break;
            }
            if lows[j] < min_l {
                min_l = lows[j];
            }
            if highs[j] > max_h {
                max_h = highs[j];
            }
        }
        if has_nan {
            out_k[i] = f64::NAN;
            continue;
        }
        let diff = max_h - min_l;
        out_k[i] = if diff.abs() > 1e-12 {
            100.0 * (closes[i] - min_l) / diff
        } else {
            50.0
        };
    }

    let min_d_idx = (k_period - 1).saturating_add(d_period - 1);
    if len > min_d_idx {
        for i in min_d_idx..len {
            let mut sum_k = 0.0_f64;
            let mut has_nan = false;
            for j in (i - (d_period - 1))..=i {
                if !out_k[j].is_finite() {
                    has_nan = true;
                    break;
                }
                sum_k += out_k[j];
            }
            out_d[i] = if has_nan { f64::NAN } else { sum_k / (d_period as f64) };
        }
    }

    0
    })
}

// ============================================================================
// Moving Average Convergence Divergence (MACD) — Canonical SMA-Seeded EMA
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct MacdResult {
    pub macd: Vec<f64>,
    pub signal: Vec<f64>,
    pub histogram: Vec<f64>,
}

pub fn macd(
    closes: &[f64],
    fast_period: usize,
    slow_period: usize,
    signal_period: usize,
) -> Result<MacdResult> {
    let len = closes.len();
    if len < slow_period || fast_period == 0 || slow_period <= fast_period || signal_period == 0 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out_macd = vec![f64::NAN; len];
    let mut out_signal = vec![f64::NAN; len];
    let mut out_hist = vec![f64::NAN; len];

    let code = monika_macd_f64(
        closes.as_ptr(),
        len,
        fast_period,
        slow_period,
        signal_period,
        out_macd.as_mut_ptr(),
        out_signal.as_mut_ptr(),
        out_hist.as_mut_ptr(),
    );
    if code != 0 {
        return Err(MonikaError::MathError("MACD calculation failed".into()));
    }
    Ok(MacdResult {
        macd: out_macd,
        signal: out_signal,
        histogram: out_hist,
    })
}

#[no_mangle]
pub extern "C" fn monika_macd_f64(
    closes_ptr: *const f64,
    len: usize,
    fast_period: usize,
    slow_period: usize,
    signal_period: usize,
    out_macd_ptr: *mut f64,
    out_signal_ptr: *mut f64,
    out_hist_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if closes_ptr.is_null()
        || out_macd_ptr.is_null()
        || out_signal_ptr.is_null()
        || out_hist_ptr.is_null()
        || len < slow_period
        || fast_period == 0
        || slow_period <= fast_period
        || signal_period == 0
    {
        return -1;
    }
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out_macd = unsafe { slice::from_raw_parts_mut(out_macd_ptr, len) };
    let out_signal = unsafe { slice::from_raw_parts_mut(out_signal_ptr, len) };
    let out_hist = unsafe { slice::from_raw_parts_mut(out_hist_ptr, len) };

    for i in 0..len {
        out_macd[i] = f64::NAN;
        out_signal[i] = f64::NAN;
        out_hist[i] = f64::NAN;
    }

    let fast_ema = sma_seeded_ema_slice(closes, fast_period);
    let slow_ema = sma_seeded_ema_slice(closes, slow_period);

    let t0 = slow_period - 1;
    for t in t0..len {
        if fast_ema[t].is_finite() && slow_ema[t].is_finite() {
            out_macd[t] = fast_ema[t] - slow_ema[t];
        }
    }

    let sig_tail = sma_seeded_ema_slice(&out_macd[t0..], signal_period);
    for (offset, val) in sig_tail.into_iter().enumerate() {
        let t = t0 + offset;
        if val.is_finite() && out_macd[t].is_finite() {
            out_signal[t] = val;
            out_hist[t] = out_macd[t] - val;
        }
    }

    0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_rsi_bounds() {
        let prices = [10.0, 11.0, 12.0, 11.5, 13.0, 14.0, 13.5, 15.0, 16.0, 17.0];
        let res = rsi(&prices, 5).unwrap();
        for &val in res.iter().take(5) {
            assert!(val.is_nan());
        }
        for &val in res.iter().skip(5) {
            assert!(val >= 0.0 && val <= 100.0);
        }
    }

    #[test]
    fn test_rsi_flat_market_is_neutral_50_and_nan_propagates() {
        let flat = [100.0; 25];
        let res = rsi(&flat, 14).unwrap();
        assert!((res[14] - 50.0).abs() < 1e-12);
        assert!((res[24] - 50.0).abs() < 1e-12);

        let mut with_nan = [100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0, 107.0];
        with_nan[5] = f64::NAN;
        let res_nan = rsi(&with_nan, 3).unwrap();
        assert!(res_nan[5].is_nan());
        assert!(res_nan[6].is_nan());
    }

    #[test]
    fn test_macd_computation() {
        let prices = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0, 19.0];
        let res = macd(&prices, 3, 6, 2).unwrap();
        assert!(res.macd[5].is_finite());
        assert!(res.signal[6].is_finite());
    }

    #[test]
    fn test_stochastic_and_oscillators_fail_closed_and_edges() {
        let h = [12.0, 12.0, 13.0, 14.0, 15.0];
        let l = [10.0, 10.0, 11.0, 12.0, 13.0];
        let c = [11.0, 11.0, 12.0, 13.0, 14.0];
        let res = stochastic(&h, &l, &c, 2, 2).unwrap();
        assert!(res.k[1].is_finite());
        assert!(res.d[2].is_finite());

        // Flat market + pure down + NaN/Inf propagation in RSI & Stochastic
        let down = [20.0, 18.0, 16.0, 14.0, 12.0, 10.0];
        let rsi_dn = rsi(&down, 3).unwrap();
        assert_eq!(rsi_dn[3], 0.0);
        let up = [10.0, 12.0, 14.0, 16.0, 18.0, 20.0];
        let rsi_up = rsi(&up, 3).unwrap();
        assert_eq!(rsi_up[3], 100.0);
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let r = rsi(&[bad, 11.0, 12.0, 13.0, 14.0], 2).unwrap();
            assert!(r[2].is_nan() && r[3].is_nan());
            let st = stochastic(&[10.0, bad, 12.0, 13.0], &[9.0, 9.0, 10.0, 11.0], &[9.5, 9.5, 11.0, 12.0], 2, 2).unwrap();
            assert!(st.k[1].is_nan() && st.d[2].is_nan());
        }
        let flat = [10.0, 10.0, 10.0, 10.0];
        let st_flat = stochastic(&flat, &flat, &flat, 2, 2).unwrap();
        assert_eq!(st_flat.k[1], 50.0);

        // C-ABI fail closed: nulls, len=0, bad periods, overflow period
        let mut out1 = [0.0; 5];

        assert_eq!(monika_rsi_f64(std::ptr::null(), 5, 2, out1.as_mut_ptr()), -1);
        assert_eq!(monika_rsi_f64(c.as_ptr(), 5, 2, std::ptr::null_mut()), -1);
        assert_eq!(monika_rsi_f64(c.as_ptr(), 0, 2, out1.as_mut_ptr()), -1);
        assert_eq!(monika_rsi_f64(c.as_ptr(), 5, 0, out1.as_mut_ptr()), -1);
        assert_eq!(monika_rsi_f64(c.as_ptr(), 5, usize::MAX, out1.as_mut_ptr()), -1);
        assert!(rsi(&c, 0).is_err());
        assert!(rsi(&c, usize::MAX).is_err());
    }

    #[test]
    fn test_monika_stochastic_c_abi_fail_closed() {
        let h = [12.0, 12.0, 13.0, 14.0, 15.0];
        let l = [10.0, 10.0, 11.0, 12.0, 13.0];
        let c = [11.0, 11.0, 12.0, 13.0, 14.0];
        let mut out1 = [0.0; 5];
        let mut out2 = [0.0; 5];
        assert_eq!(monika_stochastic_f64(std::ptr::null(), l.as_ptr(), c.as_ptr(), 5, 2, 2, out1.as_mut_ptr(), out2.as_mut_ptr()), -1);
        assert_eq!(monika_stochastic_f64(h.as_ptr(), std::ptr::null(), c.as_ptr(), 5, 2, 2, out1.as_mut_ptr(), out2.as_mut_ptr()), -1);
        assert_eq!(monika_stochastic_f64(h.as_ptr(), l.as_ptr(), std::ptr::null(), 5, 2, 2, out1.as_mut_ptr(), out2.as_mut_ptr()), -1);
        assert_eq!(monika_stochastic_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 5, 2, 2, std::ptr::null_mut(), out2.as_mut_ptr()), -1);
        assert_eq!(monika_stochastic_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 5, 2, 2, out1.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_stochastic_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 0, 2, 2, out1.as_mut_ptr(), out2.as_mut_ptr()), -1);
        assert_eq!(monika_stochastic_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 5, 0, 2, out1.as_mut_ptr(), out2.as_mut_ptr()), -1);
        assert_eq!(monika_stochastic_f64(h.as_ptr(), l.as_ptr(), c.as_ptr(), 5, 2, 0, out1.as_mut_ptr(), out2.as_mut_ptr()), -1);
        assert!(stochastic(&h, &[1.0], &c, 2, 2).is_err());
    }

    #[test]
    fn test_monika_macd_c_abi_fail_closed() {
        let c = [11.0, 11.0, 12.0, 13.0, 14.0];
        let mut out1 = [0.0; 5];
        let mut out2 = [0.0; 5];
        let mut out3 = [0.0; 5];
        assert_eq!(monika_macd_f64(std::ptr::null(), 5, 2, 4, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_macd_f64(c.as_ptr(), 5, 2, 4, 2, std::ptr::null_mut(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_macd_f64(c.as_ptr(), 5, 2, 4, 2, out1.as_mut_ptr(), std::ptr::null_mut(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_macd_f64(c.as_ptr(), 5, 2, 4, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_macd_f64(c.as_ptr(), 0, 2, 4, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_macd_f64(c.as_ptr(), 5, 0, 4, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_macd_f64(c.as_ptr(), 5, 4, 4, 2, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert_eq!(monika_macd_f64(c.as_ptr(), 5, 2, 4, 0, out1.as_mut_ptr(), out2.as_mut_ptr(), out3.as_mut_ptr()), -1);
        assert!(macd(&c, 4, 3, 2).is_err());
    }
}
