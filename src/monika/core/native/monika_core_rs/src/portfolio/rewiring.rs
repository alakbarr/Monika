use crate::error::{MonikaError, Result};

fn prepare_scaled_columns(
    returns: &[f64],
    n_cols: usize,
    start_row: usize,
    win_len: usize,
    min_obs: usize,
    scaled_colmajor: &mut [f64],
    valid: &mut [bool],
) {
    for j in 0..n_cols {
        let mut n_obs: usize = 0;
        let mut sum = 0.0;
        for r in 0..win_len {
            let v = returns[(start_row + r) * n_cols + j];
            if v.is_finite() {
                n_obs += 1;
                sum += v;
            }
        }
        if n_obs < min_obs || n_obs == 0 {
            valid[j] = false;
            continue;
        }
        let mean = sum / (n_obs as f64);
        let dst = &mut scaled_colmajor[j * win_len..(j + 1) * win_len];
        let mut sq_sum = 0.0;
        for r in 0..win_len {
            let v = returns[(start_row + r) * n_cols + j];
            let c = if v.is_finite() { v - mean } else { 0.0 };
            dst[r] = c;
            sq_sum += c * c;
        }
        let norm = sq_sum.sqrt();
        if !(norm > 0.0) || !norm.is_finite() {
            valid[j] = false;
            continue;
        }
        let inv = 1.0 / norm;
        for val in dst.iter_mut() {
            *val *= inv;
        }
        valid[j] = true;
    }
}

pub fn correlation_rewiring(
    returns: &[f64],
    n_rows: usize,
    n_cols: usize,
    event_window: usize,
    calm_window: usize,
    min_coverage: f64,
    min_peers: usize,
) -> Result<Vec<f64>> {
    if n_rows == 0 || n_cols == 0 || event_window == 0 || calm_window == 0 {
        return Err(MonikaError::InvalidDimensions(
            "correlation_rewiring dimensions and windows must be > 0".into(),
        ));
    }
    if !min_coverage.is_finite() || !(0.0..=1.0).contains(&min_coverage) {
        return Err(MonikaError::MathError("min_coverage must be finite in [0, 1]".into()));
    }
    let total = n_rows
        .checked_mul(n_cols)
        .ok_or_else(|| MonikaError::InvalidDimensions("correlation_rewiring shape overflow".into()))?;
    if returns.len() != total {
        return Err(MonikaError::InvalidDimensions("correlation_rewiring length mismatch".into()));
    }

    let mut scores = vec![f64::NAN; total];
    let Some(warmup) = calm_window.checked_add(event_window) else {
        return Err(MonikaError::InvalidWindow);
    };
    if n_rows < warmup || n_cols < 2 {
        return Ok(scores);
    }

    let min_obs_event = (min_coverage * (event_window as f64)).ceil() as usize;
    let min_obs_calm = (min_coverage * (calm_window as f64)).ceil() as usize;
    let t_start = warmup - 1;
    let n_active = n_rows.saturating_sub(t_start);
    let n_threads = crate::parallel::resolve_thread_count(n_active, 8);
    let chunk_rows = n_active.div_ceil(n_threads.max(1));

    let active_scores = &mut scores[t_start * n_cols..];
    std::thread::scope(|s| {
        for (ci, score_chunk) in active_scores.chunks_mut(chunk_rows * n_cols).enumerate() {
            let row_base = t_start + ci * chunk_rows;
            let row_cnt = score_chunk.len() / n_cols;
            s.spawn(move || {
                let mut ev_scaled = vec![0.0; event_window * n_cols];
                let mut ca_scaled = vec![0.0; calm_window * n_cols];
                let mut ev_valid = vec![false; n_cols];
                let mut ca_valid = vec![false; n_cols];
                let mut row_sums = vec![0.0; n_cols];
                let mut row_counts = vec![0usize; n_cols];

                for lt in 0..row_cnt {
                    let t = row_base + lt;
                    let ev_start = t + 1 - event_window;
                    let ca_start = t + 1 - warmup;

                    prepare_scaled_columns(
                        returns,
                        n_cols,
                        ev_start,
                        event_window,
                        min_obs_event,
                        &mut ev_scaled,
                        &mut ev_valid,
                    );
                    prepare_scaled_columns(
                        returns,
                        n_cols,
                        ca_start,
                        calm_window,
                        min_obs_calm,
                        &mut ca_scaled,
                        &mut ca_valid,
                    );

                    row_sums.fill(0.0);
                    row_counts.fill(0);

                    for i in 0..n_cols {
                        if !ev_valid[i] || !ca_valid[i] {
                            continue;
                        }
                        let ev_i = &ev_scaled[i * event_window..(i + 1) * event_window];
                        let ca_i = &ca_scaled[i * calm_window..(i + 1) * calm_window];
                        for j in (i + 1)..n_cols {
                            if !ev_valid[j] || !ca_valid[j] {
                                continue;
                            }
                            let ev_j = &ev_scaled[j * event_window..(j + 1) * event_window];
                            let ca_j = &ca_scaled[j * calm_window..(j + 1) * calm_window];

                            let mut corr_ev = 0.0;
                            for r in 0..event_window {
                                corr_ev += ev_i[r] * ev_j[r];
                            }
                            let mut corr_ca = 0.0;
                            for r in 0..calm_window {
                                corr_ca += ca_i[r] * ca_j[r];
                            }

                            let delta = (corr_ev - corr_ca).abs();
                            row_sums[i] += delta;
                            row_counts[i] += 1;
                            row_sums[j] += delta;
                            row_counts[j] += 1;
                        }
                    }

                    let row_out = &mut score_chunk[lt * n_cols..(lt + 1) * n_cols];
                    for i in 0..n_cols {
                        let cnt = row_counts[i];
                        if cnt >= min_peers && cnt > 0 {
                            row_out[i] = row_sums[i] / (cnt as f64);
                        }
                    }
                }
            });
        }
    });

    Ok(scores)
}

