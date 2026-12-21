use crate::error::{ffi_guard, MonikaError, Result};
use std::collections::VecDeque;
use std::slice;

pub const QLIB158_FACTOR_COUNT: usize = 154;
pub const QLIB158_WINDOWS: [usize; 5] = [5, 10, 20, 30, 60];

#[inline]
fn safe_div(a: f64, b: f64) -> f64 {
    if !a.is_finite() || !b.is_finite() || b == 0.0 {
        return f64::NAN;
    }
    let sign = if b > 0.0 { 1.0 } else { -1.0 };
    let denom = b + 1e-12 * sign;
    let res = a / denom;
    if res.is_finite() {
        res
    } else {
        f64::NAN
    }
}

fn fill_kbar(
    slot_id: usize,
    open: &[f64],
    high: &[f64],
    low: &[f64],
    close: &[f64],
    out: &mut [f64],
) {
    let n = close.len();
    for i in 0..n {
        let o = open[i];
        let h = high[i];
        let l = low[i];
        let c = close[i];
        out[i] = match slot_id {
            0 => safe_div(c - o, o),
            1 => {
                if o.is_finite() && h.is_finite() && l.is_finite() && c.is_finite() {
                    safe_div(c - o, h - l)
                } else {
                    f64::NAN
                }
            }
            2 => safe_div(h - l, o),
            3 => {
                if o.is_finite() && h.is_finite() && c.is_finite() {
                    safe_div(h - o.max(c), o)
                } else {
                    f64::NAN
                }
            }
            4 => {
                if o.is_finite() && h.is_finite() && l.is_finite() && c.is_finite() {
                    safe_div(h - o.max(c), h - l)
                } else {
                    f64::NAN
                }
            }
            5 => {
                if o.is_finite() && l.is_finite() && c.is_finite() {
                    safe_div(o.min(c) - l, o)
                } else {
                    f64::NAN
                }
            }
            6 => {
                if o.is_finite() && h.is_finite() && l.is_finite() && c.is_finite() {
                    safe_div(o.min(c) - l, h - l)
                } else {
                    f64::NAN
                }
            }
            7 => safe_div(2.0 * c - h - l, o),
            _ => {
                if o.is_finite() && h.is_finite() && l.is_finite() && c.is_finite() {
                    safe_div(2.0 * c - h - l, h - l)
                } else {
                    f64::NAN
                }
            }
        };
    }
}

fn rolling_mean_std(arr: &[f64], w: usize, need_std: bool) -> (Vec<f64>, Vec<f64>) {
    let n = arr.len();
    let mut means = vec![f64::NAN; n];
    let mut stds = if need_std { vec![f64::NAN; n] } else { Vec::new() };
    if n < w {
        return (means, stds);
    }
    let w_f = w as f64;
    let denom_deg = (w - 1) as f64;
    for t in (w - 1)..n {
        let start = t + 1 - w;
        let mut sum = 0.0_f64;
        let mut valid = true;
        for &v in &arr[start..=t] {
            if !v.is_finite() {
                valid = false;
                break;
            }
            sum += v;
        }
        if !valid {
            continue;
        }
        let mean = sum / w_f;
        means[t] = mean;
        if need_std {
            let mut sq = 0.0_f64;
            for &v in &arr[start..=t] {
                let d = v - mean;
                sq += d * d;
            }
            stds[t] = (sq / denom_deg).sqrt();
        }
    }
    (means, stds)
}

fn rolling_extrema_and_arg(arr: &[f64], w: usize, is_max: bool) -> (Vec<f64>, Vec<f64>) {
    let n = arr.len();
    let mut vals = vec![f64::NAN; n];
    let mut idxs = vec![f64::NAN; n];
    if n < w {
        return (vals, idxs);
    }
    let mut dq: VecDeque<usize> = VecDeque::with_capacity(w);
    let mut last_bad: isize = -1;
    let w_i = w as isize;
    for (i, &v) in arr.iter().enumerate() {
        if !v.is_finite() {
            last_bad = i as isize;
            dq.clear();
            continue;
        }
        while let Some(&front) = dq.front() {
            if front + w <= i {
                dq.pop_front();
            } else {
                break;
            }
        }
        while let Some(&back) = dq.back() {
            let cmp = if is_max { arr[back] < v } else { arr[back] > v };
            if cmp {
                dq.pop_back();
            } else {
                break;
            }
        }
        dq.push_back(i);
        if i + 1 >= w && (i as isize - w_i) >= last_bad {
            let best = dq.front().copied().unwrap_or(i);
            vals[i] = arr[best];
            idxs[i] = (best - (i + 1 - w)) as f64;
        }
    }
    (vals, idxs)
}

