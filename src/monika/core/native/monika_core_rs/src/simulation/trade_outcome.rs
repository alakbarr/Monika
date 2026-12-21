// ==============================================================================
// File: simulation/trade_outcome.rs
// Description: Zero-lookahead intra-bar trade outcome and PnL simulation kernel.
// ==============================================================================

use crate::error::MonikaError;

/// Output of a simulated trade forward execution.
#[repr(C)]
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SimulatedTradeOutcome {
    pub exit_price: f64,
    pub exit_reason: i32, // 0 = StopLoss, 1 = TakeProfit, 2 = TimeExit
    pub bars_held: i32,
    pub exit_timestamp: i64,
    pub r_multiple: f64,
    pub equity_return: f64,
    pub pnl_pct: f64,
}

impl Default for SimulatedTradeOutcome {
    fn default() -> Self {
        Self {
            exit_price: 0.0,
            exit_reason: 2,
            bars_held: 0,
            exit_timestamp: 0,
            r_multiple: 0.0,
            equity_return: 0.0,
            pnl_pct: 0.0,
        }
    }
}

fn simulate_single_trade_outcome_validated(
    direction: i32,
    entry_price: f64,
    sl: f64,
    tp: f64,
    slippage_cost: f64,
    max_bars: usize,
    future_opens: &[f64],
    future_highs: &[f64],
    future_lows: &[f64],
    future_closes: &[f64],
    future_timestamps: &[i64],
) -> SimulatedTradeOutcome {
    let mut exit_price = entry_price;
    let mut exit_reason = 2i32; // Default to TimeExit
    let mut exit_time = future_timestamps[0];
    let mut bars_held = 0i32;

    for idx in 0..max_bars {
        let f_open = future_opens[idx];
        let f_high = future_highs[idx];
        let f_low = future_lows[idx];
        bars_held += 1;
        exit_time = future_timestamps[idx];

        if direction == 1 {
            // BUY TRADE
            // 1. Gap open past stop loss
            if f_open <= sl {
                exit_price = f_open - slippage_cost;
                exit_reason = 0;
                break;
            }
            // 2. Intra-bar collision (worst-case assumption: SL hit first)
            if f_low <= sl && f_high >= tp {
                exit_price = sl - slippage_cost;
                exit_reason = 0;
                break;
            } else if f_low <= sl {
                exit_price = sl - slippage_cost;
                exit_reason = 0;
                break;
            } else if f_high >= tp {
                exit_price = tp;
                exit_reason = 1;
                break;
            }
        } else {
            // SELL TRADE
            // 1. Gap open past stop loss
            if f_open >= sl {
                exit_price = f_open + slippage_cost;
                exit_reason = 0;
                break;
            }
            // 2. Intra-bar collision (worst-case assumption: SL hit first)
            if f_high >= sl && f_low <= tp {
                exit_price = sl + slippage_cost;
                exit_reason = 0;
                break;
            } else if f_high >= sl {
                exit_price = sl + slippage_cost;
                exit_reason = 0;
                break;
            } else if f_low <= tp {
                exit_price = tp;
                exit_reason = 1;
                break;
            }
        }

        // If this was the last allowed bar, exit at close price
        if idx == max_bars - 1 {
            exit_price = future_closes[idx];
            exit_reason = 2;
        }
    }

    // PnL & R-multiple calculation
    let price_diff = if direction == 1 {
        exit_price - entry_price
    } else {
        entry_price - exit_price
    };

    let risk_dist = (entry_price - sl).abs();
    let r_multiple = if risk_dist > 1e-7 {
        price_diff / risk_dist
    } else {
        (price_diff / entry_price) * 100.0
    };

    let equity_return = r_multiple * 0.01;
    let pnl_pct = r_multiple * 1.0;

    SimulatedTradeOutcome {
        exit_price,
        exit_reason,
        bars_held,
        exit_timestamp: exit_time,
        r_multiple,
        equity_return,
        pnl_pct,
    }
}

