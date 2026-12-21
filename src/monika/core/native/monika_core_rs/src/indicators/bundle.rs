use crate::error::ffi_guard_i32;
use crate::ffi_check::{ranges_disjoint, valid_ptr_len};
use crate::indicators::moving_averages::{donchian_channels, ema, sma, supertrend};
use crate::indicators::oscillators::{macd, rsi, stochastic};
use crate::indicators::volatility::{adx, atr, bollinger_bands};
use crate::statistics::rolling::rolling_corr;
use crate::statistics::volatility::yang_zhang;

pub const BUNDLE_FLAG_OBV: u32 = 1 << 0;
pub const BUNDLE_FLAG_YZ_AC1: u32 = 1 << 1;
pub const BUNDLE_FLAG_EXTENDED: u32 = 1 << 2;

#[repr(C)]
#[derive(Debug, Clone, Copy)]
pub struct CCanonicalIndicatorConfig {
    pub rsi_period: usize,
    pub macd_fast: usize,
    pub macd_slow: usize,
    pub macd_signal: usize,
    pub bb_period: usize,
    pub bb_std: f64,
    pub stoch_k: usize,
    pub stoch_d: usize,
    pub atr_period: usize,
    pub adx_period: usize,
    pub yz_window: usize,
    pub ac1_window: usize,
    pub supertrend_period: usize,
    pub supertrend_mult: f64,
    pub donchian_window: usize,
    pub keltner_window: usize,
    pub keltner_atr: usize,
    pub keltner_mult: f64,
    pub ichi_tenkan: usize,
    pub ichi_kijun: usize,
    pub flags: u32,
}

#[inline]
fn write_tail(out: &mut [f64], row: usize, n_tail: usize, series: &[f64]) {
    let dst = &mut out[row * n_tail..(row + 1) * n_tail];
    let start = series.len().saturating_sub(n_tail);
    let src = &series[start..];
    if src.len() == n_tail {
        dst.copy_from_slice(src);
    } else {
        dst.fill(f64::NAN);
    }
}

#[inline]
fn write_nan_row(out: &mut [f64], row: usize, n_tail: usize) {
    out[row * n_tail..(row + 1) * n_tail].fill(f64::NAN);
}

#[inline]
fn expected_row_count(n_sma: usize, n_ema: usize, flags: u32) -> usize {
    let mut rows = n_sma + n_ema + 15;
    if flags & BUNDLE_FLAG_OBV != 0 {
        rows += 1;
    }
    if flags & BUNDLE_FLAG_YZ_AC1 != 0 {
        rows += 2;
    }
    if flags & BUNDLE_FLAG_EXTENDED != 0 {
        rows += 9;
    }
    rows
}

fn compute_obv_vec(closes: &[f64], vols: &[f64]) -> Vec<f64> {
    let n = closes.len();
    let mut out = vec![0.0_f64; n];
    if n == 0 || !vols.iter().any(|&v| v > 0.0) {
        return out;
    }
    let mut acc = 0.0_f64;
    for i in 1..n {
        let diff = closes[i] - closes[i - 1];
        let dir = if diff > 0.0 {
            1.0
        } else if diff < 0.0 {
            -1.0
        } else {
            0.0
        };
        acc += dir * vols[i];
        out[i] = if acc.is_nan() { 0.0 } else { acc };
    }
    out
}

