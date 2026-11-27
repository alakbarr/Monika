use crate::error::{MonikaError, Result};
use std::slice;

// ============================================================================
// Yang-Zhang Historical Volatility Estimator
// ============================================================================

pub fn yang_zhang(
    opens: &[f64],
    highs: &[f64],
    lows: &[f64],
    closes: &[f64],
    window: usize,
) -> Result<Vec<f64>> {
    let len = opens.len();
    let Some(min_len) = window.checked_add(1) else {
        return Err(MonikaError::InvalidWindow);
    };
    if len != highs.len() || len != lows.len() || len != closes.len() || len < min_len || window < 2 {
        return Err(MonikaError::InvalidWindow);
    }
    let mut out = vec![f64::NAN; len];
    let code = monika_yang_zhang_f64(
        opens.as_ptr(),
        highs.as_ptr(),
        lows.as_ptr(),
        closes.as_ptr(),
        len,
        window,
        out.as_mut_ptr(),
    );
    if code != 0 {
        return Err(MonikaError::MathError("Yang-Zhang calculation failed".into()));
    }
    Ok(out)
}

#[no_mangle]
pub extern "C" fn monika_yang_zhang_f64(
    opens_ptr: *const f64,
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        let Some(min_len) = window.checked_add(1) else {
            return -1;
        };
    if opens_ptr.is_null()
        || highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || out_ptr.is_null()
        || len < min_len
        || window < 2
    {
        return -1;
    }
    let opens = unsafe { slice::from_raw_parts(opens_ptr, len) };
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..len {
        out[i] = f64::NAN;
    }

    let n = window;
    let n_f = n as f64;
    let k = 0.34 / (1.34 + ((n_f + 1.0) / (n_f - 1.0)));

    let mut log_oc = vec![f64::NAN; len];
    let mut log_co = vec![f64::NAN; len];
    let mut rs_term = vec![f64::NAN; len];
    let mut bar_valid = vec![false; len];

    for i in 0..len {
        let o = opens[i];
        let h = highs[i];
        let l = lows[i];
        let c = closes[i];
        if !o.is_finite() || !h.is_finite() || !l.is_finite() || !c.is_finite() || o <= 0.0 || h <= 0.0 || l <= 0.0 || c <= 0.0 {
            continue;
        }
        let op = o.max(1e-6);
        let hp = h.max(op);
        let lp = l.max(1e-6);
        let cp = c.max(1e-6);
        bar_valid[i] = true;

        log_oc[i] = (cp / (op + 1e-12)).ln();

        if i > 0 && closes[i - 1].is_finite() && closes[i - 1] > 0.0 {
            let cp_prev = closes[i - 1].max(1e-6);
            log_co[i] = (op / (cp_prev + 1e-12)).ln();
        } else if i == 0 {
            log_co[i] = 0.0;
        }

        let lho = (hp / (op + 1e-12)).ln();
        let llo = (lp / (op + 1e-12)).ln();
        let lhc = (hp / (cp + 1e-12)).ln();
        let llc = (lp / (cp + 1e-12)).ln();
        rs_term[i] = lho * lhc + llo * llc;
    }

    for i in n..len {
        let start = i + 1 - n;
        let mut rs_sum = 0.0_f64;
        let mut co_sum = 0.0_f64;
        let mut oc_sum = 0.0_f64;
        let mut has_invalid = false;
        for j in start..=i {
            if !bar_valid[j] || !log_co[j].is_finite() {
                has_invalid = true;
                break;
            }
            rs_sum += rs_term[j];
            co_sum += log_co[j];
            oc_sum += log_oc[j];
        }
        if has_invalid {
            out[i] = f64::NAN;
            continue;
        }
        let rs_mean = rs_sum / n_f;
        let co_mean = co_sum / n_f;
        let oc_mean = oc_sum / n_f;

        let mut co_var_sum = 0.0_f64;
        let mut oc_var_sum = 0.0_f64;
        for j in start..=i {
            let d_co = log_co[j] - co_mean;
            co_var_sum += d_co * d_co;
            let d_oc = log_oc[j] - oc_mean;
            oc_var_sum += d_oc * d_oc;
        }
        let co_var = co_var_sum / (n_f - 1.0);
        let oc_var = oc_var_sum / (n_f - 1.0);

        let yz_var = co_var + (oc_var * k) + (rs_mean * (1.0 - k));
        out[i] = if yz_var > 0.0 { yz_var.sqrt() } else { 0.0 };
    }

    0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_yang_zhang_positive() {
        let opens = [100.0, 101.0, 102.0, 101.5, 103.0];
        let highs = [102.0, 103.0, 104.0, 103.5, 105.0];
        let lows = [99.0, 100.0, 101.0, 100.0, 102.0];
        let closes = [101.0, 102.0, 101.5, 103.0, 104.0];
        let res = yang_zhang(&opens, &highs, &lows, &closes, 3).unwrap();
        assert!(res[3].is_finite());
        assert!(res[3] > 0.0);
    }

    #[test]
    fn test_yang_zhang_c_abi_fail_closed_and_non_finite() {
        let o = [100.0, 101.0, 102.0, 101.5, 103.0];
        let h = [102.0, 103.0, 104.0, 103.5, 105.0];
        let l = [99.0, 100.0, 101.0, 100.0, 102.0];
        let c = [101.0, 102.0, 101.5, 103.0, 104.0];
        let mut out = [0.0; 5];

        assert_eq!(monika_yang_zhang_f64(std::ptr::null(), h.as_ptr(), l.as_ptr(), c.as_ptr(), 5, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_yang_zhang_f64(o.as_ptr(), std::ptr::null(), l.as_ptr(), c.as_ptr(), 5, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_yang_zhang_f64(o.as_ptr(), h.as_ptr(), std::ptr::null(), c.as_ptr(), 5, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_yang_zhang_f64(o.as_ptr(), h.as_ptr(), l.as_ptr(), std::ptr::null(), 5, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_yang_zhang_f64(o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), 5, 2, std::ptr::null_mut()), -1);
        assert_eq!(monika_yang_zhang_f64(o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), 0, 2, out.as_mut_ptr()), -1);
        assert_eq!(monika_yang_zhang_f64(o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), 5, 1, out.as_mut_ptr()), -1);
        assert_eq!(monika_yang_zhang_f64(o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), 5, 5, out.as_mut_ptr()), -1);
        assert_eq!(monika_yang_zhang_f64(o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), 5, usize::MAX, out.as_mut_ptr()), -1);

        for bad in [0.0, -1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let mut bo = o; bo[1] = bad;
            assert_eq!(monika_yang_zhang_f64(bo.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), 5, 2, out.as_mut_ptr()), 0);
            assert!(out[2].is_nan());
        }
        assert!(yang_zhang(&o, &h, &l, &c, usize::MAX).is_err());
        assert!(yang_zhang(&o[..2], &h, &l, &c, 2).is_err());
    }
}
