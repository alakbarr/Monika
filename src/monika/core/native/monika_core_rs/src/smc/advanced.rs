use crate::error::ffi_guard_i32;
use crate::ffi_check::{ranges_disjoint, valid_ptr_len};

#[no_mangle]
pub extern "C" fn monika_detect_equal_levels_f64(
    prices_ptr: *const f64,
    tols_ptr: *const f64,
    n: usize,
    min_touches: usize,
    out_group_id_per_item_ptr: *mut i32,
    out_avg_prices_ptr: *mut f64,
    out_last_tols_ptr: *mut f64,
    out_counts_ptr: *mut u32,
    out_cap: usize,
    out_n_groups_ptr: *mut usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if min_touches < 2
            || !valid_ptr_len(prices_ptr, n)
            || !valid_ptr_len(tols_ptr, n)
            || !valid_ptr_len(out_group_id_per_item_ptr, n)
            || !valid_ptr_len(out_avg_prices_ptr, out_cap)
            || !valid_ptr_len(out_last_tols_ptr, out_cap)
            || !valid_ptr_len(out_counts_ptr, out_cap)
            || !valid_ptr_len(out_n_groups_ptr, 1)
            || !ranges_disjoint(prices_ptr, n, out_avg_prices_ptr, out_cap)
            || !ranges_disjoint(tols_ptr, n, out_last_tols_ptr, out_cap)
        {
            return -1;
        }
        if n == 0 {
            unsafe { *out_n_groups_ptr = 0 };
            return 0;
        }
        let prices = unsafe { std::slice::from_raw_parts(prices_ptr, n) };
        let tols = unsafe { std::slice::from_raw_parts(tols_ptr, n) };
        let mut used = vec![false; n];
        let mut group_ids = vec![-1i32; n];
        let mut avg_prices = Vec::new();
        let mut last_tols = Vec::new();
        let mut counts = Vec::new();
        let mut members = Vec::new();

        for i in 0..n {
            if used[i] {
                continue;
            }
            used[i] = true;
            members.clear();
            let pi = prices[i];
            for j in (i + 1)..n {
                if !used[j] && (pi - prices[j]).abs() <= tols[j] {
                    used[j] = true;
                    members.push(j);
                }
            }
            if !members.is_empty() && (members.len() + 1) >= min_touches {
                let gid = avg_prices.len() as i32;
                let mut sum = pi;
                group_ids[i] = gid;
                for &m in &members {
                    sum += prices[m];
                    group_ids[m] = gid;
                }
                let cnt = members.len() + 1;
                avg_prices.push(sum / (cnt as f64));
                last_tols.push(tols[members[members.len() - 1]]);
                counts.push(cnt as u32);
            }
        }

        let n_groups = avg_prices.len();
        unsafe { *out_n_groups_ptr = n_groups };
        if n_groups > out_cap {
            return -2;
        }
        let out_gids = unsafe { std::slice::from_raw_parts_mut(out_group_id_per_item_ptr, n) };
        out_gids.copy_from_slice(&group_ids);
        if n_groups > 0 {
            unsafe {
                std::slice::from_raw_parts_mut(out_avg_prices_ptr, n_groups)
                    .copy_from_slice(&avg_prices);
                std::slice::from_raw_parts_mut(out_last_tols_ptr, n_groups)
                    .copy_from_slice(&last_tols);
                std::slice::from_raw_parts_mut(out_counts_ptr, n_groups).copy_from_slice(&counts);
            }
        }
        0
    })
}

