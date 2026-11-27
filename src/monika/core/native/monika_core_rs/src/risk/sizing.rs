// ==============================================================================
// File: risk/sizing.rs
// Description: Deterministic mechanical fortress position sizing and lot quantization.
// ==============================================================================

use crate::error::MonikaError;

/// Strict floor rounding down to lot step (fail closed, never round up).
/// Rounding up increases financial risk.
pub fn round_lot_down(raw_lots: f64, lot_step: f64) -> Result<f64, MonikaError> {
    if !raw_lots.is_finite()
        || !lot_step.is_finite()
        || lot_step <= 0.0
        || raw_lots <= 0.0
    {
        return Ok(0.0);
    }

    // Add tiny ULP compensation before flooring exact binary-float multiples (e.g. 0.29 / 0.01)
    let ratio = raw_lots / lot_step;
    if !ratio.is_finite() {
        return Ok(0.0);
    }
    let steps = (ratio + 1e-12).floor();
    if steps <= 0.0 {
        return Ok(0.0);
    }

    // Preserve full arbitrary step resolution (e.g. 0.25, 0.05, 0.0001) without EVER rounding up
    let scale = 1e8;
    let mut quantized = ((steps * lot_step) * scale).round() / scale;
    if !quantized.is_finite() {
        return Ok(0.0);
    }
    if quantized > raw_lots && steps >= 1.0 {
        quantized = (((steps - 1.0) * lot_step) * scale).round() / scale;
    }
    Ok(quantized.max(0.0))
}

/// Calculates raw position sizing lots: (equity * (risk_pct / 100.0)) / (sl_pips * pip_value_per_lot).
pub fn calculate_raw_lots(
    equity: f64,
    risk_pct: f64,
    sl_distance_pips: f64,
    pip_value_per_lot: f64,
) -> Result<f64, MonikaError> {
    if !equity.is_finite()
        || equity <= 0.0
        || !risk_pct.is_finite()
        || risk_pct <= 0.0
        || !sl_distance_pips.is_finite()
        || sl_distance_pips <= 0.0
        || !pip_value_per_lot.is_finite()
        || pip_value_per_lot <= 0.0
    {
        return Err(MonikaError::InvalidDimensions(
            "Position sizing parameters must be strictly positive and finite".to_string(),
        ));
    }

    let risk_amount = equity * (risk_pct / 100.0);
    let denom = sl_distance_pips * pip_value_per_lot;
    if !denom.is_finite() || denom <= 0.0 {
        return Err(MonikaError::MathError(
            "Denom for lot size calculation is zero, non-finite, or negative".to_string(),
        ));
    }

    let raw_lots = risk_amount / denom;
    if !raw_lots.is_finite() {
        return Err(MonikaError::MathError(
            "Computed lot size is non-finite".to_string(),
        ));
    }
    Ok(raw_lots)
}

/// Quantizes raw lots down to lot_step and enforces broker min/max lot constraints.
pub fn quantize_and_clamp_lots(
    raw_lots: f64,
    lot_step: f64,
    min_lot: f64,
    max_lot: f64,
) -> Result<f64, MonikaError> {
    if !raw_lots.is_finite()
        || !lot_step.is_finite()
        || !min_lot.is_finite()
        || !max_lot.is_finite()
        || raw_lots <= 0.0
        || lot_step <= 0.0
        || min_lot < 0.0
        || max_lot < 0.0
    {
        return Ok(0.0);
    }

    let mut quantized = round_lot_down(raw_lots, lot_step)?;
    if max_lot > 0.0 && quantized > max_lot {
        quantized = round_lot_down(max_lot, lot_step)?;
    }

    if quantized < min_lot {
        // Under broker minimum lot size: reject to fail closed
        return Ok(0.0);
    }

    Ok(quantized)
}

