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
    if len == 0 || len != lows.len() {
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
    crate::error::ffi_guard(-1, || {
        if highs_ptr.is_null()
        || lows_ptr.is_null()
        || out_high_mask.is_null()
        || out_low_mask.is_null()
        || len == 0
    {
        return -1;
    }
    let n = window.max(1);
    let Some(min_len) = n.checked_mul(2).and_then(|v| v.checked_add(1)) else {
        return -1;
    };
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let h_mask = unsafe { slice::from_raw_parts_mut(out_high_mask, len) };
    let l_mask = unsafe { slice::from_raw_parts_mut(out_low_mask, len) };

    if !highs.iter().all(|v| v.is_finite()) || !lows.iter().all(|v| v.is_finite()) {
        return -1;
    }

    for i in 0..len {
        h_mask[i] = 0;
        l_mask[i] = 0;
    }
    if len < min_len {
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
    })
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
    if len == 0 || len != lows.len() {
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
    crate::error::ffi_guard(-1, || {
        if highs_ptr.is_null()
        || lows_ptr.is_null()
        || out_indices.is_null()
        || out_types.is_null()
        || out_prices.is_null()
        || len == 0
    {
        return -1;
    }
    let ord = order.max(1);
    let Some(two_ord) = ord.checked_mul(2) else {
        return -1;
    };
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    if !highs.iter().all(|v| v.is_finite()) || !lows.iter().all(|v| v.is_finite()) {
        return -1;
    }
    if len <= two_ord {
        return 0;
    }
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
    })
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

        // Pivots deduplication & alternation
        let ph = [1.0, 3.0, 2.0, 5.0, 4.0, 3.0, 2.0, 1.0];
        let pl = [0.5, 2.0, 1.5, 3.0, 2.0, 1.0, 0.2, 0.8];
        let piv = find_swing_pivots(&ph, &pl, 1).unwrap();
        assert!(!piv.is_empty());
    }

    #[test]
    fn test_monika_find_swings_c_abi_fail_closed() {
        let h = [1.0, 2.0, 5.0, 3.0, 1.0];
        let l = [0.5, 1.0, 2.0, 1.5, 0.5];
        let mut hm = [0u8; 5];
        let mut lm = [0u8; 5];

        assert_eq!(monika_find_swings_f64(std::ptr::null(), l.as_ptr(), 5, 1, hm.as_mut_ptr(), lm.as_mut_ptr()), -1);
        assert_eq!(monika_find_swings_f64(h.as_ptr(), std::ptr::null(), 5, 1, hm.as_mut_ptr(), lm.as_mut_ptr()), -1);
        assert_eq!(monika_find_swings_f64(h.as_ptr(), l.as_ptr(), 5, 1, std::ptr::null_mut(), lm.as_mut_ptr()), -1);
        assert_eq!(monika_find_swings_f64(h.as_ptr(), l.as_ptr(), 5, 1, hm.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_find_swings_f64(h.as_ptr(), l.as_ptr(), 0, 1, hm.as_mut_ptr(), lm.as_mut_ptr()), -1);
        assert_eq!(monika_find_swings_f64(h.as_ptr(), l.as_ptr(), 5, usize::MAX, hm.as_mut_ptr(), lm.as_mut_ptr()), -1);
        assert_eq!(monika_find_swings_f64(h.as_ptr(), l.as_ptr(), 2, 5, hm.as_mut_ptr(), lm.as_mut_ptr()), 0);
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bh = [1.0, bad, 5.0, 3.0, 1.0];
            assert_eq!(monika_find_swings_f64(bh.as_ptr(), l.as_ptr(), 5, 1, hm.as_mut_ptr(), lm.as_mut_ptr()), -1);
            assert_eq!(monika_find_swings_f64(h.as_ptr(), bh.as_ptr(), 5, 1, hm.as_mut_ptr(), lm.as_mut_ptr()), -1);
            assert!(find_swings(&bh, &l, 1).is_err());
        }
        assert!(find_swings(&[], &[], 1).is_err());
        assert!(find_swings(&h, &l[..2], 1).is_err());
    }

    #[test]
    fn test_monika_find_swing_pivots_c_abi_fail_closed() {
        let h = [1.0, 2.0, 5.0, 3.0, 1.0];
        let l = [0.5, 1.0, 2.0, 1.5, 0.5];
        let mut idx = [0usize; 5];
        let mut typ = [0u8; 5];
        let mut pr = [0.0; 5];

        assert_eq!(monika_find_swing_pivots_f64(std::ptr::null(), l.as_ptr(), 5, 1, idx.as_mut_ptr(), typ.as_mut_ptr(), pr.as_mut_ptr()), -1);
        assert_eq!(monika_find_swing_pivots_f64(h.as_ptr(), std::ptr::null(), 5, 1, idx.as_mut_ptr(), typ.as_mut_ptr(), pr.as_mut_ptr()), -1);
        assert_eq!(monika_find_swing_pivots_f64(h.as_ptr(), l.as_ptr(), 5, 1, std::ptr::null_mut(), typ.as_mut_ptr(), pr.as_mut_ptr()), -1);
        assert_eq!(monika_find_swing_pivots_f64(h.as_ptr(), l.as_ptr(), 5, 1, idx.as_mut_ptr(), std::ptr::null_mut(), pr.as_mut_ptr()), -1);
        assert_eq!(monika_find_swing_pivots_f64(h.as_ptr(), l.as_ptr(), 5, 1, idx.as_mut_ptr(), typ.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_find_swing_pivots_f64(h.as_ptr(), l.as_ptr(), 0, 1, idx.as_mut_ptr(), typ.as_mut_ptr(), pr.as_mut_ptr()), -1);
        assert_eq!(monika_find_swing_pivots_f64(h.as_ptr(), l.as_ptr(), 5, usize::MAX, idx.as_mut_ptr(), typ.as_mut_ptr(), pr.as_mut_ptr()), -1);
        assert_eq!(monika_find_swing_pivots_f64(h.as_ptr(), l.as_ptr(), 2, 5, idx.as_mut_ptr(), typ.as_mut_ptr(), pr.as_mut_ptr()), 0);
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bh = [1.0, bad, 5.0, 3.0, 1.0];
            assert_eq!(monika_find_swing_pivots_f64(bh.as_ptr(), l.as_ptr(), 5, 1, idx.as_mut_ptr(), typ.as_mut_ptr(), pr.as_mut_ptr()), -1);
            assert_eq!(monika_find_swing_pivots_f64(h.as_ptr(), bh.as_ptr(), 5, 1, idx.as_mut_ptr(), typ.as_mut_ptr(), pr.as_mut_ptr()), -1);
            assert!(find_swing_pivots(&bh, &l, 1).is_err());
        }
        assert!(find_swing_pivots(&[], &[], 1).is_err());
        assert!(find_swing_pivots(&h, &l[..2], 1).is_err());

        // Cover consecutive same-side pivot replacement (higher high & lower low) and inside-bar skip
        let h2 = [1.0, 5.0, 4.0, 4.5, 4.2, 7.0, 2.0, 3.0, 1.0, 2.5, 2.0, 1.5];
        let l2 = [0.5, 2.0, 2.5, 2.2, 2.3, 3.0, 0.8, 1.0, 0.2, 1.0, 0.9, 0.7];
        let pivots = find_swing_pivots(&h2, &l2, 1).unwrap();
        assert!(!pivots.is_empty());
        // Explicit swing low + inside bar + right-side lower-low break + consecutive lower-low pivot replacement
        let sw_h = [10.0, 10.0, 9.0, 11.0, 10.0, 9.0, 10.0];
        let sw_l = [5.0, 2.0, 4.0, 3.0, 3.5, 1.0, 4.0];
        let sw = find_swings(&sw_h, &sw_l, 1).unwrap();
        assert_eq!(sw.low_mask[1], 1);
        assert_eq!(sw.low_mask[5], 1);
        let ll_piv = find_swing_pivots(&[10.0, 9.0, 8.0, 7.0, 6.0, 7.0], &[5.0, 2.0, 4.0, 3.0, 1.0, 4.0], 1).unwrap();
        assert!(ll_piv.iter().any(|p| p.pivot_type == 2 && p.price == 1.0));
    }
}
