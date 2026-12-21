use crate::error::ffi_guard_i32;
use crate::ffi_check::valid_ptr_len;

#[inline]
fn prob_to_logit(p: f64) -> f64 {
    let pc = p.clamp(0.01, 0.99);
    (pc / (1.0 - pc)).ln()
}

#[no_mangle]
pub extern "C" fn monika_fit_platt_scaling_f64(
    probs_ptr: *const f64,
    outcomes_ptr: *const u8,
    n: usize,
    max_iter: usize,
    out_a_ptr: *mut f64,
    out_b_ptr: *mut f64,
) -> i32 {
    ffi_guard_i32(&mut || {
        if !valid_ptr_len(probs_ptr, n)
            || !valid_ptr_len(outcomes_ptr, n)
            || !valid_ptr_len(out_a_ptr, 1)
            || !valid_ptr_len(out_b_ptr, 1)
        {
            return -1;
        }
        if n < 5 {
            unsafe {
                *out_a_ptr = 1.0;
                *out_b_ptr = 0.0;
            }
            return 0;
        }
        let probs = unsafe { std::slice::from_raw_parts(probs_ptr, n) };
        let outs = unsafe { std::slice::from_raw_parts(outcomes_ptr, n) };
        if probs.iter().any(|v| !v.is_finite()) {
            return -1;
        }
        let nf = n as f64;
        let mean_p = probs.iter().sum::<f64>() / nf;
        let var_p = probs.iter().map(|&p| (p - mean_p) * (p - mean_p)).sum::<f64>() / nf;
        let logits: Vec<f64> = probs.iter().map(|&p| prob_to_logit(p)).collect();
        let mean_z = logits.iter().sum::<f64>() / nf;
        let var_z = logits.iter().map(|&z| (z - mean_z) * (z - mean_z)).sum::<f64>() / nf;
        let n_pos = outs.iter().filter(|&&y| y != 0).count() as f64;
        let n_neg = nf - n_pos;

        if var_p < 1e-6 || var_z < 1e-6 {
            let b_int = ((n_pos + 1.0) / (n_neg + 1.0)).ln();
            unsafe {
                *out_a_ptr = 0.0;
                *out_b_ptr = (b_int * 10000.0).round() / 10000.0;
            }
            return 0;
        }

        let t_pos = (n_pos + 1.0) / (n_pos + 2.0);
        let t_neg = 1.0 / (n_neg + 2.0);
        let mut a = 0.0_f64;
        let mut b = ((n_pos + 1.0) / (n_neg + 1.0)).ln();

        for _ in 0..max_iter {
            let mut g1 = 0.0;
            let mut g2 = 0.0;
            let mut h11 = 1e-9;
            let mut h22 = 1e-9;
            let mut h12 = 0.0;
            for i in 0..n {
                let z = logits[i];
                let t = if outs[i] != 0 { t_pos } else { t_neg };
                let val = (a * z + b).clamp(-30.0, 30.0);
                let p = 1.0 / (1.0 + (-val).exp());
                let d1 = p - t;
                let d2 = (p * (1.0 - p)).max(1e-15);
                g1 += z * d1;
                g2 += d1;
                h11 += z * z * d2;
                h22 += d2;
                h12 += z * d2;
            }
            let det = h11 * h22 - h12 * h12;
            let da = (-(g1 * h22 - g2 * h12) / det).clamp(-5.0, 5.0);
            let db = (-(g2 * h11 - g1 * h12) / det).clamp(-5.0, 5.0);
            let prev_a = a;
            let prev_b = b;
            a = (a + da).clamp(0.0, 20.0);
            b = (b + db).clamp(-20.0, 20.0);
            if (a - prev_a).abs() < 1e-5 && (b - prev_b).abs() < 1e-5 {
                break;
            }
        }
        unsafe {
            *out_a_ptr = (a * 10000.0).round() / 10000.0;
            *out_b_ptr = (b * 10000.0).round() / 10000.0;
        }
        0
    })
}