#[no_mangle]
pub extern "C" fn monika_correlation_rewiring_f64(
    returns_ptr: *const f64,
    n_rows: usize,
    n_cols: usize,
    event_window: usize,
    calm_window: usize,
    min_coverage: f64,
    min_peers: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if returns_ptr.is_null() || out_ptr.is_null() || n_rows == 0 || n_cols == 0 {
            return -1;
        }
        let Some(total) = n_rows.checked_mul(n_cols) else {
            return -1;
        };
        let returns = unsafe { std::slice::from_raw_parts(returns_ptr, total) };
        let out = unsafe { std::slice::from_raw_parts_mut(out_ptr, total) };
        match correlation_rewiring(
            returns,
            n_rows,
            n_cols,
            event_window,
            calm_window,
            min_coverage,
            min_peers,
        ) {
            Ok(res) => {
                out.copy_from_slice(&res);
                0
            }
            Err(_) => -1,
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_correlation_rewiring_math_coverage_and_validation() {
        // 4 bars, 3 assets, event=2, calm=2 -> bar t=3 active
        let mut rets = vec![
            0.01, 0.02, -0.01, // t=0 calm
            -0.01, -0.02, 0.01, // t=1 calm: corr(0,1)=+1, corr(0,2)=-1, corr(1,2)=-1
            0.02, -0.02, 0.02, // t=2 event
            -0.02, 0.02, -0.02, // t=3 event: corr(0,1)=-1, corr(0,2)=+1, corr(1,2)=-1
        ];
        // |Δρ(0,1)|=2, |Δρ(0,2)|=2, |Δρ(1,2)|=0 => row0=2.0, row1=1.0, row2=1.0
        let scores = correlation_rewiring(&rets, 4, 3, 2, 2, 0.9, 1).unwrap();
        assert!(scores[..9].iter().all(|v| v.is_nan()));
        assert!((scores[9] - 2.0).abs() < 1e-12);
        assert!((scores[10] - 1.0).abs() < 1e-12);
        assert!((scores[11] - 1.0).abs() < 1e-12);

        // Zero-norm column in calm + NaN missing coverage + min_peers rejection
        rets[0] = 0.0;
        rets[3] = 0.0; // col 0 zero variance in calm
        rets[11] = f64::NAN; // col 2 insufficient coverage in event
        let degraded = correlation_rewiring(&rets, 4, 3, 2, 2, 0.9, 1).unwrap();
        assert!(degraded[9..].iter().all(|v| v.is_nan()));

        // Event invalid col j while col i valid + calm invalid col j
        let partial = [
            0.01, 0.02, 0.05, // t=0
            -0.01, -0.02, -0.05, // t=1
            0.03, 0.01, f64::NAN, // t=2 (col 2 missing)
            -0.03, -0.01, -0.02, // t=3
        ];
        let p_res = correlation_rewiring(&partial, 4, 3, 2, 2, 0.9, 2).unwrap();
        // Only pair (0,1) is valid -> count=1 < min_peers=2 -> all NaN
        assert!(p_res[9..].iter().all(|v| v.is_nan()));

        // Insufficient rows (< warmup) and single column -> all NaN cleanly
        let short = correlation_rewiring(&[0.01; 6], 2, 3, 2, 2, 0.9, 1).unwrap();
        assert!(short.iter().all(|v| v.is_nan()));
        let single_col = correlation_rewiring(&[0.01, -0.01, 0.02, -0.02], 4, 1, 2, 2, 0.9, 1).unwrap();
        assert!(single_col.iter().all(|v| v.is_nan()));

        // Input validation errors
        assert!(correlation_rewiring(&[], 0, 2, 2, 2, 0.9, 1).is_err());
        assert!(correlation_rewiring(&[], 2, 0, 2, 2, 0.9, 1).is_err());
        assert!(correlation_rewiring(&[0.0; 4], 2, 2, 0, 2, 0.9, 1).is_err());
        assert!(correlation_rewiring(&[0.0; 4], 2, 2, 2, 0, 0.9, 1).is_err());
        assert!(correlation_rewiring(&[0.0; 4], 2, 2, 1, 1, f64::NAN, 1).is_err());
        assert!(correlation_rewiring(&[0.0; 4], 2, 2, 1, 1, 1.5, 1).is_err());
        assert!(correlation_rewiring(&[0.0; 4], usize::MAX, 2, 1, 1, 0.9, 1).is_err());
        assert!(correlation_rewiring(&[0.0; 3], 2, 2, 1, 1, 0.9, 1).is_err());
        assert!(correlation_rewiring(&[0.0; 4], 2, 2, usize::MAX, 1, 0.9, 1).is_err());
    }

    #[test]
    fn test_correlation_rewiring_c_abi_fail_closed() {
        let rets = [0.01, -0.01, -0.01, 0.01, 0.02, -0.02, -0.02, 0.02];
        let mut out = [0.0; 8];
        assert_eq!(
            monika_correlation_rewiring_f64(rets.as_ptr(), 4, 2, 2, 2, 0.9, 1, out.as_mut_ptr()),
            0
        );
        assert!((out[6] - 0.0).abs() < 1e-12);

        assert_eq!(
            monika_correlation_rewiring_f64(std::ptr::null(), 4, 2, 2, 2, 0.9, 1, out.as_mut_ptr()),
            -1
        );
        assert_eq!(
            monika_correlation_rewiring_f64(rets.as_ptr(), 4, 2, 2, 2, 0.9, 1, std::ptr::null_mut()),
            -1
        );
        assert_eq!(
            monika_correlation_rewiring_f64(rets.as_ptr(), 0, 2, 2, 2, 0.9, 1, out.as_mut_ptr()),
            -1
        );
        assert_eq!(
            monika_correlation_rewiring_f64(rets.as_ptr(), 4, 0, 2, 2, 0.9, 1, out.as_mut_ptr()),
            -1
        );
        assert_eq!(
            monika_correlation_rewiring_f64(rets.as_ptr(), usize::MAX, 2, 2, 2, 0.9, 1, out.as_mut_ptr()),
            -1
        );
        assert_eq!(
            monika_correlation_rewiring_f64(rets.as_ptr(), 4, 2, 0, 2, 0.9, 1, out.as_mut_ptr()),
            -1
        );
        // NaN observation inside a valid window with min_frac < 1 exercises v.is_finite() == false path
        let mut nan_r = [0.01, -0.01, -0.01, 0.01, 0.02, -0.02, -0.02, 0.02];
        nan_r[0] = f64::NAN;
        assert_eq!(
            monika_correlation_rewiring_f64(nan_r.as_ptr(), 4, 2, 2, 2, 0.5, 1, out.as_mut_ptr()),
            0
        );
        // Short matrix (n_rows < event_window + calm_window) skips outer loop cleanly
        assert_eq!(
            monika_correlation_rewiring_f64(rets.as_ptr(), 2, 2, 2, 2, 0.5, 1, out.as_mut_ptr()),
            0
        );
    }
}