/// Validates Stop Loss and Take Profit alignment against entry price.
/// Returns (sl_distance_price, sl_distance_pips, rr_ratio).
pub fn validate_sl_tp(
    direction: i32, // 1 for Buy, -1 for Sell
    entry_price: f64,
    stop_loss: f64,
    take_profit: f64, // 0.0 if not specified
    pip_size: f64,
) -> Result<(f64, f64, f64), MonikaError> {
    if !entry_price.is_finite()
        || entry_price <= 0.0
        || !stop_loss.is_finite()
        || stop_loss <= 0.0
        || !take_profit.is_finite()
        || take_profit < 0.0
        || !pip_size.is_finite()
        || pip_size <= 0.0
    {
        return Err(MonikaError::InvalidDimensions(
            "Price and pip specifications must be strictly positive and finite".to_string(),
        ));
    }

    if direction == 1 {
        // Buy: SL must be below entry price
        if stop_loss >= entry_price {
            return Err(MonikaError::InvalidDimensions(
                "For BUY: stop_loss must be strictly below entry_price".to_string(),
            ));
        }
        if take_profit > 0.0 && take_profit <= entry_price {
            return Err(MonikaError::InvalidDimensions(
                "For BUY: take_profit must be strictly above entry_price".to_string(),
            ));
        }
    } else if direction == -1 {
        // Sell: SL must be above entry price
        if stop_loss <= entry_price {
            return Err(MonikaError::InvalidDimensions(
                "For SELL: stop_loss must be strictly above entry_price".to_string(),
            ));
        }
        if take_profit > 0.0 && take_profit >= entry_price {
            return Err(MonikaError::InvalidDimensions(
                "For SELL: take_profit must be strictly below entry_price".to_string(),
            ));
        }
    } else {
        return Err(MonikaError::InvalidDimensions(
            "Direction must be 1 (Buy) or -1 (Sell)".to_string(),
        ));
    }

    let sl_dist_price = (entry_price - stop_loss).abs();
    let sl_dist_pips = sl_dist_price / pip_size;
    let rr_ratio = if take_profit > 0.0 && sl_dist_price > 1e-9 {
        (take_profit - entry_price).abs() / sl_dist_price
    } else {
        0.0
    };

    Ok((sl_dist_price, sl_dist_pips, rr_ratio))
}

// -----------------------------------------------------------------------------
// Tier 2: C-ABI Foreign Function Interface (ctypes)
// -----------------------------------------------------------------------------

#[no_mangle]
pub extern "C" fn monika_risk_round_lot_down_f64(raw: f64, step: f64) -> f64 {
    crate::error::ffi_guard(0.0, || match round_lot_down(raw, step) {
        Ok(v) => v,
        Err(_) => 0.0,
    })
}

#[no_mangle]
pub extern "C" fn monika_risk_calculate_lots_f64(
    equity: f64,
    risk_pct: f64,
    sl_distance_pips: f64,
    pip_val_per_lot: f64,
    lot_step: f64,
    min_lot: f64,
    max_lot: f64,
    out_lots: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if out_lots.is_null()
            || !lot_step.is_finite()
            || lot_step <= 0.0
            || !min_lot.is_finite()
            || min_lot < 0.0
            || !max_lot.is_finite()
            || max_lot < 0.0
        {
            return -1;
        }

        match calculate_raw_lots(equity, risk_pct, sl_distance_pips, pip_val_per_lot) {
            Ok(raw_lots) => match quantize_and_clamp_lots(raw_lots, lot_step, min_lot, max_lot) {
                Ok(clamped) => {
                    unsafe {
                        *out_lots = clamped;
                    }
                    0
                }
                Err(_) => -1,
            },
            Err(_) => -1,
        }
    })
}

