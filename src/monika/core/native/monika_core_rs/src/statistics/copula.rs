use crate::error::{ffi_guard, MonikaError, Result};
use std::slice;

#[inline]
fn normalize_finite(v: f64) -> Result<f64> {
    if !v.is_finite() {
        return Err(MonikaError::MathError("Non-finite input in copula kernel".into()));
    }
    Ok(if v == 0.0 { 0.0 } else { v })
}

fn merge_sort_count_inversions(arr: &mut [f64], scratch: &mut [f64]) -> i128 {
    let n = arr.len();
    if n < 2 {
        return 0;
    }
    let mid = n / 2;
    let mut inv = merge_sort_count_inversions(&mut arr[..mid], &mut scratch[..mid])
        + merge_sort_count_inversions(&mut arr[mid..], &mut scratch[mid..]);

    scratch[..n].copy_from_slice(arr);
    let mut i = 0;
    let mut j = mid;
    let mut k = 0;
    while i < mid && j < n {
        // Ties in y are neither concordant nor discordant (count strictly less right < left)
        if scratch[j] < scratch[i] {
            arr[k] = scratch[j];
            inv += (mid - i) as i128;
            j += 1;
        } else {
            arr[k] = scratch[i];
            i += 1;
        }
        k += 1;
    }
    while i < mid {
        arr[k] = scratch[i];
        i += 1;
        k += 1;
    }
    while j < n {
        arr[k] = scratch[j];
        j += 1;
        k += 1;
    }
    inv
}

/// Compute exact Kendall's tau-a `(C - D) / (n * (n - 1) / 2)` in O(N log N) via Knight's algorithm.
pub fn kendall_tau_a(x: &[f64], y: &[f64]) -> Result<f64> {
    if x.len() != y.len() {
        return Err(MonikaError::InvalidDimensions("x and y length mismatch".into()));
    }
    let n = x.len();
    if n == 0 {
        return Err(MonikaError::EmptyInput);
    }
    if n == 1 {
        let _ = normalize_finite(x[0])?;
        let _ = normalize_finite(y[0])?;
        return Ok(0.0);
    }

    let mut pairs: Vec<(f64, f64)> = Vec::with_capacity(n);
    for (&xv, &yv) in x.iter().zip(y.iter()) {
        pairs.push((normalize_finite(xv)?, normalize_finite(yv)?));
    }
    pairs.sort_by(|a, b| a.0.total_cmp(&b.0).then_with(|| a.1.total_cmp(&b.1)));

    let mut t_x: i128 = 0;
    let mut t_xy: i128 = 0;
    let mut i = 0;
    while i < n {
        let x_val = pairs[i].0;
        let mut j = i + 1;
        while j < n && pairs[j].0 == x_val {
            j += 1;
        }
        let run_x = (j - i) as i128;
        if run_x > 1 {
            t_x += run_x * (run_x - 1) / 2;
            let mut k = i;
            while k < j {
                let y_val = pairs[k].1;
                let mut l = k + 1;
                while l < j && pairs[l].1 == y_val {
                    l += 1;
                }
                let run_xy = (l - k) as i128;
                if run_xy > 1 {
                    t_xy += run_xy * (run_xy - 1) / 2;
                }
                k = l;
            }
        }
        i = j;
    }

    let mut ys: Vec<f64> = pairs.into_iter().map(|(_, yv)| yv).collect();
    let mut scratch = vec![0.0_f64; n];
    let discordant = merge_sort_count_inversions(&mut ys, &mut scratch);

    let mut t_y: i128 = 0;
    let mut yi = 0;
    while yi < n {
        let y_val = ys[yi];
        let mut yj = yi + 1;
        while yj < n && ys[yj] == y_val {
            yj += 1;
        }
        let run_y = (yj - yi) as i128;
        if run_y > 1 {
            t_y += run_y * (run_y - 1) / 2;
        }
        yi = yj;
    }

    let m = (n as i128) * ((n as i128) - 1) / 2;
    let num = m - t_x - t_y + t_xy - 2 * discordant;
    Ok((num as f64) / (m as f64))
}

