use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Fair Value Gap (FVG)
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct FvgRecord {
    pub index: usize,
    pub fvg_type: u8, // 1 = bullish, 2 = bearish
    pub gap_high: f64,
    pub gap_low: f64,
    pub filled_idx: isize,
}

pub fn find_fvg(
    highs: &[f64],
    lows: &[f64],
    atr: &[f64],
    min_atr_factor: f64,
) -> Result<Vec<FvgRecord>> {
    let len = highs.len();
    if len != lows.len() || len != atr.len() || len < 3 {
        return Err(MonikaError::InvalidLength);
    }
    let mut indices = vec![0usize; len];
    let mut types = vec![0u8; len];
    let mut gap_high = vec![0.0_f64; len];
    let mut gap_low = vec![0.0_f64; len];
    let mut filled_idx = vec![-1isize; len];

    let count = monika_find_fvg_f64(
        highs.as_ptr(),
        lows.as_ptr(),
        atr.as_ptr(),
        len,
        min_atr_factor,
        indices.as_mut_ptr(),
        types.as_mut_ptr(),
        gap_high.as_mut_ptr(),
        gap_low.as_mut_ptr(),
        filled_idx.as_mut_ptr(),
    );
    if count < 0 {
        return Err(MonikaError::MathError("Find FVG failed".into()));
    }
    let n = count as usize;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        out.push(FvgRecord {
            index: indices[i],
            fvg_type: types[i],
            gap_high: gap_high[i],
            gap_low: gap_low[i],
            filled_idx: filled_idx[i],
        });
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_find_fvg_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    atr_ptr: *const f64,
    len: usize,
    min_atr_factor: f64,
    out_indices_ptr: *mut usize,
    out_types_ptr: *mut u8,
    out_gap_high_ptr: *mut f64,
    out_gap_low_ptr: *mut f64,
    out_filled_idx_ptr: *mut isize,
) -> isize {
    crate::error::ffi_guard(-1, || {
        if highs_ptr.is_null()
        || lows_ptr.is_null()
        || atr_ptr.is_null()
        || out_indices_ptr.is_null()
        || out_types_ptr.is_null()
        || out_gap_high_ptr.is_null()
        || out_gap_low_ptr.is_null()
        || out_filled_idx_ptr.is_null()
        || len < 3
        || len > isize::MAX as usize
        || !min_atr_factor.is_finite()
        || min_atr_factor < 0.0
    {
        return -1;
    }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let atr = unsafe { slice::from_raw_parts(atr_ptr, len) };

    if !highs.iter().all(|v| v.is_finite())
        || !lows.iter().all(|v| v.is_finite())
        || !atr.iter().all(|v| v.is_finite() && *v >= 0.0)
    {
        return -1;
    }

    let out_indices = unsafe { slice::from_raw_parts_mut(out_indices_ptr, len) };
    let out_types = unsafe { slice::from_raw_parts_mut(out_types_ptr, len) };
    let out_gap_high = unsafe { slice::from_raw_parts_mut(out_gap_high_ptr, len) };
    let out_gap_low = unsafe { slice::from_raw_parts_mut(out_gap_low_ptr, len) };
    let out_filled_idx = unsafe { slice::from_raw_parts_mut(out_filled_idx_ptr, len) };

    let mut count = 0usize;

    for i in 0..(len - 2) {
        let c1_h = highs[i];
        let c1_l = lows[i];
        let c3_h = highs[i + 2];
        let c3_l = lows[i + 2];
        let current_atr = atr[i + 2];

        // Bullish FVG: candle_3_low > candle_1_high
        if c3_l > c1_h {
            let gap_low = c1_h;
            let gap_high = c3_l;
            let gap_size = gap_high - gap_low;

            if gap_size >= current_atr * min_atr_factor {
                let gap_mid = (gap_high + gap_low) / 2.0;
                let mut filled: isize = -1;
                for j in (i + 3)..len {
                    if lows[j] <= gap_mid {
                        filled = j as isize;
                        break;
                    }
                }
                out_indices[count] = i + 2;
                out_types[count] = 1; // 1 = bullish
                out_gap_high[count] = gap_high;
                out_gap_low[count] = gap_low;
                out_filled_idx[count] = filled;
                count += 1;
            }
        } else if c3_h < c1_l {
            // Bearish FVG: candle_3_high < candle_1_low
            let gap_high = c1_l;
            let gap_low = c3_h;
            let gap_size = gap_high - gap_low;

            if gap_size >= current_atr * min_atr_factor {
                let gap_mid = (gap_high + gap_low) / 2.0;
                let mut filled: isize = -1;
                for j in (i + 3)..len {
                    if highs[j] >= gap_mid {
                        filled = j as isize;
                        break;
                    }
                }
                out_indices[count] = i + 2;
                out_types[count] = 2; // 2 = bearish
                out_gap_high[count] = gap_high;
                out_gap_low[count] = gap_low;
                out_filled_idx[count] = filled;
                count += 1;
            }
        }
    }

    count as isize
    })
}