fn rolling_quantiles(arr: &[f64], w: usize, need_hi: bool, need_lo: bool) -> (Vec<f64>, Vec<f64>) {
    let n = arr.len();
    let mut q_hi = if need_hi { vec![f64::NAN; n] } else { Vec::new() };
    let mut q_lo = if need_lo { vec![f64::NAN; n] } else { Vec::new() };
    if n < w {
        return (q_hi, q_lo);
    }
    let mut buf = [0.0_f64; 60];
    let pos_hi = 0.8 * ((w - 1) as f64);
    let lo_hi = pos_hi.floor() as usize;
    let hi_hi = pos_hi.ceil() as usize;
    let frac_hi = pos_hi - (lo_hi as f64);

    let pos_lo = 0.2 * ((w - 1) as f64);
    let lo_lo = pos_lo.floor() as usize;
    let hi_lo = pos_lo.ceil() as usize;
    let frac_lo = pos_lo - (lo_lo as f64);

    for t in (w - 1)..n {
        let start = t + 1 - w;
        let mut valid = true;
        for k in 0..w {
            let v = arr[start + k];
            if !v.is_finite() {
                valid = false;
                break;
            }
            buf[k] = v;
        }
        if !valid {
            continue;
        }
        buf[..w].sort_unstable_by(f64::total_cmp);
        if need_hi {
            q_hi[t] = buf[lo_hi] + frac_hi * (buf[hi_hi] - buf[lo_hi]);
        }
        if need_lo {
            q_lo[t] = buf[lo_lo] + frac_lo * (buf[hi_lo] - buf[lo_lo]);
        }
    }
    (q_hi, q_lo)
}

fn compute_rsqr(close: &[f64], w: usize, out: &mut [f64]) {
    let n = close.len();
    out.fill(f64::NAN);
    if n < w {
        return;
    }
    let w_f = w as f64;
    let denom_deg = (w - 1) as f64;
    let t_mean = 0.5 * (w_f - 1.0);
    let mut var_t = 0.0_f64;
    for k in 0..w {
        let dt = (k as f64) - t_mean;
        var_t += dt * dt;
    }
    let var_t_sample = var_t / denom_deg;

    for t in (w - 1)..n {
        let start = t + 1 - w;
        let mut sum_c = 0.0_f64;
        let mut valid = true;
        for &v in &close[start..=t] {
            if !v.is_finite() {
                valid = false;
                break;
            }
            sum_c += v;
        }
        if !valid {
            continue;
        }
        let mean_c = sum_c / w_f;
        let mut var_c = 0.0_f64;
        let mut cov_ct = 0.0_f64;
        for k in 0..w {
            let dc = close[start + k] - mean_c;
            let dt = (k as f64) - t_mean;
            var_c += dc * dc;
            cov_ct += dc * dt;
        }
        let var_c_sample = var_c / denom_deg;
        if var_c_sample > 1e-14 {
            let std_prod = (var_c_sample * var_t_sample).sqrt();
            let cov_sample = cov_ct / denom_deg;
            let corr = (cov_sample / std_prod).clamp(-1.0, 1.0);
            out[t] = corr * corr;
        }
    }
}

fn compute_rank(close: &[f64], w: usize, out: &mut [f64]) {
    let n = close.len();
    out.fill(f64::NAN);
    if n < w {
        return;
    }
    let w_f = w as f64;
    for t in (w - 1)..n {
        let last = close[t];
        if !last.is_finite() {
            continue;
        }
        let start = t + 1 - w;
        let mut less = 0usize;
        let mut eq = 0usize;
        let mut valid = true;
        for &v in &close[start..=t] {
            if !v.is_finite() {
                valid = false;
                break;
            }
            if v < last {
                less += 1;
            } else if v == last {
                eq += 1;
            }
        }
        if valid {
            out[t] = (less as f64 + 0.5 * (eq as f64 + 1.0)) / w_f;
        }
    }
}

fn compute_corr(x: &[f64], y: &[f64], w: usize, out: &mut [f64]) {
    let n = x.len();
    out.fill(f64::NAN);
    if n < w {
        return;
    }
    let w_f = w as f64;
    let denom_deg = (w - 1) as f64;
    for t in (w - 1)..n {
        let start = t + 1 - w;
        let mut sx = 0.0_f64;
        let mut sy = 0.0_f64;
        let mut valid = true;
        for k in start..=t {
            if !x[k].is_finite() || !y[k].is_finite() {
                valid = false;
                break;
            }
            sx += x[k];
            sy += y[k];
        }
        if !valid {
            continue;
        }
        let mx = sx / w_f;
        let my = sy / w_f;
        let mut vx = 0.0_f64;
        let mut vy = 0.0_f64;
        let mut cov = 0.0_f64;
        for k in start..=t {
            let dx = x[k] - mx;
            let dy = y[k] - my;
            vx += dx * dx;
            vy += dy * dy;
            cov += dx * dy;
        }
        let vxs = vx / denom_deg;
        let vys = vy / denom_deg;
        if vxs > 1e-14 && vys > 1e-14 {
            let sp = (vxs * vys).sqrt();
            out[t] = ((cov / denom_deg) / sp).clamp(-1.0, 1.0);
        }
    }
}

fn compute_diff_ratios(diff: &[f64], w: usize, mode: u8, out: &mut [f64]) {
    let n = diff.len();
    out.fill(f64::NAN);
    if n < w {
        return;
    }
    for t in (w - 1)..n {
        let start = t + 1 - w;
        let mut sum_pos = 0.0_f64;
        let mut sum_neg = 0.0_f64;
        let mut sum_abs = 0.0_f64;
        let mut valid = true;
        for &d in &diff[start..=t] {
            if !d.is_finite() {
                valid = false;
                break;
            }
            if d > 0.0 {
                sum_pos += d;
            } else if d < 0.0 {
                sum_neg += -d;
            }
            sum_abs += d.abs();
        }
        if !valid {
            continue;
        }
        let num = match mode {
            0 => sum_pos,
            1 => sum_neg,
            _ => sum_pos - sum_neg,
        };
        out[t] = safe_div(num, sum_abs);
    }
}