/// Simulates forward bar-by-bar execution for a single trade setup.
///
/// `future_opens`, `future_highs`, `future_lows`, `future_closes`, `future_timestamps`
/// must contain the candles strictly AFTER the signal was generated (starting from bar i + 1).
pub fn simulate_single_trade_outcome(
    direction: i32,
    entry_price: f64,
    sl: f64,
    tp: f64,
    slippage_cost: f64,
    max_hold_bars: usize,
    future_opens: &[f64],
    future_highs: &[f64],
    future_lows: &[f64],
    future_closes: &[f64],
    future_timestamps: &[i64],
) -> Result<SimulatedTradeOutcome, MonikaError> {
    let n = future_opens.len();
    if n == 0
        || n > i32::MAX as usize
        || future_highs.len() != n
        || future_lows.len() != n
        || future_closes.len() != n
        || future_timestamps.len() != n
    {
        return Err(MonikaError::InvalidDimensions(
            "Future candle slices must have equal, non-zero length".to_string(),
        ));
    }

    if direction != 1 && direction != -1 {
        return Err(MonikaError::InvalidDimensions(
            "Direction must be 1 (Buy) or -1 (Sell)".to_string(),
        ));
    }

    if !entry_price.is_finite()
        || entry_price <= 0.0
        || !sl.is_finite()
        || sl <= 0.0
        || !tp.is_finite()
        || tp <= 0.0
        || !slippage_cost.is_finite()
        || slippage_cost < 0.0
    {
        return Err(MonikaError::InvalidDimensions(
            "Trade price parameters must be finite and strictly positive, slippage >= 0".to_string(),
        ));
    }

    let max_bars = if max_hold_bars == 0 {
        n
    } else {
        std::cmp::min(max_hold_bars, n)
    };

    if !future_opens.iter().all(|v| v.is_finite() && *v > 0.0)
        || !future_highs.iter().all(|v| v.is_finite() && *v > 0.0)
        || !future_lows.iter().all(|v| v.is_finite() && *v > 0.0)
        || !future_closes.iter().all(|v| v.is_finite() && *v > 0.0)
    {
        return Err(MonikaError::MathError(
            "Future OHLC slices must contain finite positive prices".to_string(),
        ));
    }

    Ok(simulate_single_trade_outcome_validated(
        direction,
        entry_price,
        sl,
        tp,
        slippage_cost,
        max_bars,
        &future_opens[..max_bars],
        &future_highs[..max_bars],
        &future_lows[..max_bars],
        &future_closes[..max_bars],
        &future_timestamps[..max_bars],
    ))
}

