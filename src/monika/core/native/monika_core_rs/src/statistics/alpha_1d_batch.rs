use crate::error::ffi_guard_i32;
use crate::ffi_check::valid_ptr_len;
use crate::parallel::resolve_thread_count;

#[inline]
fn safe_div(a: f64, b: f64) -> f64 {
    if !a.is_finite() || !b.is_finite() || b == 0.0 {
        f64::NAN
    } else {
        let sign = if b > 0.0 { 1.0 } else { -1.0 };
        let denom = b + 1e-12 * sign;
        let q = a / denom;
        if q.is_finite() { q } else { f64::NAN }
    }
}

#[inline]
fn max_nan(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() { f64::NAN } else { a.max(b) }
}

#[inline]
fn min_nan(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() { f64::NAN } else { a.min(b) }
}

fn delay(x: &[f64], d: usize) -> Vec<f64> {
    let n = x.len();
    let mut out = vec![f64::NAN; n];
    if d < n {
        out[d..].copy_from_slice(&x[..n - d]);
    }
    out
}

fn delta(x: &[f64], d: usize) -> Vec<f64> {
    let n = x.len();
    let mut out = vec![f64::NAN; n];
    if d < n {
        for i in d..n {
            out[i] = x[i] - x[i - d];
        }
    }
    out
}

fn ts_sum(x: &[f64], w: usize) -> Vec<f64> {
    let n = x.len();
    let mut out = vec![f64::NAN; n];
    if w == 0 || n < w {
        return out;
    }
    for i in (w - 1)..n {
        let mut s = 0.0;
        let mut ok = true;
        for &v in &x[(i + 1 - w)..=i] {
            if !v.is_finite() {
                ok = false;
                break;
            }
            s += v;
        }
        if ok {
            out[i] = s;
        }
    }
    out
}

fn ts_mean(x: &[f64], w: usize) -> Vec<f64> {
    let mut out = ts_sum(x, w);
    let inv = 1.0 / (w as f64);
    for v in &mut out {
        if v.is_finite() {
            *v *= inv;
        }
    }
    out
}

fn ts_mean_minp(x: &[f64], w: usize, min_p: usize) -> Vec<f64> {
    let n = x.len();
    let mut out = vec![f64::NAN; n];
    for i in 0..n {
        let start = (i + 1).saturating_sub(w);
        let mut s = 0.0;
        let mut c = 0usize;
        for &v in &x[start..=i] {
            if v.is_finite() {
                s += v;
                c += 1;
            }
        }
        if c >= min_p {
            out[i] = s / (c as f64);
        }
    }
    out
}

fn ts_std_minp(x: &[f64], w: usize, min_p: usize) -> Vec<f64> {
    let n = x.len();
    let mut out = vec![f64::NAN; n];
    for i in 0..n {
        let start = (i + 1).saturating_sub(w);
        let mut s = 0.0;
        let mut c = 0usize;
        for &v in &x[start..=i] {
            if v.is_finite() {
                s += v;
                c += 1;
            }
        }
        if c >= min_p && c >= 2 {
            let mean = s / (c as f64);
            let mut ss = 0.0;
            for &v in &x[start..=i] {
                if v.is_finite() {
                    let d = v - mean;
                    ss += d * d;
                }
            }
            out[i] = (ss / ((c - 1) as f64)).sqrt();
        }
    }
    out
}

fn ts_std(x: &[f64], w: usize) -> Vec<f64> {
    let n = x.len();
    let mut out = vec![f64::NAN; n];
    if w < 2 || n < w {
        return out;
    }
    for i in (w - 1)..n {
        let sl = &x[(i + 1 - w)..=i];
        let mut s = 0.0;
        let mut ok = true;
        for &v in sl {
            if !v.is_finite() {
                ok = false;
                break;
            }
            s += v;
        }
        if !ok {
            continue;
        }
        let mean = s / (w as f64);
        let mut ss = 0.0;
        for &v in sl {
            let d = v - mean;
            ss += d * d;
        }
        out[i] = (ss / ((w - 1) as f64)).sqrt();
    }
    out
}

