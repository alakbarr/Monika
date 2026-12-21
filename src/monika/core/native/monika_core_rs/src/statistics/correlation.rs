use crate::error::ffi_guard_i32;
use crate::ffi_check::valid_ptr_len;

#[no_mangle]
pub extern "C" fn monika_pearson_pair_f64(
    a_ptr: *const f64,
    b_ptr: *const f64,
    n: usize,
    out_corr_ptr: *mut f64,
) -> i32 {
    ffi_guard_i32(&mut || {
        if !valid_ptr_len(a_ptr, n) || !valid_ptr_len(b_ptr, n) || !valid_ptr_len(out_corr_ptr, 1) {
            return -1;
        }
        if n < 2 {
            unsafe { *out_corr_ptr = 0.0 };
            return 0;
        }
        let a = unsafe { std::slice::from_raw_parts(a_ptr, n) };
        let b = unsafe { std::slice::from_raw_parts(b_ptr, n) };
        if a.iter().any(|v| !v.is_finite()) || b.iter().any(|v| !v.is_finite()) {
            return -1;
        }
        let nf = n as f64;
        let ma = a.iter().sum::<f64>() / nf;
        let mb = b.iter().sum::<f64>() / nf;
        let mut cov = 0.0;
        let mut va = 0.0;
        let mut vb = 0.0;
        for i in 0..n {
            let da = a[i] - ma;
            let db = b[i] - mb;
            cov += da * db;
            va += da * da;
            vb += db * db;
        }
        let denom = (va * vb).sqrt();
        let corr = if denom == 0.0 {
            0.0
        } else {
            ((cov / denom) * 10000.0).round() / 10000.0
        };
        unsafe { *out_corr_ptr = corr.clamp(-1.0, 1.0) };
        0
    })
}

fn ewma_corr_slice(a: &[f64], b: &[f64], span: usize, min_periods: usize) -> f64 {
    let alpha = 2.0 / ((span as f64) + 1.0);
    let decay = 1.0 - alpha;
    let mut sum_wt = 0.0_f64;
    let mut sum_wt2 = 0.0_f64;
    let mut mean_x = 0.0_f64;
    let mut mean_y = 0.0_f64;
    let mut cov_xy = 0.0_f64;
    let mut var_x = 0.0_f64;
    let mut var_y = 0.0_f64;
    let mut nobs = 0usize;
    let mut pending_decay = 1.0_f64;

    for i in 0..a.len() {
        let x = a[i];
        let y = b[i];
        if !x.is_finite() || !y.is_finite() {
            if nobs > 0 {
                pending_decay *= decay;
            }
            continue;
        }
        nobs += 1;
        if nobs == 1 {
            mean_x = x;
            mean_y = y;
            sum_wt = 1.0;
            sum_wt2 = 1.0;
            pending_decay = 1.0;
        } else {
            let step_decay = pending_decay * decay;
            pending_decay = 1.0;
            sum_wt *= step_decay;
            sum_wt2 *= step_decay * step_decay;
            sum_wt += 1.0;
            sum_wt2 += 1.0;
            let dx = x - mean_x;
            let dy = y - mean_y;
            mean_x += dx / sum_wt;
            mean_y += dy / sum_wt;
            let dx2 = x - mean_x;
            let dy2 = y - mean_y;
            cov_xy = step_decay * cov_xy + dx * dy2;
            var_x = step_decay * var_x + dx * dx2;
            var_y = step_decay * var_y + dy * dy2;
        }
    }

    let mp = min_periods.max(2);
    if nobs < mp {
        return f64::NAN;
    }
    let denom_wt = sum_wt - sum_wt2 / sum_wt;
    if denom_wt <= 0.0 || var_x <= 0.0 || var_y <= 0.0 {
        return f64::NAN;
    }
    let d = (var_x * var_y).sqrt();
    if d > 0.0 && d.is_finite() {
        (cov_xy / d).clamp(-1.0, 1.0)
    } else {
        f64::NAN
    }
}

/// Exact parity with pandas `s1.ewm(span=span, min_periods=min_periods, adjust=True).corr(s2).iloc[-1]`.
#[no_mangle]
pub extern "C" fn monika_ewma_corr_pair_f64(
    a_ptr: *const f64,
    b_ptr: *const f64,
    n: usize,
    span: usize,
    min_periods: usize,
    out_corr_ptr: *mut f64,
) -> i32 {
    ffi_guard_i32(&mut || {
        if span == 0 || !valid_ptr_len(a_ptr, n) || !valid_ptr_len(b_ptr, n) || !valid_ptr_len(out_corr_ptr, 1) {
            return -1;
        }
        if n == 0 {
            unsafe { *out_corr_ptr = f64::NAN };
            return 0;
        }
        let a = unsafe { std::slice::from_raw_parts(a_ptr, n) };
        let b = unsafe { std::slice::from_raw_parts(b_ptr, n) };
        unsafe { *out_corr_ptr = ewma_corr_slice(a, b, span, min_periods) };
        0
    })
}

