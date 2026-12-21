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
    let expected_chunks = n_partitions.checked_mul(n_strats).ok_or(MonikaError::InvalidLength)?;
    let expected_combos = n_combos.checked_mul(half_s).ok_or(MonikaError::InvalidLength)?;
    if chunk_sums.len() != expected_chunks
        || chunk_sq_sums.len() != expected_chunks
        || chunk_counts.len() != n_partitions
        || is_combos.len() != expected_combos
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
    crate::error::ffi_guard(-1, || {
        if chunk_sums_ptr.is_null()
        || chunk_sq_sums_ptr.is_null()
        || chunk_counts_ptr.is_null()
        || is_combos_ptr.is_null()
        || out_oos_ranks_ptr.is_null()
        || n_partitions < 2
        || n_strats == 0
        || n_combos == 0
        || half_s == 0
        || half_s >= n_partitions
    {
        return -1;
    }
    let Some(chunk_len) = n_partitions.checked_mul(n_strats) else {
        return -1;
    };
    let Some(combos_len) = n_combos.checked_mul(half_s) else {
        return -1;
    };
    let chunk_sums = unsafe { slice::from_raw_parts(chunk_sums_ptr, chunk_len) };
    let chunk_sq_sums = unsafe { slice::from_raw_parts(chunk_sq_sums_ptr, chunk_len) };
    let chunk_counts = unsafe { slice::from_raw_parts(chunk_counts_ptr, n_partitions) };
    let is_combos = unsafe { slice::from_raw_parts(is_combos_ptr, combos_len) };
    let out_ranks = unsafe { slice::from_raw_parts_mut(out_oos_ranks_ptr, n_combos) };

    // Validate chunk inputs before division or indexing
    let mut tot_sums = vec![0.0_f64; n_strats];
    let mut tot_sq_sums = vec![0.0_f64; n_strats];
    let mut tot_count: usize = 0;
    for c in 0..n_partitions {
        if chunk_counts[c] == 0 {
            return -1;
        }
        tot_count = match tot_count.checked_add(chunk_counts[c]) {
            Some(v) => v,
            None => return -1,
        };
        let base = c * n_strats;
        for j in 0..n_strats {
            let s = chunk_sums[base + j];
            let sq = chunk_sq_sums[base + j];
            if !s.is_finite() || !sq.is_finite() {
                return -1;
            }
            tot_sums[j] += s;
            tot_sq_sums[j] += sq;
        }
    }

    let n_threads = crate::parallel::resolve_thread_count(n_combos, 16);
    let chunk = n_combos.div_ceil(n_threads);
    let had_err = std::sync::atomic::AtomicBool::new(false);
    let under_total = std::sync::atomic::AtomicIsize::new(0);
    let tot_sums_ref = &tot_sums;
    let tot_sq_ref = &tot_sq_sums;

    std::thread::scope(|s| {
        for (ci, rank_chunk) in out_ranks.chunks_mut(chunk).enumerate() {
            let combo_base = ci * chunk;
            let err_ref = &had_err;
            let under_ref = &under_total;
            s.spawn(move || {
                let mut seen_parts = vec![false; n_partitions];
                let mut is_sum = vec![0.0_f64; n_strats];
                let mut is_sq = vec![0.0_f64; n_strats];
                let mut oos_sr = vec![f64::NEG_INFINITY; n_strats];
                let mut local_under: isize = 0;

                for local_i in 0..rank_chunk.len() {
                    let combo_idx = combo_base + local_i;
                    is_sum.fill(0.0);
                    is_sq.fill(0.0);
                    seen_parts.fill(false);
                    let mut is_n: usize = 0;
                    let combo_slice = &is_combos[combo_idx * half_s..(combo_idx + 1) * half_s];
                    for &c_idx in combo_slice {
                        if c_idx >= n_partitions || seen_parts[c_idx] {
                            err_ref.store(true, std::sync::atomic::Ordering::Relaxed);
                            return;
                        }
                        seen_parts[c_idx] = true;
                        is_n += chunk_counts[c_idx];
                        let base = c_idx * n_strats;
                        for j in 0..n_strats {
                            is_sum[j] += chunk_sums[base + j];
                            is_sq[j] += chunk_sq_sums[base + j];
                        }
                    }
                    if is_n <= 1 || tot_count <= is_n + 1 {
                        err_ref.store(true, std::sync::atomic::Ordering::Relaxed);
                        return;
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

                        let sum_oos = tot_sums_ref[j] - is_sum[j];
                        let sq_oos = tot_sq_ref[j] - is_sq[j];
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
                    rank_chunk[local_i] = rank;
                    if rank <= 0.50 {
                        local_under += 1;
                    }
                }
                under_ref.fetch_add(local_under, std::sync::atomic::Ordering::Relaxed);
            });
        }
    });

    if had_err.load(std::sync::atomic::Ordering::Relaxed) {
        return -1;
    }
    under_total.load(std::sync::atomic::Ordering::Relaxed)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_cscv_null_ptr_and_fail_closed_edges() {
        let sums = [0.1, -0.05, 0.2, 0.1, -0.1, 0.05, 0.15, 0.2]; // 4x2
        let sq = [0.02, 0.01, 0.04, 0.02, 0.02, 0.01, 0.03, 0.04];
        let counts = [10usize, 10, 10, 10];
        let combos = [0usize, 1, 2, 3];
        let mut out = [0.0; 2];

        // Basic valid run via Tier 1
        let (under, ranks) = cscv_pbo_from_chunks(&sums, &sq, &counts, 4, 2, &combos, 2, 2).unwrap();
        assert!(under >= 0);
        assert_eq!(ranks.len(), 2);

        // Null pointer for every pointer param
        assert_eq!(monika_cscv_pbo_from_chunks_f64(std::ptr::null(), sq.as_ptr(), counts.as_ptr(), 4, 2, combos.as_ptr(), 2, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), std::ptr::null(), counts.as_ptr(), 4, 2, combos.as_ptr(), 2, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), std::ptr::null(), 4, 2, combos.as_ptr(), 2, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), counts.as_ptr(), 4, 2, std::ptr::null(), 2, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), counts.as_ptr(), 4, 2, combos.as_ptr(), 2, 2, std::ptr::null_mut()), -1);

        // Zero / invalid dims & overflow
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), counts.as_ptr(), 1, 2, combos.as_ptr(), 2, 1, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), counts.as_ptr(), 4, 0, combos.as_ptr(), 2, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), counts.as_ptr(), 4, 2, combos.as_ptr(), 0, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), counts.as_ptr(), 4, 2, combos.as_ptr(), 2, 0, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), counts.as_ptr(), 4, 2, combos.as_ptr(), 2, 4, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), counts.as_ptr(), usize::MAX, 2, combos.as_ptr(), 2, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), counts.as_ptr(), 4, 2, combos.as_ptr(), usize::MAX, 2, out.as_mut_ptr()), -1);

        // Zero chunk count & overflow total count
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), [10, 0, 10, 10].as_ptr(), 4, 2, combos.as_ptr(), 2, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), [usize::MAX, 1, 10, 10].as_ptr(), 4, 2, combos.as_ptr(), 2, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums[..6].as_ptr(), sq[..6].as_ptr(), [10, 10, 1].as_ptr(), 3, 2, [0, 1].as_ptr(), 1, 2, out[..1].as_mut_ptr()), -1); // tot_count <= is_n + 1 (oos_n == 1)
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), [1, 10, 10, 10].as_ptr(), 4, 2, [0, 1, 2, 3].as_ptr(), 1, 1, out.as_mut_ptr()), -1); // is_n <= 1

        // NaN / +Inf / -Inf in sums and sq_sums
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let mut bs = sums;
            bs[0] = bad;
            assert_eq!(monika_cscv_pbo_from_chunks_f64(bs.as_ptr(), sq.as_ptr(), counts.as_ptr(), 4, 2, combos.as_ptr(), 2, 2, out.as_mut_ptr()), -1);
            let mut bq = sq;
            bq[0] = bad;
            assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), bq.as_ptr(), counts.as_ptr(), 4, 2, combos.as_ptr(), 2, 2, out.as_mut_ptr()), -1);
        }

        // OOB or duplicate partition index in combo
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), counts.as_ptr(), 4, 2, [0, 99].as_ptr(), 1, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_cscv_pbo_from_chunks_f64(sums.as_ptr(), sq.as_ptr(), counts.as_ptr(), 4, 2, [1, 1].as_ptr(), 1, 2, out.as_mut_ptr()), -1);

        // Tier-1 length mismatch & overflow
        assert!(cscv_pbo_from_chunks(&sums, &sq, &counts, usize::MAX, 2, &combos, 2, 2).is_err());
        assert!(cscv_pbo_from_chunks(&sums, &sq, &counts, 4, 2, &combos, usize::MAX, 2).is_err());
        assert!(cscv_pbo_from_chunks(&sums[..2], &sq, &counts, 4, 2, &combos, 2, 2).is_err());
        assert!(cscv_pbo_from_chunks(&sums, &sq, &[0, 10, 10, 10], 4, 2, &combos, 2, 2).is_err());

        // Equal / zero-std strategy rows cover tie (0.5) & local_under branches
        let flat_s = [0.0; 8];
        let flat_q = [0.0; 8];
        let flat_c = [10usize; 4];
        let mut pbo_out = [0.0; 2];
        assert!(
            monika_cscv_pbo_from_chunks_f64(
                flat_s.as_ptr(), flat_q.as_ptr(), flat_c.as_ptr(), 4, 2, combos.as_ptr(), 2, 2, pbo_out.as_mut_ptr()
            ) >= 0
        );
        // Divergent IS vs OOS where best IS underperforms OOS median
        let div_s = [1.0, 10.0, 1.0, 10.0, 10.0, 1.0, 10.0, 1.0];
        let div_q = [1.0, 11.0, 1.0, 11.0, 11.0, 1.0, 11.0, 1.0];
        assert!(
            monika_cscv_pbo_from_chunks_f64(
                div_s.as_ptr(), div_q.as_ptr(), flat_c.as_ptr(), 4, 2, combos.as_ptr(), 2, 2, pbo_out.as_mut_ptr()
            ) >= 0
        );
        // Consistent winner (IS best == OOS best) hits rank > 0.50 branch
        let win_s = [10.0, 1.0, 10.0, 1.0, 10.0, 1.0, 10.0, 1.0];
        let win_q = [11.0, 2.0, 11.0, 2.0, 11.0, 2.0, 11.0, 2.0];
        assert_eq!(
            monika_cscv_pbo_from_chunks_f64(
                win_s.as_ptr(), win_q.as_ptr(), flat_c.as_ptr(), 4, 2, combos.as_ptr(), 2, 2, pbo_out.as_mut_ptr()
            ),
            0
        );
    }
}