/// Batch execution of multiple simulated trades across a single price series.
pub fn simulate_batch_trade_outcomes(
    directions: &[i32],
    signal_bar_indices: &[usize],
    entry_prices: &[f64],
    sls: &[f64],
    tps: &[f64],
    slippage_cost: f64,
    max_hold_bars: usize,
    opens: &[f64],
    highs: &[f64],
    lows: &[f64],
    closes: &[f64],
    timestamps: &[i64],
) -> Result<Vec<SimulatedTradeOutcome>, MonikaError> {
    let m = directions.len();
    if m == 0
        || signal_bar_indices.len() != m
        || entry_prices.len() != m
        || sls.len() != m
        || tps.len() != m
    {
        return Err(MonikaError::InvalidDimensions(
            "All trade input arrays must have equal non-zero length".to_string(),
        ));
    }

    let total_candles = opens.len();
    if total_candles == 0
        || total_candles > i32::MAX as usize
        || highs.len() != total_candles
        || lows.len() != total_candles
        || closes.len() != total_candles
        || timestamps.len() != total_candles
    {
        return Err(MonikaError::InvalidDimensions(
            "Candle slices must have equal, non-zero length".to_string(),
        ));
    }
    if !slippage_cost.is_finite() || slippage_cost < 0.0 {
        return Err(MonikaError::InvalidDimensions(
            "slippage_cost must be finite and non-negative".to_string(),
        ));
    }
    if !opens.iter().all(|v| v.is_finite() && *v > 0.0)
        || !highs.iter().all(|v| v.is_finite() && *v > 0.0)
        || !lows.iter().all(|v| v.is_finite() && *v > 0.0)
        || !closes.iter().all(|v| v.is_finite() && *v > 0.0)
    {
        return Err(MonikaError::MathError(
            "Candle OHLC slices must contain finite positive prices".to_string(),
        ));
    }

    let mut outcomes = Vec::with_capacity(m);

    for k in 0..m {
        if directions[k] != 1 && directions[k] != -1 {
            return Err(MonikaError::InvalidDimensions(
                "Direction must be 1 (Buy) or -1 (Sell)".to_string(),
            ));
        }
        if !entry_prices[k].is_finite()
            || entry_prices[k] <= 0.0
            || !sls[k].is_finite()
            || sls[k] <= 0.0
            || !tps[k].is_finite()
            || tps[k] <= 0.0
        {
            return Err(MonikaError::InvalidDimensions(
                "Trade price parameters must be finite and strictly positive".to_string(),
            ));
        }

        let sig_idx = signal_bar_indices[k];
        let Some(exec_start) = sig_idx.checked_add(1) else {
            return Err(MonikaError::InvalidLength);
        };

        if exec_start >= total_candles {
            // Signal at or beyond end of candle history; cannot evaluate outcome
            outcomes.push(SimulatedTradeOutcome::default());
            continue;
        }

        let avail = total_candles - exec_start;
        let max_bars = if max_hold_bars == 0 {
            avail
        } else {
            std::cmp::min(max_hold_bars, avail)
        };

        let end = exec_start + max_bars;
        let future_o = &opens[exec_start..end];
        let future_h = &highs[exec_start..end];
        let future_l = &lows[exec_start..end];
        let future_c = &closes[exec_start..end];
        let future_t = &timestamps[exec_start..end];

        let outcome = simulate_single_trade_outcome_validated(
            directions[k],
            entry_prices[k],
            sls[k],
            tps[k],
            slippage_cost,
            max_bars,
            future_o,
            future_h,
            future_l,
            future_c,
            future_t,
        );

        outcomes.push(outcome);
    }

    Ok(outcomes)
}

// -----------------------------------------------------------------------------
// Tier 2: C-ABI Foreign Function Interface (ctypes)
// -----------------------------------------------------------------------------

#[no_mangle]
pub extern "C" fn monika_sim_trade_outcome_f64(
    direction: i32,
    entry_price: f64,
    sl: f64,
    tp: f64,
    slippage_cost: f64,
    max_hold_bars: usize,
    opens: *const f64,
    highs: *const f64,
    lows: *const f64,
    closes: *const f64,
    timestamps: *const i64,
    candle_len: usize,
    out_outcome: *mut SimulatedTradeOutcome,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if opens.is_null()
            || highs.is_null()
            || lows.is_null()
            || closes.is_null()
            || timestamps.is_null()
            || out_outcome.is_null()
            || candle_len == 0
        {
            return -1;
        }

        let o_slice = unsafe { std::slice::from_raw_parts(opens, candle_len) };
        let h_slice = unsafe { std::slice::from_raw_parts(highs, candle_len) };
        let l_slice = unsafe { std::slice::from_raw_parts(lows, candle_len) };
        let c_slice = unsafe { std::slice::from_raw_parts(closes, candle_len) };
        let t_slice = unsafe { std::slice::from_raw_parts(timestamps, candle_len) };

        match simulate_single_trade_outcome(
            direction,
            entry_price,
            sl,
            tp,
            slippage_cost,
            max_hold_bars,
            o_slice,
            h_slice,
            l_slice,
            c_slice,
            t_slice,
        ) {
            Ok(outcome) => {
                unsafe {
                    *out_outcome = outcome;
                }
                0
            }
            Err(_) => -1,
        }
    })
}