fn ts_min(x: &[f64], w: usize) -> Vec<f64> {
    let n = x.len();
    let mut out = vec![f64::NAN; n];
    if w == 0 || n < w {
        return out;
    }
    for i in (w - 1)..n {
        let mut m = f64::INFINITY;
        let mut ok = true;
        for &v in &x[(i + 1 - w)..=i] {
            if !v.is_finite() {
                ok = false;
                break;
            }
            if v < m {
                m = v;
            }
        }
        if ok {
            out[i] = m;
        }
    }
    out
}

fn ts_max(x: &[f64], w: usize) -> Vec<f64> {
    let n = x.len();
    let mut out = vec![f64::NAN; n];
    if w == 0 || n < w {
        return out;
    }
    for i in (w - 1)..n {
        let mut m = f64::NEG_INFINITY;
        let mut ok = true;
        for &v in &x[(i + 1 - w)..=i] {
            if !v.is_finite() {
                ok = false;
                break;
            }
            if v > m {
                m = v;
            }
        }
        if ok {
            out[i] = m;
        }
    }
    out
}

fn ts_rank(x: &[f64], w: usize) -> Vec<f64> {
    let n = x.len();
    let mut out = vec![f64::NAN; n];
    if w == 0 || n < w {
        return out;
    }
    let wf = w as f64;
    for i in (w - 1)..n {
        let sl = &x[(i + 1 - w)..=i];
        let cur = sl[w - 1];
        if !cur.is_finite() {
            continue;
        }
        let mut less = 0usize;
        let mut eq = 0usize;
        let mut ok = true;
        for &v in sl {
            if !v.is_finite() {
                ok = false;
                break;
            }
            if v < cur {
                less += 1;
            } else if v == cur {
                eq += 1;
            }
        }
        if ok {
            out[i] = ((less as f64) + 0.5 * ((eq + 1) as f64)) / wf;
        }
    }
    out
}

fn decay_linear(x: &[f64], w: usize) -> Vec<f64> {
    let n = x.len();
    let mut out = vec![f64::NAN; n];
    if w == 0 || n < w {
        return out;
    }
    let denom = (w * (w + 1)) as f64 * 0.5;
    for i in (w - 1)..n {
        let sl = &x[(i + 1 - w)..=i];
        let mut acc = 0.0;
        let mut ok = true;
        for (k, &v) in sl.iter().enumerate() {
            if !v.is_finite() {
                ok = false;
                break;
            }
            acc += v * ((k + 1) as f64);
        }
        if ok {
            out[i] = acc / denom;
        }
    }
    out
}

fn ts_corr(a: &[f64], b: &[f64], w: usize) -> Vec<f64> {
    let n = a.len();
    let mut out = vec![f64::NAN; n];
    if w < 2 || n < w {
        return out;
    }
    let wf = w as f64;
    for i in (w - 1)..n {
        let sa = &a[(i + 1 - w)..=i];
        let sb = &b[(i + 1 - w)..=i];
        let mut ma = 0.0;
        let mut mb = 0.0;
        let mut ok = true;
        for k in 0..w {
            if !sa[k].is_finite() || !sb[k].is_finite() {
                ok = false;
                break;
            }
            ma += sa[k];
            mb += sb[k];
        }
        if !ok {
            continue;
        }
        ma /= wf;
        mb /= wf;
        let mut cov = 0.0;
        let mut va = 0.0;
        let mut vb = 0.0;
        for k in 0..w {
            let da = sa[k] - ma;
            let db = sb[k] - mb;
            cov += da * db;
            va += da * da;
            vb += db * db;
        }
        let denom = (va * vb).sqrt();
        if denom > 1e-12 && denom.is_finite() {
            out[i] = (cov / denom).clamp(-1.0, 1.0);
        }
    }
    out
}