fn compute_vwap_vec(
    highs: &[f64],
    lows: &[f64],
    closes: &[f64],
    vols: &[f64],
    day_codes: Option<&[i64]>,
) -> Vec<f64> {
    let n = closes.len();
    let mut out = vec![f64::NAN; n];
    let mut cum_pv = 0.0_f64;
    let mut cum_v = 0.0_f64;
    let mut cum_tp = 0.0_f64;
    let mut day_count = 0usize;
    let mut prev_day = i64::MIN;
    for i in 0..n {
        if let Some(ds) = day_codes {
            if ds[i] != prev_day {
                cum_pv = 0.0;
                cum_v = 0.0;
                cum_tp = 0.0;
                day_count = 0;
                prev_day = ds[i];
            }
        }
        let tp = (highs[i] + lows[i] + closes[i]) / 3.0;
        let vol = if vols[i].is_finite() && vols[i] > 0.0 {
            vols[i]
        } else {
            0.0
        };
        cum_pv += tp * vol;
        cum_v += vol;
        cum_tp += tp;
        day_count += 1;
        out[i] = if cum_v > 0.0 {
            cum_pv / cum_v
        } else {
            cum_tp / (day_count as f64)
        };
    }
    out
}

fn compute_ichimoku_mid(highs: &[f64], lows: &[f64], period: usize) -> Vec<f64> {
    let n = highs.len();
    let mut out = vec![f64::NAN; n];
    if period == 0 || n < period {
        return out;
    }
    for i in (period - 1)..n {
        let mut mx = f64::NEG_INFINITY;
        let mut mn = f64::INFINITY;
        let mut bad = false;
        for j in (i + 1 - period)..=i {
            if highs[j].is_nan() || lows[j].is_nan() {
                bad = true;
                break;
            }
            if highs[j] > mx {
                mx = highs[j];
            }
            if lows[j] < mn {
                mn = lows[j];
            }
        }
        out[i] = if bad { f64::NAN } else { 0.5 * (mx + mn) };
    }
    out
}

