use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Order Blocks Detection & Mitigation
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct OrderBlockRecord {
    pub index: usize,
    pub direction: u8, // 1 = bullish, 2 = bearish
    pub price_high: f64,
    pub price_low: f64,
    pub confirmed_idx: usize,
    pub mitigated_idx: isize,
}

pub fn find_order_blocks(
    opens: &[f64],
    highs: &[f64],
    lows: &[f64],
    closes: &[f64],
    atr: f64,
) -> Result<Vec<OrderBlockRecord>> {
    let len = opens.len();
    if len != highs.len() || len != lows.len() || len != closes.len() || len < 10 || atr <= 0.0 {
        return Err(MonikaError::InvalidLength);
    }
    let mut out_indices = vec![0usize; len];
    let mut out_directions = vec![0u8; len];
    let mut out_price_high = vec![0.0_f64; len];
    let mut out_price_low = vec![0.0_f64; len];
    let mut out_confirmed = vec![0usize; len];
    let mut out_mitigated = vec![-1isize; len];

    let count = monika_find_order_blocks_f64(
        opens.as_ptr(),
        highs.as_ptr(),
        lows.as_ptr(),
        closes.as_ptr(),
        len,
        atr,
        out_indices.as_mut_ptr(),
        out_directions.as_mut_ptr(),
        out_price_high.as_mut_ptr(),
        out_price_low.as_mut_ptr(),
        out_confirmed.as_mut_ptr(),
        out_mitigated.as_mut_ptr(),
    );
    if count < 0 {
        return Err(MonikaError::MathError("Find order blocks failed".into()));
    }
    let n = count as usize;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        out.push(OrderBlockRecord {
            index: out_indices[i],
            direction: out_directions[i],
            price_high: out_price_high[i],
            price_low: out_price_low[i],
            confirmed_idx: out_confirmed[i],
            mitigated_idx: out_mitigated[i],
        });
    }
    Ok(out)
}

