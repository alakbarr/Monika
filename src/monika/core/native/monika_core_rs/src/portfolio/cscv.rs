use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// CSCV Probability of Backtest Overfitting (PBO)
// ============================================================================

pub fn cscv_pbo_from_chunks(
    chunk_sums: &[f64],
    chunk_sq_sums: &[f64],
    chunk_counts: &[usize],
    n_partitions: usize,
    n_strats: usize,
    is_combos: &[usize],
    n_combos: usize,
    half_s: usize,
) -> Result<(isize, Vec<f64>)> {
    if chunk_sums.len() != n_partitions * n_strats
        || chunk_sq_sums.len() != n_partitions * n_strats
        || chunk_counts.len() != n_partitions
        || is_combos.len() != n_combos * half_s
    {
        return Err(MonikaError::InvalidLength);
    }
    let mut out_ranks = vec![0.0_f64; n_combos];
    let underperforming = monika_cscv_pbo_from_chunks_f64(
        chunk_sums.as_ptr(),
        chunk_sq_sums.as_ptr(),
        chunk_counts.as_ptr(),
        n_partitions,
        n_strats,
        is_combos.as_ptr(),
        n_combos,
        half_s,
        out_ranks.as_mut_ptr(),
    );
    if underperforming < 0 {
        return Err(MonikaError::MathError("CSCV PBO calculation failed".into()));
    }
    Ok((underperforming, out_ranks))
}

#[no_mangle]
pub extern "C" fn monika_cscv_pbo_from_chunks_f64(
    chunk_sums_ptr: *const f64,
    chunk_sq_sums_ptr: *const f64,
    chunk_counts_ptr: *const usize,
    n_partitions: usize,
    n_strats: usize,
    is_combos_ptr: *const usize,
    n_combos: usize,
    half_s: usize,
    out_oos_ranks_ptr: *mut f64,
) -> isize {
    if chunk_sums_ptr.is_null()
        || chunk_sq_sums_ptr.is_null()
        || chunk_counts_ptr.is_null()
        || is_combos_ptr.is_null()
        || out_oos_ranks_ptr.is_null()
    {
        return -1;
    }
    let chunk_sums = unsafe { slice::from_raw_parts(chunk_sums_ptr, n_partitions * n_strats) };
    let chunk_sq_sums = unsafe { slice::from_raw_parts(chunk_sq_sums_ptr, n_partitions * n_strats) };
    let chunk_counts = unsafe { slice::from_raw_parts(chunk_counts_ptr, n_partitions) };
    let is_combos = unsafe { slice::from_raw_parts(is_combos_ptr, n_combos * half_s) };
    let out_ranks = unsafe { slice::from_raw_parts_mut(out_oos_ranks_ptr, n_combos) };

    // Precompute total sums across all partitions per strategy
    let mut tot_sums = vec![0.0_f64; n_strats];
    let mut tot_sq_sums = vec![0.0_f64; n_strats];
    let mut tot_count: usize = 0;
    for c in 0..n_partitions {
        tot_count += chunk_counts[c];
        let base = c * n_strats;
        for j in 0..n_strats {
            tot_sums[j] += chunk_sums[base + j];
            tot_sq_sums[j] += chunk_sq_sums[base + j];
        }
    }

    let mut is_sum = vec![0.0_f64; n_strats];
    let mut is_sq = vec![0.0_f64; n_strats];
    let mut oos_sr = vec![f64::NEG_INFINITY; n_strats];
    let mut underperforming: isize = 0;

    for combo_idx in 0..n_combos {
        is_sum.fill(0.0);
        is_sq.fill(0.0);
        let mut is_n: usize = 0;
        let combo_slice = &is_combos[combo_idx * half_s..(combo_idx + 1) * half_s];
        for &c_idx in combo_slice {
            is_n += chunk_counts[c_idx];
            let base = c_idx * n_strats;
            for j in 0..n_strats {
                is_sum[j] += chunk_sums[base + j];
                is_sq[j] += chunk_sq_sums[base + j];
            }
        }
        let oos_n = tot_count - is_n;
        let is_nf = is_n as f64;
        let oos_nf = oos_n as f64;

        let mut best_is_strat: usize = 0;
        let mut best_is_sr = f64::NEG_INFINITY;

        for j in 0..n_strats {
            let mean_is = is_sum[j] / is_nf;
            let var_is = ((is_sq[j] - (is_sum[j] * mean_is)) / (is_nf - 1.0)).max(0.0);
            let std_is = var_is.sqrt();
            let sr_is = if std_is > 1e-12 { mean_is / std_is } else { f64::NEG_INFINITY };
            if sr_is > best_is_sr {
                best_is_sr = sr_is;
                best_is_strat = j;
            }

            let sum_oos = tot_sums[j] - is_sum[j];
            let sq_oos = tot_sq_sums[j] - is_sq[j];
            let mean_oos = sum_oos / oos_nf;
            let var_oos = ((sq_oos - (sum_oos * mean_oos)) / (oos_nf - 1.0)).max(0.0);
            let std_oos = var_oos.sqrt();
            oos_sr[j] = if std_oos > 1e-12 { mean_oos / std_oos } else { f64::NEG_INFINITY };
        }

        let target_oos = oos_sr[best_is_strat];
        let mut valid_count = 0usize;
        let mut le_count = 0usize;
        for &val in &oos_sr {
            if val.is_finite() {
                valid_count += 1;
                if val <= target_oos {
                    le_count += 1;
                }
            }
        }
        let rank = if valid_count > 0 {
            (le_count as f64) / (valid_count as f64)
        } else {
            0.5
        };
        out_ranks[combo_idx] = rank;
        if rank <= 0.50 {
            underperforming += 1;
        }
    }

    underperforming
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_cscv_null_ptr() {
        assert_eq!(
            monika_cscv_pbo_from_chunks_f64(
                std::ptr::null(),
                std::ptr::null(),
                std::ptr::null(),
                0,
                0,
                std::ptr::null(),
                0,
                0,
                std::ptr::null_mut()
            ),
            -1
        );
    }
}