#[no_mangle]
pub extern "C" fn monika_compute_canonical_bundle_f64(
    open_ptr: *const f64,
    high_ptr: *const f64,
    low_ptr: *const f64,
    close_ptr: *const f64,
    vol_ptr: *const f64,
    day_codes_ptr: *const i64,
    len: usize,
    sma_periods_ptr: *const usize,
    n_sma: usize,
    ema_periods_ptr: *const usize,
    n_ema: usize,
    cfg_ptr: *const CCanonicalIndicatorConfig,
    n_tail: usize,
    out_matrix_ptr: *mut f64,
    out_len: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if len == 0
            || n_tail == 0
            || n_tail > len
            || !valid_ptr_len(open_ptr, len)
            || !valid_ptr_len(high_ptr, len)
            || !valid_ptr_len(low_ptr, len)
            || !valid_ptr_len(close_ptr, len)
            || !valid_ptr_len(vol_ptr, len)
            || (!day_codes_ptr.is_null() && !valid_ptr_len(day_codes_ptr, len))
            || !valid_ptr_len(sma_periods_ptr, n_sma)
            || !valid_ptr_len(ema_periods_ptr, n_ema)
            || !valid_ptr_len(cfg_ptr, 1)
            || !valid_ptr_len(out_matrix_ptr, out_len)
            || !ranges_disjoint(close_ptr, len, out_matrix_ptr, out_len)
        {
            return -1;
        }
        let cfg = unsafe { &*cfg_ptr };
        let expected_rows = expected_row_count(n_sma, n_ema, cfg.flags);
        if expected_rows.checked_mul(n_tail) != Some(out_len) {
            return -1;
        }

        let opens = unsafe { std::slice::from_raw_parts(open_ptr, len) };
        let highs = unsafe { std::slice::from_raw_parts(high_ptr, len) };
        let lows = unsafe { std::slice::from_raw_parts(low_ptr, len) };
        let closes = unsafe { std::slice::from_raw_parts(close_ptr, len) };
        let vols = unsafe { std::slice::from_raw_parts(vol_ptr, len) };
        let day_codes = if day_codes_ptr.is_null() {
            None
        } else {
            Some(unsafe { std::slice::from_raw_parts(day_codes_ptr, len) })
        };
        let sma_periods = if n_sma == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(sma_periods_ptr, n_sma) }
        };
        let ema_periods = if n_ema == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(ema_periods_ptr, n_ema) }
        };
        let out = unsafe { std::slice::from_raw_parts_mut(out_matrix_ptr, out_len) };

        let mut row = 0usize;
        for &p in sma_periods {
            match sma(closes, p) {
                Ok(v) => write_tail(out, row, n_tail, &v),
                Err(_) => write_nan_row(out, row, n_tail),
            }
            row += 1;
        }
        for &p in ema_periods {
            match ema(closes, p) {
                Ok(v) => write_tail(out, row, n_tail, &v),
                Err(_) => write_nan_row(out, row, n_tail),
            }
            row += 1;
        }

        // base + 0: RSI
        match rsi(closes, cfg.rsi_period) {
            Ok(v) => write_tail(out, row, n_tail, &v),
            Err(_) => write_nan_row(out, row, n_tail),
        }
        row += 1;

        // base + 1, 2, 3: MACD line, signal, hist
        match macd(closes, cfg.macd_fast, cfg.macd_slow, cfg.macd_signal) {
            Ok(m) => {
                write_tail(out, row, n_tail, &m.macd);
                write_tail(out, row + 1, n_tail, &m.signal);
                write_tail(out, row + 2, n_tail, &m.histogram);
            }
            Err(_) => {
                write_nan_row(out, row, n_tail);
                write_nan_row(out, row + 1, n_tail);
                write_nan_row(out, row + 2, n_tail);
            }
        }
        row += 3;

        // base + 4, 5, 6, 7, 8: BB upper, mid, lower, pct_b, width (* 100.0)
        match bollinger_bands(closes, cfg.bb_period, cfg.bb_std) {
            Ok(bb) => {
                let mut pct_b = vec![f64::NAN; len];
                let mut width = vec![f64::NAN; len];
                for i in 0..len {
                    let diff = bb.upper[i] - bb.lower[i];
                    pct_b[i] = if !diff.is_finite() {
                        f64::NAN
                    } else if diff != 0.0 {
                        (closes[i] - bb.lower[i]) / diff
                    } else {
                        0.0
                    };
                    let m = bb.middle[i];
                    width[i] = if !m.is_finite() {
                        f64::NAN
                    } else if m != 0.0 {
                        (diff / m) * 100.0
                    } else {
                        0.0
                    };
                }
                write_tail(out, row, n_tail, &bb.upper);
                write_tail(out, row + 1, n_tail, &bb.middle);
                write_tail(out, row + 2, n_tail, &bb.lower);
                write_tail(out, row + 3, n_tail, &pct_b);
                write_tail(out, row + 4, n_tail, &width);
            }
            Err(_) => {
                for off in 0..5 {
                    write_nan_row(out, row + off, n_tail);
                }
            }
        }
        row += 5;

        // base + 9, 10: STOCH k, d
        match stochastic(highs, lows, closes, cfg.stoch_k, cfg.stoch_d) {
            Ok(st) => {
                write_tail(out, row, n_tail, &st.k);
                write_tail(out, row + 1, n_tail, &st.d);
            }
            Err(_) => {
                write_nan_row(out, row, n_tail);
                write_nan_row(out, row + 1, n_tail);
            }
        }
        row += 2;

        // base + 11: ATR
        match atr(highs, lows, closes, cfg.atr_period) {
            Ok(a) => write_tail(out, row, n_tail, &a),
            Err(_) => write_nan_row(out, row, n_tail),
        }
        row += 1;

        // base + 12, 13, 14: ADX, +DI, -DI
        match adx(highs, lows, closes, cfg.adx_period) {
            Ok(ax) => {
                write_tail(out, row, n_tail, &ax.adx);
                write_tail(out, row + 1, n_tail, &ax.plus_di);
                write_tail(out, row + 2, n_tail, &ax.minus_di);
            }
            Err(_) => {
                write_nan_row(out, row, n_tail);
                write_nan_row(out, row + 1, n_tail);
                write_nan_row(out, row + 2, n_tail);
            }
        }
        row += 3;

        if cfg.flags & BUNDLE_FLAG_OBV != 0 {
            let obv = compute_obv_vec(closes, vols);
            write_tail(out, row, n_tail, &obv);
            row += 1;
        }

        if cfg.flags & BUNDLE_FLAG_YZ_AC1 != 0 {
            // Match _classic_core.py:49-52 clamping
            let yz_w = cfg.yz_window.max(2);
            if len >= yz_w + 1 {
                let mut oc = Vec::with_capacity(len);
                let mut hc = Vec::with_capacity(len);
                let mut lc = Vec::with_capacity(len);
                for i in 0..len {
                    let op = opens[i].max(1e-6);
                    oc.push(op);
                    hc.push(highs[i].max(op));
                    lc.push(lows[i].max(1e-6));
                }
                let yz = yang_zhang(&oc, &hc, &lc, closes, yz_w).unwrap_or_default();
                write_tail(out, row, n_tail, &yz);
            } else {
                write_nan_row(out, row, n_tail);
            }
            let ac_w = cfg.ac1_window.max(2);
            if len >= ac_w + 2 {
                let mut rets = vec![f64::NAN; len];
                let mut lag = vec![f64::NAN; len];
                for i in 1..len {
                    if closes[i - 1] != 0.0 {
                        rets[i] = (closes[i] / closes[i - 1]) - 1.0;
                    }
                    lag[i] = rets[i - 1];
                }
                let ac = rolling_corr(&rets, &lag, ac_w).unwrap_or_default();
                write_tail(out, row + 1, n_tail, &ac);
            } else {
                write_nan_row(out, row + 1, n_tail);
            }
            row += 2;
        }

        if cfg.flags & BUNDLE_FLAG_EXTENDED != 0 {
            let vwap = compute_vwap_vec(highs, lows, closes, vols, day_codes);
            write_tail(out, row, n_tail, &vwap);

            match supertrend(highs, lows, closes, cfg.supertrend_period, cfg.supertrend_mult) {
                Ok(st) => {
                    let dir_f64: Vec<f64> = st.direction.iter().map(|&d| d as f64).collect();
                    write_tail(out, row + 1, n_tail, &st.supertrend);
                    write_tail(out, row + 2, n_tail, &dir_f64);
                }
                Err(_) => {
                    write_nan_row(out, row + 1, n_tail);
                    write_nan_row(out, row + 2, n_tail);
                }
            }

            match donchian_channels(highs, lows, cfg.donchian_window) {
                Ok(dc) => {
                    write_tail(out, row + 3, n_tail, &dc.upper);
                    write_tail(out, row + 4, n_tail, &dc.lower);
                }
                Err(_) => {
                    write_nan_row(out, row + 3, n_tail);
                    write_nan_row(out, row + 4, n_tail);
                }
            }

            match (
                ema(closes, cfg.keltner_window),
                atr(highs, lows, closes, cfg.keltner_atr),
            ) {
                (Ok(mid), Ok(a)) => {
                    let mut ku = vec![f64::NAN; len];
                    let mut kl = vec![f64::NAN; len];
                    for i in 0..len {
                        ku[i] = mid[i] + cfg.keltner_mult * a[i];
                        kl[i] = mid[i] - cfg.keltner_mult * a[i];
                    }
                    write_tail(out, row + 5, n_tail, &ku);
                    write_tail(out, row + 6, n_tail, &kl);
                }
                _ => {
                    write_nan_row(out, row + 5, n_tail);
                    write_nan_row(out, row + 6, n_tail);
                }
            }

            let tk = compute_ichimoku_mid(highs, lows, cfg.ichi_tenkan);
            let kj = compute_ichimoku_mid(highs, lows, cfg.ichi_kijun);
            write_tail(out, row + 7, n_tail, &tk);
            write_tail(out, row + 8, n_tail, &kj);
        }

        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_bundle_full_flags_and_guards() {
        let n = 80usize;
        let opens: Vec<f64> = (0..n).map(|i| 100.0 + (i as f64) * 0.2).collect();
        let closes: Vec<f64> = (0..n).map(|i| 100.1 + (i as f64) * 0.2 + ((i as f64) * 0.5).sin()).collect();
        let highs: Vec<f64> = opens.iter().zip(&closes).map(|(&o, &c)| o.max(c) + 0.8).collect();
        let lows: Vec<f64> = opens.iter().zip(&closes).map(|(&o, &c)| o.min(c) - 0.8).collect();
        let vols: Vec<f64> = (0..n).map(|i| if i % 15 == 0 { 0.0 } else { 100.0 + i as f64 }).collect();
        let days: Vec<i64> = (0..n).map(|i| 20250301 + (i / 20) as i64).collect();
        let smas = [5usize, 10];
        let emas = [9usize, 21];
        let cfg = CCanonicalIndicatorConfig {
            rsi_period: 14,
            macd_fast: 12,
            macd_slow: 26,
            macd_signal: 9,
            bb_period: 20,
            bb_std: 2.0,
            stoch_k: 14,
            stoch_d: 3,
            atr_period: 14,
            adx_period: 14,
            yz_window: 20,
            ac1_window: 20,
            supertrend_period: 10,
            supertrend_mult: 3.0,
            donchian_window: 20,
            keltner_window: 20,
            keltner_atr: 10,
            keltner_mult: 2.0,
            ichi_tenkan: 9,
            ichi_kijun: 26,
            flags: BUNDLE_FLAG_OBV | BUNDLE_FLAG_YZ_AC1 | BUNDLE_FLAG_EXTENDED,
        };
        let rows = smas.len() + emas.len() + 15 + 1 + 2 + 9;
        let tail = 30usize;
        let mut out = vec![0.0; rows * tail];
        assert_eq!(
            monika_compute_canonical_bundle_f64(
                opens.as_ptr(), highs.as_ptr(), lows.as_ptr(), closes.as_ptr(), vols.as_ptr(),
                days.as_ptr(), n, smas.as_ptr(), smas.len(), emas.as_ptr(), emas.len(),
                &cfg, tail, out.as_mut_ptr(), out.len()
            ),
            0
        );
        // Last RSI and VWAP finite
        assert!(out[(4 * tail) + (tail - 1)].is_finite());
        assert!(out[((rows - 9) * tail) + (tail - 1)].is_finite());

        // Short input triggers NaN warmup gracefully + null day_codes path
        let mut out_short = vec![0.0; rows * 5];
        assert_eq!(
            monika_compute_canonical_bundle_f64(
                opens.as_ptr(), highs.as_ptr(), lows.as_ptr(), closes.as_ptr(), [0.0; 5].as_ptr(),
                core::ptr::null(), 5, smas.as_ptr(), smas.len(), emas.as_ptr(), emas.len(),
                &cfg, 5, out_short.as_mut_ptr(), out_short.len()
            ),
            0
        );
        // Guards
        assert_eq!(
            monika_compute_canonical_bundle_f64(
                opens.as_ptr(), highs.as_ptr(), lows.as_ptr(), closes.as_ptr(), vols.as_ptr(),
                days.as_ptr(), n, smas.as_ptr(), smas.len(), emas.as_ptr(), emas.len(),
                &cfg, tail, out.as_mut_ptr(), out.len() - 1
            ),
            -1
        );
        assert_eq!(
            monika_compute_canonical_bundle_f64(
                core::ptr::null(), highs.as_ptr(), lows.as_ptr(), closes.as_ptr(), vols.as_ptr(),
                days.as_ptr(), n, smas.as_ptr(), smas.len(), emas.as_ptr(), emas.len(),
                &cfg, tail, out.as_mut_ptr(), out.len()
            ),
            -1
        );

        // Cover flags=0, n_sma=0, n_ema=0, NaN bars in OBV/midpoint/VWAP, overflow guards, short YZ/AC1
        assert_eq!(expected_row_count(2, 1, 0), 18);
        assert_eq!(expected_row_count(1, 0, BUNDLE_FLAG_OBV | BUNDLE_FLAG_YZ_AC1 | BUNDLE_FLAG_EXTENDED), 28);
        let mut short_dst = [0.0; 5];
        write_tail(&mut short_dst, 0, 5, &[1.0, 2.0]);
        assert!(short_dst.iter().all(|v| v.is_nan()));
        let obv_eq = compute_obv_vec(&[10.0, 10.0, 12.0], &[100.0, 50.0, 25.0]);
        assert_eq!(obv_eq, vec![0.0, 0.0, 25.0]);
        let obv_nan = compute_obv_vec(&[10.0, 11.0], &[100.0, f64::NAN]);
        assert_eq!(obv_nan[1], 0.0);
        let cfg_min = CCanonicalIndicatorConfig { flags: 0, ..cfg };
        let mut out_min = vec![0.0; 15 * 5];
        assert_eq!(
            monika_compute_canonical_bundle_f64(
                opens.as_ptr(), highs.as_ptr(), lows.as_ptr(), closes.as_ptr(), vols.as_ptr(),
                core::ptr::null(), 5, core::ptr::null(), 0, core::ptr::null(), 0,
                &cfg_min, 5, out_min.as_mut_ptr(), out_min.len()
            ),
            0
        );
        let mut h_nan = highs.clone();
        let mut l_nan = lows.clone();
        let mut c_nan = closes.clone();
        h_nan[3] = f64::NAN;
        l_nan[3] = f64::NAN;
        c_nan[2] = 0.0;
        let mut out_nan = vec![0.0; rows * 30];
        let cfg_bad_yz = CCanonicalIndicatorConfig { yz_window: 0, ac1_window: 0, ..cfg };
        assert_eq!(
            monika_compute_canonical_bundle_f64(
                opens.as_ptr(), h_nan.as_ptr(), l_nan.as_ptr(), c_nan.as_ptr(), vols.as_ptr(),
                days.as_ptr(), n, smas.as_ptr(), smas.len(), emas.as_ptr(), emas.len(),
                &cfg_bad_yz, 30, out_nan.as_mut_ptr(), out_nan.len()
            ),
            0
        );
        // Flat zero closes hit diff==0 and m==0; n < tail hits write_tail padding branch
        let zeros = vec![0.0; 30];
        let mut out_pad = vec![0.0; rows * 30];
        assert_eq!(
            monika_compute_canonical_bundle_f64(
                zeros.as_ptr(), zeros.as_ptr(), zeros.as_ptr(), zeros.as_ptr(), zeros.as_ptr(),
                core::ptr::null(), 30, smas.as_ptr(), smas.len(), emas.as_ptr(), emas.len(),
                &cfg_bad_yz, 30, out_pad.as_mut_ptr(), out_pad.len()
            ),
            0
        );
        assert_eq!(
            monika_compute_canonical_bundle_f64(
                opens.as_ptr(), highs.as_ptr(), lows.as_ptr(), closes.as_ptr(), vols.as_ptr(),
                days.as_ptr(), n, smas.as_ptr(), usize::MAX, emas.as_ptr(), 0,
                &cfg, 5, out.as_mut_ptr(), out.len()
            ),
            -1
        );
        assert_eq!(
            monika_compute_canonical_bundle_f64(
                opens.as_ptr(), highs.as_ptr(), lows.as_ptr(), closes.as_ptr(), vols.as_ptr(),
                days.as_ptr(), n, smas.as_ptr(), smas.len(), emas.as_ptr(), emas.len(),
                &cfg, usize::MAX / 2, out.as_mut_ptr(), out.len()
            ),
            -1
        );
    }
}
