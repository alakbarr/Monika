// ==============================================================================
// File: simulation/alignment.rs
// Description: Multi-timeframe monotonic timestamp alignment for zero-lookahead backtesting.
// ==============================================================================

use crate::error::MonikaError;

/// Aligns a sorted series of primary timeframe timestamps with a sorted series
/// of secondary timeframe timestamps using a monotonic two-pointer scan.
///
/// For each primary timestamp `t`, finds the rightmost secondary timestamp `s`
/// such that `s <= t`.
///
/// Returns a `Vec<i64>` where `out[i]` is the index in `secondary_times`,
/// or `-1` if no secondary timestamp is `<= primary_times[i]`.
fn align_monotonic_unchecked(primary_times: &[i64], secondary_times: &[i64]) -> Vec<i64> {
    let mut out = Vec::with_capacity(primary_times.len());
    let mut sec_idx = 0usize;
    let sec_len = secondary_times.len();

    for &p_time in primary_times {
        while sec_idx < sec_len && secondary_times[sec_idx] <= p_time {
            sec_idx += 1;
        }
        if sec_idx == 0 {
            out.push(-1);
        } else {
            out.push((sec_idx - 1) as i64);
        }
    }
    out
}

pub fn align_monotonic_timestamps(
    primary_times: &[i64],
    secondary_times: &[i64],
) -> Result<Vec<i64>, MonikaError> {
    if primary_times.is_empty() || secondary_times.is_empty() {
        return Err(MonikaError::InvalidDimensions(
            "Timestamp series must not be empty".to_string(),
        ));
    }
    Ok(align_monotonic_unchecked(primary_times, secondary_times))
}

// -----------------------------------------------------------------------------
// Tier 2: C-ABI Foreign Function Interface (ctypes)
// -----------------------------------------------------------------------------

#[no_mangle]
pub extern "C" fn monika_sim_align_timeframes_i64(
    primary_times: *const i64,
    primary_len: usize,
    secondary_times: *const i64,
    secondary_len: usize,
    out_indices: *mut i64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if primary_times.is_null()
            || secondary_times.is_null()
            || out_indices.is_null()
            || primary_len == 0
            || secondary_len == 0
        {
            return -1;
        }

        let p_slice = unsafe { std::slice::from_raw_parts(primary_times, primary_len) };
        let s_slice = unsafe { std::slice::from_raw_parts(secondary_times, secondary_len) };
        let aligned = align_monotonic_unchecked(p_slice, s_slice);
        unsafe {
            std::ptr::copy_nonoverlapping(aligned.as_ptr(), out_indices, primary_len);
        }
        0
    })
}