pub fn find_order_blocks_causal(
    opens: &[f64],
    highs: &[f64],
    lows: &[f64],
    closes: &[f64],
    atr_series: &[f64],
) -> Result<Vec<OrderBlockRecord>> {
    let len = opens.len();
    if len != highs.len() || len != lows.len() || len != closes.len() || len != atr_series.len() || len < 10 {
        return Err(MonikaError::InvalidLength);
    }
    let mut out_indices = vec![0usize; len];
    let mut out_directions = vec![0u8; len];
    let mut out_price_high = vec![0.0_f64; len];
    let mut out_price_low = vec![0.0_f64; len];
    let mut out_confirmed = vec![0usize; len];
    let mut out_mitigated = vec![-1isize; len];

    let count = monika_find_order_blocks_causal_f64(
        opens.as_ptr(),
        highs.as_ptr(),
        lows.as_ptr(),
        closes.as_ptr(),
        len,
        atr_series.as_ptr(),
        out_indices.as_mut_ptr(),
        out_directions.as_mut_ptr(),
        out_price_high.as_mut_ptr(),
        out_price_low.as_mut_ptr(),
        out_confirmed.as_mut_ptr(),
        out_mitigated.as_mut_ptr(),
    );
    if count < 0 {
        return Err(MonikaError::MathError("Find causal order blocks failed".into()));
    }
    let n = count as usize;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        out.push(OrderBlockRecord {
            index: out_indices[i],
            direction: out_directions[i],
            price_high: out_price_high[i],
            price_low: out_price_low[i],
            confirmed_idx: out_confirmed[i],
            mitigated_idx: out_mitigated[i],
        });
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_find_order_blocks_causal_f64(
    opens_ptr: *const f64,
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    atr_ptr: *const f64,
    out_indices_ptr: *mut usize,
    out_directions_ptr: *mut u8,
    out_price_high_ptr: *mut f64,
    out_price_low_ptr: *mut f64,
    out_confirmed_ptr: *mut usize,
    out_mitigated_ptr: *mut isize,
) -> isize {
    if opens_ptr.is_null()
        || highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || atr_ptr.is_null()
        || out_indices_ptr.is_null()
        || out_directions_ptr.is_null()
        || out_price_high_ptr.is_null()
        || out_price_low_ptr.is_null()
        || out_confirmed_ptr.is_null()
        || out_mitigated_ptr.is_null()
        || len < 10
    {
        return -1;
    }

    let opens = unsafe { slice::from_raw_parts(opens_ptr, len) };
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let atr_series = unsafe { slice::from_raw_parts(atr_ptr, len) };

    let out_indices = unsafe { slice::from_raw_parts_mut(out_indices_ptr, len) };
    let out_directions = unsafe { slice::from_raw_parts_mut(out_directions_ptr, len) };
    let out_price_high = unsafe { slice::from_raw_parts_mut(out_price_high_ptr, len) };
    let out_price_low = unsafe { slice::from_raw_parts_mut(out_price_low_ptr, len) };
    let out_confirmed = unsafe { slice::from_raw_parts_mut(out_confirmed_ptr, len) };
    let out_mitigated = unsafe { slice::from_raw_parts_mut(out_mitigated_ptr, len) };

    let mut count = 0usize;

    for i in 2..(len.saturating_sub(5)) {
        let atr_i = atr_series[i];
        if !atr_i.is_finite() || atr_i <= 0.0 {
            continue;
        }
        let c_open = opens[i];
        let c_close = closes[i];
        let c_high = highs[i];
        let c_low = lows[i];
        if !c_open.is_finite() || !c_close.is_finite() || !c_high.is_finite() || !c_low.is_finite() {
            continue;
        }
        let impulse_end = (i + 5).min(len - 1);

        if c_close < c_open {
            let body_size = c_open - c_close;
            let mut impulse_high = highs[i + 1];
            for k in (i + 2)..=impulse_end {
                if highs[k] > impulse_high {
                    impulse_high = highs[k];
                }
            }
            let impulse_move = impulse_high - c_high;

            if impulse_move > (body_size * 2.0).max(atr_i * 1.5) {
                let confirm_idx = (i + 10).min(len - 1);
                let mut post_impulse_low = lows[i + 1];
                for k in (i + 2)..=confirm_idx {
                    if lows[k] < post_impulse_low {
                        post_impulse_low = lows[k];
                    }
                }
                if post_impulse_low > c_low {
                    let ob_mid = (c_high + c_low) / 2.0;
                    let mut mitigated: isize = -1;
                    for k in (i + 1)..len {
                        if lows[k] <= ob_mid {
                            mitigated = k as isize;
                            break;
                        }
                    }

                    out_indices[count] = i;
                    out_directions[count] = 1;
                    out_price_high[count] = c_high;
                    out_price_low[count] = c_low;
                    out_confirmed[count] = confirm_idx;
                    out_mitigated[count] = mitigated;
                    count += 1;
                }
            }
        } else if c_close > c_open {
            let body_size = c_close - c_open;
            let mut impulse_low = lows[i + 1];
            for k in (i + 2)..=impulse_end {
                if lows[k] < impulse_low {
                    impulse_low = lows[k];
                }
            }
            let impulse_move = c_low - impulse_low;

            if impulse_move > (body_size * 2.0).max(atr_i * 1.5) {
                let confirm_idx = (i + 10).min(len - 1);
                let mut post_impulse_high = highs[i + 1];
                for k in (i + 2)..=confirm_idx {
                    if highs[k] > post_impulse_high {
                        post_impulse_high = highs[k];
                    }
                }
                if post_impulse_high < c_high {
                    let ob_mid = (c_high + c_low) / 2.0;
                    let mut mitigated: isize = -1;
                    for k in (i + 1)..len {
                        if highs[k] >= ob_mid {
                            mitigated = k as isize;
                            break;
                        }
                    }

                    out_indices[count] = i;
                    out_directions[count] = 2;
                    out_price_high[count] = c_high;
                    out_price_low[count] = c_low;
                    out_confirmed[count] = confirm_idx;
                    out_mitigated[count] = mitigated;
                    count += 1;
                }
            }
        }
    }

    count as isize
}

#[no_mangle]
pub extern "C" fn monika_find_order_blocks_f64(
    opens_ptr: *const f64,
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    atr: f64,
    out_indices_ptr: *mut usize,
    out_directions_ptr: *mut u8,
    out_price_high_ptr: *mut f64,
    out_price_low_ptr: *mut f64,
    out_confirmed_ptr: *mut usize,
    out_mitigated_ptr: *mut isize,
) -> isize {
    if opens_ptr.is_null()
        || highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || out_indices_ptr.is_null()
        || out_directions_ptr.is_null()
        || out_price_high_ptr.is_null()
        || out_price_low_ptr.is_null()
        || out_confirmed_ptr.is_null()
        || out_mitigated_ptr.is_null()
        || len < 10
        || atr <= 0.0
    {
        return -1;
    }

    let opens = unsafe { slice::from_raw_parts(opens_ptr, len) };
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };

    let out_indices = unsafe { slice::from_raw_parts_mut(out_indices_ptr, len) };
    let out_directions = unsafe { slice::from_raw_parts_mut(out_directions_ptr, len) };
    let out_price_high = unsafe { slice::from_raw_parts_mut(out_price_high_ptr, len) };
    let out_price_low = unsafe { slice::from_raw_parts_mut(out_price_low_ptr, len) };
    let out_confirmed = unsafe { slice::from_raw_parts_mut(out_confirmed_ptr, len) };
    let out_mitigated = unsafe { slice::from_raw_parts_mut(out_mitigated_ptr, len) };

    let mut count = 0usize;

    for i in 2..(len.saturating_sub(5)) {
        let c_open = opens[i];
        let c_close = closes[i];
        let c_high = highs[i];
        let c_low = lows[i];
        let impulse_end = (i + 5).min(len - 1);

        // Bullish OB: bearish candle followed by impulse bullish move
        if c_close < c_open {
            let body_size = c_open - c_close;
            let mut impulse_high = highs[i + 1];
            for k in (i + 2)..=impulse_end {
                if highs[k] > impulse_high {
                    impulse_high = highs[k];
                }
            }
            let impulse_move = impulse_high - c_high;

            if impulse_move > (body_size * 2.0).max(atr * 1.5) {
                let confirm_idx = (i + 10).min(len - 1);
                let mut post_impulse_low = lows[i + 1];
                for k in (i + 2)..=confirm_idx {
                    if lows[k] < post_impulse_low {
                        post_impulse_low = lows[k];
                    }
                }
                if post_impulse_low > c_low {
                    let ob_mid = (c_high + c_low) / 2.0;
                    let mut mitigated: isize = -1;
                    for k in (i + 1)..len {
                        if lows[k] <= ob_mid {
                            mitigated = k as isize;
                            break;
                        }
                    }

                    out_indices[count] = i;
                    out_directions[count] = 1; // 1 = bullish
                    out_price_high[count] = c_high;
                    out_price_low[count] = c_low;
                    out_confirmed[count] = confirm_idx;
                    out_mitigated[count] = mitigated;
                    count += 1;
                }
            }
        } else if c_close > c_open {
            // Bearish OB: bullish candle followed by impulse bearish move
            let body_size = c_close - c_open;
            let mut impulse_low = lows[i + 1];
            for k in (i + 2)..=impulse_end {
                if lows[k] < impulse_low {
                    impulse_low = lows[k];
                }
            }
            let impulse_move = c_low - impulse_low;

            if impulse_move > (body_size * 2.0).max(atr * 1.5) {
                let confirm_idx = (i + 10).min(len - 1);
                let mut post_impulse_high = highs[i + 1];
                for k in (i + 2)..=confirm_idx {
                    if highs[k] > post_impulse_high {
                        post_impulse_high = highs[k];
                    }
                }
                if post_impulse_high < c_high {
                    let ob_mid = (c_high + c_low) / 2.0;
                    let mut mitigated: isize = -1;
                    for k in (i + 1)..len {
                        if highs[k] >= ob_mid {
                            mitigated = k as isize;
                            break;
                        }
                    }

                    out_indices[count] = i;
                    out_directions[count] = 2; // 2 = bearish
                    out_price_high[count] = c_high;
                    out_price_low[count] = c_low;
                    out_confirmed[count] = confirm_idx;
                    out_mitigated[count] = mitigated;
                    count += 1;
                }
            }
        }
    }

    count as isize
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_order_blocks_length_check() {
        let opens = [10.0; 5];
        let highs = [12.0; 5];
        let lows = [8.0; 5];
        let closes = [11.0; 5];
        assert!(find_order_blocks(&opens, &highs, &lows, &closes, 1.0).is_err());
    }

    #[test]
    fn test_order_blocks_causal_invariant_to_future_volatility() {
        let mut opens = vec![10.0; 30];
        let mut highs = vec![11.0; 30];
        let mut lows = vec![9.0; 30];
        let mut closes = vec![10.0; 30];
        let mut atrs = vec![2.0; 30];

        // OB at index 5: bearish candle followed by bullish impulse, remaining above ob_low=8.0
        opens[5] = 10.0;
        closes[5] = 9.0;
        highs[5] = 12.0;
        lows[5] = 8.0;
        opens[6] = 10.0;
        closes[6] = 14.0;
        highs[6] = 18.0;
        lows[6] = 10.0;
        for k in 7..30 {
            opens[k] = 16.0;
            closes[k] = 16.5;
            highs[k] = 17.0;
            lows[k] = 15.0;
        }

        let obs_prefix = find_order_blocks_causal(&opens, &highs, &lows, &closes, &atrs).unwrap();
        assert!(!obs_prefix.is_empty());

        // Append massive future volatility spike with ATR=100.0 after index 30
        opens.extend(vec![20.0; 20]);
        closes.extend(vec![25.0; 20]);
        highs.extend(vec![120.0; 20]);
        lows.extend(vec![19.0; 20]);
        atrs.extend(vec![100.0; 20]);

        let obs_extended = find_order_blocks_causal(&opens, &highs, &lows, &closes, &atrs).unwrap();
        let early_prefix: Vec<_> = obs_prefix.iter().filter(|o| o.confirmed_idx < 30).map(|o| o.index).collect();
        let early_extended: Vec<_> = obs_extended.iter().filter(|o| o.confirmed_idx < 30).map(|o| o.index).collect();
        assert_eq!(early_prefix, early_extended);
    }
}
