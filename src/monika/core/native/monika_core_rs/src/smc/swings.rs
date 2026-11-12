use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Swing Highs & Lows (Mask Detection)
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct SwingsMask {
    pub high_mask: Vec<u8>,
    pub low_mask: Vec<u8>,
}

pub fn find_swings(highs: &[f64], lows: &[f64], window: usize) -> Result<SwingsMask> {
    let len = highs.len();
    if len != lows.len() {
        return Err(MonikaError::InvalidLength);
    }
    let mut high_mask = vec![0u8; len];
    let mut low_mask = vec![0u8; len];

    let code = monika_find_swings_f64(
        highs.as_ptr(),
        lows.as_ptr(),
        len,
        window,
        high_mask.as_mut_ptr(),
        low_mask.as_mut_ptr(),
    );
    if code != 0 {
        return Err(MonikaError::MathError("Find swings calculation failed".into()));
    }
    Ok(SwingsMask { high_mask, low_mask })
}

#[no_mangle]
pub extern "C" fn monika_find_swings_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    len: usize,
    window: usize,
    out_high_mask: *mut u8,
    out_low_mask: *mut u8,
) -> i32 {
    if highs_ptr.is_null() || lows_ptr.is_null() || out_high_mask.is_null() || out_low_mask.is_null() {
        return -1;
    }
    let n = window.max(1);
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let h_mask = unsafe { slice::from_raw_parts_mut(out_high_mask, len) };
    let l_mask = unsafe { slice::from_raw_parts_mut(out_low_mask, len) };

    for i in 0..len {
        h_mask[i] = 0;
        l_mask[i] = 0;
    }
    if len < 2 * n + 1 {
        return 0;
    }

    for i in n..(len - n) {
        if highs[i] <= highs[i - 1] && lows[i] >= lows[i - 1] {
            continue;
        }
        let h_val = highs[i];
        let l_val = lows[i];

        let mut is_sh = true;
        for k in (i - n)..i {
            if highs[k] >= h_val {
                is_sh = false;
                break;
            }
        }
        if is_sh {
            for k in (i + 1)..=(i + n) {
                if highs[k] >= h_val {
                    is_sh = false;
                    break;
                }
            }
        }
        if is_sh {
            h_mask[i] = 1;
        }

        let mut is_sl = true;
        for k in (i - n)..i {
            if lows[k] <= l_val {
                is_sl = false;
                break;
            }
        }
        if is_sl {
            for k in (i + 1)..=(i + n) {
                if lows[k] <= l_val {
                    is_sl = false;
                    break;
                }
            }
        }
        if is_sl {
            l_mask[i] = 1;
        }
    }
    0
}

// ============================================================================
// Swing Pivots
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct SwingPivot {
    pub index: usize,
    pub pivot_type: u8, // 1 = high, 2 = low
    pub price: f64,
}

pub fn find_swing_pivots(highs: &[f64], lows: &[f64], order: usize) -> Result<Vec<SwingPivot>> {
    let len = highs.len();
    if len != lows.len() {
        return Err(MonikaError::InvalidLength);
    }
    let mut indices = vec![0usize; len];
    let mut types = vec![0u8; len];
    let mut prices = vec![0.0_f64; len];

    let count = monika_find_swing_pivots_f64(
        highs.as_ptr(),
        lows.as_ptr(),
        len,
        order,
        indices.as_mut_ptr(),
        types.as_mut_ptr(),
        prices.as_mut_ptr(),
    );
    if count < 0 {
        return Err(MonikaError::MathError("Find swing pivots failed".into()));
    }
    let n = count as usize;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        out.push(SwingPivot {
            index: indices[i],
            pivot_type: types[i],
            price: prices[i],
        });
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_find_swing_pivots_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    len: usize,
    order: usize,
    out_indices: *mut usize,
    out_types: *mut u8,
    out_prices: *mut f64,
) -> isize {
    if highs_ptr.is_null() || lows_ptr.is_null() || out_indices.is_null() || out_types.is_null() || out_prices.is_null() {
        return -1;
    }
    let ord = order.max(1);
    if len <= 2 * ord {
        return 0;
    }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let indices = unsafe { slice::from_raw_parts_mut(out_indices, len) };
    let types = unsafe { slice::from_raw_parts_mut(out_types, len) };
    let prices = unsafe { slice::from_raw_parts_mut(out_prices, len) };

    let mut count: usize = 0;

    for i in ord..(len - ord) {
        let h_i = highs[i];
        let mut is_peak = true;
        for k in 1..=ord {
            if h_i < highs[i - k] || h_i < highs[i + k] {
                is_peak = false;
                break;
            }
        }
        let mut p_type: u8 = 0;
        let mut p_price: f64 = 0.0;
        if is_peak {
            p_type = 1; // high
            p_price = h_i;
        } else {
            let l_i = lows[i];
            let mut is_trough = true;
            for k in 1..=ord {
                if l_i > lows[i - k] || l_i > lows[i + k] {
                    is_trough = false;
                    break;
                }
            }
            if is_trough {
                p_type = 2; // low
                p_price = l_i;
            }
        }

        if p_type != 0 {
            if count == 0 {
                indices[0] = i;
                types[0] = p_type;
                prices[0] = p_price;
                count = 1;
            } else {
                let last_idx = count - 1;
                if types[last_idx] == p_type {
                    if (p_type == 1 && p_price > prices[last_idx])
                        || (p_type == 2 && p_price < prices[last_idx])
                    {
                        indices[last_idx] = i;
                        prices[last_idx] = p_price;
                    }
                } else {
                    indices[count] = i;
                    types[count] = p_type;
                    prices[count] = p_price;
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
    fn test_find_swings_basic() {
        let highs = [1.0, 2.0, 5.0, 3.0, 1.0];
        let lows = [0.5, 1.0, 2.0, 1.5, 0.5];
        let res = find_swings(&highs, &lows, 1).unwrap();
        assert_eq!(res.high_mask[2], 1);
    }
}