#[inline]
fn sign_np(v: f64) -> f64 {
    if !v.is_finite() {
        f64::NAN
    } else if v > 0.0 {
        1.0
    } else if v < 0.0 {
        -1.0
    } else {
        0.0
    }
}

fn compute_one_factor(
    fid: u32,
    open: &[f64],
    high: &[f64],
    low: &[f64],
    close: &[f64],
    vol: &[f64],
    vwap: &[f64],
) -> Vec<f64> {
    let n = close.len();
    match fid {
        0 => {
            let c1 = delay(close, 1);
            let ret: Vec<f64> = (0..n).map(|i| safe_div(close[i] - c1[i], c1[i])).collect();
            let trend = ts_mean_minp(&ret, 20, 5);
            let resid: Vec<f64> = (0..n).map(|i| ret[i] - trend[i]).collect();
            ts_std_minp(&resid, 30, 10)
        }
        1 => ts_corr(open, vol, 10).into_iter().map(|v| -v).collect(),
        2 => {
            let adv20 = ts_mean(vol, 20);
            let d7 = delta(close, 7);
            let d7_abs: Vec<f64> = d7.iter().map(|v| v.abs()).collect();
            let rk = ts_rank(&d7_abs, 60);
            (0..n)
                .map(|i| {
                    if !adv20[i].is_finite() {
                        f64::NAN
                    } else if adv20[i] < vol[i] {
                        (-rk[i]) * sign_np(d7[i])
                    } else if close[i].is_finite() {
                        -1.0
                    } else {
                        f64::NAN
                    }
                })
                .collect()
        }
        3 => {
            let d1 = delta(close, 1);
            let min5 = ts_min(&d1, 5);
            let max5 = ts_max(&d1, 5);
            (0..n)
                .map(|i| {
                    if !min5[i].is_finite() || !max5[i].is_finite() {
                        f64::NAN
                    } else if min5[i] > 0.0 || max5[i] < 0.0 {
                        d1[i]
                    } else {
                        -d1[i]
                    }
                })
                .collect()
        }
        4 => {
            let dv = delta(vol, 1);
            let dc = delta(close, 1);
            (0..n).map(|i| sign_np(dv[i]) * (-dc[i])).collect()
        }
        5 => {
            let adv20 = ts_mean(vol, 20);
            let m8 = ts_mean(close, 8);
            let s8 = ts_std(close, 8);
            let m2 = ts_mean(close, 2);
            (0..n)
                .map(|i| {
                    let v_adv = safe_div(vol[i], adv20[i]);
                    if !m8[i].is_finite() || !s8[i].is_finite() || !m2[i].is_finite() || !v_adv.is_finite() {
                        f64::NAN
                    } else if (m8[i] + s8[i]) < m2[i] {
                        -1.0
                    } else if m2[i] < (m8[i] - s8[i]) || v_adv >= 1.0 {
                        1.0
                    } else {
                        -1.0
                    }
                })
                .collect()
        }
        6 => {
            let mh = ts_mean(high, 20);
            let dh2 = delta(high, 2);
            (0..n)
                .map(|i| {
                    if !mh[i].is_finite() {
                        f64::NAN
                    } else if mh[i] < high[i] {
                        -dh2[i]
                    } else {
                        0.0 * close[i]
                    }
                })
                .collect()
        }
        7 => {
            let m100 = ts_mean(close, 100);
            let dm = delta(&m100, 100);
            let c100 = delay(close, 100);
            let min100 = ts_min(close, 100);
            let dc3 = delta(close, 3);
            (0..n)
                .map(|i| {
                    let x = safe_div(dm[i], c100[i]);
                    if !x.is_finite() {
                        f64::NAN
                    } else if x <= 0.05 {
                        -(close[i] - min100[i])
                    } else {
                        -dc3[i]
                    }
                })
                .collect()
        }
        8 => {
            let rv = ts_rank(vol, 5);
            let rh = ts_rank(high, 5);
            let c = ts_corr(&rv, &rh, 5);
            ts_max(&c, 3).into_iter().map(|v| -v).collect()
        }
        9 => {
            let c1 = delay(close, 1);
            let ret: Vec<f64> = (0..n).map(|i| if c1[i] != 0.0 { close[i] / c1[i] - 1.0 } else { f64::NAN }).collect();
            let chl: Vec<f64> = (0..n).map(|i| close[i] + high[i] - low[i]).collect();
            let r1 = ts_rank(vol, 32);
            let r2 = ts_rank(&chl, 16);
            let r3 = ts_rank(&ret, 32);
            (0..n).map(|i| r1[i] * (1.0 - r2[i]) * (1.0 - r3[i])).collect()
        }
        10 => (0..n).map(|i| (high[i] * low[i]).sqrt() - vwap[i]).collect(),
        11 => {
            let adv20 = ts_mean(vol, 20);
            let ratio: Vec<f64> = (0..n).map(|i| safe_div(vol[i], adv20[i])).collect();
            let nd7: Vec<f64> = delta(close, 7).into_iter().map(|v| -v).collect();
            let r1 = ts_rank(&ratio, 20);
            let r2 = ts_rank(&nd7, 8);
            (0..n).map(|i| r1[i] * r2[i]).collect()
        }
        12 => {
            let c20 = delay(close, 20);
            let c10 = delay(close, 10);
            let c1 = delay(close, 1);
            (0..n)
                .map(|i| {
                    let x = ((c20[i] - c10[i]) / 10.0) - ((c10[i] - close[i]) / 10.0);
                    if !x.is_finite() {
                        f64::NAN
                    } else if 0.25 < x {
                        -1.0
                    } else if x < 0.0 {
                        1.0
                    } else {
                        -(close[i] - c1[i])
                    }
                })
                .collect()
        }
        13 => {
            let d1 = delta(close, 1);
            let c1 = delay(close, 1);
            let d1_lag = delta(&c1, 1);
            let corr = ts_corr(&d1, &d1_lag, 250);
            let r_sq: Vec<f64> = (0..n)
                .map(|i| {
                    let q = safe_div(d1[i], c1[i]);
                    q * q
                })
                .collect();
            let denom = ts_sum(&r_sq, 250);
            (0..n).map(|i| safe_div(safe_div(corr[i] * d1[i], close[i]), denom[i])).collect()
        }
        14 => {
            let c20 = delay(close, 20);
            let c10 = delay(close, 10);
            let c1 = delay(close, 1);
            (0..n)
                .map(|i| {
                    let x = ((c20[i] - c10[i]) / 10.0) - ((c10[i] - close[i]) / 10.0);
                    if !x.is_finite() {
                        f64::NAN
                    } else if x < -0.1 {
                        1.0
                    } else {
                        -(close[i] - c1[i])
                    }
                })
                .collect()
        }
        15 => {
            let c20 = delay(close, 20);
            let c10 = delay(close, 10);
            let c1 = delay(close, 1);
            (0..n)
                .map(|i| {
                    let x = ((c20[i] - c10[i]) / 10.0) - ((c10[i] - close[i]) / 10.0);
                    if !x.is_finite() {
                        f64::NAN
                    } else if x < -0.05 {
                        1.0
                    } else {
                        -(close[i] - c1[i])
                    }
                })
                .collect()
        }
        16 => {
            let x: Vec<f64> = (0..n)
                .map(|i| safe_div((close[i] - low[i]) - (high[i] - close[i]), close[i] - low[i]))
                .collect();
            delta(&x, 9).into_iter().map(|v| -v).collect()
        }
        17 => (0..n)
            .map(|i| {
                let num = (low[i] - close[i]) * open[i].powi(5);
                let den = (low[i] - high[i]) * close[i].powi(5);
                -safe_div(num, den)
            })
            .collect(),
        18 => {
            let c = ts_corr(vwap, vol, 4);
            let d = decay_linear(&c, 8);
            ts_rank(&d, 6).into_iter().map(|v| -v).collect()
        }
        19 => {
            let c = ts_corr(vwap, vol, 4);
            let d = decay_linear(&c, 16);
            ts_rank(&d, 8).into_iter().map(|v| -v).collect()
        }
        20 => {
            let vmax = ts_max(vwap, 15);
            let diff: Vec<f64> = (0..n).map(|i| vwap[i] - vmax[i]).collect();
            let base = ts_rank(&diff, 21);
            let exp = delta(close, 5);
            (0..n)
                .map(|i| {
                    if !base[i].is_finite() || !exp[i].is_finite() {
                        f64::NAN
                    } else {
                        let ec = exp[i].clamp(-50.0, 50.0);
                        sign_np(base[i]) * base[i].abs().powf(ec)
                    }
                })
                .collect()
        }
        21 => {
            let adv10 = ts_mean(vol, 10);
            let a = ts_rank(&decay_linear(&ts_corr(low, &adv10, 7), 6), 4);
            let b = ts_rank(&decay_linear(&delta(vwap, 3), 10), 15);
            (0..n).map(|i| a[i] - b[i]).collect()
        }
        22 => (0..n).map(|i| safe_div(close[i] - open[i], high[i] - low[i] + 0.001)).collect(),
        23 => {
            let rng: Vec<f64> = (0..n).map(|i| high[i] - low[i]).collect();
            let avg = ts_mean(&rng, 10);
            (0..n).map(|i| safe_div(rng[i], avg[i]) - 1.0).collect()
        }
        24 => {
            let asym: Vec<f64> = (0..n)
                .map(|i| {
                    let cr = high[i] - low[i];
                    let bh = max_nan(open[i], close[i]);
                    let bl = min_nan(open[i], close[i]);
                    safe_div((bl - low[i]) - (high[i] - bh), cr)
                })
                .collect();
            ts_mean(&asym, 5)
        }
        25 => {
            let log_v: Vec<f64> = vol.iter().map(|&v| if v > 0.0 { v.ln() } else { f64::NAN }).collect();
            let dlv = delta(&log_v, 1);
            let ir: Vec<f64> = (0..n).map(|i| safe_div(close[i] - open[i], open[i])).collect();
            let rv = ts_rank(&dlv, 6);
            let rr = ts_rank(&ir, 6);
            ts_corr(&rv, &rr, 6).into_iter().map(|v| -v).collect()
        }
        26 => {
            let pv: Vec<f64> = (0..n).map(|i| close[i] * vol[i]).collect();
            let sf = ts_sum(&pv, 5);
            let vf = ts_sum(vol, 5);
            let ss = ts_sum(&pv, 14);
            let vs = ts_sum(vol, 14);
            (0..n)
                .map(|i| {
                    let vwf = safe_div(sf[i], vf[i]);
                    let vws = safe_div(ss[i], vs[i]);
                    safe_div(vwf - vws, vws)
                })
                .collect()
        }
        _ => vec![f64::NAN; n],
    }
}

