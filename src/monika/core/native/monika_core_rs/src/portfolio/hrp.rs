use crate::error::ffi_guard_i32;
use crate::ffi_check::{ranges_disjoint, valid_ptr_len};

fn hrp_cluster_variance(cov: &[f64], n: usize, idxs: &[usize]) -> f64 {
    let m = idxs.len();
    let mut inv_diag = vec![0.0; m];
    let mut sum_inv = 0.0;
    for (pos, &i) in idxs.iter().enumerate() {
        let d = cov[i * n + i].max(1e-16);
        let iv = 1.0 / d;
        inv_diag[pos] = iv;
        sum_inv += iv;
    }
    let mut w = vec![0.0; m];
    for pos in 0..m {
        w[pos] = inv_diag[pos] / sum_inv;
    }
    let mut var = 0.0;
    for a in 0..m {
        let ia = idxs[a];
        let mut row_dot = 0.0;
        for b in 0..m {
            let ib = idxs[b];
            row_dot += cov[ia * n + ib] * w[b];
        }
        var += w[a] * row_dot;
    }
    if !var.is_finite() || var < 1e-16 {
        0.0
    } else {
        var
    }
}

#[no_mangle]
pub extern "C" fn monika_solve_hrp_f64(
    cov_ptr: *const f64,
    n: usize,
    out_weights_ptr: *mut f64,
    out_cap: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        let Some(nn) = n.checked_mul(n) else {
            return -1;
        };
        if n == 0
            || out_cap < n
            || !valid_ptr_len(cov_ptr, nn)
            || !valid_ptr_len(out_weights_ptr, out_cap)
            || !ranges_disjoint(cov_ptr, nn, out_weights_ptr, out_cap)
        {
            return -1;
        }
        let raw_cov = unsafe { std::slice::from_raw_parts(cov_ptr, nn) };
        let out = unsafe { std::slice::from_raw_parts_mut(out_weights_ptr, n) };
        if n == 1 {
            out[0] = 1.0;
            return 0;
        }

        let mut cov = vec![0.0; nn];
        for i in 0..nn {
            let v = raw_cov[i];
            cov[i] = if v.is_nan() {
                0.0
            } else if v.is_infinite() {
                if v.is_sign_positive() {
                    1.0
                } else {
                    -1.0
                }
            } else {
                v
            };
        }

        let mut vols = vec![0.0; n];
        for i in 0..n {
            vols[i] = cov[i * n + i].max(1e-16).sqrt();
        }
        let mut dist = vec![0.0; nn];
        for i in 0..n {
            for j in 0..n {
                if i == j {
                    dist[i * n + j] = 0.0;
                } else {
                    let corr = (cov[i * n + j] / (vols[i] * vols[j])).clamp(-1.0, 1.0);
                    dist[i * n + j] = (0.5 * (1.0 - corr)).clamp(0.0, 1.0).sqrt();
                }
            }
        }
        for i in 0..n {
            for j in (i + 1)..n {
                let s = 0.5 * (dist[i * n + j] + dist[j * n + i]);
                dist[i * n + j] = s;
                dist[j * n + i] = s;
            }
        }

        let mut left_child = vec![usize::MAX; 2 * n];
        let mut right_child = vec![usize::MAX; 2 * n];
        let mut active: Vec<usize> = (0..n).collect();
        let mut cur_dist = dist;
        let mut next_id = n;

        while active.len() > 1 {
            let k = active.len();
            let mut min_d = f64::INFINITY;
            let mut bi = 0usize;
            let mut bj = 1usize;
            for i in 0..k {
                for j in (i + 1)..k {
                    let dv = cur_dist[i * k + j];
                    if dv.is_finite() && dv < min_d {
                        min_d = dv;
                        bi = i;
                        bj = j;
                    }
                }
            }
            let node_id = next_id;
            next_id += 1;
            left_child[node_id] = active[bi];
            right_child[node_id] = active[bj];

            let mut old_idx = Vec::with_capacity(k - 2);
            let mut new_active = Vec::with_capacity(k - 1);
            for idx in 0..k {
                if idx != bi && idx != bj {
                    old_idx.push(idx);
                    new_active.push(active[idx]);
                }
            }
            new_active.push(node_id);
            let nk = new_active.len();
            let mut new_dist = vec![0.0; nk * nk];
            for (rn, &ro) in old_idx.iter().enumerate() {
                for (cn, &co) in old_idx.iter().enumerate() {
                    new_dist[rn * nk + cn] = cur_dist[ro * k + co];
                }
            }
            let last = nk - 1;
            for (idx, &o) in old_idx.iter().enumerate() {
                let d_ab = 0.5 * (cur_dist[bi * k + o] + cur_dist[bj * k + o]);
                new_dist[idx * nk + last] = d_ab;
                new_dist[last * nk + idx] = d_ab;
            }
            active = new_active;
            cur_dist = new_dist;
        }

        let mut sorted = Vec::with_capacity(n);
        let mut stack = vec![active[0]];
        while let Some(u) = stack.pop() {
            if u < n {
                sorted.push(u);
            } else {
                stack.push(right_child[u]);
                stack.push(left_child[u]);
            }
        }

        let mut w = vec![1.0_f64; n];
        let mut clusters: Vec<Vec<usize>> = vec![sorted];
        while !clusters.is_empty() {
            let mut next_clusters = Vec::new();
            for cluster in clusters {
                let mid = cluster.len() / 2;
                let c1 = &cluster[..mid];
                let c2 = &cluster[mid..];
                let var1 = hrp_cluster_variance(&cov, n, c1);
                let var2 = hrp_cluster_variance(&cov, n, c2);
                let total_var = var1 + var2;
                let alpha = if var1 <= 1e-16
                    || var2 <= 1e-16
                    || total_var <= 1e-16
                    || !total_var.is_finite()
                {
                    0.5
                } else {
                    (1.0 - var1 / total_var).clamp(0.05, 0.95)
                };
                for &i in c1 {
                    w[i] *= alpha;
                }
                for &i in c2 {
                    w[i] *= 1.0 - alpha;
                }
                if c1.len() > 1 {
                    next_clusters.push(c1.to_vec());
                }
                if c2.len() > 1 {
                    next_clusters.push(c2.to_vec());
                }
            }
            clusters = next_clusters;
        }

        let sum_w: f64 = w.iter().sum();
        for wi in &mut w {
            *wi /= sum_w;
        }
        out.copy_from_slice(&w);
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_hrp_and_guards() {
        let cov = [
            0.04, 0.018, 0.001, 0.018, 0.05, 0.002, 0.001, 0.002, 0.09,
        ];
        let mut w = [0.0; 3];
        assert_eq!(monika_solve_hrp_f64(cov.as_ptr(), 3, w.as_mut_ptr(), 3), 0);
        let s: f64 = w.iter().sum();
        assert!((s - 1.0).abs() < 1e-12 && w.iter().all(|&x| x > 0.0));

        // Zero-var + NaN/Inf sanitization
        let deg = [
            0.0, 0.0, f64::NAN,
            0.0, 0.04, f64::INFINITY,
            f64::NEG_INFINITY, 0.0, 0.09,
        ];
        assert_eq!(monika_solve_hrp_f64(deg.as_ptr(), 3, w.as_mut_ptr(), 3), 0);
        assert!((w.iter().sum::<f64>() - 1.0).abs() < 1e-12);

        let mut w1 = [0.0; 1];
        assert_eq!(monika_solve_hrp_f64([0.04].as_ptr(), 1, w1.as_mut_ptr(), 1), 0);
        assert_eq!(w1[0], 1.0);
        assert_eq!(monika_solve_hrp_f64(cov.as_ptr(), 0, w.as_mut_ptr(), 3), -1);
        assert_eq!(monika_solve_hrp_f64(cov.as_ptr(), 3, w.as_mut_ptr(), 2), -1);
        assert_eq!(monika_solve_hrp_f64(core::ptr::null(), 3, w.as_mut_ptr(), 3), -1);
        assert_eq!(monika_solve_hrp_f64(cov.as_ptr(), usize::MAX, w.as_mut_ptr(), 3), -1);
        let mut w4 = [0.0; 4];
        let cov4 = [
            0.04, 0.01, 0.0, 0.0,
            0.01, 0.05, 0.0, 0.0,
            0.0, 0.0, 0.06, 0.02,
            0.0, 0.0, 0.02, 0.08,
        ];
        assert_eq!(monika_solve_hrp_f64(cov4.as_ptr(), 4, w4.as_mut_ptr(), 4), 0);
        assert!((w4.iter().sum::<f64>() - 1.0).abs() < 1e-12);
        // Two zero-variance assets exercise denom == 1e-16 fallback (corr = 0.0)
        let mut w2 = [0.0; 2];
        assert_eq!(monika_solve_hrp_f64([0.0; 4].as_ptr(), 2, w2.as_mut_ptr(), 2), 0);
        assert!((w2[0] - 0.5).abs() < 1e-12 && (w2[1] - 0.5).abs() < 1e-12);
    }
}
