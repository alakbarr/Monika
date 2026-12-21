use crate::error::ffi_guard_i32;
use crate::ffi_check::{ranges_disjoint, valid_ptr_len};
use crate::parallel::resolve_thread_count;

#[no_mangle]
pub extern "C" fn monika_cs_rank_2d_f64(
    mat_ptr: *const f64,
    n_rows: usize,
    n_cols: usize,
    out_ptr: *mut f64,
    out_len: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        let Some(total) = n_rows.checked_mul(n_cols) else {
            return -1;
        };
        if out_len != total
            || !valid_ptr_len(mat_ptr, total)
            || !valid_ptr_len(out_ptr, total)
            || !ranges_disjoint(mat_ptr, total, out_ptr, total)
        {
            return -1;
        }
        if total == 0 {
            return 0;
        }
        let mat = unsafe { std::slice::from_raw_parts(mat_ptr, total) };
        let out = unsafe { std::slice::from_raw_parts_mut(out_ptr, total) };
        let n_threads = resolve_thread_count(n_rows, 256);
        let rows_per_chunk = n_rows.div_ceil(n_threads);
        std::thread::scope(|s| {
            for (ci, out_chunk) in out.chunks_mut(rows_per_chunk * n_cols).enumerate() {
                let r_start = ci * rows_per_chunk;
                let r_cnt = out_chunk.len() / n_cols;
                let mat_chunk = &mat[r_start * n_cols..(r_start + r_cnt) * n_cols];
                s.spawn(move || {
                    let mut pairs: Vec<(f64, usize)> = Vec::with_capacity(n_cols);
                    for r in 0..r_cnt {
                        let row = &mat_chunk[r * n_cols..(r + 1) * n_cols];
                        let out_row = &mut out_chunk[r * n_cols..(r + 1) * n_cols];
                        out_row.fill(f64::NAN);
                        pairs.clear();
                        for (c, &v) in row.iter().enumerate() {
                            if !v.is_nan() {
                                pairs.push((v, c));
                            }
                        }
                        let k = pairs.len();
                        if k == 0 {
                            continue;
                        }
                        pairs.sort_by(|a, b| a.0.total_cmp(&b.0));
                        let kf = k as f64;
                        let mut i = 0;
                        while i < k {
                            let mut j = i + 1;
                            while j < k && pairs[j].0 == pairs[i].0 {
                                j += 1;
                            }
                            let avg_rank = 0.5 * ((i + 1) as f64 + (j as f64));
                            let pct = avg_rank / kf;
                            for m in i..j {
                                out_row[pairs[m].1] = pct;
                            }
                            i = j;
                        }
                    }
                });
            }
        });
        0
    })
}

#[no_mangle]
pub extern "C" fn monika_cs_zscore_2d_f64(
    mat_ptr: *const f64,
    n_rows: usize,
    n_cols: usize,
    out_ptr: *mut f64,
    out_len: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        let Some(total) = n_rows.checked_mul(n_cols) else {
            return -1;
        };
        if out_len != total
            || !valid_ptr_len(mat_ptr, total)
            || !valid_ptr_len(out_ptr, total)
            || !ranges_disjoint(mat_ptr, total, out_ptr, total)
        {
            return -1;
        }
        if total == 0 {
            return 0;
        }
        let mat = unsafe { std::slice::from_raw_parts(mat_ptr, total) };
        let out = unsafe { std::slice::from_raw_parts_mut(out_ptr, total) };
        let n_threads = resolve_thread_count(n_rows, 256);
        let rows_per_chunk = n_rows.div_ceil(n_threads);
        std::thread::scope(|s| {
            for (ci, out_chunk) in out.chunks_mut(rows_per_chunk * n_cols).enumerate() {
                let r_start = ci * rows_per_chunk;
                let r_cnt = out_chunk.len() / n_cols;
                let mat_chunk = &mat[r_start * n_cols..(r_start + r_cnt) * n_cols];
                s.spawn(move || {
                    for r in 0..r_cnt {
                        let row = &mat_chunk[r * n_cols..(r + 1) * n_cols];
                        let out_row = &mut out_chunk[r * n_cols..(r + 1) * n_cols];
                        out_row.fill(f64::NAN);
                        let mut sum = 0.0;
                        let mut cnt = 0usize;
                        for &v in row {
                            if !v.is_nan() {
                                sum += v;
                                cnt += 1;
                            }
                        }
                        // Exact pandas ±Inf propagation: Inf stays in mean -> row becomes NaN.
                        if cnt < 2 || !sum.is_finite() {
                            continue;
                        }
                        let mean = sum / (cnt as f64);
                        let mut var_sum = 0.0;
                        for &v in row {
                            if !v.is_nan() {
                                let d = v - mean;
                                var_sum += d * d;
                            }
                        }
                        let std = (var_sum / ((cnt - 1) as f64)).sqrt();
                        if !std.is_finite() || std <= 0.0 {
                            continue;
                        }
                        let inv_std = 1.0 / std;
                        for c in 0..n_cols {
                            let v = row[c];
                            if !v.is_nan() {
                                out_row[c] = (v - mean) * inv_std;
                            }
                        }
                    }
                });
            }
        });
        0
    })
}