const META: [(usize, u8); 27] = [
    (30, 8),
    (10, 1 | 16 | 8),
    (67, 8 | 16),
    (6, 8),
    (2, 8 | 16),
    (20, 8 | 16),
    (20, 2 | 8),
    (200, 8),
    (13, 2 | 16 | 8),
    (33, 2 | 4 | 8 | 16),
    (1, 2 | 4 | 32 | 8),
    (39, 8 | 16),
    (21, 8),
    (251, 8),
    (21, 8),
    (21, 8),
    (10, 2 | 4 | 8),
    (1, 1 | 2 | 4 | 8),
    (25, 16 | 32 | 8),
    (30, 16 | 32 | 8),
    (35, 8 | 32),
    (30, 4 | 16 | 32 | 8),
    (1, 1 | 2 | 4 | 8),
    (10, 2 | 4 | 8),
    (5, 1 | 2 | 4 | 8),
    (12, 8 | 1 | 16),
    (14, 8 | 16),
];

#[no_mangle]
pub extern "C" fn monika_alpha_1d_batch_f64(
    open_ptr: *const f64,
    high_ptr: *const f64,
    low_ptr: *const f64,
    close_ptr: *const f64,
    vol_ptr: *const f64,
    vwap_ptr: *const f64,
    len: usize,
    factor_ids_ptr: *const u32,
    n_factors: usize,
    out_matrix_ptr: *mut f64,
    out_len: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        let Some(expected) = n_factors.checked_mul(len) else {
            return -1;
        };
        if out_len != expected
            || !valid_ptr_len(open_ptr, len)
            || !valid_ptr_len(high_ptr, len)
            || !valid_ptr_len(low_ptr, len)
            || !valid_ptr_len(close_ptr, len)
            || !valid_ptr_len(vol_ptr, len)
            || (!vwap_ptr.is_null() && !valid_ptr_len(vwap_ptr, len))
            || !valid_ptr_len(factor_ids_ptr, n_factors)
            || !valid_ptr_len(out_matrix_ptr, expected)
        {
            return -1;
        }
        if n_factors == 0 || len == 0 {
            return 0;
        }
        let open = unsafe { std::slice::from_raw_parts(open_ptr, len) };
        let high = unsafe { std::slice::from_raw_parts(high_ptr, len) };
        let low = unsafe { std::slice::from_raw_parts(low_ptr, len) };
        let close = unsafe { std::slice::from_raw_parts(close_ptr, len) };
        let vol = unsafe { std::slice::from_raw_parts(vol_ptr, len) };
        let nan_vwap = if vwap_ptr.is_null() { vec![f64::NAN; len] } else { Vec::new() };
        let vwap: &[f64] = if vwap_ptr.is_null() {
            &nan_vwap
        } else {
            unsafe { std::slice::from_raw_parts(vwap_ptr, len) }
        };
        let fids = unsafe { std::slice::from_raw_parts(factor_ids_ptr, n_factors) };
        if fids.iter().any(|&f| f >= 27) {
            return -1;
        }
        let out = unsafe { std::slice::from_raw_parts_mut(out_matrix_ptr, expected) };
        let n_threads = resolve_thread_count(n_factors, 4);
        let chunk_factors = n_factors.div_ceil(n_threads);
        std::thread::scope(|s| {
            for (ci, out_chunk) in out.chunks_mut(chunk_factors * len).enumerate() {
                let start_f = ci * chunk_factors;
                let cnt_f = out_chunk.len() / len;
                let fid_slice = &fids[start_f..start_f + cnt_f];
                s.spawn(move || {
                    for (local_i, &fid) in fid_slice.iter().enumerate() {
                        let mut vals = compute_one_factor(fid, open, high, low, close, vol, vwap);
                        let (warmup, col_mask) = META[fid as usize];
                        for i in 0..len {
                            if !vals[i].is_finite() {
                                vals[i] = f64::NAN;
                                continue;
                            }
                            let bad = ((col_mask & 1) != 0 && open[i].is_nan())
                                || ((col_mask & 2) != 0 && high[i].is_nan())
                                || ((col_mask & 4) != 0 && low[i].is_nan())
                                || ((col_mask & 8) != 0 && close[i].is_nan())
                                || ((col_mask & 16) != 0 && vol[i].is_nan())
                                || ((col_mask & 32) != 0 && vwap[i].is_nan());
                            if bad {
                                vals[i] = f64::NAN;
                            }
                        }
                        if len < warmup {
                            vals.fill(f64::NAN);
                        } else if warmup > 1 {
                            vals[..(warmup - 1)].fill(f64::NAN);
                        }
                        out_chunk[local_i * len..(local_i + 1) * len].copy_from_slice(&vals);
                    }
                });
            }
        });
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_all_27_factors_and_guards() {
        let n = 280usize;
        let open: Vec<f64> = (0..n).map(|i| 100.0 + ((i as f64) * 1.13).sin() * 2.0 + ((i as f64) * 0.27).cos() * 0.5 + (i as f64) * 0.03).collect();
        let close: Vec<f64> = (0..n).map(|i| 100.1 + ((i as f64) * 0.87).cos() * 2.0 + ((i as f64) * 1.71).sin() * 0.4 + (i as f64) * 0.03).collect();
        let high: Vec<f64> = (0..n).map(|i| open[i].max(close[i]) + 0.5 + ((i * 7) % 5) as f64 * 0.1).collect();
        let low: Vec<f64> = (0..n).map(|i| open[i].min(close[i]) - 0.5 - ((i * 3) % 5) as f64 * 0.1).collect();
        let vol: Vec<f64> = (0..n).map(|i| 1000.0 + ((i as f64) * 1.41).sin() * 300.0 + ((i as f64) * 0.63).cos() * 120.0).collect();
        let vwap: Vec<f64> = (0..n).map(|i| (high[i] + low[i] + close[i]) / 3.0).collect();
        let fids: Vec<u32> = (0..27).collect();
        let mut out = vec![f64::NAN; 27 * n];
        assert_eq!(
            monika_alpha_1d_batch_f64(
                open.as_ptr(), high.as_ptr(), low.as_ptr(), close.as_ptr(), vol.as_ptr(), vwap.as_ptr(),
                n, fids.as_ptr(), 27, out.as_mut_ptr(), 27 * n
            ),
            0
        );
        for fid in 0..27 {
            let row = &out[fid * n..(fid + 1) * n];
            assert!(row.last().is_some_and(|v| v.is_finite()), "factor {fid} last bar not finite");
        }
        assert_eq!(
            monika_alpha_1d_batch_f64(
                open.as_ptr(), high.as_ptr(), low.as_ptr(), close.as_ptr(), vol.as_ptr(), core::ptr::null(),
                n, [27u32].as_ptr(), 1, out.as_mut_ptr(), n
            ),
            -1
        );

        // Cover helper edge branches: short series, NaN/Inf, zero denom, negative vol, overflow, null, empty, fid=99
        let tiny = [1.0, 2.0];
        assert!(delay(&tiny, 5).iter().all(|v| v.is_nan()));
        assert!(delta(&tiny, 5).iter().all(|v| v.is_nan()));
        assert!(ts_sum(&tiny, 0).iter().all(|v| v.is_nan()));
        assert!(ts_std(&tiny, 1).iter().all(|v| v.is_nan()));
        assert!(ts_std(&[1.0, f64::NAN, 2.0, 3.0], 2)[1].is_nan());
        assert!(ts_min(&tiny, 0).iter().all(|v| v.is_nan()));
        assert!(ts_max(&tiny, 0).iter().all(|v| v.is_nan()));
        assert!(decay_linear(&tiny, 0).iter().all(|v| v.is_nan()));
        assert!(ts_rank(&tiny, 0).iter().all(|v| v.is_nan()));
        assert!(ts_corr(&tiny, &tiny, 1).iter().all(|v| v.is_nan()));
        assert!(ts_corr(&[1.0, 2.0, 3.0], &[2.0, 4.0, 6.0], 2)[2].is_finite());
        assert!(ts_corr(&[1.0, 1.0, 1.0], &[2.0, 2.0, 2.0], 2)[2].is_nan());
        // Factor 2 NaN close where adv20 >= vol, factor 7 x > 0.05 ramp (needs >= 200 bars for delta(m100,100)), factor 16/18
        let jmp_c: Vec<f64> = (0..220).map(|i| 100.0 + (i as f64) * 10.0).collect();
        let jmp_v = vec![10.0; 220];
        let mut c2 = jmp_c.clone();
        c2[30] = f64::NAN;
        let _ = compute_one_factor(2, &jmp_c, &jmp_c, &jmp_c, &c2, &jmp_v, &jmp_c);
        let _ = compute_one_factor(7, &jmp_c, &jmp_c, &jmp_c, &jmp_c, &jmp_v, &jmp_c);
        let big_c = vec![1e200; 120];
        let _ = compute_one_factor(16, &big_c, &big_c, &big_c, &big_c, &jmp_v, &big_c);
        let _ = compute_one_factor(18, &big_c, &big_c, &big_c, &big_c, &jmp_v, &big_c);
        assert!(safe_div(f64::MAX, 1e-300).is_nan());
        assert_eq!(sign_np(0.0), 0.0);
        assert!(max_nan(f64::NAN, 1.0).is_nan());
        assert!(min_nan(f64::NAN, 1.0).is_nan());
        assert!(safe_div(1.0, 0.0).is_nan());
        assert!(compute_one_factor(99, &open, &high, &low, &close, &vol, &vwap).iter().all(|v| v.is_nan()));

        // Short length (< warmup) + NaN + zero close + negative vol across all 27 factors
        let mut o_edge = open[..20].to_vec();
        let mut h_edge = high[..20].to_vec();
        let mut l_edge = low[..20].to_vec();
        let mut c_edge = close[..20].to_vec();
        let mut v_edge = vol[..20].to_vec();
        let mut w_edge = vwap[..20].to_vec();
        c_edge[2] = 0.0;
        v_edge[3] = -1.0;
        w_edge[4] = f64::NAN;
        let mut out_short = vec![0.0; 27 * 20];
        assert_eq!(
            monika_alpha_1d_batch_f64(
                o_edge.as_ptr(), h_edge.as_ptr(), l_edge.as_ptr(), c_edge.as_ptr(), v_edge.as_ptr(), w_edge.as_ptr(),
                20, fids.as_ptr(), 27, out_short.as_mut_ptr(), out_short.len()
            ),
            0
        );
        // Also cover fid 0..27 overflow, null, empty
        o_edge[0] = f64::NAN;
        h_edge[0] = f64::NAN;
        l_edge[0] = f64::NAN;
        c_edge[1] = f64::NAN; // fid=10 ignores close, hits col_mask NaN propagation guard
        assert_eq!(
            monika_alpha_1d_batch_f64(
                o_edge.as_ptr(), h_edge.as_ptr(), l_edge.as_ptr(), c_edge.as_ptr(), v_edge.as_ptr(), w_edge.as_ptr(),
                20, fids.as_ptr(), 27, out_short.as_mut_ptr(), out_short.len()
            ),
            0
        );
        assert_eq!(
            monika_alpha_1d_batch_f64(
                open.as_ptr(), high.as_ptr(), low.as_ptr(), close.as_ptr(), vol.as_ptr(), vwap.as_ptr(),
                usize::MAX, fids.as_ptr(), 2, out.as_mut_ptr(), 2
            ),
            -1
        );
        assert_eq!(
            monika_alpha_1d_batch_f64(
                core::ptr::null(), high.as_ptr(), low.as_ptr(), close.as_ptr(), vol.as_ptr(), vwap.as_ptr(),
                10, fids.as_ptr(), 1, out.as_mut_ptr(), 10
            ),
            -1
        );
        assert_eq!(
            monika_alpha_1d_batch_f64(
                core::ptr::null(), core::ptr::null(), core::ptr::null(), core::ptr::null(), core::ptr::null(), core::ptr::null(),
                0, core::ptr::null(), 0, core::ptr::null_mut(), 0
            ),
            0
        );
    }
}