#[no_mangle]
pub extern "C" fn monika_fit_isotonic_pav_f64(
    probs_ptr: *const f64,
    outcomes_ptr: *const u8,
    n: usize,
    out_min_x_ptr: *mut f64,
    out_max_x_ptr: *mut f64,
    out_prob_ptr: *mut f64,
    out_cap: usize,
    out_n_blocks_ptr: *mut usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if !valid_ptr_len(probs_ptr, n)
            || !valid_ptr_len(outcomes_ptr, n)
            || !valid_ptr_len(out_min_x_ptr, out_cap)
            || !valid_ptr_len(out_max_x_ptr, out_cap)
            || !valid_ptr_len(out_prob_ptr, out_cap)
            || !valid_ptr_len(out_n_blocks_ptr, 1)
        {
            return -1;
        }
        if n == 0 {
            unsafe { *out_n_blocks_ptr = 0 };
            return 0;
        }
        let probs = unsafe { std::slice::from_raw_parts(probs_ptr, n) };
        let outs = unsafe { std::slice::from_raw_parts(outcomes_ptr, n) };
        if probs.iter().any(|v| !v.is_finite()) {
            return -1;
        }
        let mut pairs: Vec<(f64, f64)> = probs
            .iter()
            .zip(outs.iter())
            .map(|(&p, &y)| (p, if y != 0 { 1.0 } else { 0.0 }))
            .collect();
        pairs.sort_by(|a, b| a.0.total_cmp(&b.0));

        struct Block {
            w: f64,
            sum_y: f64,
            min_x: f64,
            max_x: f64,
            mean_y: f64,
        }
        let mut stack: Vec<Block> = Vec::with_capacity(n);
        for (x, y) in pairs {
            stack.push(Block {
                w: 1.0,
                sum_y: y,
                min_x: x,
                max_x: x,
                mean_y: y,
            });
            while stack.len() >= 2 {
                let len = stack.len();
                if stack[len - 2].mean_y > stack[len - 1].mean_y {
                    let b2 = stack.pop().unwrap_or(Block {
                        w: 0.0,
                        sum_y: 0.0,
                        min_x: 0.0,
                        max_x: 0.0,
                        mean_y: 0.0,
                    });
                    let b1 = &mut stack[len - 2];
                    b1.w += b2.w;
                    b1.sum_y += b2.sum_y;
                    b1.min_x = b1.min_x.min(b2.min_x);
                    b1.max_x = b1.max_x.max(b2.max_x);
                    b1.mean_y = b1.sum_y / b1.w;
                } else {
                    break;
                }
            }
        }
        let nb = stack.len();
        unsafe { *out_n_blocks_ptr = nb };
        if nb > out_cap {
            return -2;
        }
        let o_min = unsafe { std::slice::from_raw_parts_mut(out_min_x_ptr, nb) };
        let o_max = unsafe { std::slice::from_raw_parts_mut(out_max_x_ptr, nb) };
        let o_pr = unsafe { std::slice::from_raw_parts_mut(out_prob_ptr, nb) };
        for (i, b) in stack.iter().enumerate() {
            o_min[i] = (b.min_x * 10000.0).round() / 10000.0;
            o_max[i] = (b.max_x * 10000.0).round() / 10000.0;
            o_pr[i] = (b.mean_y * 10000.0).round() / 10000.0;
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_platt_and_pav() {
        let probs = [0.1, 0.2, 0.3, 0.4, 0.6, 0.7, 0.8, 0.9];
        let outs = [0u8, 0, 0, 1, 0, 1, 1, 1];
        let (mut a, mut b) = (0.0, 0.0);
        assert_eq!(monika_fit_platt_scaling_f64(probs.as_ptr(), outs.as_ptr(), 8, 50, &mut a, &mut b), 0);
        assert!(a > 0.0);
        let (mut minx, mut maxx, mut pr) = ([0.0; 8], [0.0; 8], [0.0; 8]);
        let mut nb = 0usize;
        assert_eq!(
            monika_fit_isotonic_pav_f64(
                probs.as_ptr(), outs.as_ptr(), 8,
                minx.as_mut_ptr(), maxx.as_mut_ptr(), pr.as_mut_ptr(), 1, &mut nb
            ),
            -2
        );
        assert!(nb >= 2);
        assert_eq!(
            monika_fit_isotonic_pav_f64(
                probs.as_ptr(), outs.as_ptr(), 8,
                minx.as_mut_ptr(), maxx.as_mut_ptr(), pr.as_mut_ptr(), 8, &mut nb
            ),
            0
        );
        for i in 1..nb {
            assert!(pr[i] >= pr[i - 1]);
        }

        // Platt: null, n<5, NaN, zero variance; Isotonic: null, n=0, NaN
        assert_eq!(monika_fit_platt_scaling_f64(core::ptr::null(), outs.as_ptr(), 8, 50, &mut a, &mut b), -1);
        assert_eq!(monika_fit_platt_scaling_f64(probs.as_ptr(), outs.as_ptr(), 4, 50, &mut a, &mut b), 0);
        assert_eq!(a, 1.0);
        let nan_p = [0.1, f64::NAN, 0.3, 0.4, 0.5];
        assert_eq!(monika_fit_platt_scaling_f64(nan_p.as_ptr(), outs.as_ptr(), 5, 50, &mut a, &mut b), -1);
        let flat_p = [0.5; 6];
        assert_eq!(monika_fit_platt_scaling_f64(flat_p.as_ptr(), outs.as_ptr(), 6, 50, &mut a, &mut b), 0);
        assert_eq!(a, 0.0);

        assert_eq!(
            monika_fit_isotonic_pav_f64(core::ptr::null(), outs.as_ptr(), 8, minx.as_mut_ptr(), maxx.as_mut_ptr(), pr.as_mut_ptr(), 8, &mut nb),
            -1
        );
        assert_eq!(
            monika_fit_isotonic_pav_f64(core::ptr::null(), core::ptr::null(), 0, core::ptr::null_mut(), core::ptr::null_mut(), core::ptr::null_mut(), 0, &mut nb),
            0
        );
        assert_eq!(nb, 0);
        assert_eq!(
            monika_fit_isotonic_pav_f64(nan_p.as_ptr(), outs.as_ptr(), 5, minx.as_mut_ptr(), maxx.as_mut_ptr(), pr.as_mut_ptr(), 5, &mut nb),
            -1
        );
    }
}