#[no_mangle]
pub extern "C" fn monika_sim_batch_trade_outcomes_f64(
    directions: *const i32,
    signal_bar_indices: *const usize,
    entry_prices: *const f64,
    sls: *const f64,
    tps: *const f64,
    trades_len: usize,
    slippage_cost: f64,
    max_hold_bars: usize,
    opens: *const f64,
    highs: *const f64,
    lows: *const f64,
    closes: *const f64,
    timestamps: *const i64,
    candle_len: usize,
    out_outcomes: *mut SimulatedTradeOutcome,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if directions.is_null()
            || signal_bar_indices.is_null()
            || entry_prices.is_null()
            || sls.is_null()
            || tps.is_null()
            || opens.is_null()
            || highs.is_null()
            || lows.is_null()
            || closes.is_null()
            || timestamps.is_null()
            || out_outcomes.is_null()
            || trades_len == 0
            || candle_len == 0
        {
            return -1;
        }

        let dir_slice = unsafe { std::slice::from_raw_parts(directions, trades_len) };
        let sig_slice = unsafe { std::slice::from_raw_parts(signal_bar_indices, trades_len) };
        let ep_slice = unsafe { std::slice::from_raw_parts(entry_prices, trades_len) };
        let sl_slice = unsafe { std::slice::from_raw_parts(sls, trades_len) };
        let tp_slice = unsafe { std::slice::from_raw_parts(tps, trades_len) };

        let o_slice = unsafe { std::slice::from_raw_parts(opens, candle_len) };
        let h_slice = unsafe { std::slice::from_raw_parts(highs, candle_len) };
        let l_slice = unsafe { std::slice::from_raw_parts(lows, candle_len) };
        let c_slice = unsafe { std::slice::from_raw_parts(closes, candle_len) };
        let t_slice = unsafe { std::slice::from_raw_parts(timestamps, candle_len) };

        match simulate_batch_trade_outcomes(
            dir_slice,
            sig_slice,
            ep_slice,
            sl_slice,
            tp_slice,
            slippage_cost,
            max_hold_bars,
            o_slice,
            h_slice,
            l_slice,
            c_slice,
            t_slice,
        ) {
            Ok(outcomes) => {
                unsafe {
                    std::ptr::copy_nonoverlapping(outcomes.as_ptr(), out_outcomes, trades_len);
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
    fn test_simulate_single_buy_take_profit() {
        let opens = vec![1.1000, 1.1020, 1.1040];
        let highs = vec![1.1030, 1.1060, 1.1050];
        let lows = vec![1.0990, 1.1010, 1.1030];
        let closes = vec![1.1020, 1.1050, 1.1040];
        let times = vec![1000, 1060, 1120];

        // Buy at 1.1000, SL at 1.0950, TP at 1.1050 (Risk = 0.0050, TP = +0.0050 = 1R)
        let outcome = simulate_single_trade_outcome(
            1, 1.1000, 1.0950, 1.1050, 0.0001, 10, &opens, &highs, &lows, &closes, &times,
        )
        .unwrap();

        assert_eq!(outcome.exit_reason, 1); // TP hit on bar 1 (high 1.1060 >= 1.1050)
        assert_eq!(outcome.exit_price, 1.1050);
        assert_eq!(outcome.bars_held, 2);
        assert_eq!(outcome.exit_timestamp, 1060);
        assert!((outcome.r_multiple - 1.0).abs() < 1e-4);
    }

    #[test]
    fn test_simulate_single_buy_stop_loss() {
        let opens = vec![1.1000, 1.0960];
        let highs = vec![1.1010, 1.0970];
        let lows = vec![1.0980, 1.0930];
        let closes = vec![1.0990, 1.0940];
        let times = vec![1000, 1060];

        // Buy at 1.1000, SL at 1.0950, TP at 1.1100
        let outcome = simulate_single_trade_outcome(
            1, 1.1000, 1.0950, 1.1100, 0.0001, 10, &opens, &highs, &lows, &closes, &times,
        )
        .unwrap();

        assert_eq!(outcome.exit_reason, 0); // SL hit on bar 1 (low 1.0930 <= 1.0950)
        assert_eq!(outcome.exit_price, 1.0950 - 0.0001); // SL minus slippage
        assert_eq!(outcome.bars_held, 2);
    }

    #[test]
    fn test_simulate_single_sell_time_exit() {
        let opens = vec![1.1000, 1.1005];
        let highs = vec![1.1010, 1.1010];
        let lows = vec![1.0995, 1.0995];
        let closes = vec![1.1002, 1.0998];
        let times = vec![1000, 1060];

        // Sell at 1.1000, SL at 1.1050, TP at 1.0900, max_hold_bars = 2
        let outcome = simulate_single_trade_outcome(
            -1, 1.1000, 1.1050, 1.0900, 0.0001, 2, &opens, &highs, &lows, &closes, &times,
        )
        .unwrap();

        assert_eq!(outcome.exit_reason, 2); // Time exit at bar 1 close
        assert_eq!(outcome.exit_price, 1.0998);
        assert_eq!(outcome.bars_held, 2);
    }

    #[test]
    fn test_simulate_all_branches_and_c_abi_fail_closed() {
        let o = [1.1000, 1.0900];
        let h = [1.1200, 1.1200];
        let l = [1.0800, 1.0800];
        let c = [1.1000, 1.1000];
        let t = [1000i64, 1060];

        // Buy gap open past SL
        let g_buy = simulate_single_trade_outcome(1, 1.1000, 1.1050, 1.1500, 0.0001, 0, &o, &h, &l, &c, &t).unwrap();
        assert_eq!(g_buy.exit_reason, 0);
        // Buy intrabar SL+TP collision -> SL wins
        let col_buy = simulate_single_trade_outcome(1, 1.1000, 1.0950, 1.1100, 0.0001, 1, &o, &h, &l, &c, &t).unwrap();
        assert_eq!(col_buy.exit_reason, 0);
        // Sell gap open past SL, intrabar collision, SL, TP, risk_dist <= 1e-7
        let g_sell = simulate_single_trade_outcome(-1, 1.1000, 1.0950, 1.0500, 0.0001, 1, &o, &h, &l, &c, &t).unwrap();
        assert_eq!(g_sell.exit_reason, 0);
        let col_sell = simulate_single_trade_outcome(-1, 1.1000, 1.1100, 1.0900, 0.0001, 1, &o, &h, &l, &c, &t).unwrap();
        assert_eq!(col_sell.exit_reason, 0);
        let sl_sell = simulate_single_trade_outcome(-1, 1.1000, 1.1100, 1.0500, 0.0001, 1, &o, &h, &l, &c, &t).unwrap();
        assert_eq!(sl_sell.exit_reason, 0);
        let tp_sell = simulate_single_trade_outcome(-1, 1.1000, 1.1500, 1.0900, 0.0001, 1, &o, &h, &l, &c, &t).unwrap();
        assert_eq!(tp_sell.exit_reason, 1);
        let tiny_r = simulate_single_trade_outcome(1, 1.1000, 1.1000, 1.1500, 0.0, 1, &[1.1000], &[1.1600], &[1.1000], &[1.1500], &[1000]).unwrap();
        assert_eq!(tiny_r.exit_reason, 0);

        // C-ABI single trade null ptrs, len=0, invalid params, NaN/+Inf/-Inf
        let mut out = SimulatedTradeOutcome::default();
        assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, 0.0, 1, std::ptr::null(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, &mut out), -1);
        assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, 0.0, 1, o.as_ptr(), std::ptr::null(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, &mut out), -1);
        assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, 0.0, 1, o.as_ptr(), h.as_ptr(), std::ptr::null(), c.as_ptr(), t.as_ptr(), 2, &mut out), -1);
        assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, 0.0, 1, o.as_ptr(), h.as_ptr(), l.as_ptr(), std::ptr::null(), t.as_ptr(), 2, &mut out), -1);
        assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, 0.0, 1, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), std::ptr::null(), 2, &mut out), -1);
        assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, 0.0, 1, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, std::ptr::null_mut()), -1);
        assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, 0.0, 1, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 0, &mut out), -1);
        assert_eq!(monika_sim_trade_outcome_f64(0, 1.1, 1.09, 1.12, 0.0, 1, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, &mut out), -1);

        for bad in [0.0, -1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert_eq!(monika_sim_trade_outcome_f64(1, bad, 1.09, 1.12, 0.0, 1, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, &mut out), -1);
            assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, bad, 1.12, 0.0, 1, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, &mut out), -1);
            assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, bad, 0.0, 1, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, &mut out), -1);
            let bad_slice = [1.1, bad];
            assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, 0.0, 1, bad_slice.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, &mut out), -1);
            assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, 0.0, 1, o.as_ptr(), bad_slice.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, &mut out), -1);
            assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, 0.0, 1, o.as_ptr(), h.as_ptr(), bad_slice.as_ptr(), c.as_ptr(), t.as_ptr(), 2, &mut out), -1);
            assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, 0.0, 1, o.as_ptr(), h.as_ptr(), l.as_ptr(), bad_slice.as_ptr(), t.as_ptr(), 2, &mut out), -1);
        }
        for bad_slip in [-0.1, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, bad_slip, 1, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, &mut out), -1);
        }

        // Batch C-ABI: valid + every null ptr + len=0 + sig_idx overflow + invalid trade + NaN
        let dirs = [1i32, -1];
        let sigs = [0usize, 1];
        let eps = [1.1, 1.1];
        let sls = [1.05, 1.15];
        let tps = [1.11, 1.05];
        let mut outs = [SimulatedTradeOutcome::default(); 2];
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), 0);
        assert_eq!(outs[1].bars_held, 0);

        assert_eq!(monika_sim_batch_trade_outcomes_f64(std::ptr::null(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), std::ptr::null(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), std::ptr::null(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), std::ptr::null(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), std::ptr::null(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, std::ptr::null(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), std::ptr::null(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), std::ptr::null(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), std::ptr::null(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), std::ptr::null(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, std::ptr::null_mut()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 0, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 0, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), [usize::MAX, 0].as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64([0, 1].as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), [1.1, f64::NAN].as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, -0.1, 2, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);
        assert_eq!(monika_sim_batch_trade_outcomes_f64(dirs.as_ptr(), sigs.as_ptr(), eps.as_ptr(), sls.as_ptr(), tps.as_ptr(), 2, 0.0, 2, [1.1, f64::INFINITY].as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, outs.as_mut_ptr()), -1);

        assert!(simulate_batch_trade_outcomes(&[], &sigs, &eps, &sls, &tps, 0.0, 2, &o, &h, &l, &c, &t).is_err());
        assert!(simulate_batch_trade_outcomes(&dirs, &sigs, &eps, &sls, &tps, 0.0, 2, &[], &h, &l, &c, &t).is_err());

        // Batch-vs-single exact equivalence + max_hold_bars=0 coverage
        let o_eq = [1.10, 1.11, 1.12, 1.13];
        let h_eq = [1.11, 1.12, 1.13, 1.14];
        let l_eq = [1.09, 1.10, 1.11, 1.12];
        let c_eq = [1.105, 1.115, 1.125, 1.135];
        let t_eq = [1000i64, 1060, 1120, 1180];
        let s_eq = simulate_single_trade_outcome(1, 1.10, 1.08, 1.15, 0.0, 2, &o_eq[1..], &h_eq[1..], &l_eq[1..], &c_eq[1..], &t_eq[1..]).unwrap();
        let b_eq = simulate_batch_trade_outcomes(&[1], &[0], &[1.10], &[1.08], &[1.15], 0.0, 2, &o_eq, &h_eq, &l_eq, &c_eq, &t_eq).unwrap();
        assert_eq!(s_eq.exit_reason, b_eq[0].exit_reason);
        assert_eq!(s_eq.exit_price, b_eq[0].exit_price);
        assert_eq!(s_eq.bars_held, b_eq[0].bars_held);
        assert_eq!(s_eq.exit_timestamp, b_eq[0].exit_timestamp);
        let b_all = simulate_batch_trade_outcomes(&[1], &[0], &[1.10], &[1.08], &[1.15], 0.0, 0, &o, &h, &l, &c, &t).unwrap();
        assert_eq!(b_all[0].bars_held, 1);

        // Single-trade C-ABI happy path + Tier-1 dimension mismatch
        assert_eq!(monika_sim_trade_outcome_f64(1, 1.1, 1.09, 1.12, 0.0, 1, o.as_ptr(), h.as_ptr(), l.as_ptr(), c.as_ptr(), t.as_ptr(), 2, &mut out), 0);
        assert!(simulate_single_trade_outcome(1, 1.1, 1.09, 1.12, 0.0, 1, &o, &h[..1], &l, &c, &t).is_err());
    }
}