#[no_mangle]
pub extern "C" fn monika_cs_scale_2d_f64(
    mat_ptr: *const f64,
    n_rows: usize,
    n_cols: usize,
    a: f64,
    out_ptr: *mut f64,
    out_len: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        let Some(total) = n_rows.checked_mul(n_cols) else {
            return -1;
        };
        if out_len != total
            || !a.is_finite()
            || !valid_ptr_len(mat_ptr, total)
            || !valid_ptr_len(out_ptr, total)
            || !ranges_disjoint(mat_ptr, total, out_ptr, total)
        {
            return -1;
        }
        if total == 0 {
            return 0;
        }
        let mat = unsafe { std::slice::from_raw_parts(mat_ptr, total) };
        let out = unsafe { std::slice::from_raw_parts_mut(out_ptr, total) };
        let n_threads = resolve_thread_count(n_rows, 256);
        let rows_per_chunk = n_rows.div_ceil(n_threads);
        std::thread::scope(|s| {
            for (ci, out_chunk) in out.chunks_mut(rows_per_chunk * n_cols).enumerate() {
                let r_start = ci * rows_per_chunk;
                let r_cnt = out_chunk.len() / n_cols;
                let mat_chunk = &mat[r_start * n_cols..(r_start + r_cnt) * n_cols];
                s.spawn(move || {
                    for r in 0..r_cnt {
                        let row = &mat_chunk[r * n_cols..(r + 1) * n_cols];
                        let out_row = &mut out_chunk[r * n_cols..(r + 1) * n_cols];
                        out_row.fill(f64::NAN);
                        let mut abs_sum = 0.0;
                        for &v in row {
                            if !v.is_nan() {
                                abs_sum += v.abs();
                            }
                        }
                        if abs_sum.is_nan() || abs_sum <= 0.0 {
                            continue;
                        }
                        for c in 0..n_cols {
                            let v = row[c];
                            if !v.is_nan() {
                                let s = (v * a) / abs_sum;
                                if s.is_finite() {
                                    out_row[c] = s;
                                }
                            }
                        }
                    }
                });
            }
        });
        0
    })
}

#[no_mangle]
pub extern "C" fn monika_cs_indneutralize_2d_f64(
    mat_ptr: *const f64,
    sector_codes_ptr: *const i32,
    n_rows: usize,
    n_cols: usize,
    n_groups: usize,
    is_static: u32,
    out_ptr: *mut f64,
    out_len: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        let Some(total) = n_rows.checked_mul(n_cols) else {
            return -1;
        };
        let sec_len = if is_static != 0 { n_cols } else { total };
        if out_len != total
            || !valid_ptr_len(mat_ptr, total)
            || !valid_ptr_len(sector_codes_ptr, sec_len)
            || !valid_ptr_len(out_ptr, total)
            || !ranges_disjoint(mat_ptr, total, out_ptr, total)
        {
            return -1;
        }
        if total == 0 {
            return 0;
        }
        let mat = unsafe { std::slice::from_raw_parts(mat_ptr, total) };
        let codes = unsafe { std::slice::from_raw_parts(sector_codes_ptr, sec_len) };
        let out = unsafe { std::slice::from_raw_parts_mut(out_ptr, total) };
        out.copy_from_slice(mat);
        if n_groups == 0 {
            return 0;
        }
        let mut sums = vec![0.0; n_groups];
        let mut cnts = vec![0usize; n_groups];
        for r in 0..n_rows {
            sums.fill(0.0);
            cnts.fill(0);
            let row_off = r * n_cols;
            let row_codes = if is_static != 0 {
                codes
            } else {
                &codes[row_off..row_off + n_cols]
            };
            for c in 0..n_cols {
                let g = row_codes[c];
                let v = mat[row_off + c];
                if g >= 0 && (g as usize) < n_groups && !v.is_nan() {
                    let gi = g as usize;
                    sums[gi] += v;
                    cnts[gi] += 1;
                }
            }
            for c in 0..n_cols {
                let g = row_codes[c];
                if g >= 0 && (g as usize) < n_groups {
                    let gi = g as usize;
                    if cnts[gi] > 0 {
                        let v = mat[row_off + c];
                        if !v.is_nan() {
                            out[row_off + c] = v - sums[gi] / (cnts[gi] as f64);
                        }
                    }
                }
            }
        }
        0
    })
}

