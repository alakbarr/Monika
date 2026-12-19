use crate::error::{MonikaError, Result};
use crate::statistics::rolling::{
    decay_linear, rolling_corr, ts_argmax, ts_argmin, ts_max, ts_mean, ts_min, ts_rank, ts_std, ts_sum,
};

fn build_two_stack_prod(arr: &[f64], window: usize) -> Result<Vec<f64>> {
    if window < 1 || arr.len() < window {
        return Err(MonikaError::InvalidWindow);
    }
    let n = arr.len();
    let mut out = vec![f64::NAN; n];
    // Two-stack monotonic/monoid queue: exact O(N) sliding product with zero division drift.
    let mut in_stack: Vec<(f64, f64, bool)> = Vec::with_capacity(window);
    let mut out_stack: Vec<(f64, bool)> = Vec::with_capacity(window);

    for (i, &val) in arr.iter().enumerate() {
        let (p_prev, f_prev) = in_stack.last().map(|x| (x.1, x.2)).unwrap_or((1.0, true));
        let vf = val.is_finite();
        let all_f = f_prev && vf;
        let p_new = if all_f { p_prev * val } else { 0.0 };
        in_stack.push((val, p_new, all_f));

        if i >= window {
            if out_stack.is_empty() {
                let mut acc_p = 1.0;
                let mut acc_f = true;
                while let Some((raw, _, _)) = in_stack.pop() {
                    acc_f = acc_f && raw.is_finite();
                    acc_p = if acc_f { raw * acc_p } else { 0.0 };
                    out_stack.push((acc_p, acc_f));
                }
            }
            out_stack.pop();
        }

        if i >= window - 1 {
            let (in_p, in_f) = in_stack.last().map(|x| (x.1, x.2)).unwrap_or((1.0, true));
            let (out_p, out_f) = out_stack.last().copied().unwrap_or((1.0, true));
            out[i] = if in_f && out_f { out_p * in_p } else { f64::NAN };
        }
    }
    Ok(out)
}

pub fn ts_prod(arr: &[f64], window: usize) -> Result<Vec<f64>> {
    build_two_stack_prod(arr, window)
}

pub fn rolling_cov(x: &[f64], y: &[f64], window: usize) -> Result<Vec<f64>> {
    if x.len() != y.len() {
        return Err(MonikaError::InvalidDimensions("rolling_cov slice lengths must match".into()));
    }
    if window < 2 || x.len() < window {
        return Err(MonikaError::InvalidWindow);
    }
    let n = x.len();
    let mut out = vec![f64::NAN; n];
    let w_f64 = window as f64;
    let denom = (window - 1) as f64;
    let mut last_bad: Option<usize> = None;

    for i in 0..n {
        if !x[i].is_finite() || !y[i].is_finite() {
            last_bad = Some(i);
        }
        if i + 1 < window {
            continue;
        }
        let start = i + 1 - window;
        if let Some(bad) = last_bad {
            if bad >= start {
                continue;
            }
        }
        let xw = &x[start..=i];
        let yw = &y[start..=i];
        let mx = xw.iter().sum::<f64>() / w_f64;
        let my = yw.iter().sum::<f64>() / w_f64;
        let mut num = 0.0;
        for k in 0..window {
            num += (xw[k] - mx) * (yw[k] - my);
        }
        out[i] = num / denom;
    }
    Ok(out)
}

fn validate_2d_shape(len: usize, n_rows: usize, n_cols: usize, ctx: &str) -> Result<usize> {
    if n_rows == 0 || n_cols == 0 {
        return Err(MonikaError::InvalidDimensions(format!("{ctx} dimensions must be > 0")));
    }
    let total = n_rows
        .checked_mul(n_cols)
        .ok_or_else(|| MonikaError::InvalidDimensions(format!("{ctx} shape overflow")))?;
    if len != total {
        return Err(MonikaError::InvalidDimensions(format!("{ctx} length mismatch")));
    }
    Ok(total)
}