/// Compute 1-based average ranks matching pandas.Series.rank(method="average") in O(N log N).
pub fn average_ranks(arr: &[f64]) -> Result<Vec<f64>> {
    let n = arr.len();
    if n == 0 {
        return Err(MonikaError::EmptyInput);
    }
    let mut indexed: Vec<(f64, usize)> = Vec::with_capacity(n);
    for (idx, &v) in arr.iter().enumerate() {
        indexed.push((normalize_finite(v)?, idx));
    }
    indexed.sort_by(|a, b| a.0.total_cmp(&b.0));

    let mut out = vec![0.0_f64; n];
    let mut i = 0;
    while i < n {
        let val = indexed[i].0;
        let mut j = i + 1;
        while j < n && indexed[j].0 == val {
            j += 1;
        }
        let avg_rank = ((i + 1 + j) as f64) * 0.5;
        for &(_, orig_idx) in &indexed[i..j] {
            out[orig_idx] = avg_rank;
        }
        i = j;
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_kendall_tau_f64(
    x_ptr: *const f64,
    y_ptr: *const f64,
    len: usize,
    out_tau: *mut f64,
) -> i32 {
    ffi_guard(-1, || {
        if x_ptr.is_null()
            || y_ptr.is_null()
            || out_tau.is_null()
            || len == 0
            || len > (isize::MAX as usize) / std::mem::size_of::<f64>()
        {
            return -1;
        }
        let x = unsafe { slice::from_raw_parts(x_ptr, len) };
        let y = unsafe { slice::from_raw_parts(y_ptr, len) };
        match kendall_tau_a(x, y) {
            Ok(tau) => {
                unsafe {
                    *out_tau = tau;
                }
                0
            }
            Err(_) => -1,
        }
    })
}

#[no_mangle]
pub extern "C" fn monika_average_ranks_f64(
    arr_ptr: *const f64,
    len: usize,
    out_ranks_ptr: *mut f64,
) -> i32 {
    ffi_guard(-1, || {
        if arr_ptr.is_null()
            || out_ranks_ptr.is_null()
            || len == 0
            || len > (isize::MAX as usize) / std::mem::size_of::<f64>()
        {
            return -1;
        }
        let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
        match average_ranks(arr) {
            Ok(ranks) => {
                let out = unsafe { slice::from_raw_parts_mut(out_ranks_ptr, len) };
                out.copy_from_slice(&ranks);
                0
            }
            Err(_) => -1,
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn naive_tau_a(x: &[f64], y: &[f64]) -> f64 {
        let n = x.len();
        let mut c = 0i64;
        let mut d = 0i64;
        for i in 0..n {
            for j in (i + 1)..n {
                let dx = x[i] - x[j];
                let dy = y[i] - y[j];
                let prod = dx * dy;
                if prod > 0.0 {
                    c += 1;
                } else if prod < 0.0 {
                    d += 1;
                }
            }
        }
        let m = (n * (n - 1) / 2) as f64;
        ((c - d) as f64) / m
    }

    #[test]
    fn test_kendall_tau_a_exact_with_ties_and_negative_zero() {
        let cases = [
            (vec![1.0, 2.0, 3.0, 4.0, 5.0], vec![10.0, 20.0, 30.0, 40.0, 50.0]),
            (vec![5.0, 4.0, 3.0, 2.0, 1.0], vec![10.0, 20.0, 30.0, 40.0, 50.0]),
            (vec![1.0, 1.0, 2.0, 2.0, 3.0], vec![2.0, 1.0, 2.0, 3.0, 1.0]),
            (vec![0.0, -0.0, 1.0, 1.0, 2.0], vec![-0.0, 0.0, 0.0, 2.0, 2.0]),
            (vec![1.0, 1.0, 1.0], vec![2.0, 2.0, 2.0]),
            (vec![1.0, 2.0, 1.0, 3.0, 2.0, 4.0, 0.5], vec![3.0, 1.0, 4.0, 2.0, 1.0, 5.0, 0.5]),
        ];
        for (x, y) in cases {
            let expected = naive_tau_a(&x, &y);
            let got = kendall_tau_a(&x, &y).unwrap();
            assert!((got - expected).abs() < 1e-12, "mismatch: got={got}, expected={expected}");
        }
        assert_eq!(kendall_tau_a(&[1.0], &[2.0]).unwrap(), 0.0);
        assert!(kendall_tau_a(&[], &[]).is_err());
        assert!(kendall_tau_a(&[1.0, 2.0], &[1.0]).is_err());
        assert!(kendall_tau_a(&[1.0, f64::NAN], &[1.0, 2.0]).is_err());
        assert!(kendall_tau_a(&[1.0, 2.0], &[1.0, f64::INFINITY]).is_err());
    }

    #[test]
    fn test_average_ranks_with_ties_and_errors() {
        let ranks = average_ranks(&[30.0, 10.0, 20.0, 20.0, 40.0]).unwrap();
        assert_eq!(ranks, vec![4.0, 1.0, 2.5, 2.5, 5.0]);
        assert_eq!(average_ranks(&[-0.0, 0.0]).unwrap(), vec![1.5, 1.5]);
        assert!(average_ranks(&[]).is_err());
        assert!(average_ranks(&[1.0, f64::NAN]).is_err());
    }

    #[test]
    fn test_c_abi_copula_fail_closed() {
        let x = [1.0, 2.0, 3.0, 4.0];
        let y = [1.0, 3.0, 2.0, 4.0];
        let mut tau = 0.0;
        let mut ranks = [0.0; 4];

        assert_eq!(monika_kendall_tau_f64(std::ptr::null(), y.as_ptr(), 4, &mut tau), -1);
        assert_eq!(monika_kendall_tau_f64(x.as_ptr(), std::ptr::null(), 4, &mut tau), -1);
        assert_eq!(monika_kendall_tau_f64(x.as_ptr(), y.as_ptr(), 4, std::ptr::null_mut()), -1);
        assert_eq!(monika_kendall_tau_f64(x.as_ptr(), y.as_ptr(), 0, &mut tau), -1);
        assert_eq!(monika_kendall_tau_f64(x.as_ptr(), y.as_ptr(), 4, &mut tau), 0);
        assert!((tau - naive_tau_a(&x, &y)).abs() < 1e-12);

        let bad = [1.0, f64::NAN];
        assert_eq!(monika_kendall_tau_f64(bad.as_ptr(), bad.as_ptr(), 2, &mut tau), -1);
        assert_eq!(monika_kendall_tau_f64([f64::NAN].as_ptr(), [1.0].as_ptr(), 1, &mut tau), -1);
        assert_eq!(monika_kendall_tau_f64([1.0].as_ptr(), [f64::NAN].as_ptr(), 1, &mut tau), -1);

        assert_eq!(monika_average_ranks_f64(std::ptr::null(), 4, ranks.as_mut_ptr()), -1);
        assert_eq!(monika_average_ranks_f64(x.as_ptr(), 4, std::ptr::null_mut()), -1);
        assert_eq!(monika_average_ranks_f64(x.as_ptr(), 0, ranks.as_mut_ptr()), -1);
        assert_eq!(monika_average_ranks_f64(bad.as_ptr(), 2, ranks.as_mut_ptr()), -1);
        assert_eq!(monika_average_ranks_f64(x.as_ptr(), 4, ranks.as_mut_ptr()), 0);
        assert_eq!(ranks, [1.0, 2.0, 3.0, 4.0]);
    }
}