// ============================================================================
// Wick-to-Wick Implied FVG
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct WickFvgRecord {
    pub index: usize,
    pub fvg_type: u8,
    pub gap_low: f64,
    pub gap_high: f64,
    pub midpoint: f64,
}

pub fn find_wick_fvg(
    highs: &[f64],
    lows: &[f64],
    min_atr: f64,
    max_out: usize,
) -> Result<Vec<WickFvgRecord>> {
    let len = highs.len();
    if len != lows.len() || len < 3 || max_out == 0 {
        return Err(MonikaError::InvalidLength);
    }
    let mut indices = vec![0usize; max_out];
    let mut types = vec![0u8; max_out];
    let mut gap_lows = vec![0.0_f64; max_out];
    let mut gap_highs = vec![0.0_f64; max_out];
    let mut midpoints = vec![0.0_f64; max_out];

    let count = monika_find_wick_fvg_f64(
        highs.as_ptr(),
        lows.as_ptr(),
        len,
        min_atr,
        indices.as_mut_ptr(),
        types.as_mut_ptr(),
        gap_lows.as_mut_ptr(),
        gap_highs.as_mut_ptr(),
        midpoints.as_mut_ptr(),
        max_out,
    );
    if count < 0 {
        return Err(MonikaError::MathError("Find wick FVG failed".into()));
    }
    let n = count as usize;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        out.push(WickFvgRecord {
            index: indices[i],
            fvg_type: types[i],
            gap_low: gap_lows[i],
            gap_high: gap_highs[i],
            midpoint: midpoints[i],
        });
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_find_wick_fvg_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    len: usize,
    min_atr: f64,
    out_indices_ptr: *mut usize,
    out_types_ptr: *mut u8,
    out_gap_lows_ptr: *mut f64,
    out_gap_highs_ptr: *mut f64,
    out_midpoints_ptr: *mut f64,
    max_out: usize,
) -> isize {
    crate::error::ffi_guard(-1, || {
        if highs_ptr.is_null()
        || lows_ptr.is_null()
        || out_indices_ptr.is_null()
        || out_types_ptr.is_null()
        || out_gap_lows_ptr.is_null()
        || out_gap_highs_ptr.is_null()
        || out_midpoints_ptr.is_null()
        || len < 3
        || max_out == 0
        || max_out > isize::MAX as usize
        || !min_atr.is_finite()
        || min_atr < 0.0
    {
        return -1;
    }

    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    if !highs.iter().all(|v| v.is_finite()) || !lows.iter().all(|v| v.is_finite()) {
        return -1;
    }
    let out_indices = unsafe { slice::from_raw_parts_mut(out_indices_ptr, max_out) };
    let out_types = unsafe { slice::from_raw_parts_mut(out_types_ptr, max_out) };
    let out_gap_lows = unsafe { slice::from_raw_parts_mut(out_gap_lows_ptr, max_out) };
    let out_gap_highs = unsafe { slice::from_raw_parts_mut(out_gap_highs_ptr, max_out) };
    let out_midpoints = unsafe { slice::from_raw_parts_mut(out_midpoints_ptr, max_out) };

    let atr_thresh = if min_atr > 0.0 { min_atr * 0.2 } else { 0.0 };
    let mut count = 0usize;

    for i in 2..len {
        if count >= max_out {
            break;
        }
        let c1_h = highs[i - 2];
        let c1_l = lows[i - 2];
        let c3_h = highs[i];
        let c3_l = lows[i];

        // Bullish Implied FVG: c3.low > c1.high
        if c3_l > c1_h {
            let gap_size = c3_l - c1_h;
            if gap_size >= atr_thresh {
                out_indices[count] = i;
                out_types[count] = 1;
                out_gap_lows[count] = c1_h;
                out_gap_highs[count] = c3_l;
                out_midpoints[count] = (c1_h + c3_l) * 0.5;
                count += 1;
            }
        }
        // Bearish Implied FVG: c3.high < c1.low
        else if c3_h < c1_l {
            let gap_size = c1_l - c3_h;
            if gap_size >= atr_thresh {
                out_indices[count] = i;
                out_types[count] = 2;
                out_gap_lows[count] = c3_h;
                out_gap_highs[count] = c1_l;
                out_midpoints[count] = (c1_l + c3_h) * 0.5;
                count += 1;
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
    fn test_find_fvg_bullish() {
        let highs = [10.0, 15.0, 20.0, 18.0];
        let lows = [8.0, 12.0, 14.0, 13.0];
        let atr = [1.0, 1.0, 1.0, 1.0];
        // c3_l (14.0) > c1_h (10.0), gap = 4.0 >= 0.5 * 1.0
        let res = find_fvg(&highs, &lows, &atr, 0.5).unwrap();
        assert_eq!(res.len(), 1);
        assert_eq!(res[0].fvg_type, 1);

        // Bearish FVG + filled check
        let b_highs = [20.0, 15.0, 10.0, 18.0];
        let b_lows = [18.0, 12.0, 8.0, 9.0];
        let b_res = find_fvg(&b_highs, &b_lows, &atr, 0.5).unwrap();
        assert_eq!(b_res.len(), 1);
        assert_eq!(b_res[0].fvg_type, 2);
        assert_eq!(b_res[0].filled_idx, 3);

        // Bullish filled FVG
        let f_highs = [10.0, 15.0, 20.0, 15.0];
        let f_lows = [8.0, 12.0, 14.0, 10.0];
        let f_res = find_fvg(&f_highs, &f_lows, &atr, 0.5).unwrap();
        assert_eq!(f_res[0].filled_idx, 3);
    }

    #[test]
    fn test_fvg_and_wick_fvg_c_abi_fail_closed() {
        let h = [10.0, 15.0, 20.0, 12.0, 8.0];
        let l = [8.0, 12.0, 14.0, 9.0, 5.0];
        let a = [1.0; 5];
        let mut idx = [0usize; 5];
        let mut typ = [0u8; 5];
        let mut gh = [0.0; 5];
        let mut gl = [0.0; 5];
        let mut fi = [0isize; 5];

        // Wick FVG basic + max_out cap
        let w_res = find_wick_fvg(&h, &l, 0.5, 1).unwrap();
        assert_eq!(w_res.len(), 1);
        let w_bear = find_wick_fvg(&[20.0, 15.0, 10.0], &[18.0, 12.0, 8.0], 0.0, 3).unwrap();
        assert_eq!(w_bear[0].fvg_type, 2);

        // monika_find_fvg_f64 nulls, len=0/<3, negative/NaN/Inf
        assert_eq!(monika_find_fvg_f64(std::ptr::null(), l.as_ptr(), a.as_ptr(), 5, 0.3, idx.as_mut_ptr(), typ.as_mut_ptr(), gh.as_mut_ptr(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
        assert_eq!(monika_find_fvg_f64(h.as_ptr(), std::ptr::null(), a.as_ptr(), 5, 0.3, idx.as_mut_ptr(), typ.as_mut_ptr(), gh.as_mut_ptr(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
        assert_eq!(monika_find_fvg_f64(h.as_ptr(), l.as_ptr(), std::ptr::null(), 5, 0.3, idx.as_mut_ptr(), typ.as_mut_ptr(), gh.as_mut_ptr(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
        assert_eq!(monika_find_fvg_f64(h.as_ptr(), l.as_ptr(), a.as_ptr(), 5, 0.3, std::ptr::null_mut(), typ.as_mut_ptr(), gh.as_mut_ptr(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
        assert_eq!(monika_find_fvg_f64(h.as_ptr(), l.as_ptr(), a.as_ptr(), 5, 0.3, idx.as_mut_ptr(), std::ptr::null_mut(), gh.as_mut_ptr(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
        assert_eq!(monika_find_fvg_f64(h.as_ptr(), l.as_ptr(), a.as_ptr(), 5, 0.3, idx.as_mut_ptr(), typ.as_mut_ptr(), std::ptr::null_mut(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
        assert_eq!(monika_find_fvg_f64(h.as_ptr(), l.as_ptr(), a.as_ptr(), 5, 0.3, idx.as_mut_ptr(), typ.as_mut_ptr(), gh.as_mut_ptr(), std::ptr::null_mut(), fi.as_mut_ptr()), -1);
        assert_eq!(monika_find_fvg_f64(h.as_ptr(), l.as_ptr(), a.as_ptr(), 5, 0.3, idx.as_mut_ptr(), typ.as_mut_ptr(), gh.as_mut_ptr(), gl.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_find_fvg_f64(h.as_ptr(), l.as_ptr(), a.as_ptr(), 0, 0.3, idx.as_mut_ptr(), typ.as_mut_ptr(), gh.as_mut_ptr(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
        assert_eq!(monika_find_fvg_f64(h.as_ptr(), l.as_ptr(), a.as_ptr(), 2, 0.3, idx.as_mut_ptr(), typ.as_mut_ptr(), gh.as_mut_ptr(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
    }

    #[test]
    fn test_monika_find_wick_fvg_c_abi_fail_closed() {
        let h = [10.0, 15.0, 20.0, 12.0, 8.0];
        let l = [8.0, 12.0, 14.0, 9.0, 5.0];
        let a = [1.0; 5];
        let mut idx = [0usize; 5];
        let mut typ = [0u8; 5];
        let mut gh = [0.0; 5];
        let mut gl = [0.0; 5];
        let mut fi = [0isize; 5];
        let mut mid = [0.0; 5];

        // monika_find_wick_fvg_f64 nulls, len=0/<3, max_out=0
        assert_eq!(monika_find_wick_fvg_f64(std::ptr::null(), l.as_ptr(), 5, 0.1, idx.as_mut_ptr(), typ.as_mut_ptr(), gl.as_mut_ptr(), gh.as_mut_ptr(), mid.as_mut_ptr(), 5), -1);
        assert_eq!(monika_find_wick_fvg_f64(h.as_ptr(), std::ptr::null(), 5, 0.1, idx.as_mut_ptr(), typ.as_mut_ptr(), gl.as_mut_ptr(), gh.as_mut_ptr(), mid.as_mut_ptr(), 5), -1);
        assert_eq!(monika_find_wick_fvg_f64(h.as_ptr(), l.as_ptr(), 5, 0.1, std::ptr::null_mut(), typ.as_mut_ptr(), gl.as_mut_ptr(), gh.as_mut_ptr(), mid.as_mut_ptr(), 5), -1);
        assert_eq!(monika_find_wick_fvg_f64(h.as_ptr(), l.as_ptr(), 5, 0.1, idx.as_mut_ptr(), std::ptr::null_mut(), gl.as_mut_ptr(), gh.as_mut_ptr(), mid.as_mut_ptr(), 5), -1);
        assert_eq!(monika_find_wick_fvg_f64(h.as_ptr(), l.as_ptr(), 5, 0.1, idx.as_mut_ptr(), typ.as_mut_ptr(), std::ptr::null_mut(), gh.as_mut_ptr(), mid.as_mut_ptr(), 5), -1);
        assert_eq!(monika_find_wick_fvg_f64(h.as_ptr(), l.as_ptr(), 5, 0.1, idx.as_mut_ptr(), typ.as_mut_ptr(), gl.as_mut_ptr(), std::ptr::null_mut(), mid.as_mut_ptr(), 5), -1);
        assert_eq!(monika_find_wick_fvg_f64(h.as_ptr(), l.as_ptr(), 5, 0.1, idx.as_mut_ptr(), typ.as_mut_ptr(), gl.as_mut_ptr(), gh.as_mut_ptr(), std::ptr::null_mut(), 5), -1);
        assert_eq!(monika_find_wick_fvg_f64(h.as_ptr(), l.as_ptr(), 0, 0.1, idx.as_mut_ptr(), typ.as_mut_ptr(), gl.as_mut_ptr(), gh.as_mut_ptr(), mid.as_mut_ptr(), 5), -1);
        assert_eq!(monika_find_wick_fvg_f64(h.as_ptr(), l.as_ptr(), 5, 0.1, idx.as_mut_ptr(), typ.as_mut_ptr(), gl.as_mut_ptr(), gh.as_mut_ptr(), mid.as_mut_ptr(), 0), -1);

        for bad in [-0.1, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert_eq!(monika_find_fvg_f64(h.as_ptr(), l.as_ptr(), a.as_ptr(), 5, bad, idx.as_mut_ptr(), typ.as_mut_ptr(), gh.as_mut_ptr(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
            assert_eq!(monika_find_wick_fvg_f64(h.as_ptr(), l.as_ptr(), 5, bad, idx.as_mut_ptr(), typ.as_mut_ptr(), gl.as_mut_ptr(), gh.as_mut_ptr(), mid.as_mut_ptr(), 5), -1);
            assert!(find_fvg(&h, &l, &a, bad).is_err());
            assert!(find_wick_fvg(&h, &l, bad, 5).is_err());
        }
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bh = [10.0, bad, 20.0, 12.0, 8.0];
            assert_eq!(monika_find_fvg_f64(bh.as_ptr(), l.as_ptr(), a.as_ptr(), 5, 0.3, idx.as_mut_ptr(), typ.as_mut_ptr(), gh.as_mut_ptr(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
            assert_eq!(monika_find_fvg_f64(h.as_ptr(), bh.as_ptr(), a.as_ptr(), 5, 0.3, idx.as_mut_ptr(), typ.as_mut_ptr(), gh.as_mut_ptr(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
            assert_eq!(monika_find_fvg_f64(h.as_ptr(), l.as_ptr(), bh.as_ptr(), 5, 0.3, idx.as_mut_ptr(), typ.as_mut_ptr(), gh.as_mut_ptr(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
            assert_eq!(monika_find_wick_fvg_f64(bh.as_ptr(), l.as_ptr(), 5, 0.1, idx.as_mut_ptr(), typ.as_mut_ptr(), gl.as_mut_ptr(), gh.as_mut_ptr(), mid.as_mut_ptr(), 5), -1);
            assert_eq!(monika_find_wick_fvg_f64(h.as_ptr(), bh.as_ptr(), 5, 0.1, idx.as_mut_ptr(), typ.as_mut_ptr(), gl.as_mut_ptr(), gh.as_mut_ptr(), mid.as_mut_ptr(), 5), -1);
        }
        assert_eq!(monika_find_fvg_f64(h.as_ptr(), l.as_ptr(), [1.0, -1.0, 1.0, 1.0, 1.0].as_ptr(), 5, 0.3, idx.as_mut_ptr(), typ.as_mut_ptr(), gh.as_mut_ptr(), gl.as_mut_ptr(), fi.as_mut_ptr()), -1);
        assert!(find_fvg(&h[..2], &l[..2], &a[..2], 0.3).is_err());
        assert!(find_wick_fvg(&h[..2], &l[..2], 0.1, 1).is_err());

        // Cover bullish & bearish FVG detection + fill + wick FVG bullish/bearish
        let h_gap = [10.0, 13.0, 15.0, 14.0, 12.0, 11.0, 9.0, 8.0, 10.0];
        let l_gap = [9.0, 11.0, 13.0, 12.0, 10.0, 9.0, 7.0, 6.0, 7.5];
        let a_gap = [0.5; 9];
        let fvgs = find_fvg(&h_gap, &l_gap, &a_gap, 0.1).unwrap();
        assert!(!fvgs.is_empty());
        let wfvgs = find_wick_fvg(&h_gap, &l_gap, 0.1, 10).unwrap();
        assert!(!wfvgs.is_empty());
        // Sub-threshold bullish & bearish gaps skipped in both FVG and wick-FVG kernels
        assert!(find_fvg(&h_gap, &l_gap, &a_gap, 100.0).unwrap().is_empty());
        assert!(find_wick_fvg(&h_gap, &l_gap, 100.0, 10).unwrap().is_empty());
    }
}