pub fn ts_op_2d(data: &[f64], n_rows: usize, n_cols: usize, window: usize, op_code: u32) -> Result<Vec<f64>> {
    let total = validate_2d_shape(data.len(), n_rows, n_cols, "ts_op_2d")?;
    let min_w = if op_code == 6 { 2 } else { 1 };
    if op_code > 9 {
        return Err(MonikaError::InvalidDimensions("ts_op_2d invalid op_code".into()));
    }
    if window < min_w || n_rows < window {
        return Err(MonikaError::InvalidWindow);
    }

    let mut out = vec![f64::NAN; total];
    let n_threads = crate::parallel::resolve_thread_count(n_cols, 4);
    let cols_per_chunk = n_cols.div_ceil(n_threads);
    let had_err = std::sync::atomic::AtomicBool::new(false);
    std::thread::scope(|s| {
        for (ci, out_chunk) in out.chunks_mut(cols_per_chunk * n_rows).enumerate() {
            let c_base = ci * cols_per_chunk;
            let c_cnt = out_chunk.len() / n_rows;
            let err_ref = &had_err;
            s.spawn(move || {
                for lc in 0..c_cnt {
                    let c = c_base + lc;
                    let col = &data[c * n_rows..(c + 1) * n_rows];
                    let res = match op_code {
                        0 => ts_rank(col, window),
                        1 => decay_linear(col, window),
                        2 => ts_argmax(col, window),
                        3 => ts_argmin(col, window),
                        4 => ts_mean(col, window),
                        5 => ts_sum(col, window),
                        6 => ts_std(col, window),
                        7 => ts_max(col, window),
                        8 => ts_min(col, window),
                        _ => ts_prod(col, window),
                    };
                    match res {
                        Ok(col_res) => out_chunk[lc * n_rows..(lc + 1) * n_rows].copy_from_slice(&col_res),
                        Err(_) => {
                            err_ref.store(true, std::sync::atomic::Ordering::Relaxed);
                            return;
                        }
                    }
                }
            });
        }
    });
    if had_err.load(std::sync::atomic::Ordering::Relaxed) {
        return Err(MonikaError::InvalidWindow);
    }
    Ok(out)
}

pub fn ts_pair_2d(
    x: &[f64],
    y: &[f64],
    n_rows: usize,
    n_cols: usize,
    window: usize,
    op_code: u32,
) -> Result<Vec<f64>> {
    let total = validate_2d_shape(x.len(), n_rows, n_cols, "ts_pair_2d")?;
    if y.len() != total {
        return Err(MonikaError::InvalidDimensions("ts_pair_2d y length mismatch".into()));
    }
    if op_code > 1 {
        return Err(MonikaError::InvalidDimensions("ts_pair_2d invalid op_code".into()));
    }
    if window < 2 || n_rows < window {
        return Err(MonikaError::InvalidWindow);
    }

    let mut out = vec![f64::NAN; total];
    let n_threads = crate::parallel::resolve_thread_count(n_cols, 4);
    let cols_per_chunk = n_cols.div_ceil(n_threads);
    let had_err = std::sync::atomic::AtomicBool::new(false);
    std::thread::scope(|s| {
        for (ci, out_chunk) in out.chunks_mut(cols_per_chunk * n_rows).enumerate() {
            let c_base = ci * cols_per_chunk;
            let c_cnt = out_chunk.len() / n_rows;
            let err_ref = &had_err;
            s.spawn(move || {
                for lc in 0..c_cnt {
                    let c = c_base + lc;
                    let start = c * n_rows;
                    let end = start + n_rows;
                    let xc = &x[start..end];
                    let yc = &y[start..end];
                    let res = if op_code == 0 {
                        rolling_corr(xc, yc, window)
                    } else {
                        rolling_cov(xc, yc, window)
                    };
                    match res {
                        Ok(col_res) => out_chunk[lc * n_rows..(lc + 1) * n_rows].copy_from_slice(&col_res),
                        Err(_) => {
                            err_ref.store(true, std::sync::atomic::Ordering::Relaxed);
                            return;
                        }
                    }
                }
            });
        }
    });
    if had_err.load(std::sync::atomic::Ordering::Relaxed) {
        return Err(MonikaError::InvalidWindow);
    }
    Ok(out)
}

