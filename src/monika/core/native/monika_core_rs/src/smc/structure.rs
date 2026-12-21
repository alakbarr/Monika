use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Support / Resistance Zones
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct SrZoneRecord {
    pub price_high: f64,
    pub price_low: f64,
    pub touches: usize,
    pub last_touched: f64,
}

pub fn find_sr_zones(
    prices: &[f64],
    timestamps: &[f64],
    tolerance: f64,
    min_touches: usize,
) -> Result<Vec<SrZoneRecord>> {
    let len = prices.len();
    if len != timestamps.len() || len == 0 {
        return Err(MonikaError::InvalidLength);
    }
    let mut out_price_high = vec![0.0_f64; len];
    let mut out_price_low = vec![0.0_f64; len];
    let mut out_touches = vec![0usize; len];
    let mut out_last_touched = vec![0.0_f64; len];

    let count = monika_find_sr_zones_f64(
        prices.as_ptr(),
        timestamps.as_ptr(),
        len,
        tolerance,
        min_touches,
        out_price_high.as_mut_ptr(),
        out_price_low.as_mut_ptr(),
        out_touches.as_mut_ptr(),
        out_last_touched.as_mut_ptr(),
    );
    if count < 0 {
        return Err(MonikaError::MathError("Find SR zones failed".into()));
    }
    let n = count as usize;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        out.push(SrZoneRecord {
            price_high: out_price_high[i],
            price_low: out_price_low[i],
            touches: out_touches[i],
            last_touched: out_last_touched[i],
        });
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_find_sr_zones_f64(
    prices_ptr: *const f64,
    timestamps_ptr: *const f64,
    len: usize,
    tolerance: f64,
    min_touches: usize,
    out_price_high_ptr: *mut f64,
    out_price_low_ptr: *mut f64,
    out_touches_ptr: *mut usize,
    out_last_touched_ptr: *mut f64,
) -> isize {
    crate::error::ffi_guard(-1, || {
        if prices_ptr.is_null()
        || timestamps_ptr.is_null()
        || out_price_high_ptr.is_null()
        || out_price_low_ptr.is_null()
        || out_touches_ptr.is_null()
        || out_last_touched_ptr.is_null()
        || len == 0
        || !tolerance.is_finite()
        || tolerance < 0.0
    {
        return -1;
    }

    let prices = unsafe { slice::from_raw_parts(prices_ptr, len) };
    let timestamps = unsafe { slice::from_raw_parts(timestamps_ptr, len) };
    if !prices.iter().all(|v| v.is_finite()) || !timestamps.iter().all(|v| v.is_finite()) {
        return -1;
    }

    let out_price_high = unsafe { slice::from_raw_parts_mut(out_price_high_ptr, len) };
    let out_price_low = unsafe { slice::from_raw_parts_mut(out_price_low_ptr, len) };
    let out_touches = unsafe { slice::from_raw_parts_mut(out_touches_ptr, len) };
    let out_last_touched = unsafe { slice::from_raw_parts_mut(out_last_touched_ptr, len) };

    // Pair (price, timestamp) and sort by price ascending
    let mut points: Vec<(f64, f64)> = Vec::with_capacity(len);
    for i in 0..len {
        points.push((prices[i], timestamps[i]));
    }
    points.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));

    let mut used = vec![false; len];
    let mut zone_count = 0usize;

    for i in 0..len {
        if used[i] {
            continue;
        }

        let price_i = points[i].0;
        let ts_i = points[i].1;
        used[i] = true;

        let cluster_p_min = price_i;
        let mut cluster_p_max = price_i;
        let mut cluster_touches = 1usize;
        let mut cluster_last_ts = ts_i;

        for j in (i + 1)..len {
            let price_j = points[j].0;
            let ts_j = points[j].1;

            let denom = if price_i.abs() > 1e-8 { price_i.abs() } else { 1e-8 };
            if (price_j - price_i).abs() / denom <= tolerance {
                used[j] = true;
                cluster_touches += 1;
                if price_j > cluster_p_max { cluster_p_max = price_j; }
                if ts_j > cluster_last_ts { cluster_last_ts = ts_j; }
            } else {
                break;
            }
        }

        if cluster_touches >= min_touches {
            out_price_high[zone_count] = cluster_p_max;
            out_price_low[zone_count] = cluster_p_min;
            out_touches[zone_count] = cluster_touches;
            out_last_touched[zone_count] = cluster_last_ts;
            zone_count += 1;
        }
    }

    zone_count as isize
    })
}

