use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Candle Resampling (Multi-timeframe OHLCV Aggregation)
// ============================================================================

#[derive(Debug, Clone, PartialEq)]
pub struct ResampledCandles {
    pub timestamps: Vec<i64>,
    pub opens: Vec<f64>,
    pub highs: Vec<f64>,
    pub lows: Vec<f64>,
    pub closes: Vec<f64>,
    pub volumes: Vec<f64>,
}

pub fn resample_candles(
    timestamps: &[i64],
    opens: &[f64],
    highs: &[f64],
    lows: &[f64],
    closes: &[f64],
    volumes: &[f64],
    factor: usize,
) -> Result<ResampledCandles> {
    let len = timestamps.len();
    if len != opens.len()
        || len != highs.len()
        || len != lows.len()
        || len != closes.len()
        || len != volumes.len()
        || len == 0
        || factor == 0
    {
        return Err(MonikaError::InvalidLength);
    }
    let max_out = len / factor + 1;
    let mut out_ts = vec![0i64; max_out];
    let mut out_o = vec![0.0_f64; max_out];
    let mut out_h = vec![0.0_f64; max_out];
    let mut out_l = vec![0.0_f64; max_out];
    let mut out_c = vec![0.0_f64; max_out];
    let mut out_v = vec![0.0_f64; max_out];

    let count = monika_resample_candles_f64(
        timestamps.as_ptr(),
        opens.as_ptr(),
        highs.as_ptr(),
        lows.as_ptr(),
        closes.as_ptr(),
        volumes.as_ptr(),
        len,
        factor,
        out_ts.as_mut_ptr(),
        out_o.as_mut_ptr(),
        out_h.as_mut_ptr(),
        out_l.as_mut_ptr(),
        out_c.as_mut_ptr(),
        out_v.as_mut_ptr(),
        max_out,
    );
    if count < 0 {
        return Err(MonikaError::MathError("Resample candles failed".into()));
    }
    let n = count as usize;
    out_ts.truncate(n);
    out_o.truncate(n);
    out_h.truncate(n);
    out_l.truncate(n);
    out_c.truncate(n);
    out_v.truncate(n);

    Ok(ResampledCandles {
        timestamps: out_ts,
        opens: out_o,
        highs: out_h,
        lows: out_l,
        closes: out_c,
        volumes: out_v,
    })
}

#[no_mangle]
pub extern "C" fn monika_resample_candles_f64(
    timestamps_ptr: *const i64,
    opens_ptr: *const f64,
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    volumes_ptr: *const f64,
    len: usize,
    factor: usize,
    out_timestamps_ptr: *mut i64,
    out_opens_ptr: *mut f64,
    out_highs_ptr: *mut f64,
    out_lows_ptr: *mut f64,
    out_closes_ptr: *mut f64,
    out_volumes_ptr: *mut f64,
    max_out: usize,
) -> isize {
    if timestamps_ptr.is_null()
        || opens_ptr.is_null()
        || highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || volumes_ptr.is_null()
        || out_timestamps_ptr.is_null()
        || out_opens_ptr.is_null()
        || out_highs_ptr.is_null()
        || out_lows_ptr.is_null()
        || out_closes_ptr.is_null()
        || out_volumes_ptr.is_null()
        || len == 0
        || factor == 0
        || max_out == 0
    {
        return -1;
    }

    let timestamps = unsafe { slice::from_raw_parts(timestamps_ptr, len) };
    let opens = unsafe { slice::from_raw_parts(opens_ptr, len) };
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let volumes = unsafe { slice::from_raw_parts(volumes_ptr, len) };

    let out_ts = unsafe { slice::from_raw_parts_mut(out_timestamps_ptr, max_out) };
    let out_o = unsafe { slice::from_raw_parts_mut(out_opens_ptr, max_out) };
    let out_h = unsafe { slice::from_raw_parts_mut(out_highs_ptr, max_out) };
    let out_l = unsafe { slice::from_raw_parts_mut(out_lows_ptr, max_out) };
    let out_c = unsafe { slice::from_raw_parts_mut(out_closes_ptr, max_out) };
    let out_v = unsafe { slice::from_raw_parts_mut(out_volumes_ptr, max_out) };

    let mut out_count = 0usize;
    let mut i = 0usize;

    while i + factor <= len && out_count < max_out {
        let chunk_end = i + factor;
        let c_open = opens[i];
        let mut c_high = highs[i];
        let mut c_low = lows[i];
        let mut c_vol = 0.0;

        for k in i..chunk_end {
            if highs[k] > c_high { c_high = highs[k]; }
            if lows[k] < c_low { c_low = lows[k]; }
            c_vol += volumes[k];
        }

        let c_close = closes[chunk_end - 1];
        let c_ts = timestamps[chunk_end - 1];

        out_ts[out_count] = c_ts;
        out_o[out_count] = c_open;
        out_h[out_count] = c_high;
        out_l[out_count] = c_low;
        out_c[out_count] = c_close;
        out_v[out_count] = c_vol;

        out_count += 1;
        i += factor;
    }

    out_count as isize
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_resample_candles_factor_2() {
        let ts = [100, 200, 300, 400];
        let o = [10.0, 11.0, 12.0, 13.0];
        let h = [12.0, 13.0, 14.0, 15.0];
        let l = [9.0, 10.0, 11.0, 12.0];
        let c = [11.0, 12.0, 13.0, 14.0];
        let v = [1.0, 2.0, 3.0, 4.0];

        let res = resample_candles(&ts, &o, &h, &l, &c, &v, 2).unwrap();
        assert_eq!(res.opens.len(), 2);
        assert_eq!(res.opens[0], 10.0);
        assert_eq!(res.highs[0], 13.0);
        assert_eq!(res.lows[0], 9.0);
        assert_eq!(res.closes[0], 12.0);
        assert_eq!(res.volumes[0], 3.0);
    }
}