pub fn ts_resi_rsqr_2d(data: &[f64], n_rows: usize, n_cols: usize, window: usize) -> Result<(Vec<f64>, Vec<f64>)> {
    let total = validate_2d_shape(data.len(), n_rows, n_cols, "ts_resi_rsqr_2d")?;
    if window < 2 || n_rows < window {
        return Err(MonikaError::InvalidWindow);
    }

    let w_f64 = window as f64;
    let x_mean = (w_f64 - 1.0) / 2.0;
    let mut x_dm = Vec::with_capacity(window);
    let mut sum_x_dm2 = 0.0;
    for k in 0..window {
        let d = (k as f64) - x_mean;
        x_dm.push(d);
        sum_x_dm2 += d * d;
    }

    let mut resi_all = vec![f64::NAN; total];
    let mut rsqr_all = vec![f64::NAN; total];

    for c in 0..n_cols {
        let col_off = c * n_rows;
        let col = &data[col_off..col_off + n_rows];
        let mut last_bad: Option<usize> = None;

        for i in 0..n_rows {
            if !col[i].is_finite() {
                last_bad = Some(i);
            }
            if i + 1 < window {
                continue;
            }
            let start = i + 1 - window;
            if let Some(bad) = last_bad {
                if bad >= start {
                    continue;
                }
            }
            let win = &col[start..=i];
            let y_mean = win.iter().sum::<f64>() / w_f64;
            let mut cov_xy = 0.0;
            let mut ss_tot = 0.0;
            for k in 0..window {
                let dy = win[k] - y_mean;
                cov_xy += dy * x_dm[k];
                ss_tot += dy * dy;
            }
            let slope = cov_xy / sum_x_dm2;
            let intercept = y_mean - slope * x_mean;
            let y_pred = intercept + slope * (w_f64 - 1.0);
            resi_all[col_off + i] = win[window - 1] - y_pred;
            let denom = sum_x_dm2 * ss_tot;
            let r2 = if denom > 1e-12 {
                ((cov_xy * cov_xy) / denom).clamp(0.0, 1.0)
            } else {
                0.0
            };
            rsqr_all[col_off + i] = r2;
        }
    }

    Ok((resi_all, rsqr_all))
}

#[no_mangle]
pub extern "C" fn monika_ts_op_2d_f64(
    data_ptr: *const f64,
    n_rows: usize,
    n_cols: usize,
    window: usize,
    op_code: u32,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if data_ptr.is_null() || out_ptr.is_null() || n_rows == 0 || n_cols == 0 {
            return -1;
        }
        let Some(total) = n_rows.checked_mul(n_cols) else {
            return -1;
        };
        let data = unsafe { std::slice::from_raw_parts(data_ptr, total) };
        let out = unsafe { std::slice::from_raw_parts_mut(out_ptr, total) };
        match ts_op_2d(data, n_rows, n_cols, window, op_code) {
            Ok(res) => {
                out.copy_from_slice(&res);
                0
            }
            Err(_) => -1,
        }
    })
}