// ============================================================================
// Market Structure Breaks (BOS / CHoCH)
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct StructureBreakRecord {
    pub break_index: usize,
    pub break_type: u8, // 1 = BOS, 2 = CHoCH
    pub direction: u8,  // 1 = bullish, 2 = bearish
    pub price: f64,
}

pub fn detect_structure_breaks(
    closes: &[f64],
    swing_indices: &[usize],
    swing_prices: &[f64],
    swing_types: &[u8],
) -> Result<Vec<StructureBreakRecord>> {
    let len = closes.len();
    let n_swings = swing_indices.len();
    if n_swings != swing_prices.len() || n_swings != swing_types.len() || len == 0 || n_swings == 0 {
        return Err(MonikaError::InvalidLength);
    }
    let mut out_break_indices = vec![0usize; n_swings];
    let mut out_break_types = vec![0u8; n_swings];
    let mut out_directions = vec![0u8; n_swings];
    let mut out_prices = vec![0.0_f64; n_swings];

    let count = monika_detect_structure_breaks_f64(
        closes.as_ptr(),
        len,
        swing_indices.as_ptr(),
        swing_prices.as_ptr(),
        swing_types.as_ptr(),
        n_swings,
        out_break_indices.as_mut_ptr(),
        out_break_types.as_mut_ptr(),
        out_directions.as_mut_ptr(),
        out_prices.as_mut_ptr(),
    );
    if count < 0 {
        return Err(MonikaError::MathError("Detect structure breaks failed".into()));
    }
    let n = count as usize;
    let mut out = Vec::with_capacity(n);
    for i in 0..n {
        out.push(StructureBreakRecord {
            break_index: out_break_indices[i],
            break_type: out_break_types[i],
            direction: out_directions[i],
            price: out_prices[i],
        });
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_detect_structure_breaks_f64(
    closes_ptr: *const f64,
    len: usize,
    swing_indices_ptr: *const usize,
    swing_prices_ptr: *const f64,
    swing_types_ptr: *const u8,
    n_swings: usize,
    out_break_indices_ptr: *mut usize,
    out_break_types_ptr: *mut u8,
    out_directions_ptr: *mut u8,
    out_prices_ptr: *mut f64,
) -> isize {
    crate::error::ffi_guard(-1, || {
        if closes_ptr.is_null()
        || swing_indices_ptr.is_null()
        || swing_prices_ptr.is_null()
        || swing_types_ptr.is_null()
        || out_break_indices_ptr.is_null()
        || out_break_types_ptr.is_null()
        || out_directions_ptr.is_null()
        || out_prices_ptr.is_null()
        || len == 0
        || n_swings == 0
    {
        return -1;
    }

    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let swing_indices = unsafe { slice::from_raw_parts(swing_indices_ptr, n_swings) };
    let swing_prices = unsafe { slice::from_raw_parts(swing_prices_ptr, n_swings) };
    let swing_types = unsafe { slice::from_raw_parts(swing_types_ptr, n_swings) };

    if !closes.iter().all(|v| v.is_finite())
        || !swing_prices.iter().all(|v| v.is_finite())
        || swing_types.iter().any(|&t| t != 1 && t != 2)
    {
        return -1;
    }

    let out_break_indices = unsafe { slice::from_raw_parts_mut(out_break_indices_ptr, n_swings) };
    let out_break_types = unsafe { slice::from_raw_parts_mut(out_break_types_ptr, n_swings) };
    let out_directions = unsafe { slice::from_raw_parts_mut(out_directions_ptr, n_swings) };
    let out_prices = unsafe { slice::from_raw_parts_mut(out_prices_ptr, n_swings) };

    let mut current_trend = 0u8;
    let mut last_high: Option<f64> = None;
    let mut last_high_idx: usize = 0;
    let mut last_low: Option<f64> = None;
    let mut last_low_idx: usize = 0;

    let mut break_count = 0usize;

    for s in 0..n_swings {
        let s_idx = swing_indices[s];
        let Some(end_i) = s_idx.checked_add(1).map(|v| v.min(len)) else {
            return -1;
        };
        let price = swing_prices[s];
        let typ = swing_types[s]; // 1 = high, 2 = low

        if typ == 1 {
            if let Some(lh) = last_high {
                if price > lh {
                    let start_i = last_high_idx;
                    let mut break_idx: Option<usize> = None;

                    for c in start_i..end_i {
                        if closes[c] > lh {
                            break_idx = Some(c);
                            break;
                        }
                    }

                    if let Some(b_idx) = break_idx {
                        let b_type = if current_trend == 2 { 2u8 } else { 1u8 }; // 2 = CHoCH, 1 = BOS
                        out_break_indices[break_count] = b_idx;
                        out_break_types[break_count] = b_type;
                        out_directions[break_count] = 1; // 1 = bullish
                        out_prices[break_count] = lh;
                        break_count += 1;
                        current_trend = 1;
                    }
                } else if price < lh {
                    current_trend = 2;
                }
            }
            last_high = Some(price);
            last_high_idx = s_idx;
        } else {
            if let Some(ll) = last_low {
                if price < ll {
                    let start_i = last_low_idx;
                    let mut break_idx: Option<usize> = None;

                    for c in start_i..end_i {
                        if closes[c] < ll {
                            break_idx = Some(c);
                            break;
                        }
                    }

                    if let Some(b_idx) = break_idx {
                        let b_type = if current_trend == 1 { 2u8 } else { 1u8 }; // 2 = CHoCH, 1 = BOS
                        out_break_indices[break_count] = b_idx;
                        out_break_types[break_count] = b_type;
                        out_directions[break_count] = 2; // 2 = bearish
                        out_prices[break_count] = ll;
                        break_count += 1;
                        current_trend = 2;
                    }
                } else if price > ll {
                    current_trend = 1;
                }
            }
            last_low = Some(price);
            last_low_idx = s_idx;
        }
    }

    break_count as isize
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_sr_zones_clustering() {
        let prices = [100.0, 100.2, 100.1, 150.0, 150.1];
        let timestamps = [1.0, 2.0, 3.0, 4.0, 5.0];
        let res = find_sr_zones(&prices, &timestamps, 0.01, 2).unwrap();
        assert_eq!(res.len(), 2);
    }

    #[test]
    fn test_structure_breaks_and_sr_c_abi_fail_closed() {
        // Exercise BOS + CHoCH in both bullish and bearish directions
        let closes = [100.0, 102.0, 99.0, 105.0, 95.0, 100.0, 106.0];
        let s_idx = [1usize, 2, 3, 4, 5, 6];
        let s_p = [102.0, 99.0, 105.0, 95.0, 100.0, 106.0];
        let s_t = [1u8, 2, 1, 2, 1, 1];
        let breaks = detect_structure_breaks(&closes, &s_idx, &s_p, &s_t).unwrap();
        assert!(breaks.iter().any(|b| b.direction == 1 && b.break_type == 1)); // bullish BOS
        assert!(breaks.iter().any(|b| b.direction == 2 && b.break_type == 2)); // bearish CHoCH
        assert!(breaks.iter().any(|b| b.direction == 1 && b.break_type == 2)); // bullish CHoCH

        // Bearish BOS + higher-low trend switch
        let closes2 = [100.0, 105.0, 102.0, 95.0, 98.0];
        let b2 = detect_structure_breaks(&closes2, &[1, 2, 3, 4], &[105.0, 102.0, 95.0, 98.0], &[1, 2, 2, 2]).unwrap();
        assert!(b2.iter().any(|b| b.direction == 2 && b.break_type == 1));

        // C-ABI fail closed for monika_find_sr_zones_f64
        let prices = [100.0, 100.1];
        let ts = [1.0, 2.0];
        let mut ph = [0.0; 2];
        let mut pl = [0.0; 2];
        let mut touches = [0usize; 2];
        let mut last = [0.0; 2];
        assert_eq!(monika_find_sr_zones_f64(std::ptr::null(), ts.as_ptr(), 2, 0.01, 2, ph.as_mut_ptr(), pl.as_mut_ptr(), touches.as_mut_ptr(), last.as_mut_ptr()), -1);
        assert_eq!(monika_find_sr_zones_f64(prices.as_ptr(), std::ptr::null(), 2, 0.01, 2, ph.as_mut_ptr(), pl.as_mut_ptr(), touches.as_mut_ptr(), last.as_mut_ptr()), -1);
        assert_eq!(monika_find_sr_zones_f64(prices.as_ptr(), ts.as_ptr(), 2, 0.01, 2, std::ptr::null_mut(), pl.as_mut_ptr(), touches.as_mut_ptr(), last.as_mut_ptr()), -1);
        assert_eq!(monika_find_sr_zones_f64(prices.as_ptr(), ts.as_ptr(), 2, 0.01, 2, ph.as_mut_ptr(), std::ptr::null_mut(), touches.as_mut_ptr(), last.as_mut_ptr()), -1);
        assert_eq!(monika_find_sr_zones_f64(prices.as_ptr(), ts.as_ptr(), 2, 0.01, 2, ph.as_mut_ptr(), pl.as_mut_ptr(), std::ptr::null_mut(), last.as_mut_ptr()), -1);
        assert_eq!(monika_find_sr_zones_f64(prices.as_ptr(), ts.as_ptr(), 2, 0.01, 2, ph.as_mut_ptr(), pl.as_mut_ptr(), touches.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_find_sr_zones_f64(prices.as_ptr(), ts.as_ptr(), 0, 0.01, 2, ph.as_mut_ptr(), pl.as_mut_ptr(), touches.as_mut_ptr(), last.as_mut_ptr()), -1);
        for bad in [-0.01, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert_eq!(monika_find_sr_zones_f64(prices.as_ptr(), ts.as_ptr(), 2, bad, 2, ph.as_mut_ptr(), pl.as_mut_ptr(), touches.as_mut_ptr(), last.as_mut_ptr()), -1);
        }
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert_eq!(monika_find_sr_zones_f64([100.0, bad].as_ptr(), ts.as_ptr(), 2, 0.01, 2, ph.as_mut_ptr(), pl.as_mut_ptr(), touches.as_mut_ptr(), last.as_mut_ptr()), -1);
            assert_eq!(monika_find_sr_zones_f64(prices.as_ptr(), [1.0, bad].as_ptr(), 2, 0.01, 2, ph.as_mut_ptr(), pl.as_mut_ptr(), touches.as_mut_ptr(), last.as_mut_ptr()), -1);
        }
        assert!(find_sr_zones(&[], &[], 0.01, 2).is_err());
        assert!(find_sr_zones(&prices, &ts, -0.1, 2).is_err());
    }

    #[test]
    fn test_monika_detect_structure_breaks_c_abi_fail_closed() {
        let closes = [100.0, 102.0, 99.0, 105.0, 95.0, 100.0, 106.0];
        let s_idx = [1usize, 2, 3, 4, 5, 6];
        let s_p = [102.0, 99.0, 105.0, 95.0, 100.0, 106.0];
        let s_t = [1u8, 2, 1, 2, 1, 1];

        let mut bi = [0usize; 8];
        let mut bt = [0u8; 8];
        let mut bd = [0u8; 8];
        let mut bp = [0.0; 8];
        assert_eq!(monika_detect_structure_breaks_f64(std::ptr::null(), 7, s_idx.as_ptr(), s_p.as_ptr(), s_t.as_ptr(), 6, bi.as_mut_ptr(), bt.as_mut_ptr(), bd.as_mut_ptr(), bp.as_mut_ptr()), -1);
        assert_eq!(monika_detect_structure_breaks_f64(closes.as_ptr(), 7, std::ptr::null(), s_p.as_ptr(), s_t.as_ptr(), 6, bi.as_mut_ptr(), bt.as_mut_ptr(), bd.as_mut_ptr(), bp.as_mut_ptr()), -1);
        assert_eq!(monika_detect_structure_breaks_f64(closes.as_ptr(), 7, s_idx.as_ptr(), std::ptr::null(), s_t.as_ptr(), 6, bi.as_mut_ptr(), bt.as_mut_ptr(), bd.as_mut_ptr(), bp.as_mut_ptr()), -1);
        assert_eq!(monika_detect_structure_breaks_f64(closes.as_ptr(), 7, s_idx.as_ptr(), s_p.as_ptr(), std::ptr::null(), 6, bi.as_mut_ptr(), bt.as_mut_ptr(), bd.as_mut_ptr(), bp.as_mut_ptr()), -1);
        assert_eq!(monika_detect_structure_breaks_f64(closes.as_ptr(), 7, s_idx.as_ptr(), s_p.as_ptr(), s_t.as_ptr(), 6, std::ptr::null_mut(), bt.as_mut_ptr(), bd.as_mut_ptr(), bp.as_mut_ptr()), -1);
        assert_eq!(monika_detect_structure_breaks_f64(closes.as_ptr(), 7, s_idx.as_ptr(), s_p.as_ptr(), s_t.as_ptr(), 6, bi.as_mut_ptr(), std::ptr::null_mut(), bd.as_mut_ptr(), bp.as_mut_ptr()), -1);
        assert_eq!(monika_detect_structure_breaks_f64(closes.as_ptr(), 7, s_idx.as_ptr(), s_p.as_ptr(), s_t.as_ptr(), 6, bi.as_mut_ptr(), bt.as_mut_ptr(), std::ptr::null_mut(), bp.as_mut_ptr()), -1);
        assert_eq!(monika_detect_structure_breaks_f64(closes.as_ptr(), 7, s_idx.as_ptr(), s_p.as_ptr(), s_t.as_ptr(), 6, bi.as_mut_ptr(), bt.as_mut_ptr(), bd.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_detect_structure_breaks_f64(closes.as_ptr(), 0, s_idx.as_ptr(), s_p.as_ptr(), s_t.as_ptr(), 6, bi.as_mut_ptr(), bt.as_mut_ptr(), bd.as_mut_ptr(), bp.as_mut_ptr()), -1);
        assert_eq!(monika_detect_structure_breaks_f64(closes.as_ptr(), 7, s_idx.as_ptr(), s_p.as_ptr(), s_t.as_ptr(), 0, bi.as_mut_ptr(), bt.as_mut_ptr(), bd.as_mut_ptr(), bp.as_mut_ptr()), -1);
        assert_eq!(monika_detect_structure_breaks_f64(closes.as_ptr(), 7, [usize::MAX, 1].as_ptr(), [10.0, 11.0].as_ptr(), [1, 1].as_ptr(), 2, bi.as_mut_ptr(), bt.as_mut_ptr(), bd.as_mut_ptr(), bp.as_mut_ptr()), -1);
        assert_eq!(monika_detect_structure_breaks_f64(closes.as_ptr(), 7, [0, 1].as_ptr(), [10.0, 11.0].as_ptr(), [9, 1].as_ptr(), 2, bi.as_mut_ptr(), bt.as_mut_ptr(), bd.as_mut_ptr(), bp.as_mut_ptr()), -1);
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let mut bc = closes;
            bc[0] = bad;
            assert_eq!(monika_detect_structure_breaks_f64(bc.as_ptr(), 7, s_idx.as_ptr(), s_p.as_ptr(), s_t.as_ptr(), 6, bi.as_mut_ptr(), bt.as_mut_ptr(), bd.as_mut_ptr(), bp.as_mut_ptr()), -1);
            let mut bsp = s_p;
            bsp[0] = bad;
            assert_eq!(monika_detect_structure_breaks_f64(closes.as_ptr(), 7, s_idx.as_ptr(), bsp.as_ptr(), s_t.as_ptr(), 6, bi.as_mut_ptr(), bt.as_mut_ptr(), bd.as_mut_ptr(), bp.as_mut_ptr()), -1);
        }
        assert!(detect_structure_breaks(&[], &s_idx, &s_p, &s_t).is_err());
        assert!(detect_structure_breaks(&closes, &[usize::MAX], &[10.0], &[1]).is_err());

        // Cover SR zone clustering (overlapping/used skip + min_touches met) and BOS/CHoCH trend flips
        let sr_p = [100.0, 100.1, 100.05, 110.0, 110.05];
        let sr_t = [1.0, 2.0, 3.0, 4.0, 5.0];
        let zones = find_sr_zones(&sr_p, &sr_t, 0.01, 2).unwrap();
        assert_eq!(zones.len(), 2);

        let cs = [100.0, 102.0, 99.0, 105.0, 101.0, 94.0, 96.0, 107.0, 100.0, 90.0];
        let si = [1usize, 2, 3, 5, 7, 9];
        let sp = [102.0, 99.0, 105.0, 94.0, 107.0, 90.0];
        let st = [1u8, 2, 1, 2, 1, 2];
        let sbs = detect_structure_breaks(&cs, &si, &sp, &st).unwrap();
        assert!(!sbs.is_empty());

        // Equal highs / lows (price == lh, price == ll) and zero-price SR cluster denominator fallback
        let z_zones = find_sr_zones(&[0.0, 0.0, 100.0, 100.5, 99.5, 100.0], &[1.0, 2.0, 3.0, 4.0, 5.0, 6.0], 0.02, 1).unwrap();
        assert!(!z_zones.is_empty());
        let eq_c = [100.0, 102.0, 98.0, 102.0, 98.0, 100.0, 100.0];
        let _ = detect_structure_breaks(&eq_c, &[1, 2, 3, 4, 5, 6], &[102.0, 98.0, 102.0, 98.0, 101.0, 99.0], &[1, 2, 1, 2, 1, 2]).unwrap();
        // High swing strictly below last_high sets trend=2; low swing strictly above last_low sets trend=1
        let _ = detect_structure_breaks(&[100.0; 5], &[1, 2, 3, 4], &[105.0, 95.0, 102.0, 97.0], &[1, 2, 1, 2]).unwrap();
        // Used-node skip in SR clustering + lower cluster price_j + isolated zone below min_touches
        let sr2 = find_sr_zones(&[100.5, 102.0, 100.0, 200.0], &[1.0, 2.0, 3.0, 4.0], 0.01, 2).unwrap();
        assert_eq!(sr2.len(), 1);
        // Wick-only higher high and lower low with no close break (break_idx == None)
        let _ = detect_structure_breaks(&[100.0; 6], &[1, 2, 3, 4, 5], &[102.0, 98.0, 105.0, 95.0, 103.0], &[1, 2, 1, 2, 1]).unwrap();
    }
}