/// K-way merge multi-asset sorted timestamp union + row-major `(n_syms, grid_len)` index map.
#[no_mangle]
pub extern "C" fn monika_align_multi_asset_i64(
    ts_concat_ptr: *const i64,
    sym_offsets_ptr: *const usize,
    n_syms: usize,
    out_grid_ptr: *mut i64,
    out_grid_cap: usize,
    out_grid_len_ptr: *mut usize,
    out_idx_map_ptr: *mut i64,
    out_idx_map_cap: usize,
) -> i32 {
    use crate::ffi_check::{ranges_disjoint, valid_ptr_len};
    crate::error::ffi_guard_i32(&mut || {
        if n_syms == 0 || !valid_ptr_len(sym_offsets_ptr, n_syms + 1) || !valid_ptr_len(out_grid_len_ptr, 1) {
            return -1;
        }
        let offsets = unsafe { std::slice::from_raw_parts(sym_offsets_ptr, n_syms + 1) };
        if offsets[0] != 0 {
            return -1;
        }
        for s in 0..n_syms {
            if offsets[s] > offsets[s + 1] {
                return -1;
            }
        }
        let total_ts = offsets[n_syms];
        if !valid_ptr_len(ts_concat_ptr, total_ts)
            || !valid_ptr_len(out_grid_ptr, out_grid_cap)
            || !valid_ptr_len(out_idx_map_ptr, out_idx_map_cap)
            || !ranges_disjoint(ts_concat_ptr, total_ts, out_grid_ptr, out_grid_cap)
        {
            return -1;
        }
        if total_ts == 0 {
            unsafe { *out_grid_len_ptr = 0 };
            return 0;
        }
        let ts_all = unsafe { std::slice::from_raw_parts(ts_concat_ptr, total_ts) };
        let mut cursors: Vec<usize> = (0..n_syms).map(|s| offsets[s]).collect();
        let mut grid: Vec<i64> = Vec::new();
        let mut idx_rows: Vec<i64> = Vec::new();

        loop {
            let mut min_ts = i64::MAX;
            let mut any = false;
            for s in 0..n_syms {
                let c = cursors[s];
                if c < offsets[s + 1] {
                    let v = ts_all[c];
                    if !any || v < min_ts {
                        min_ts = v;
                        any = true;
                    }
                }
            }
            if !any {
                break;
            }
            grid.push(min_ts);
            for s in 0..n_syms {
                let c = cursors[s];
                if c < offsets[s + 1] && ts_all[c] == min_ts {
                    idx_rows.push((c - offsets[s]) as i64);
                    cursors[s] = c + 1;
                } else {
                    idx_rows.push(-1);
                }
            }
        }

        let g_len = grid.len();
        let needed_map = g_len * n_syms;
        unsafe { *out_grid_len_ptr = g_len };
        if g_len > out_grid_cap || needed_map > out_idx_map_cap {
            return -2;
        }
        let out_grid = unsafe { std::slice::from_raw_parts_mut(out_grid_ptr, g_len) };
        out_grid.copy_from_slice(&grid);
        let out_map = unsafe { std::slice::from_raw_parts_mut(out_idx_map_ptr, needed_map) };
        for g in 0..g_len {
            for s in 0..n_syms {
                out_map[s * g_len + g] = idx_rows[g * n_syms + s];
            }
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_align_monotonic_timestamps_basic() {
        let h1_times = vec![1000, 1060, 1120, 1180, 1240];
        let m15_times = vec![990, 1005, 1020, 1035, 1050, 1065, 1080, 1095, 1110];

        let aligned = align_monotonic_timestamps(&h1_times, &m15_times).unwrap();
        assert_eq!(aligned.len(), 5);
        // At 1000: m15[0] = 990 <= 1000, m15[1] = 1005 > 1000 -> index 0
        assert_eq!(aligned[0], 0);
        // At 1060: m15[4] = 1050 <= 1060, m15[5] = 1065 > 1060 -> index 4
        assert_eq!(aligned[1], 4);
        // At 1120: m15[8] = 1110 <= 1120 -> index 8
        assert_eq!(aligned[2], 8);
        assert_eq!(aligned[3], 8);
        assert_eq!(aligned[4], 8);
    }

    #[test]
    fn test_align_monotonic_timestamps_before_first() {
        let h1_times = vec![500, 1000];
        let m15_times = vec![600, 700, 1000];

        let aligned = align_monotonic_timestamps(&h1_times, &m15_times).unwrap();
        assert_eq!(aligned[0], -1); // 500 is before 600
        assert_eq!(aligned[1], 2); // 1000 matches m15[2]
    }

    #[test]
    fn test_align_monotonic_c_abi_fail_closed() {
        let p = [500i64, 1000];
        let s = [600i64, 800, 1000];
        let mut out = [0i64; 2];

        assert_eq!(monika_sim_align_timeframes_i64(std::ptr::null(), 2, s.as_ptr(), 3, out.as_mut_ptr()), -1);
        assert_eq!(monika_sim_align_timeframes_i64(p.as_ptr(), 2, std::ptr::null(), 3, out.as_mut_ptr()), -1);
        assert_eq!(monika_sim_align_timeframes_i64(p.as_ptr(), 2, s.as_ptr(), 3, std::ptr::null_mut()), -1);
        assert_eq!(monika_sim_align_timeframes_i64(p.as_ptr(), 0, s.as_ptr(), 3, out.as_mut_ptr()), -1);
        assert_eq!(monika_sim_align_timeframes_i64(p.as_ptr(), 2, s.as_ptr(), 0, out.as_mut_ptr()), -1);
        assert_eq!(monika_sim_align_timeframes_i64(p.as_ptr(), 2, s.as_ptr(), 3, out.as_mut_ptr()), 0);
        assert_eq!(out, [-1, 2]);

        assert!(align_monotonic_timestamps(&[], &s).is_err());
        assert!(align_monotonic_timestamps(&p, &[]).is_err());
    }

    #[test]
    fn test_align_multi_asset_i64_all_branches() {
        let ts = [100i64, 200, 300, 150, 200, 400];
        let offsets = [0usize, 3, 6];
        let mut grid = [0i64; 8];
        let mut g_len = 0usize;
        let mut imap = [0i64; 16];

        assert_eq!(
            monika_align_multi_asset_i64(ts.as_ptr(), offsets.as_ptr(), 2, grid.as_mut_ptr(), 8, &mut g_len, imap.as_mut_ptr(), 16),
            0
        );
        assert_eq!(g_len, 5);
        assert_eq!(&grid[..5], &[100, 150, 200, 300, 400]);
        assert_eq!(&imap[..5], &[0, -1, 1, 2, -1]);
        assert_eq!(&imap[5..10], &[-1, 0, 1, -1, 2]);

        // Capacity too small -> -2
        assert_eq!(
            monika_align_multi_asset_i64(ts.as_ptr(), offsets.as_ptr(), 2, grid.as_mut_ptr(), 2, &mut g_len, imap.as_mut_ptr(), 16),
            -2
        );
        assert_eq!(g_len, 5);

        // Empty total timestamps -> 0 with g_len = 0
        let empty_offsets = [0usize, 0, 0];
        assert_eq!(
            monika_align_multi_asset_i64(std::ptr::null(), empty_offsets.as_ptr(), 2, std::ptr::null_mut(), 0, &mut g_len, std::ptr::null_mut(), 0),
            0
        );
        assert_eq!(g_len, 0);

        // Fail-closed validation branches
        assert_eq!(
            monika_align_multi_asset_i64(ts.as_ptr(), offsets.as_ptr(), 0, grid.as_mut_ptr(), 8, &mut g_len, imap.as_mut_ptr(), 16),
            -1
        );
        let bad_start = [1usize, 3, 6];
        assert_eq!(
            monika_align_multi_asset_i64(ts.as_ptr(), bad_start.as_ptr(), 2, grid.as_mut_ptr(), 8, &mut g_len, imap.as_mut_ptr(), 16),
            -1
        );
        let bad_order = [0usize, 4, 2];
        assert_eq!(
            monika_align_multi_asset_i64(ts.as_ptr(), bad_order.as_ptr(), 2, grid.as_mut_ptr(), 8, &mut g_len, imap.as_mut_ptr(), 16),
            -1
        );
        assert_eq!(
            monika_align_multi_asset_i64(std::ptr::null(), offsets.as_ptr(), 2, grid.as_mut_ptr(), 8, &mut g_len, imap.as_mut_ptr(), 16),
            -1
        );
    }
}