/// Rolling Fisher-Pearson sample skewness matching pandas `.rolling(w, min_periods=w).skew()`.
/// Returns `0.0` on constant windows (`var <= 1e-12`).
#[no_mangle]
pub extern "C" fn monika_ts_skew_2d_f64(
    mat_ptr: *const f64,
    n_rows: usize,
    n_cols: usize,
    window: usize,
    out_ptr: *mut f64,
    out_len: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        let Some(total) = n_rows.checked_mul(n_cols) else {
            return -1;
        };
        if window < 3
            || out_len != total
            || !valid_ptr_len(mat_ptr, total)
            || !valid_ptr_len(out_ptr, total)
            || !ranges_disjoint(mat_ptr, total, out_ptr, total)
        {
            return -1;
        }
        if total == 0 {
            return 0;
        }
        let mat = unsafe { std::slice::from_raw_parts(mat_ptr, total) };
        let out = unsafe { std::slice::from_raw_parts_mut(out_ptr, total) };
        out.fill(f64::NAN);
        if n_rows < window {
            return 0;
        }
        let wf = window as f64;
        let bias_adj = wf / ((wf - 1.0) * (wf - 2.0));
        for c in 0..n_cols {
            for r in (window - 1)..n_rows {
                let start = r + 1 - window;
                let mut sum = 0.0;
                let mut valid = true;
                for i in start..=r {
                    let v = mat[i * n_cols + c];
                    if !v.is_finite() {
                        valid = false;
                        break;
                    }
                    sum += v;
                }
                if !valid {
                    continue;
                }
                let mean = sum / wf;
                let mut m2 = 0.0;
                let mut m3 = 0.0;
                for i in start..=r {
                    let d = mat[i * n_cols + c] - mean;
                    let d2 = d * d;
                    m2 += d2;
                    m3 += d2 * d;
                }
                let var = m2 / (wf - 1.0);
                if !var.is_finite() {
                    continue;
                }
                if var <= 1e-12 {
                    out[r * n_cols + c] = 0.0;
                    continue;
                }
                let std = var.sqrt();
                out[r * n_cols + c] = bias_adj * (m3 / (std * std * std));
            }
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_cross_sectional_ops_and_inf_parity() {
        let mat = [
            1.0, 2.0, 2.0, f64::NAN,
            1.0, f64::INFINITY, 3.0, 4.0,
            5.0, 5.0, 5.0, 5.0,
        ];
        let mut out = [0.0; 12];
        assert_eq!(monika_cs_rank_2d_f64(mat.as_ptr(), 3, 4, out.as_mut_ptr(), 12), 0);
        assert!((out[0] - 1.0 / 3.0).abs() < 1e-12);
        assert!((out[1] - 2.5 / 3.0).abs() < 1e-12);
        assert!(out[3].is_nan());

        assert_eq!(monika_cs_zscore_2d_f64(mat.as_ptr(), 3, 4, out.as_mut_ptr(), 12), 0);
        assert!(out[4].is_nan() && out[5].is_nan()); // Inf row propagates NaN
        assert!(out[8].is_nan()); // zero std -> NaN

        assert_eq!(monika_cs_scale_2d_f64(mat.as_ptr(), 3, 4, 2.0, out.as_mut_ptr(), 12), 0);
        assert!((out[0] - 0.4).abs() < 1e-12);
        assert_eq!(out[4], 0.0); // finite / Inf = 0.0
        assert!(out[5].is_nan()); // Inf / Inf = NaN

        let codes = [0i32, 0, 1, 1];
        assert_eq!(monika_cs_indneutralize_2d_f64(mat.as_ptr(), codes.as_ptr(), 3, 4, 2, 1, out.as_mut_ptr(), 12), 0);
        assert!((out[0] + 0.5).abs() < 1e-12);
        assert!((out[1] - 0.5).abs() < 1e-12);

        let col = [1.0, 1.0, 1.0, 1.0, 2.0, 10.0];
        let mut sk = [0.0; 6];
        assert_eq!(monika_ts_skew_2d_f64(col.as_ptr(), 6, 1, 4, sk.as_mut_ptr(), 6), 0);
        assert_eq!(sk[3], 0.0);
        assert!(sk[5] > 0.0);
        assert_eq!(monika_ts_skew_2d_f64(core::ptr::null(), 0, 0, 4, core::ptr::null_mut(), 0), 0);
        assert_eq!(monika_ts_skew_2d_f64(col.as_ptr(), 6, 1, 2, sk.as_mut_ptr(), 6), -1);

        // Cover overflow, null, total=0, dynamic sector codes, zero/NaN scale, NaN/Inf skew
        assert_eq!(monika_cs_rank_2d_f64(mat.as_ptr(), usize::MAX, 2, out.as_mut_ptr(), 12), -1);
        assert_eq!(monika_cs_rank_2d_f64(core::ptr::null(), 2, 2, out.as_mut_ptr(), 4), -1);
        assert_eq!(monika_cs_rank_2d_f64(core::ptr::null(), 0, 0, core::ptr::null_mut(), 0), 0);
        let all_nan_row = [f64::NAN, f64::NAN];
        let mut o2 = [0.0; 2];
        assert_eq!(monika_cs_rank_2d_f64(all_nan_row.as_ptr(), 1, 2, o2.as_mut_ptr(), 2), 0);

        assert_eq!(monika_cs_zscore_2d_f64(mat.as_ptr(), usize::MAX, 2, out.as_mut_ptr(), 12), -1);
        assert_eq!(monika_cs_zscore_2d_f64(core::ptr::null(), 2, 2, out.as_mut_ptr(), 4), -1);
        assert_eq!(monika_cs_zscore_2d_f64(core::ptr::null(), 0, 0, core::ptr::null_mut(), 0), 0);

        assert_eq!(monika_cs_scale_2d_f64(mat.as_ptr(), usize::MAX, 2, 1.0, out.as_mut_ptr(), 12), -1);
        assert_eq!(monika_cs_scale_2d_f64(core::ptr::null(), 2, 2, 1.0, out.as_mut_ptr(), 4), -1);
        assert_eq!(monika_cs_scale_2d_f64(core::ptr::null(), 0, 0, 1.0, core::ptr::null_mut(), 0), 0);
        let zeros = [0.0, 0.0];
        assert_eq!(monika_cs_scale_2d_f64(zeros.as_ptr(), 1, 2, 1.0, o2.as_mut_ptr(), 2), 0);

        let dyn_codes = [0i32, 0, 1, 1, 1, 1, 0, 0, 0, 1, 0, 1];
        assert_eq!(monika_cs_indneutralize_2d_f64(mat.as_ptr(), dyn_codes.as_ptr(), 3, 4, 2, 0, out.as_mut_ptr(), 12), 0);
        assert_eq!(monika_cs_indneutralize_2d_f64(mat.as_ptr(), codes.as_ptr(), usize::MAX, 2, 2, 1, out.as_mut_ptr(), 12), -1);
        assert_eq!(monika_cs_indneutralize_2d_f64(core::ptr::null(), codes.as_ptr(), 2, 2, 2, 1, out.as_mut_ptr(), 4), -1);
        assert_eq!(monika_cs_indneutralize_2d_f64(core::ptr::null(), core::ptr::null(), 0, 0, 2, 1, core::ptr::null_mut(), 0), 0);
        assert_eq!(monika_cs_indneutralize_2d_f64(mat.as_ptr(), codes.as_ptr(), 3, 4, 0, 1, out.as_mut_ptr(), 12), 0);

        assert_eq!(monika_ts_skew_2d_f64(col.as_ptr(), usize::MAX, 2, 4, sk.as_mut_ptr(), 6), -1);
        assert_eq!(monika_ts_skew_2d_f64(col.as_ptr(), 2, 1, 4, sk.as_mut_ptr(), 2), 0);
        let bad_col = [1.0, f64::NAN, 3.0, 4.0, 1e308, -1e308, 1e308, -1e308];
        let mut sk8 = [0.0; 8];
        assert_eq!(monika_ts_skew_2d_f64(bad_col.as_ptr(), 8, 1, 4, sk8.as_mut_ptr(), 8), 0);
        // Group with all-NaN members (cnts==0) and NaN member inside valid group
        let nan_grp = [f64::NAN, 1.0, f64::NAN, f64::NAN];
        let mut og4 = [0.0; 4];
        assert_eq!(monika_cs_indneutralize_2d_f64(nan_grp.as_ptr(), [-1i32, 0, 1, 1].as_ptr(), 1, 4, 2, 1, og4.as_mut_ptr(), 4), 0);
        assert!(og4[0].is_nan() && og4[2].is_nan());
    }
}