fn build_diff(arr: &[f64]) -> Vec<f64> {
    let n = arr.len();
    let mut out = vec![f64::NAN; n];
    for i in 1..n {
        if arr[i].is_finite() && arr[i - 1].is_finite() {
            out[i] = arr[i] - arr[i - 1];
        }
    }
    out
}

fn build_up_down(close: &[f64], need_up: bool, need_dn: bool) -> (Vec<f64>, Vec<f64>) {
    let n = close.len();
    let mut up = if need_up { vec![f64::NAN; n] } else { Vec::new() };
    let mut dn = if need_dn { vec![f64::NAN; n] } else { Vec::new() };
    for i in 1..n {
        if close[i].is_finite() && close[i - 1].is_finite() {
            if need_up {
                up[i] = if close[i] > close[i - 1] { 1.0 } else { 0.0 };
            }
            if need_dn {
                dn[i] = if close[i] < close[i - 1] { 1.0 } else { 0.0 };
            }
        }
    }
    (up, dn)
}

fn eval_qlib158_into(
    open: &[f64],
    high: &[f64],
    low: &[f64],
    close: &[f64],
    volume: &[f64],
    mask: &[u8],
    out: &mut [f64],
) {
    let n = close.len();
    let mut slot_of = [-1isize; QLIB158_FACTOR_COUNT];
    let mut cursor = 0isize;
    for idx in 0..QLIB158_FACTOR_COUNT {
        if mask[idx] == 1 {
            slot_of[idx] = cursor;
            cursor += 1;
        }
    }

    for k in 0..9 {
        let s = slot_of[k];
        if s >= 0 {
            let su = s as usize;
            fill_kbar(k, open, high, low, close, &mut out[su * n..(su + 1) * n]);
        }
    }

    let any_fam = |fam: usize| -> bool { (0..5).any(|wi| slot_of[9 + fam * 5 + wi] >= 0) };

    let need_dc = any_fam(20) || any_fam(21) || any_fam(22);
    let dc = if need_dc { build_diff(close) } else { Vec::new() };

    let need_dv = any_fam(26) || any_fam(27) || any_fam(28);
    let dv = if need_dv { build_diff(volume) } else { Vec::new() };

    let need_up = any_fam(17) || any_fam(19);
    let need_dn = any_fam(18) || any_fam(19);
    let (up_arr, dn_arr) = if need_up || need_dn {
        build_up_down(close, need_up, need_dn)
    } else {
        (Vec::new(), Vec::new())
    };

    let logv = if any_fam(15) {
        volume
            .iter()
            .map(|&v| {
                if v.is_finite() && v > -1.0 {
                    v.ln_1p()
                } else {
                    f64::NAN
                }
            })
            .collect::<Vec<f64>>()
    } else {
        Vec::new()
    };

    let (c_ret, logvr) = if any_fam(16) {
        let mut cr = vec![f64::NAN; n];
        let mut lvr = vec![f64::NAN; n];
        for i in 1..n {
            cr[i] = safe_div(close[i], close[i - 1]);
            if volume[i].is_finite() && volume[i - 1].is_finite() {
                let vr = safe_div(volume[i] + 1.0, volume[i - 1] + 1.0);
                if vr.is_finite() && vr > 0.0 {
                    lvr[i] = vr.ln();
                }
            }
        }
        (cr, lvr)
    } else {
        (Vec::new(), Vec::new())
    };

    let arv = if any_fam(25) {
        let mut a = vec![f64::NAN; n];
        for i in 1..n {
            let ret = safe_div(close[i], close[i - 1]) - 1.0;
            if ret.is_finite() && volume[i].is_finite() {
                let p = ret.abs() * volume[i];
                if p.is_finite() {
                    a[i] = p;
                }
            }
        }
        a
    } else {
        Vec::new()
    };

    let out_addr = out.as_mut_ptr() as usize;
    let slot_of_ref = &slot_of;
    let up_ref = &up_arr;
    let dn_ref = &dn_arr;
    let dc_ref = &dc;
    let dv_ref = &dv;
    let logv_ref = &logv;
    let cret_ref = &c_ret;
    let logvr_ref = &logvr;
    let arv_ref = &arv;
    let min_wi_chunk = if n >= 512 { 1 } else { 5 };

    crate::parallel::parallel_for_chunks(QLIB158_WINDOWS.len(), min_wi_chunk, |wi_start, wi_end| {
        // SAFETY: Each slot_of[9 + fam * 5 + wi] holds a strictly unique row index assigned above.
        let row_mut = |su: usize| -> &mut [f64] {
            unsafe { slice::from_raw_parts_mut((out_addr as *mut f64).add(su * n), n) }
        };
        for wi in wi_start..wi_end {
            let w = QLIB158_WINDOWS[wi];
            let w_f = w as f64;
            let any_win_fam_l = |fam: usize| -> bool { slot_of_ref[9 + fam * 5 + wi] >= 0 };

            let s_roc = slot_of_ref[9 + wi];
            if s_roc >= 0 {
                let row = row_mut(s_roc as usize);
                row.fill(f64::NAN);
                for i in w..n {
                    row[i] = safe_div(close[i], close[i - w]) - 1.0;
                }
            }

            let s_beta = slot_of_ref[9 + 3 * 5 + wi];
            if s_beta >= 0 {
                let row = row_mut(s_beta as usize);
                row.fill(f64::NAN);
                for i in w..n {
                    row[i] = safe_div(close[i] - close[i - w], close[i]) / w_f;
                }
            }

            let need_c_mean = any_win_fam_l(1) || any_win_fam_l(2) || any_win_fam_l(5);
            let need_c_std = any_win_fam_l(2);
            if need_c_mean {
                let (c_mean, c_std) = rolling_mean_std(close, w, need_c_std);
                if slot_of_ref[9 + 5 + wi] >= 0 {
                    let row = row_mut(slot_of_ref[9 + 5 + wi] as usize);
                    for i in 0..n {
                        row[i] = safe_div(c_mean[i], close[i]);
                    }
                }
                if slot_of_ref[9 + 2 * 5 + wi] >= 0 {
                    let row = row_mut(slot_of_ref[9 + 2 * 5 + wi] as usize);
                    for i in 0..n {
                        row[i] = safe_div(c_std[i], close[i]);
                    }
                }
                if slot_of_ref[9 + 5 * 5 + wi] >= 0 {
                    let row = row_mut(slot_of_ref[9 + 5 * 5 + wi] as usize);
                    for i in 0..n {
                        row[i] = safe_div(close[i] - c_mean[i], close[i]);
                    }
                }
            }

            if slot_of_ref[9 + 4 * 5 + wi] >= 0 {
                compute_rsqr(close, w, row_mut(slot_of_ref[9 + 4 * 5 + wi] as usize));
            }

            let need_h = any_win_fam_l(6) || any_win_fam_l(11) || any_win_fam_l(12) || any_win_fam_l(14);
            let need_l = any_win_fam_l(7) || any_win_fam_l(11) || any_win_fam_l(13) || any_win_fam_l(14);
            let (h_max, h_arg) = if need_h {
                rolling_extrema_and_arg(high, w, true)
            } else {
                (Vec::new(), Vec::new())
            };
            let (l_min, l_arg) = if need_l {
                rolling_extrema_and_arg(low, w, false)
            } else {
                (Vec::new(), Vec::new())
            };

            if slot_of_ref[9 + 6 * 5 + wi] >= 0 {
                let row = row_mut(slot_of_ref[9 + 6 * 5 + wi] as usize);
                for i in 0..n {
                    row[i] = safe_div(h_max[i], close[i]);
                }
            }
            if slot_of_ref[9 + 7 * 5 + wi] >= 0 {
                let row = row_mut(slot_of_ref[9 + 7 * 5 + wi] as usize);
                for i in 0..n {
                    row[i] = safe_div(l_min[i], close[i]);
                }
            }
            if slot_of_ref[9 + 11 * 5 + wi] >= 0 {
                let row = row_mut(slot_of_ref[9 + 11 * 5 + wi] as usize);
                for i in 0..n {
                    row[i] = if close[i].is_finite() {
                        safe_div(close[i] - l_min[i], h_max[i] - l_min[i])
                    } else {
                        f64::NAN
                    };
                }
            }
            if slot_of_ref[9 + 12 * 5 + wi] >= 0 {
                let row = row_mut(slot_of_ref[9 + 12 * 5 + wi] as usize);
                for i in 0..n {
                    row[i] = h_arg[i] / w_f;
                }
            }
            if slot_of_ref[9 + 13 * 5 + wi] >= 0 {
                let row = row_mut(slot_of_ref[9 + 13 * 5 + wi] as usize);
                for i in 0..n {
                    row[i] = l_arg[i] / w_f;
                }
            }
            if slot_of_ref[9 + 14 * 5 + wi] >= 0 {
                let row = row_mut(slot_of_ref[9 + 14 * 5 + wi] as usize);
                for i in 0..n {
                    row[i] = (h_arg[i] - l_arg[i]) / w_f;
                }
            }

            let need_q80 = any_win_fam_l(8);
            let need_q20 = any_win_fam_l(9);
            if need_q80 || need_q20 {
                let (q80, q20) = rolling_quantiles(close, w, need_q80, need_q20);
                if need_q80 {
                    let row = row_mut(slot_of_ref[9 + 8 * 5 + wi] as usize);
                    for i in 0..n {
                        row[i] = safe_div(q80[i], close[i]);
                    }
                }
                if need_q20 {
                    let row = row_mut(slot_of_ref[9 + 9 * 5 + wi] as usize);
                    for i in 0..n {
                        row[i] = safe_div(q20[i], close[i]);
                    }
                }
            }

            if slot_of_ref[9 + 10 * 5 + wi] >= 0 {
                compute_rank(close, w, row_mut(slot_of_ref[9 + 10 * 5 + wi] as usize));
            }
            if slot_of_ref[9 + 15 * 5 + wi] >= 0 {
                compute_corr(close, logv_ref, w, row_mut(slot_of_ref[9 + 15 * 5 + wi] as usize));
            }
            if slot_of_ref[9 + 16 * 5 + wi] >= 0 {
                compute_corr(cret_ref, logvr_ref, w, row_mut(slot_of_ref[9 + 16 * 5 + wi] as usize));
            }

            let need_up_w = any_win_fam_l(17) || any_win_fam_l(19);
            let need_dn_w = any_win_fam_l(18) || any_win_fam_l(19);
            if need_up_w || need_dn_w {
                let up_m = if need_up_w { rolling_mean_std(up_ref, w, false).0 } else { Vec::new() };
                let dn_m = if need_dn_w { rolling_mean_std(dn_ref, w, false).0 } else { Vec::new() };
                if slot_of_ref[9 + 17 * 5 + wi] >= 0 {
                    row_mut(slot_of_ref[9 + 17 * 5 + wi] as usize).copy_from_slice(&up_m);
                }
                if slot_of_ref[9 + 18 * 5 + wi] >= 0 {
                    row_mut(slot_of_ref[9 + 18 * 5 + wi] as usize).copy_from_slice(&dn_m);
                }
                if slot_of_ref[9 + 19 * 5 + wi] >= 0 {
                    let row = row_mut(slot_of_ref[9 + 19 * 5 + wi] as usize);
                    for i in 0..n {
                        row[i] = up_m[i] - dn_m[i];
                    }
                }
            }

            if slot_of_ref[9 + 20 * 5 + wi] >= 0 {
                compute_diff_ratios(dc_ref, w, 0, row_mut(slot_of_ref[9 + 20 * 5 + wi] as usize));
            }
            if slot_of_ref[9 + 21 * 5 + wi] >= 0 {
                compute_diff_ratios(dc_ref, w, 1, row_mut(slot_of_ref[9 + 21 * 5 + wi] as usize));
            }
            if slot_of_ref[9 + 22 * 5 + wi] >= 0 {
                compute_diff_ratios(dc_ref, w, 2, row_mut(slot_of_ref[9 + 22 * 5 + wi] as usize));
            }

            let need_v_mean = any_win_fam_l(23) || any_win_fam_l(24);
            let need_v_std = any_win_fam_l(24);
            if need_v_mean {
                let (v_mean, v_std) = rolling_mean_std(volume, w, need_v_std);
                if slot_of_ref[9 + 23 * 5 + wi] >= 0 {
                    let row = row_mut(slot_of_ref[9 + 23 * 5 + wi] as usize);
                    for i in 0..n {
                        let denom = if volume[i].is_finite() { volume[i] + 1e-12 } else { f64::NAN };
                        row[i] = safe_div(v_mean[i], denom);
                    }
                }
                if slot_of_ref[9 + 24 * 5 + wi] >= 0 {
                    let row = row_mut(slot_of_ref[9 + 24 * 5 + wi] as usize);
                    for i in 0..n {
                        let denom = if volume[i].is_finite() { volume[i] + 1e-12 } else { f64::NAN };
                        row[i] = safe_div(v_std[i], denom);
                    }
                }
            }

            if slot_of_ref[9 + 25 * 5 + wi] >= 0 {
                let (am, a_std) = rolling_mean_std(arv_ref, w, true);
                let row = row_mut(slot_of_ref[9 + 25 * 5 + wi] as usize);
                for i in 0..n {
                    row[i] = safe_div(a_std[i], am[i]);
                }
            }

            if slot_of_ref[9 + 26 * 5 + wi] >= 0 {
                compute_diff_ratios(dv_ref, w, 0, row_mut(slot_of_ref[9 + 26 * 5 + wi] as usize));
            }
            if slot_of_ref[9 + 27 * 5 + wi] >= 0 {
                compute_diff_ratios(dv_ref, w, 1, row_mut(slot_of_ref[9 + 27 * 5 + wi] as usize));
            }
            if slot_of_ref[9 + 28 * 5 + wi] >= 0 {
                compute_diff_ratios(dv_ref, w, 2, row_mut(slot_of_ref[9 + 28 * 5 + wi] as usize));
            }
        }
    });
}