/// Exact parity with order_blocks.py:178-305 (distinguishes BREAKER_BLOCK vs MITIGATION_BLOCK).
#[no_mangle]
pub extern "C" fn monika_detect_breaker_blocks_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    bar_ts_ns_ptr: *const i64,
    n_bars: usize,
    low_swing_ts_ns_ptr: *const i64,
    low_swing_prices_ptr: *const f64,
    n_low_swings: usize,
    high_swing_ts_ns_ptr: *const i64,
    high_swing_prices_ptr: *const f64,
    n_high_swings: usize,
    ob_start_pos_ptr: *const usize,
    ob_dirs_ptr: *const u8,
    ob_highs_ptr: *const f64,
    ob_lows_ptr: *const f64,
    n_obs: usize,
    out_ob_idx_ptr: *mut usize,
    out_break_bar_ptr: *mut usize,
    out_new_dir_ptr: *mut u8,
    out_retested_ptr: *mut u8,
    out_swept_ptr: *mut u8,
    out_cap: usize,
    out_count_ptr: *mut usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if !valid_ptr_len(highs_ptr, n_bars)
            || !valid_ptr_len(lows_ptr, n_bars)
            || !valid_ptr_len(closes_ptr, n_bars)
            || !valid_ptr_len(bar_ts_ns_ptr, n_bars)
            || !valid_ptr_len(low_swing_ts_ns_ptr, n_low_swings)
            || !valid_ptr_len(low_swing_prices_ptr, n_low_swings)
            || !valid_ptr_len(high_swing_ts_ns_ptr, n_high_swings)
            || !valid_ptr_len(high_swing_prices_ptr, n_high_swings)
            || !valid_ptr_len(ob_start_pos_ptr, n_obs)
            || !valid_ptr_len(ob_dirs_ptr, n_obs)
            || !valid_ptr_len(ob_highs_ptr, n_obs)
            || !valid_ptr_len(ob_lows_ptr, n_obs)
            || !valid_ptr_len(out_ob_idx_ptr, out_cap)
            || !valid_ptr_len(out_break_bar_ptr, out_cap)
            || !valid_ptr_len(out_new_dir_ptr, out_cap)
            || !valid_ptr_len(out_retested_ptr, out_cap)
            || !valid_ptr_len(out_swept_ptr, out_cap)
            || !valid_ptr_len(out_count_ptr, 1)
        {
            return -1;
        }
        if n_bars == 0 || n_obs == 0 {
            unsafe { *out_count_ptr = 0 };
            return 0;
        }
        let highs = unsafe { std::slice::from_raw_parts(highs_ptr, n_bars) };
        let lows = unsafe { std::slice::from_raw_parts(lows_ptr, n_bars) };
        let closes = unsafe { std::slice::from_raw_parts(closes_ptr, n_bars) };
        let bar_ts = unsafe { std::slice::from_raw_parts(bar_ts_ns_ptr, n_bars) };
        let low_s_ts = if n_low_swings == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(low_swing_ts_ns_ptr, n_low_swings) }
        };
        let low_s_pr = if n_low_swings == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(low_swing_prices_ptr, n_low_swings) }
        };
        let high_s_ts = if n_high_swings == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(high_swing_ts_ns_ptr, n_high_swings) }
        };
        let high_s_pr = if n_high_swings == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(high_swing_prices_ptr, n_high_swings) }
        };
        let ob_start = unsafe { std::slice::from_raw_parts(ob_start_pos_ptr, n_obs) };
        let ob_dirs = unsafe { std::slice::from_raw_parts(ob_dirs_ptr, n_obs) };
        let ob_highs = unsafe { std::slice::from_raw_parts(ob_highs_ptr, n_obs) };
        let ob_lows = unsafe { std::slice::from_raw_parts(ob_lows_ptr, n_obs) };

        let last_close = closes[n_bars - 1];
        let tail_start = n_bars.saturating_sub(5);
        let mut highs_tail5_max = f64::NEG_INFINITY;
        let mut lows_tail5_min = f64::INFINITY;
        for i in tail_start..n_bars {
            if highs[i] > highs_tail5_max {
                highs_tail5_max = highs[i];
            }
            if lows[i] < lows_tail5_min {
                lows_tail5_min = lows[i];
            }
        }

        let mut res_ob = Vec::new();
        let mut res_bar = Vec::new();
        let mut res_dir = Vec::new();
        let mut res_ret = Vec::new();
        let mut res_swp = Vec::new();

        for i in 0..n_obs {
            let p_low = ob_lows[i];
            let p_high = ob_highs[i];
            if p_low == 0.0 || p_high == 0.0 {
                continue;
            }
            let sp = ob_start[i];
            if sp >= n_bars {
                continue;
            }
            let dir = ob_dirs[i];
            if dir != 1 && dir != 2 {
                continue;
            }
            let is_bull = dir == 1;
            let mut break_idx = usize::MAX;
            for (b, &cb) in closes.iter().enumerate().skip(sp) {
                if (is_bull && cb < p_low) || (!is_bull && cb > p_high) {
                    break_idx = b;
                    break;
                }
            }
            if break_idx == usize::MAX {
                continue;
            }
            let retested = if is_bull {
                highs_tail5_max >= p_low && last_close <= p_high
            } else {
                lows_tail5_min <= p_high && last_close >= p_low
            };
            let broken_ts = bar_ts[break_idx];
            let (s_ts, s_pr) = if is_bull {
                (low_s_ts, low_s_pr)
            } else {
                (high_s_ts, high_s_pr)
            };
            let mut prev_p = f64::NAN;
            let mut last_p = f64::NAN;
            let mut cnt = 0usize;
            for k in 0..s_ts.len() {
                if s_ts[k] == i64::MIN || broken_ts == i64::MIN || s_ts[k] <= broken_ts {
                    prev_p = last_p;
                    last_p = s_pr[k];
                    cnt += 1;
                }
            }
            let swept = if cnt >= 2 {
                if is_bull {
                    last_p < prev_p
                } else {
                    last_p > prev_p
                }
            } else {
                false
            };

            res_ob.push(i);
            res_bar.push(break_idx);
            res_dir.push(if is_bull { 2u8 } else { 1u8 });
            res_ret.push(if retested { 1u8 } else { 0u8 });
            res_swp.push(if swept { 1u8 } else { 0u8 });
        }

        let cnt = res_ob.len();
        unsafe { *out_count_ptr = cnt };
        if cnt > out_cap {
            return -2;
        }
        if cnt > 0 {
            unsafe {
                std::slice::from_raw_parts_mut(out_ob_idx_ptr, cnt).copy_from_slice(&res_ob);
                std::slice::from_raw_parts_mut(out_break_bar_ptr, cnt).copy_from_slice(&res_bar);
                std::slice::from_raw_parts_mut(out_new_dir_ptr, cnt).copy_from_slice(&res_dir);
                std::slice::from_raw_parts_mut(out_retested_ptr, cnt).copy_from_slice(&res_ret);
                std::slice::from_raw_parts_mut(out_swept_ptr, cnt).copy_from_slice(&res_swp);
            }
        }
        0
    })
}

