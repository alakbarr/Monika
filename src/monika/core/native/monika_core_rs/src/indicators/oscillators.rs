use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Relative Strength Index (RSI)
// ============================================================================

pub fn rsi(arr: &[f64], period: usize) -> Result<Vec<f64>> {
    if period == 0 || arr.len() < period {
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
    if arr_ptr.is_null() || out_ptr.is_null() || len < period || period == 0 {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(period - 1) {
        out[i] = f64::NAN;
    }

    let alpha = 1.0_f64 / (period as f64);
    let mut curr_up = 0.0_f64;
    let mut curr_dn = 0.0_f64;

    for t in 1..len {
        let diff = arr[t] - arr[t - 1];
        let up = if diff > 0.0 { diff } else { 0.0 };
        let dn = if diff < 0.0 { -diff } else { 0.0 };
        curr_up = alpha * up + (1.0_f64 - alpha) * curr_up;
        curr_dn = alpha * dn + (1.0_f64 - alpha) * curr_dn;

        if t >= period - 1 {
            if curr_dn == 0.0 {
                out[t] = 100.0;
            } else {
                let rs = curr_up / curr_dn;
                out[t] = 100.0 - (100.0 / (1.0 + rs));
            }
        }
    }
    0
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
        for j in (i + 1 - k_period)..=i {
            if lows[j] < min_l {
                min_l = lows[j];
            }
            if highs[j] > max_h {
                max_h = highs[j];
            }
        }
        let diff = max_h - min_l;
        out_k[i] = if diff.abs() > 1e-12 {
            100.0 * (closes[i] - min_l) / diff
        } else {
            50.0
        };
    }

    let min_d_idx = k_period - 1 + d_period - 1;
    if len > min_d_idx {
        for i in min_d_idx..len {
            let mut sum_k = 0.0_f64;
            for j in (i + 1 - d_period)..=i {
                sum_k += out_k[j];
            }
            out_d[i] = sum_k / (d_period as f64);
        }
    }

    0
}

// ============================================================================
// Moving Average Convergence Divergence (MACD)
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

    let fast_alpha = 2.0_f64 / (fast_period as f64 + 1.0_f64);
    let slow_alpha = 2.0_f64 / (slow_period as f64 + 1.0_f64);
    let signal_alpha = 2.0_f64 / (signal_period as f64 + 1.0_f64);

    let mut fast_curr = closes[0];
    let mut slow_curr = closes[0];

    let mut fast_ema = vec![f64::NAN; len];

    for t in 1..(fast_period - 1) {
        fast_curr = fast_alpha * closes[t] + (1.0_f64 - fast_alpha) * fast_curr;
    }
    for t in (fast_period - 1)..len {
        fast_curr = fast_alpha * closes[t] + (1.0_f64 - fast_alpha) * fast_curr;
        fast_ema[t] = fast_curr;
    }

    for t in 1..(slow_period - 1) {
        slow_curr = slow_alpha * closes[t] + (1.0_f64 - slow_alpha) * slow_curr;
    }
    for t in (slow_period - 1)..len {
        slow_curr = slow_alpha * closes[t] + (1.0_f64 - slow_alpha) * slow_curr;
        out_macd[t] = fast_ema[t] - slow_curr;
    }

    let t0 = slow_period - 1;
    let mut sig_curr = out_macd[t0];

    for t in (t0 + 1)..(t0 + signal_period - 1) {
        if t < len {
            sig_curr = signal_alpha * out_macd[t] + (1.0_f64 - signal_alpha) * sig_curr;
        }
    }

    let sig_start = t0 + signal_period - 1;
    for t in sig_start..len {
        sig_curr = signal_alpha * out_macd[t] + (1.0_f64 - signal_alpha) * sig_curr;
        out_signal[t] = sig_curr;
        out_hist[t] = out_macd[t] - sig_curr;
    }

    0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_rsi_bounds() {
        let prices = [10.0, 11.0, 12.0, 11.5, 13.0, 14.0, 13.5, 15.0, 16.0, 17.0];
        let res = rsi(&prices, 5).unwrap();
        for &val in res.iter().skip(4) {
            assert!(val >= 0.0 && val <= 100.0);
        }
    }

    #[test]
    fn test_macd_computation() {
        let prices = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0, 19.0];
        let res = macd(&prices, 3, 6, 2).unwrap();
        assert!(res.macd[5].is_finite());
    }
}
