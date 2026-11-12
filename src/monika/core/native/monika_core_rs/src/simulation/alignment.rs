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
pub fn align_monotonic_timestamps(
    primary_times: &[i64],
    secondary_times: &[i64],
) -> Result<Vec<i64>, MonikaError> {
    if primary_times.is_empty() || secondary_times.is_empty() {
        return Err(MonikaError::InvalidDimensions(
            "Timestamp series must not be empty".to_string(),
        ));
    }

    let mut out = Vec::with_capacity(primary_times.len());
    let mut sec_idx = 0usize;
    let sec_len = secondary_times.len();

    for &p_time in primary_times {
        // Advance secondary pointer while secondary_times[sec_idx] <= p_time
        while sec_idx < sec_len && secondary_times[sec_idx] <= p_time {
            sec_idx += 1;
        }

        if sec_idx == 0 {
            // First secondary timestamp is already greater than primary timestamp
            out.push(-1);
        } else {
            // sec_idx - 1 is the latest secondary bar closed on or before p_time
            out.push((sec_idx - 1) as i64);
        }
    }

    Ok(out)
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

    match align_monotonic_timestamps(p_slice, s_slice) {
        Ok(aligned) => {
            unsafe {
                std::ptr::copy_nonoverlapping(aligned.as_ptr(), out_indices, primary_len);
            }
            0
        }
        Err(_) => -1,
    }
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
}