/// Safe Tier 1 Rust API for fused batch Qlib-158 evaluation.
pub fn qlib158_batch(
    open: &[f64],
    high: &[f64],
    low: &[f64],
    close: &[f64],
    volume: &[f64],
    mask: &[u8],
) -> Result<Vec<f64>> {
    let n = close.len();
    if n == 0 {
        return Err(MonikaError::EmptyInput);
    }
    if open.len() != n || high.len() != n || low.len() != n || volume.len() != n {
        return Err(MonikaError::InvalidDimensions("OHLCV length mismatch".into()));
    }
    if mask.len() != QLIB158_FACTOR_COUNT || mask.iter().any(|&b| b > 1) {
        return Err(MonikaError::InvalidDimensions("mask must be 154 bytes of 0 or 1".into()));
    }
    let out_rows: usize = mask.iter().map(|&b| b as usize).sum();
    if out_rows == 0 {
        return Err(MonikaError::InvalidLength);
    }
    let mut out = vec![f64::NAN; out_rows * n];
    eval_qlib158_into(open, high, low, close, volume, mask, &mut out);
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_qlib158_factor_count() -> usize {
    ffi_guard(0, || QLIB158_FACTOR_COUNT)
}

#[no_mangle]
pub extern "C" fn monika_qlib158_batch_f64(
    open_ptr: *const f64,
    high_ptr: *const f64,
    low_ptr: *const f64,
    close_ptr: *const f64,
    volume_ptr: *const f64,
    n: usize,
    mask_ptr: *const u8,
    out_ptr: *mut f64,
    out_rows: usize,
) -> i32 {
    ffi_guard(-1, || {
        let max_elems = (isize::MAX as usize) / std::mem::size_of::<f64>();
        if open_ptr.is_null()
            || high_ptr.is_null()
            || low_ptr.is_null()
            || close_ptr.is_null()
            || volume_ptr.is_null()
            || mask_ptr.is_null()
            || out_ptr.is_null()
            || n == 0
            || n > max_elems
            || out_rows == 0
            || out_rows > QLIB158_FACTOR_COUNT
        {
            return -1;
        }
        let Some(total_elems) = out_rows.checked_mul(n) else {
            return -1;
        };
        if total_elems > max_elems {
            return -1;
        }
        let mask = unsafe { slice::from_raw_parts(mask_ptr, QLIB158_FACTOR_COUNT) };
        if mask.iter().any(|&b| b > 1) {
            return -1;
        }
        let popcount: usize = mask.iter().map(|&b| b as usize).sum();
        if popcount != out_rows {
            return -1;
        }

        let open = unsafe { slice::from_raw_parts(open_ptr, n) };
        let high = unsafe { slice::from_raw_parts(high_ptr, n) };
        let low = unsafe { slice::from_raw_parts(low_ptr, n) };
        let close = unsafe { slice::from_raw_parts(close_ptr, n) };
        let volume = unsafe { slice::from_raw_parts(volume_ptr, n) };
        let out = unsafe { slice::from_raw_parts_mut(out_ptr, total_elems) };

        eval_qlib158_into(open, high, low, close, volume, mask, out);
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_qlib158_all_154_factors_and_edge_cases() {
        assert_eq!(monika_qlib158_factor_count(), 154);

        let n = 80usize;
        let open: Vec<f64> = (0..n).map(|i| 100.0 + ((i as f64) * 0.31).sin() * 2.5 + (i as f64) * 0.05).collect();
        let close: Vec<f64> = (0..n).map(|i| 100.2 + ((i as f64) * 0.29).cos() * 2.3 + (i as f64) * 0.05).collect();
        let high: Vec<f64> = (0..n).map(|i| open[i].max(close[i]) + 0.8 + ((i % 3) as f64) * 0.2).collect();
        let low: Vec<f64> = (0..n).map(|i| open[i].min(close[i]) - 0.7 - ((i % 4) as f64) * 0.2).collect();
        let volume: Vec<f64> = (0..n).map(|i| 500.0 + ((i as f64) * 0.5).sin() * 200.0).collect();

        let mask = [1u8; QLIB158_FACTOR_COUNT];
        let res = qlib158_batch(&open, &high, &low, &close, &volume, &mask).unwrap();
        assert_eq!(res.len(), QLIB158_FACTOR_COUNT * n);
        // Spot check kmid & roc5 & last bar finite for all 154
        assert!((res[0] - (close[0] - open[0]) / (open[0] + 1e-12)).abs() < 1e-12);
        for slot in 0..QLIB158_FACTOR_COUNT {
            let last_v = res[slot * n + (n - 1)];
            assert!(last_v.is_finite(), "slot {slot} last bar not finite: {last_v}");
        }

        // Flat bars & zero volume + negative volume + NaNs/Infs trigger zero-denom, tie deque, and NaN branches
        let mut flat_o = vec![10.0; 25];
        let mut flat_h = vec![10.0; 25];
        let mut flat_l = vec![10.0; 25];
        let mut flat_c = vec![10.0; 25];
        let mut flat_v = vec![0.0; 25];
        flat_o[5] = f64::NAN;
        flat_h[6] = f64::INFINITY;
        flat_l[7] = f64::NEG_INFINITY;
        flat_c[8] = f64::NAN;
        flat_c[9] = 0.0;
        flat_c[10] = -1.0;
        flat_v[5] = -1.0;
        flat_v[6] = -2.0;
        flat_v[7] = f64::NAN;
        flat_v[12] = f64::MAX; // overflow prod in arv / safe_div

        let mut out_flat = vec![0.0; QLIB158_FACTOR_COUNT * 25];
        let code = monika_qlib158_batch_f64(
            flat_o.as_ptr(),
            flat_h.as_ptr(),
            flat_l.as_ptr(),
            flat_c.as_ptr(),
            flat_v.as_ptr(),
            25,
            mask.as_ptr(),
            out_flat.as_mut_ptr(),
            QLIB158_FACTOR_COUNT,
        );
        assert_eq!(code, 0);
        // Zero range h - l == 0 => kmid2 NaN at bar 0
        assert!(out_flat[25].is_nan());
        // Overflow in arv / safe_div
        assert!(safe_div(f64::MAX, 1e-300).is_nan());
        assert!(safe_div(1.0, -0.0).is_nan());
        assert!(safe_div(1.0, -2.0) < 0.0);
    }

    #[test]
    fn test_qlib158_short_input_selective_masks_and_fail_closed() {
        let one = [100.0];
        let mut one_mask = [0u8; QLIB158_FACTOR_COUNT];
        one_mask[0] = 1; // kmid only
        one_mask[9] = 1; // roc5 (n < w)
        one_mask[9 + 3 * 5] = 1; // beta5 (n < w)
        one_mask[9 + 4 * 5] = 1; // rsqr5 (n < w)
        one_mask[9 + 6 * 5] = 1; // max5 (n < w)
        one_mask[9 + 7 * 5] = 1; // min5 (n < w)
        one_mask[9 + 8 * 5] = 1; // qtlu5 (n < w)
        one_mask[9 + 9 * 5] = 1; // qtld5 (n < w)
        one_mask[9 + 10 * 5] = 1; // rank5 (n < w)
        one_mask[9 + 15 * 5] = 1; // corr5 (n < w)
        one_mask[9 + 20 * 5] = 1; // sump5 (n < w)
        one_mask[9 + 23 * 5] = 1; // vma5 (n < w)
        one_mask[9 + 25 * 5] = 1; // wvma5 (n < w)
        let short_res = qlib158_batch(&one, &one, &one, &one, &one, &one_mask).unwrap();
        assert_eq!(short_res.len(), 13);
        assert!(short_res[0].is_finite());
        assert!(short_res[1..].iter().all(|v| v.is_nan()));

        // Partial mask hitting imin / cntn / qtld-only branches and deque ties (decreasing then flat)
        let arr_o = [5.0, 5.0, 4.0, 4.0, 6.0, 5.0, 7.0];
        let arr_h = [6.0, 6.0, 5.0, 5.0, 7.0, 6.0, 8.0];
        let arr_l = [4.0, 4.0, 3.0, 3.0, 5.0, 4.0, 2.0];
        let arr_c = [5.0, 4.5, 4.0, 4.0, 6.0, 5.5, 6.5];
        let arr_v = [100.0, 90.0, 80.0, 85.0, 120.0, 110.0, 130.0];
        let mut sub_mask = [0u8; QLIB158_FACTOR_COUNT];
        sub_mask[9 + 9 * 5] = 1; // qtld5 only (without qtlu5)
        sub_mask[9 + 13 * 5] = 1; // imin5 only
        sub_mask[9 + 18 * 5] = 1; // cntn5 only
        sub_mask[9 + 24 * 5] = 1; // vstd5
        let sub_res = qlib158_batch(&arr_o, &arr_h, &arr_l, &arr_c, &arr_v, &sub_mask).unwrap();
        assert_eq!(sub_res.len(), 4 * 7);

        // Tier 1 errors
        assert!(qlib158_batch(&[], &[], &[], &[], &[], &sub_mask).is_err());
        assert!(qlib158_batch(&[1.0], &arr_h, &arr_l, &arr_c, &arr_v, &sub_mask).is_err());
        assert!(qlib158_batch(&arr_o, &[1.0], &arr_l, &arr_c, &arr_v, &sub_mask).is_err());
        assert!(qlib158_batch(&arr_o, &arr_h, &[1.0], &arr_c, &arr_v, &sub_mask).is_err());
        assert!(qlib158_batch(&arr_o, &arr_h, &arr_l, &arr_c, &[1.0], &sub_mask).is_err());
        assert!(qlib158_batch(&arr_o, &arr_h, &arr_l, &arr_c, &arr_v, &[0u8; 3]).is_err());
        let mut bad_mask = sub_mask;
        bad_mask[0] = 2;
        assert!(qlib158_batch(&arr_o, &arr_h, &arr_l, &arr_c, &arr_v, &bad_mask).is_err());
        let zero_mask = [0u8; QLIB158_FACTOR_COUNT];
        assert!(qlib158_batch(&arr_o, &arr_h, &arr_l, &arr_c, &arr_v, &zero_mask).is_err());

        // C-ABI fail-closed null / zero / overflow / mask checks
        let mut out = [0.0; 28];
        let p = arr_o.as_ptr();
        let mp = sub_mask.as_ptr();
        let op = out.as_mut_ptr();
        assert_eq!(monika_qlib158_batch_f64(std::ptr::null(), p, p, p, p, 7, mp, op, 4), -1);
        assert_eq!(monika_qlib158_batch_f64(p, std::ptr::null(), p, p, p, 7, mp, op, 4), -1);
        assert_eq!(monika_qlib158_batch_f64(p, p, std::ptr::null(), p, p, 7, mp, op, 4), -1);
        assert_eq!(monika_qlib158_batch_f64(p, p, p, std::ptr::null(), p, 7, mp, op, 4), -1);
        assert_eq!(monika_qlib158_batch_f64(p, p, p, p, std::ptr::null(), 7, mp, op, 4), -1);
        assert_eq!(monika_qlib158_batch_f64(p, p, p, p, p, 7, std::ptr::null(), op, 4), -1);
        assert_eq!(monika_qlib158_batch_f64(p, p, p, p, p, 7, mp, std::ptr::null_mut(), 4), -1);
        assert_eq!(monika_qlib158_batch_f64(p, p, p, p, p, 0, mp, op, 4), -1);
        assert_eq!(monika_qlib158_batch_f64(p, p, p, p, p, usize::MAX, mp, op, 4), -1);
        assert_eq!(monika_qlib158_batch_f64(p, p, p, p, p, 7, mp, op, 0), -1);
        assert_eq!(monika_qlib158_batch_f64(p, p, p, p, p, 7, mp, op, 155), -1);
        let big_n = ((isize::MAX as usize) / std::mem::size_of::<f64>()) / 2;
        assert_eq!(monika_qlib158_batch_f64(p, p, p, p, p, big_n, mp, op, 4), -1);
        assert_eq!(monika_qlib158_batch_f64(p, p, p, p, p, 7, bad_mask.as_ptr(), op, 4), -1);
        assert_eq!(monika_qlib158_batch_f64(p, p, p, p, p, 7, mp, op, 2), -1);

        // NaN high/low with finite close on rsv / max / min + positive/neg finite values on std/corr
        let mixed_h = [12.0, f64::NAN, 13.0, 14.0, 15.0, 16.0, 17.0];
        let mixed_l = [8.0, 9.0, f64::NAN, 10.0, 11.0, 12.0, 13.0];
        let mixed_c = [10.0, 11.0, 11.5, 12.0, 13.0, 14.0, f64::NAN];
        let mut rsv_mask = [0u8; QLIB158_FACTOR_COUNT];
        rsv_mask[9 + 11 * 5] = 1; // rsv5
        rsv_mask[9 + 10 * 5] = 1; // rank5
        let rsv_res = qlib158_batch(&arr_o, &mixed_h, &mixed_l, &mixed_c, &arr_v, &rsv_mask).unwrap();
        // rank5 (slot 59 -> row 0) is valid at bars 4 & 5, NaN at bar 6; rsv5 (slot 64 -> row 1) is NaN across all 7 bars
        assert!(rsv_res[4].is_finite() && rsv_res[5].is_finite() && rsv_res[6].is_nan());
        assert!(rsv_res[7..14].iter().all(|v| v.is_nan()));

        // Cover overflow check, only-lo quantile, only-dn cnt, zero-close/vol branches
        let mut q_lo_only = [0u8; QLIB158_FACTOR_COUNT];
        q_lo_only[9 + 13 * 5] = 1; // qtld5
        q_lo_only[9 + 18 * 5] = 1; // cntd5
        q_lo_only[9 + 16 * 5] = 1; // cntp5
        q_lo_only[9 + 25 * 5] = 1; // vsump5
        q_lo_only[9 + 26 * 5] = 1; // vsumn5
        let out_q = qlib158_batch(&arr_o, &arr_h, &arr_l, &arr_c, &arr_v, &q_lo_only).unwrap();
        assert_eq!(out_q.len(), 5 * 7);
        assert!(out_q[6].is_finite());

        let mut all_mask = [1u8; QLIB158_FACTOR_COUNT];
        all_mask[0] = 1;
        let zero_c = [0.0, 10.0, 0.0, 5.0, 5.0, 0.0, 10.0];
        let zero_v = [0.0, 0.0, 100.0, 0.0, 50.0, 0.0, 10.0];
        let out_z = qlib158_batch(&arr_o, &arr_h, &arr_l, &zero_c, &zero_v, &all_mask).unwrap();
        assert_eq!(out_z.len(), QLIB158_FACTOR_COUNT * 7);

        let huge_out = (isize::MAX as usize) / std::mem::size_of::<f64>();
        assert_eq!(monika_qlib158_batch_f64(p, p, p, p, p, huge_out, all_mask.as_ptr(), op, QLIB158_FACTOR_COUNT), -1);
        // Overflow in arv product (ret.abs() * vol -> Inf)
        let mut arv_mask = [0u8; QLIB158_FACTOR_COUNT];
        arv_mask[9 + 25 * 5] = 1;
        let _ = qlib158_batch(&[1.0, 10.0], &[1.0, 10.0], &[1.0, 10.0], &[1.0, 10.0], &[1e308, 1e308], &arv_mask).unwrap();

        // Cover n >= 512 parallel chunking branch + qtld-only/cntd-only masks
        let n_big = 520usize;
        let ob: Vec<f64> = (0..n_big).map(|i| 100.0 + (i as f64 * 0.1).sin()).collect();
        let hb: Vec<f64> = ob.iter().map(|v| v + 1.0).collect();
        let lb: Vec<f64> = ob.iter().map(|v| v - 1.0).collect();
        let cb: Vec<f64> = (0..n_big).map(|i| ob[i] + if i % 3 == 0 { -0.5 } else { 0.5 }).collect();
        let vb: Vec<f64> = (0..n_big).map(|i| 100.0 + (i % 7) as f64 * 10.0).collect();
        let out_big = qlib158_batch(&ob, &hb, &lb, &cb, &vb, &all_mask).unwrap();
        assert_eq!(out_big.len(), QLIB158_FACTOR_COUNT * n_big);
        let mut dn_only = [0u8; QLIB158_FACTOR_COUNT];
        dn_only[9 + 18 * 5] = 1; // cntd5 only
        dn_only[9 + 9 * 5] = 1; // qtld5 only (fam 9)
        dn_only[9 + 1 * 5] = 1; // ma5 only (hits std/beta false branches)
        let out_dn = qlib158_batch(&ob, &hb, &lb, &cb, &vb, &dn_only).unwrap();
        assert_eq!(out_dn.len(), 3 * n_big);
        let mut up_only = [0u8; QLIB158_FACTOR_COUNT];
        up_only[9 + 17 * 5] = 1; // cntp5 only (hits need_dn false)
        up_only[9 + 8 * 5] = 1; // qtlu5 only (hits need_lo false)
        up_only[9 + 2 * 5] = 1; // std5 only (hits ma/beta false)
        up_only[9 + 25 * 5] = 1; // wvma5
        let out_up = qlib158_batch(&ob, &hb, &lb, &cb, &vb, &up_only).unwrap();
        assert_eq!(out_up.len(), 4 * n_big);
    }
}