/// Unified O((N + M) log N) SMC active-mask rasterizer for FVG, OB, BOS, and ChoCH:
/// - Interval mode (`fixed_pulse_bars == 0`): active on `[s_idx, e_idx)`, `end_ts_ns == i64::MAX` => open-ended.
/// - Pulse mode (`fixed_pulse_bars > 0`): active on `[s_idx + start_bar_lag, min(n_bars, s_idx + start_bar_lag + fixed_pulse_bars))`.
#[no_mangle]
pub extern "C" fn monika_smc_rasterize_active_masks_i64(
    bar_ts_ns_ptr: *const i64,
    n_bars: usize,
    start_ts_ns_ptr: *const i64,
    end_ts_ns_ptr: *const i64,
    dirs_ptr: *const u8,
    n_zones: usize,
    start_bar_lag: usize,
    fixed_pulse_bars: usize,
    out_bull_ptr: *mut f64,
    out_bear_ptr: *mut f64,
    out_cap: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        let need_ends = fixed_pulse_bars == 0;
        if out_cap < n_bars
            || !valid_ptr_len(bar_ts_ns_ptr, n_bars)
            || !valid_ptr_len(start_ts_ns_ptr, n_zones)
            || (need_ends && !valid_ptr_len(end_ts_ns_ptr, n_zones))
            || !valid_ptr_len(dirs_ptr, n_zones)
            || !valid_ptr_len(out_bull_ptr, out_cap)
            || !valid_ptr_len(out_bear_ptr, out_cap)
            || !ranges_disjoint(out_bull_ptr, out_cap, out_bear_ptr, out_cap)
        {
            return -1;
        }
        if n_bars == 0 {
            return 0;
        }
        let bar_ts = unsafe { std::slice::from_raw_parts(bar_ts_ns_ptr, n_bars) };
        let out_bull = unsafe { std::slice::from_raw_parts_mut(out_bull_ptr, n_bars) };
        let out_bear = unsafe { std::slice::from_raw_parts_mut(out_bear_ptr, n_bars) };
        out_bull.fill(0.0);
        out_bear.fill(0.0);
        if n_zones == 0 {
            return 0;
        }
        let starts = unsafe { std::slice::from_raw_parts(start_ts_ns_ptr, n_zones) };
        let ends = if need_ends {
            Some(unsafe { std::slice::from_raw_parts(end_ts_ns_ptr, n_zones) })
        } else {
            None
        };
        let dirs = unsafe { std::slice::from_raw_parts(dirs_ptr, n_zones) };

        let mut diff_bull = vec![0i64; n_bars + 1];
        let mut diff_bear = vec![0i64; n_bars + 1];

        for z in 0..n_zones {
            let st = starts[z];
            let base_idx = bar_ts.partition_point(|&t| t < st);
            let (i_start, i_end) = if let Some(en_arr) = ends {
                if base_idx >= n_bars {
                    continue;
                }
                let en = en_arr[z];
                let ie = if en == i64::MAX || en == i64::MIN {
                    n_bars
                } else {
                    bar_ts.partition_point(|&t| t < en)
                };
                (base_idx, ie)
            } else {
                let s = base_idx.saturating_add(start_bar_lag);
                if s >= n_bars {
                    continue;
                }
                let e = s.saturating_add(fixed_pulse_bars).min(n_bars);
                (s, e)
            };
            if i_end <= i_start {
                continue;
            }
            if dirs[z] == 1 {
                diff_bull[i_start] += 1;
                diff_bull[i_end] -= 1;
            } else if dirs[z] == 2 {
                diff_bear[i_start] += 1;
                diff_bear[i_end] -= 1;
            }
        }

        let mut acc_bull = 0i64;
        let mut acc_bear = 0i64;
        for i in 0..n_bars {
            acc_bull += diff_bull[i];
            acc_bear += diff_bear[i];
            if acc_bull > 0 {
                out_bull[i] = 1.0;
            }
            if acc_bear > 0 {
                out_bear[i] = 1.0;
            }
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_equal_levels_breaker_and_rasterizer() {
        let prices = [100.0, 100.01, 105.0, 100.02, 105.01];
        let tols = [0.05; 5];
        let mut gids = [0i32; 5];
        let mut avgs = [0.0; 5];
        let mut ltols = [0.0; 5];
        let mut cnts = [0u32; 5];
        let mut ng = 0usize;
        assert_eq!(
            monika_detect_equal_levels_f64(
                prices.as_ptr(), tols.as_ptr(), 5, 2,
                gids.as_mut_ptr(), avgs.as_mut_ptr(), ltols.as_mut_ptr(), cnts.as_mut_ptr(),
                1, &mut ng
            ),
            -2
        );
        assert_eq!(ng, 2);
        assert_eq!(
            monika_detect_equal_levels_f64(
                prices.as_ptr(), tols.as_ptr(), 5, 2,
                gids.as_mut_ptr(), avgs.as_mut_ptr(), ltols.as_mut_ptr(), cnts.as_mut_ptr(),
                5, &mut ng
            ),
            0
        );
        assert_eq!(cnts[0], 3);
        assert_eq!(cnts[1], 2);

        // Breaker block
        let highs = [102.0, 101.0, 100.0, 99.0, 100.5, 99.5];
        let lows = [100.0, 99.0, 98.0, 97.0, 98.5, 98.0];
        let closes = [101.0, 100.0, 98.5, 97.5, 99.0, 98.8];
        let bts = [10i64, 20, 30, 40, 50, 60];
        let ls_ts = [15i64, 25];
        let ls_pr = [99.0, 97.0];
        let (mut oi, mut bb, mut nd, mut rt, mut sw, mut cnt) = ([0; 2], [0; 2], [0; 2], [0; 2], [0; 2], 0);
        assert_eq!(
            monika_detect_breaker_blocks_f64(
                highs.as_ptr(), lows.as_ptr(), closes.as_ptr(), bts.as_ptr(), 6,
                ls_ts.as_ptr(), ls_pr.as_ptr(), 2,
                core::ptr::null(), core::ptr::null(), 0,
                [1usize].as_ptr(), [1u8].as_ptr(), [101.0].as_ptr(), [99.0].as_ptr(), 1,
                oi.as_mut_ptr(), bb.as_mut_ptr(), nd.as_mut_ptr(), rt.as_mut_ptr(), sw.as_mut_ptr(),
                2, &mut cnt
            ),
            0
        );
        assert_eq!(cnt, 1);
        assert_eq!(nd[0], 2);
        assert_eq!(sw[0], 1);

        // Rasterizer: interval mode + pulse mode
        let mut bull = [0.0; 10];
        let mut bear = [0.0; 10];
        let ts: Vec<i64> = (0..10).map(|i| i * 10).collect();
        assert_eq!(
            monika_smc_rasterize_active_masks_i64(
                ts.as_ptr(), 10,
                [10i64, 30].as_ptr(), [40i64, i64::MAX].as_ptr(), [1u8, 2].as_ptr(), 2,
                0, 0, bull.as_mut_ptr(), bear.as_mut_ptr(), 10
            ),
            0
        );
        assert_eq!(bull[1], 1.0);
        assert_eq!(bull[4], 0.0);
        assert_eq!(bear[9], 1.0);

        assert_eq!(
            monika_smc_rasterize_active_masks_i64(
                ts.as_ptr(), 10,
                [10i64].as_ptr(), core::ptr::null(), [1u8].as_ptr(), 1,
                5, 3, bull.as_mut_ptr(), bear.as_mut_ptr(), 10
            ),
            0
        );
        assert_eq!(bull[5], 0.0);
        assert_eq!(bull[6], 1.0);
        assert_eq!(bull[8], 1.0);
        assert_eq!(bull[9], 0.0);
    }

    #[test]
    fn test_smc_advanced_edge_and_fail_closed_branches() {
        // Equal levels: invalid ptr/min_touches, n=0
        let mut gids = [0i32; 2];
        let mut avgs = [0.0; 2];
        let mut ltols = [0.0; 2];
        let mut cnts = [0u32; 2];
        let mut ng = 0usize;
        assert_eq!(
            monika_detect_equal_levels_f64(core::ptr::null(), core::ptr::null(), 1, 2, gids.as_mut_ptr(), avgs.as_mut_ptr(), ltols.as_mut_ptr(), cnts.as_mut_ptr(), 2, &mut ng),
            -1
        );
        assert_eq!(
            monika_detect_equal_levels_f64(core::ptr::null(), core::ptr::null(), 0, 2, core::ptr::null_mut(), core::ptr::null_mut(), core::ptr::null_mut(), core::ptr::null_mut(), 0, &mut ng),
            0
        );
        assert_eq!(ng, 0);

        // Equal levels: single-item group skipped when min_touches=2, plus trailing valid group flush
        let prices = [100.0, 200.0, 200.01];
        let tols = [0.05, 0.05, 0.05];
        assert_eq!(
            monika_detect_equal_levels_f64(prices.as_ptr(), tols.as_ptr(), 3, 2, gids.as_mut_ptr(), avgs.as_mut_ptr(), ltols.as_mut_ptr(), cnts.as_mut_ptr(), 2, &mut ng),
            0
        );
        assert_eq!(ng, 1);
        assert_eq!(
            monika_detect_equal_levels_f64(prices.as_ptr(), tols.as_ptr(), 3, 10, gids.as_mut_ptr(), avgs.as_mut_ptr(), ltols.as_mut_ptr(), cnts.as_mut_ptr(), 2, &mut ng),
            0
        );
        assert_eq!(ng, 0);

        // Breaker block: fail-closed + n_bars=0 + n_obs=0 + bearish OB + invalid OBs + capacity -2
        let (mut oi, mut bb, mut nd, mut rt, mut sw, mut cnt) = ([0; 2], [0; 2], [0; 2], [0; 2], [0; 2], 0);
        assert_eq!(
            monika_detect_breaker_blocks_f64(
                core::ptr::null(), core::ptr::null(), core::ptr::null(), core::ptr::null(), 0,
                core::ptr::null(), core::ptr::null(), 0, core::ptr::null(), core::ptr::null(), 0,
                core::ptr::null(), core::ptr::null(), core::ptr::null(), core::ptr::null(), 0,
                oi.as_mut_ptr(), bb.as_mut_ptr(), nd.as_mut_ptr(), rt.as_mut_ptr(), sw.as_mut_ptr(), 2, &mut cnt
            ),
            0
        );
        assert_eq!(cnt, 0);
        assert_eq!(
            monika_detect_breaker_blocks_f64(
                core::ptr::null(), core::ptr::null(), core::ptr::null(), core::ptr::null(), 2,
                core::ptr::null(), core::ptr::null(), 0, core::ptr::null(), core::ptr::null(), 0,
                core::ptr::null(), core::ptr::null(), core::ptr::null(), core::ptr::null(), 1,
                oi.as_mut_ptr(), bb.as_mut_ptr(), nd.as_mut_ptr(), rt.as_mut_ptr(), sw.as_mut_ptr(), 2, &mut cnt
            ),
            -1
        );

        let highs = [100.0, 101.0, 102.0, 104.0, 103.5, 101.5];
        let lows = [98.0, 99.0, 100.0, 101.0, 100.5, 100.0];
        let closes = [99.0, 100.0, 101.0, 103.5, 102.0, 101.2];
        let bts = [10i64, 20, 30, 40, 50, 60];
        let hs_ts = [15i64, 25];
        let hs_pr = [101.0, 103.0];
        // Include: zero-price OB, out-of-range OB start, bad dir=9, unbroken bull OB, valid bearish OB broken upward
        let ob_start = [1usize, 99, 1, 0, 1];
        let ob_dir = [1u8, 1, 9, 1, 2];
        let ob_hi = [0.0, 101.0, 101.0, 200.0, 102.0];
        let ob_lo = [0.0, 99.0, 99.0, 190.0, 100.0];
        // Note: OB[3] (bull, low=190) is also broken because closes[0..6] <= 103.5 < 190, so cnt == 2.
        assert_eq!(
            monika_detect_breaker_blocks_f64(
                highs.as_ptr(), lows.as_ptr(), closes.as_ptr(), bts.as_ptr(), 6,
                core::ptr::null(), core::ptr::null(), 0,
                hs_ts.as_ptr(), hs_pr.as_ptr(), 2,
                ob_start.as_ptr(), ob_dir.as_ptr(), ob_hi.as_ptr(), ob_lo.as_ptr(), 5,
                oi.as_mut_ptr(), bb.as_mut_ptr(), nd.as_mut_ptr(), rt.as_mut_ptr(), sw.as_mut_ptr(), 0, &mut cnt
            ),
            -2
        );
        assert_eq!(cnt, 2);
        assert_eq!(
            monika_detect_breaker_blocks_f64(
                highs.as_ptr(), lows.as_ptr(), closes.as_ptr(), bts.as_ptr(), 6,
                core::ptr::null(), core::ptr::null(), 0,
                hs_ts.as_ptr(), hs_pr.as_ptr(), 2,
                ob_start.as_ptr(), ob_dir.as_ptr(), ob_hi.as_ptr(), ob_lo.as_ptr(), 5,
                oi.as_mut_ptr(), bb.as_mut_ptr(), nd.as_mut_ptr(), rt.as_mut_ptr(), sw.as_mut_ptr(), 2, &mut cnt
            ),
            0
        );
        assert_eq!(nd[1], 1);
        assert_eq!(sw[1], 1);
        // Unbroken OB + swing after broken_ts + zero-count breaker output
        assert_eq!(
            monika_detect_breaker_blocks_f64(
                highs.as_ptr(), lows.as_ptr(), closes.as_ptr(), bts.as_ptr(), 6,
                core::ptr::null(), core::ptr::null(), 0,
                [15i64, 999].as_ptr(), hs_pr.as_ptr(), 2,
                [0usize].as_ptr(), [1u8].as_ptr(), [105.0].as_ptr(), [1.0].as_ptr(), 1,
                oi.as_mut_ptr(), bb.as_mut_ptr(), nd.as_mut_ptr(), rt.as_mut_ptr(), sw.as_mut_ptr(), 2, &mut cnt
            ),
            0
        );
        assert_eq!(cnt, 0);
        assert_eq!(
            monika_detect_breaker_blocks_f64(
                highs.as_ptr(), lows.as_ptr(), closes.as_ptr(), bts.as_ptr(), 6,
                core::ptr::null(), core::ptr::null(), 0,
                [15i64, 999].as_ptr(), hs_pr.as_ptr(), 2,
                [1usize].as_ptr(), [2u8].as_ptr(), [102.0].as_ptr(), [100.0].as_ptr(), 1,
                oi.as_mut_ptr(), bb.as_mut_ptr(), nd.as_mut_ptr(), rt.as_mut_ptr(), sw.as_mut_ptr(), 2, &mut cnt
            ),
            0
        );
        assert_eq!(cnt, 1);

        // Rasterizer: invalid ptr, n_bars=0, n_zones=0, base_idx>=n_bars, s>=n_bars, empty interval
        let mut bull = [0.0; 4];
        let mut bear = [0.0; 4];
        let ts = [10i64, 20, 30, 40];
        assert_eq!(
            monika_smc_rasterize_active_masks_i64(core::ptr::null(), 4, ts.as_ptr(), core::ptr::null(), [1u8].as_ptr(), 1, 0, 0, bull.as_mut_ptr(), bear.as_mut_ptr(), 4),
            -1
        );
        assert_eq!(
            monika_smc_rasterize_active_masks_i64(core::ptr::null(), 0, core::ptr::null(), core::ptr::null(), core::ptr::null(), 0, 0, 0, core::ptr::null_mut(), core::ptr::null_mut(), 0),
            0
        );
        assert_eq!(
            monika_smc_rasterize_active_masks_i64(ts.as_ptr(), 4, core::ptr::null(), core::ptr::null(), core::ptr::null(), 0, 0, 0, bull.as_mut_ptr(), bear.as_mut_ptr(), 4),
            0
        );
        assert_eq!(
            monika_smc_rasterize_active_masks_i64(ts.as_ptr(), 4, [999i64, 50, 20, 10].as_ptr(), [1000i64, 60, 20, 30].as_ptr(), [1u8, 2, 1, 3].as_ptr(), 4, 0, 0, bull.as_mut_ptr(), bear.as_mut_ptr(), 4),
            0
        );
        // Active bearish zone interval [10, 30) hits diff_bear[i_end] -= 1
        assert_eq!(
            monika_smc_rasterize_active_masks_i64(ts.as_ptr(), 4, [10i64].as_ptr(), [30i64].as_ptr(), [2u8].as_ptr(), 1, 0, 0, bull.as_mut_ptr(), bear.as_mut_ptr(), 4),
            0
        );
        assert_eq!(bear, [1.0, 1.0, 0.0, 0.0]);
        assert_eq!(
            monika_smc_rasterize_active_masks_i64(ts.as_ptr(), 4, [999i64].as_ptr(), core::ptr::null(), [1u8].as_ptr(), 1, 1, 2, bull.as_mut_ptr(), bear.as_mut_ptr(), 4),
            0
        );
    }
}