#[no_mangle]
pub extern "C" fn monika_ts_pair_2d_f64(
    x_ptr: *const f64,
    y_ptr: *const f64,
    n_rows: usize,
    n_cols: usize,
    window: usize,
    op_code: u32,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if x_ptr.is_null() || y_ptr.is_null() || out_ptr.is_null() || n_rows == 0 || n_cols == 0 {
            return -1;
        }
        let Some(total) = n_rows.checked_mul(n_cols) else {
            return -1;
        };
        let x = unsafe { std::slice::from_raw_parts(x_ptr, total) };
        let y = unsafe { std::slice::from_raw_parts(y_ptr, total) };
        let out = unsafe { std::slice::from_raw_parts_mut(out_ptr, total) };
        match ts_pair_2d(x, y, n_rows, n_cols, window, op_code) {
            Ok(res) => {
                out.copy_from_slice(&res);
                0
            }
            Err(_) => -1,
        }
    })
}

#[no_mangle]
pub extern "C" fn monika_ts_resi_rsqr_f64(
    data_ptr: *const f64,
    n_rows: usize,
    n_cols: usize,
    window: usize,
    out_resi_ptr: *mut f64,
    out_rsqr_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if data_ptr.is_null() || out_resi_ptr.is_null() || out_rsqr_ptr.is_null() || n_rows == 0 || n_cols == 0 {
            return -1;
        }
        let Some(total) = n_rows.checked_mul(n_cols) else {
            return -1;
        };
        let data = unsafe { std::slice::from_raw_parts(data_ptr, total) };
        let out_resi = unsafe { std::slice::from_raw_parts_mut(out_resi_ptr, total) };
        let out_rsqr = unsafe { std::slice::from_raw_parts_mut(out_rsqr_ptr, total) };
        match ts_resi_rsqr_2d(data, n_rows, n_cols, window) {
            Ok((resi, rsqr)) => {
                out_resi.copy_from_slice(&resi);
                out_rsqr.copy_from_slice(&rsqr);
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
    fn test_ts_prod_and_rolling_cov_math_and_errors() {
        let p1 = ts_prod(&[2.0, 3.0, 4.0], 1).unwrap();
        assert_eq!(p1, vec![2.0, 3.0, 4.0]);

        let p2 = ts_prod(&[2.0, 0.0, 3.0, 4.0], 2).unwrap();
        assert!(p2[0].is_nan());
        assert_eq!(p2[1], 0.0);
        assert_eq!(p2[2], 0.0);
        assert_eq!(p2[3], 12.0);

        let p_nan = ts_prod(&[2.0, f64::NAN, 4.0, 5.0], 2).unwrap();
        assert!(p_nan[0].is_nan() && p_nan[1].is_nan() && p_nan[2].is_nan());
        assert_eq!(p_nan[3], 20.0);

        assert!(ts_prod(&[1.0], 0).is_err());
        assert!(ts_prod(&[1.0], 2).is_err());

        let x = [1.0, 2.0, 3.0, 4.0, 5.0];
        let y = [2.0, 4.0, 6.0, 8.0, 10.0];
        let cov = rolling_cov(&x, &y, 3).unwrap();
        assert!(cov[0].is_nan() && cov[1].is_nan());
        assert!((cov[2] - 2.0).abs() < 1e-12);
        assert!((cov[4] - 2.0).abs() < 1e-12);

        let cov_nan = rolling_cov(&[1.0, f64::NAN, 3.0, 4.0, 5.0], &y, 2).unwrap();
        assert!(cov_nan[0].is_nan() && cov_nan[1].is_nan() && cov_nan[2].is_nan());
        assert!((cov_nan[3] - 1.0).abs() < 1e-12);

        let cov_ynan = rolling_cov(&x, &[2.0, f64::INFINITY, 6.0, 8.0, 10.0], 2).unwrap();
        assert!(cov_ynan[1].is_nan() && cov_ynan[2].is_nan());

        assert!(rolling_cov(&[1.0], &[1.0, 2.0], 2).is_err());
        assert!(rolling_cov(&[1.0, 2.0], &[1.0, 2.0], 1).is_err());
        assert!(rolling_cov(&[1.0, 2.0], &[1.0, 2.0], 3).is_err());
    }

    #[test]
    fn test_ts_op_2d_all_op_codes_and_c_abi_guards() {
        let col_major = [1.0, 2.0, 3.0, 4.0, 10.0, 20.0, 30.0, 40.0];
        for op in 0..=9 {
            let res = ts_op_2d(&col_major, 4, 2, 2, op).unwrap();
            assert_eq!(res.len(), 8);
            assert!(res[0].is_nan() && res[4].is_nan());
            assert!(res[3].is_finite() && res[7].is_finite());
        }

        assert!(ts_op_2d(&[], 0, 1, 1, 4).is_err());
        assert!(ts_op_2d(&[], 1, 0, 1, 4).is_err());
        assert!(ts_op_2d(&col_major, usize::MAX, 2, 2, 4).is_err());
        assert!(ts_op_2d(&col_major, 3, 2, 2, 4).is_err());
        assert!(ts_op_2d(&col_major, 4, 2, 2, 10).is_err());
        assert!(ts_op_2d(&col_major, 4, 2, 1, 6).is_err());
        assert!(ts_op_2d(&col_major, 4, 2, 5, 4).is_err());

        let mut out = [0.0; 8];
        assert_eq!(monika_ts_op_2d_f64(col_major.as_ptr(), 4, 2, 2, 4, out.as_mut_ptr()), 0);
        assert!((out[3] - 3.5).abs() < 1e-12 && (out[7] - 35.0).abs() < 1e-12);
        assert_eq!(monika_ts_op_2d_f64(std::ptr::null(), 4, 2, 2, 4, out.as_mut_ptr()), -1);
        assert_eq!(monika_ts_op_2d_f64(col_major.as_ptr(), 4, 2, 2, 4, std::ptr::null_mut()), -1);
        assert_eq!(monika_ts_op_2d_f64(col_major.as_ptr(), 0, 2, 2, 4, out.as_mut_ptr()), -1);
        assert_eq!(monika_ts_op_2d_f64(col_major.as_ptr(), 4, 0, 2, 4, out.as_mut_ptr()), -1);
        assert_eq!(monika_ts_op_2d_f64(col_major.as_ptr(), usize::MAX, 2, 2, 4, out.as_mut_ptr()), -1);
        assert_eq!(monika_ts_op_2d_f64(col_major.as_ptr(), 4, 2, 2, 99, out.as_mut_ptr()), -1);
    }

    #[test]
    fn test_ts_pair_2d_and_resi_rsqr_2d() {
        let x = [1.0, 2.0, 3.0, 4.0, 2.0, 4.0, 6.0, 8.0];
        let y = [2.0, 4.0, 6.0, 8.0, 1.0, 2.0, 3.0, 4.0];
        let corr = ts_pair_2d(&x, &y, 4, 2, 3, 0).unwrap();
        let cov = ts_pair_2d(&x, &y, 4, 2, 3, 1).unwrap();
        assert!((corr[3] - 1.0).abs() < 1e-12 && (corr[7] - 1.0).abs() < 1e-12);
        assert!((cov[3] - 2.0).abs() < 1e-12 && (cov[7] - 2.0).abs() < 1e-12);

        assert!(ts_pair_2d(&x, &y[..4], 4, 2, 3, 0).is_err());
        assert!(ts_pair_2d(&x, &y, 4, 2, 3, 2).is_err());
        assert!(ts_pair_2d(&x, &y, 4, 2, 1, 0).is_err());
        assert!(ts_pair_2d(&x, &y, 4, 2, 5, 1).is_err());

        let mut out = [0.0; 8];
        assert_eq!(monika_ts_pair_2d_f64(x.as_ptr(), y.as_ptr(), 4, 2, 3, 1, out.as_mut_ptr()), 0);
        assert_eq!(monika_ts_pair_2d_f64(std::ptr::null(), y.as_ptr(), 4, 2, 3, 0, out.as_mut_ptr()), -1);
        assert_eq!(monika_ts_pair_2d_f64(x.as_ptr(), std::ptr::null(), 4, 2, 3, 0, out.as_mut_ptr()), -1);
        assert_eq!(monika_ts_pair_2d_f64(x.as_ptr(), y.as_ptr(), 4, 2, 3, 0, std::ptr::null_mut()), -1);
        assert_eq!(monika_ts_pair_2d_f64(x.as_ptr(), y.as_ptr(), 0, 2, 3, 0, out.as_mut_ptr()), -1);
        assert_eq!(monika_ts_pair_2d_f64(x.as_ptr(), y.as_ptr(), 4, 0, 3, 0, out.as_mut_ptr()), -1);
        assert_eq!(monika_ts_pair_2d_f64(x.as_ptr(), y.as_ptr(), usize::MAX, 2, 3, 0, out.as_mut_ptr()), -1);
        assert_eq!(monika_ts_pair_2d_f64(x.as_ptr(), y.as_ptr(), 4, 2, 1, 0, out.as_mut_ptr()), -1);

        // Resi & R^2: linear trend, flat zero-variance, and NaN skip
        let reg_data = [
            1.0, 2.0, 3.0, 4.0, // perfect line
            5.0, 5.0, 5.0, 5.0, // flat -> resi=0, rsqr=0
            1.0, f64::NAN, 3.0, 4.0, // NaN skips invalid windows
        ];
        let (resi, rsqr) = ts_resi_rsqr_2d(&reg_data, 4, 3, 3).unwrap();
        assert!(resi[0].is_nan() && resi[1].is_nan());
        assert!(resi[2].abs() < 1e-12 && (rsqr[2] - 1.0).abs() < 1e-12);
        assert!(resi[6].abs() < 1e-12 && rsqr[6].abs() < 1e-12);
        assert!(resi[10].is_nan() && resi[11].is_nan());

        assert!(ts_resi_rsqr_2d(&reg_data, 4, 3, 1).is_err());
        assert!(ts_resi_rsqr_2d(&reg_data, 4, 3, 5).is_err());

        let mut out_resi = [0.0; 12];
        let mut out_rsqr = [0.0; 12];
        assert_eq!(
            monika_ts_resi_rsqr_f64(reg_data.as_ptr(), 4, 3, 3, out_resi.as_mut_ptr(), out_rsqr.as_mut_ptr()),
            0
        );
        assert!(out_resi[2].abs() < 1e-12);
        assert_eq!(monika_ts_resi_rsqr_f64(std::ptr::null(), 4, 3, 3, out_resi.as_mut_ptr(), out_rsqr.as_mut_ptr()), -1);
        assert_eq!(monika_ts_resi_rsqr_f64(reg_data.as_ptr(), 4, 3, 3, std::ptr::null_mut(), out_rsqr.as_mut_ptr()), -1);
        assert_eq!(monika_ts_resi_rsqr_f64(reg_data.as_ptr(), 4, 3, 3, out_resi.as_mut_ptr(), std::ptr::null_mut()), -1);
        assert_eq!(monika_ts_resi_rsqr_f64(reg_data.as_ptr(), 0, 3, 3, out_resi.as_mut_ptr(), out_rsqr.as_mut_ptr()), -1);
        assert_eq!(monika_ts_resi_rsqr_f64(reg_data.as_ptr(), 4, 0, 3, out_resi.as_mut_ptr(), out_rsqr.as_mut_ptr()), -1);
        assert_eq!(
            monika_ts_resi_rsqr_f64(reg_data.as_ptr(), usize::MAX, 3, 3, out_resi.as_mut_ptr(), out_rsqr.as_mut_ptr()),
            -1
        );
        assert_eq!(monika_ts_resi_rsqr_f64(reg_data.as_ptr(), 4, 3, 1, out_resi.as_mut_ptr(), out_rsqr.as_mut_ptr()), -1);
    }
}
