// ==============================================================================
// File: risk/sizing.rs
// Description: Deterministic mechanical fortress position sizing and lot quantization.
// ==============================================================================

use crate::error::MonikaError;

/// Strict floor rounding down to lot step (fail closed, never round up).
/// Rounding up increases financial risk.
pub fn round_lot_down(raw_lots: f64, lot_step: f64) -> Result<f64, MonikaError> {
    if raw_lots.is_nan()
        || raw_lots.is_infinite()
        || lot_step.is_nan()
        || lot_step.is_infinite()
        || lot_step <= 0.0
        || raw_lots <= 0.0
    {
        return Ok(0.0);
    }

    // Determine precision factor based on lot_step
    let steps = (raw_lots / lot_step).floor();
    if steps <= 0.0 {
        return Ok(0.0);
    }

    // Determine decimal precision to avoid floating point epsilon noise (e.g. 0.01)
    let decimals = if lot_step < 0.001 {
        4
    } else if lot_step < 0.01 {
        3
    } else if lot_step < 0.1 {
        2
    } else if lot_step < 1.0 {
        1
    } else {
        0
    };

    let factor = 10f64.powi(decimals);
    let rounded = (steps * lot_step * factor).round() / factor;
    Ok(rounded)
}

/// Calculates raw position sizing lots: (equity * (risk_pct / 100.0)) / (sl_pips * pip_value_per_lot).
pub fn calculate_raw_lots(
    equity: f64,
    risk_pct: f64,
    sl_distance_pips: f64,
    pip_value_per_lot: f64,
) -> Result<f64, MonikaError> {
    if equity.is_nan()
        || equity <= 0.0
        || risk_pct.is_nan()
        || risk_pct <= 0.0
        || sl_distance_pips.is_nan()
        || sl_distance_pips <= 0.0
        || pip_value_per_lot.is_nan()
        || pip_value_per_lot <= 0.0
    {
        return Err(MonikaError::InvalidDimensions(
            "Position sizing parameters must be strictly positive and non-NaN".to_string(),
        ));
    }

    let risk_amount = equity * (risk_pct / 100.0);
    let denom = sl_distance_pips * pip_value_per_lot;
    if denom <= 0.0 {
        return Err(MonikaError::MathError(
            "Denom for lot size calculation is zero or negative".to_string(),
        ));
    }

    let raw_lots = risk_amount / denom;
    Ok(raw_lots)
}

/// Quantizes raw lots down to lot_step and enforces broker min/max lot constraints.
pub fn quantize_and_clamp_lots(
    raw_lots: f64,
    lot_step: f64,
    min_lot: f64,
    max_lot: f64,
) -> Result<f64, MonikaError> {
    if raw_lots <= 0.0 || lot_step <= 0.0 || min_lot < 0.0 {
        return Ok(0.0);
    }

    let rounded = round_lot_down(raw_lots, lot_step)?;
    if rounded < min_lot {
        // Under broker minimum lot size: reject to fail closed
        return Ok(0.0);
    }

    let clamped = if max_lot > 0.0 && rounded > max_lot {
        max_lot
    } else {
        rounded
    };

    Ok(clamped)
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
    if entry_price.is_nan()
        || entry_price <= 0.0
        || stop_loss.is_nan()
        || stop_loss <= 0.0
        || pip_size.is_nan()
        || pip_size <= 0.0
    {
        return Err(MonikaError::InvalidDimensions(
            "Price and pip specifications must be strictly positive and non-NaN".to_string(),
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
    match round_lot_down(raw, step) {
        Ok(v) => v,
        Err(_) => 0.0,
    }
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
    if out_lots.is_null() {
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
    }
}