#[no_mangle]
pub extern "C" fn monika_risk_validate_sl_tp_f64(
    direction: i32,
    entry: f64,
    sl: f64,
    tp: f64,
    pip_size: f64,
    out_sl_price: *mut f64,
    out_sl_pips: *mut f64,
    out_rr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if out_sl_price.is_null() || out_sl_pips.is_null() || out_rr.is_null() {
            return -1;
        }

        match validate_sl_tp(direction, entry, sl, tp, pip_size) {
            Ok((sl_price, sl_pips, rr)) => {
                unsafe {
                    *out_sl_price = sl_price;
                    *out_sl_pips = sl_pips;
                    *out_rr = rr;
                }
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
    fn test_round_lot_down() {
        assert_eq!(round_lot_down(0.158, 0.01).unwrap(), 0.15);
        assert_eq!(round_lot_down(0.150, 0.01).unwrap(), 0.15);
        assert_eq!(round_lot_down(0.009, 0.01).unwrap(), 0.0);
        assert_eq!(round_lot_down(1.78, 0.1).unwrap(), 1.7);
        assert_eq!(round_lot_down(-0.5, 0.01).unwrap(), 0.0);
        assert_eq!(round_lot_down(f64::NAN, 0.01).unwrap(), 0.0);
        assert_eq!(round_lot_down(f64::INFINITY, 0.01).unwrap(), 0.0);
        // Subtle non-decimal step (0.25) and exact binary-float multiples must never round UP
        assert_eq!(round_lot_down(0.49, 0.25).unwrap(), 0.25);
        assert_eq!(round_lot_down(0.50, 0.25).unwrap(), 0.50);
        assert_eq!(round_lot_down(0.29, 0.01).unwrap(), 0.29);
        assert_eq!(round_lot_down(0.0099999999999, 0.01).unwrap(), 0.0);
        assert_eq!(round_lot_down(0.01 - 5e-13, 0.01).unwrap(), 0.0);
    }

    #[test]
    fn test_calculate_and_clamp_lots() {
        // Equity $10,000, 1% risk ($100), SL 20 pips, pip value $10/lot -> raw = 0.50 lots
        let raw = calculate_raw_lots(10000.0, 1.0, 20.0, 10.0).unwrap();
        assert!((raw - 0.50).abs() < 1e-4);

        let clamped = quantize_and_clamp_lots(raw, 0.01, 0.01, 5.0).unwrap();
        assert_eq!(clamped, 0.50);

        // Under min_lot (0.01) -> reject (0.0)
        let tiny = quantize_and_clamp_lots(0.005, 0.01, 0.01, 5.0).unwrap();
        assert_eq!(tiny, 0.0);

        // Conflicting min_lot > max_lot -> fail closed (0.0)
        let inverted = quantize_and_clamp_lots(1.0, 0.01, 0.50, 0.25).unwrap();
        assert_eq!(inverted, 0.0);

        // Infinite equity -> fail closed
        assert!(calculate_raw_lots(f64::INFINITY, 1.0, 20.0, 10.0).is_err());
    }

    #[test]
    fn test_validate_sl_tp() {
        // Buy: Entry 1.1000, SL 1.0950, TP 1.1100, pip_size 0.0001
        let (sl_price, sl_pips, rr) = validate_sl_tp(1, 1.1000, 1.0950, 1.1100, 0.0001).unwrap();
        assert!((sl_price - 0.0050).abs() < 1e-6);
        assert!((sl_pips - 50.0).abs() < 1e-4);
        assert!((rr - 2.0).abs() < 1e-4);

        // Buy with inverted SL (SL >= Entry) -> must fail
        assert!(validate_sl_tp(1, 1.1000, 1.1050, 1.1100, 0.0001).is_err());
        assert!(validate_sl_tp(1, 1.1000, 1.0950, f64::INFINITY, 0.0001).is_err());
        assert!(validate_sl_tp(1, 1.1000, 1.0950, 1.0900, 0.0001).is_err());
        // Sell valid & invalid
        let (_sp, _spi, s_rr) = validate_sl_tp(-1, 1.1000, 1.1050, 1.0900, 0.0001).unwrap();
        assert!((s_rr - 2.0).abs() < 1e-4);
        let (_, _, zero_tp_rr) = validate_sl_tp(-1, 1.1000, 1.1050, 0.0, 0.0001).unwrap();
        assert_eq!(zero_tp_rr, 0.0);
        assert!(validate_sl_tp(-1, 1.1000, 1.0950, 1.0900, 0.0001).is_err());
        assert!(validate_sl_tp(-1, 1.1000, 1.1050, 1.1100, 0.0001).is_err());
        assert!(validate_sl_tp(0, 1.1000, 1.0950, 1.1100, 0.0001).is_err());
    }

    #[test]
    fn test_monika_risk_round_lot_down_c_abi_fail_closed() {
        assert_eq!(monika_risk_round_lot_down_f64(f64::NEG_INFINITY, 0.01), 0.0);
        assert_eq!(monika_risk_round_lot_down_f64(1e308, 1e-20), 0.0);
        assert_eq!(monika_risk_round_lot_down_f64(10.0 - 5e-12, 10.0), 0.0);
    }

    #[test]
    fn test_monika_risk_calculate_lots_c_abi_fail_closed() {
        let mut out_lots = 0.0;
        assert_eq!(monika_risk_calculate_lots_f64(10000.0, 1.0, 20.0, 10.0, 0.01, 0.01, 5.0, std::ptr::null_mut()), -1);
        assert_eq!(monika_risk_calculate_lots_f64(10000.0, 1.0, 20.0, 10.0, 0.01, 0.01, 5.0, &mut out_lots), 0);
        assert!((out_lots - 0.5).abs() < 1e-9);
        assert_eq!(monika_risk_calculate_lots_f64(10000.0, 1.0, 20.0, 10.0, 0.01, 0.01, 0.2, &mut out_lots), 0);
        assert_eq!(out_lots, 0.2);

        for bad in [0.0, -1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert_eq!(monika_risk_calculate_lots_f64(bad, 1.0, 20.0, 10.0, 0.01, 0.01, 5.0, &mut out_lots), -1);
            assert_eq!(monika_risk_calculate_lots_f64(10000.0, bad, 20.0, 10.0, 0.01, 0.01, 5.0, &mut out_lots), -1);
            assert_eq!(monika_risk_calculate_lots_f64(10000.0, 1.0, bad, 10.0, 0.01, 0.01, 5.0, &mut out_lots), -1);
            assert_eq!(monika_risk_calculate_lots_f64(10000.0, 1.0, 20.0, bad, 0.01, 0.01, 5.0, &mut out_lots), -1);
            assert_eq!(monika_risk_calculate_lots_f64(10000.0, 1.0, 20.0, 10.0, bad, 0.01, 5.0, &mut out_lots), -1);
        }
        for bad_opt in [-0.01, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert_eq!(monika_risk_calculate_lots_f64(10000.0, 1.0, 20.0, 10.0, 0.01, bad_opt, 5.0, &mut out_lots), -1);
            assert_eq!(monika_risk_calculate_lots_f64(10000.0, 1.0, 20.0, 10.0, 0.01, 0.01, bad_opt, &mut out_lots), -1);
        }
        assert_eq!(monika_risk_calculate_lots_f64(1e308, 100.0, 1e300, 1e300, 0.01, 0.01, 5.0, &mut out_lots), -1);
        assert_eq!(monika_risk_calculate_lots_f64(1e308, 100.0, 1e-10, 1e-10, 0.01, 0.01, 5.0, &mut out_lots), -1);
    }

    #[test]
    fn test_monika_risk_validate_sl_tp_c_abi_fail_closed() {
        let mut sl_p = 0.0;
        let mut sl_pi = 0.0;
        let mut rr = 0.0;
        assert_eq!(monika_risk_validate_sl_tp_f64(1, 1.1, 1.09, 1.12, 0.0001, std::ptr::null_mut(), &mut sl_pi, &mut rr), -1);
        assert_eq!(monika_risk_validate_sl_tp_f64(1, 1.1, 1.09, 1.12, 0.0001, &mut sl_p, std::ptr::null_mut(), &mut rr), -1);
        assert_eq!(monika_risk_validate_sl_tp_f64(1, 1.1, 1.09, 1.12, 0.0001, &mut sl_p, &mut sl_pi, std::ptr::null_mut()), -1);
        assert_eq!(monika_risk_validate_sl_tp_f64(1, 1.1, 1.09, 1.12, 0.0001, &mut sl_p, &mut sl_pi, &mut rr), 0);
        for bad in [0.0, -1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert_eq!(monika_risk_validate_sl_tp_f64(1, bad, 1.09, 1.12, 0.0001, &mut sl_p, &mut sl_pi, &mut rr), -1);
            assert_eq!(monika_risk_validate_sl_tp_f64(1, 1.1, bad, 1.12, 0.0001, &mut sl_p, &mut sl_pi, &mut rr), -1);
            assert_eq!(monika_risk_validate_sl_tp_f64(1, 1.1, 1.09, 1.12, bad, &mut sl_p, &mut sl_pi, &mut rr), -1);
        }
        assert_eq!(monika_risk_validate_sl_tp_f64(1, 1.1, 1.09, -1.0, 0.0001, &mut sl_p, &mut sl_pi, &mut rr), -1);
        assert_eq!(monika_risk_validate_sl_tp_f64(1, 1.1, 1.09, f64::NAN, 0.0001, &mut sl_p, &mut sl_pi, &mut rr), -1);
    }
}