/// Symmetric pairwise EWMA correlation matrix on row-major `(n_rows, n_cols)` input.
#[no_mangle]
pub extern "C" fn monika_ewma_corr_matrix_f64(
    returns_mat_ptr: *const f64,
    n_rows: usize,
    n_cols: usize,
    span: usize,
    min_periods: usize,
    out_corr_mat_ptr: *mut f64,
    out_len: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        let Some(in_total) = n_rows.checked_mul(n_cols) else {
            return -1;
        };
        let Some(out_total) = n_cols.checked_mul(n_cols) else {
            return -1;
        };
        if span == 0
            || out_len != out_total
            || !valid_ptr_len(returns_mat_ptr, in_total)
            || !valid_ptr_len(out_corr_mat_ptr, out_total)
        {
            return -1;
        }
        if out_total == 0 {
            return 0;
        }
        let mat = if in_total == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(returns_mat_ptr, in_total) }
        };
        let out = unsafe { std::slice::from_raw_parts_mut(out_corr_mat_ptr, out_total) };
        out.fill(f64::NAN);
        let mut cols: Vec<Vec<f64>> = vec![Vec::with_capacity(n_rows); n_cols];
        for r in 0..n_rows {
            let row = &mat[r * n_cols..(r + 1) * n_cols];
            for c in 0..n_cols {
                cols[c].push(row[c]);
            }
        }
        for i in 0..n_cols {
            let diag_valid = cols[i].iter().filter(|v| v.is_finite()).count() >= min_periods.max(2);
            if diag_valid {
                out[i * n_cols + i] = 1.0;
            }
            for j in (i + 1)..n_cols {
                let c = ewma_corr_slice(&cols[i], &cols[j], span, min_periods);
                out[i * n_cols + j] = c;
                out[j * n_cols + i] = c;
            }
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_pearson_and_ewma_corr() {
        let a = [1.0, 2.0, f64::NAN, 4.0, 5.0, 6.0];
        let b = [2.0, 4.0, 6.0, 8.0, 10.0, 12.0];
        let mut corr = 0.0;
        assert_eq!(monika_ewma_corr_pair_f64(a.as_ptr(), b.as_ptr(), 6, 4, 2, &mut corr), 0);
        assert!((corr - 1.0).abs() < 1e-12);
        let mat = [
            1.0, 2.0, 1.0,
            2.0, 4.0, 0.5,
            3.0, 6.0, 0.2,
            4.0, 8.0, 0.1,
        ];
        let mut omat = [0.0; 9];
        assert_eq!(monika_ewma_corr_matrix_f64(mat.as_ptr(), 4, 3, 3, 2, omat.as_mut_ptr(), 9), 0);
        assert!((omat[1] - 1.0).abs() < 1e-12);
        assert_eq!(omat[1], omat[3]);
        assert_eq!(monika_ewma_corr_pair_f64(a.as_ptr(), b.as_ptr(), 6, 0, 2, &mut corr), -1);

        // Pearson happy, n<2, zero-variance, NaN, null ptr
        assert_eq!(monika_pearson_pair_f64(b.as_ptr(), b.as_ptr(), b.len(), &mut corr), 0);
        assert!((corr - 1.0).abs() < 1e-12);
        assert_eq!(monika_pearson_pair_f64(b.as_ptr(), b.as_ptr(), 1, &mut corr), 0);
        assert_eq!(corr, 0.0);
        let const_v = [5.0, 5.0, 5.0];
        assert_eq!(monika_pearson_pair_f64(const_v.as_ptr(), const_v.as_ptr(), 3, &mut corr), 0);
        assert_eq!(corr, 0.0);
        assert_eq!(monika_pearson_pair_f64(a.as_ptr(), b.as_ptr(), 6, &mut corr), -1);
        assert_eq!(monika_pearson_pair_f64(std::ptr::null(), b.as_ptr(), 3, &mut corr), -1);

        // EWMA edge/error branches: n=0, leading NaN, insufficient nobs, constant series, null/overflow
        assert_eq!(monika_ewma_corr_pair_f64(a.as_ptr(), b.as_ptr(), 0, 4, 2, &mut corr), 0);
        assert!(corr.is_nan());
        let lead_nan = [f64::NAN, 1.0, 2.0, 3.0];
        let y_short = [1.0, 2.0, 3.0, 4.0];
        assert_eq!(monika_ewma_corr_pair_f64(lead_nan.as_ptr(), y_short.as_ptr(), 4, 3, 2, &mut corr), 0);
        assert!((corr - 1.0).abs() < 1e-12);
        assert_eq!(monika_ewma_corr_pair_f64(y_short.as_ptr(), y_short.as_ptr(), 1, 3, 2, &mut corr), 0);
        assert!(corr.is_nan());
        assert_eq!(monika_ewma_corr_pair_f64(const_v.as_ptr(), const_v.as_ptr(), 3, 3, 2, &mut corr), 0);
        assert!(corr.is_nan());
        assert_eq!(monika_ewma_corr_pair_f64(std::ptr::null(), y_short.as_ptr(), 3, 3, 2, &mut corr), -1);
        let huge = [1e308, -1e308, 1e308];
        let huge2 = [1e308, -1e308, 1e308];
        assert_eq!(monika_ewma_corr_pair_f64(huge.as_ptr(), huge2.as_ptr(), 3, 3, 2, &mut corr), 0);
        assert!(corr.is_nan());

        // EWMA matrix edge/error branches: 0 cols, 0 rows, wrong out_len, overflow, invalid span
        assert_eq!(monika_ewma_corr_matrix_f64(std::ptr::null(), 0, 0, 3, 2, std::ptr::null_mut(), 0), 0);
        let mut o1 = [0.0; 1];
        assert_eq!(monika_ewma_corr_matrix_f64(std::ptr::null(), 0, 1, 3, 2, o1.as_mut_ptr(), 1), 0);
        assert!(o1[0].is_nan());
        assert_eq!(monika_ewma_corr_matrix_f64(mat.as_ptr(), 4, 3, 3, 2, omat.as_mut_ptr(), 5), -1);
        assert_eq!(monika_ewma_corr_matrix_f64(mat.as_ptr(), usize::MAX, 2, 3, 2, omat.as_mut_ptr(), 4), -1);
        assert_eq!(monika_ewma_corr_matrix_f64(mat.as_ptr(), 1, usize::MAX, 3, 2, omat.as_mut_ptr(), 0), -1);
    }
}
