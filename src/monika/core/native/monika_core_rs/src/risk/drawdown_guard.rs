// ==============================================================================
// File: risk/drawdown_guard.rs
// Description: Real-time reflex drawdown monitor and emergency circuit breaker.
// ==============================================================================

/// Output status of the drawdown circuit breaker evaluation.
#[repr(C)]
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CircuitBreakerStatus {
    pub is_breached: i32, // 1 if breached / halted, 0 if normal
    pub breach_reason: i32, // 0=None, 1=MaxDD, 2=DailyLoss, 3=Both, 4=InvalidState
    pub current_drawdown_pct: f64,
    pub daily_drawdown_pct: f64,
}

impl Default for CircuitBreakerStatus {
    fn default() -> Self {
        Self {
            is_breached: 0,
            breach_reason: 0,
            current_drawdown_pct: 0.0,
            daily_drawdown_pct: 0.0,
        }
    }
}

/// Evaluates real-time equity drawdown against peak equity and daily starting equity.
/// Guarantees 100% fail-closed behavior on missing or corrupted equity readings.
pub fn evaluate_drawdown_breaker(
    current_equity: f64,
    peak_equity: f64,
    daily_start_equity: f64,
    max_drawdown_pct: f64,
    daily_loss_limit_pct: f64,
) -> CircuitBreakerStatus {
    // Fail-closed guard: missing, non-finite, or non-positive equity / limits halt trading immediately
    if !current_equity.is_finite()
        || current_equity <= 0.0
        || !peak_equity.is_finite()
        || peak_equity <= 0.0
        || !daily_start_equity.is_finite()
        || daily_start_equity <= 0.0
        || !max_drawdown_pct.is_finite()
        || max_drawdown_pct <= 0.0
        || !daily_loss_limit_pct.is_finite()
        || daily_loss_limit_pct <= 0.0
    {
        return CircuitBreakerStatus {
            is_breached: 1,
            breach_reason: 4, // InvalidState
            current_drawdown_pct: 100.0,
            daily_drawdown_pct: 100.0,
        };
    }

    // Effective peak equity cannot be less than current equity
    let effective_peak = if peak_equity > current_equity {
        peak_equity
    } else {
        current_equity
    };

    let current_dd_pct = ((effective_peak - current_equity) / effective_peak) * 100.0;
    let daily_dd_pct = if current_equity < daily_start_equity {
        ((daily_start_equity - current_equity) / daily_start_equity) * 100.0
    } else {
        0.0
    };

    let mut is_breached = 0i32;
    let mut breach_reason = 0i32;

    if max_drawdown_pct > 0.0 && current_dd_pct >= max_drawdown_pct {
        is_breached = 1;
        breach_reason |= 1;
    }

    if daily_loss_limit_pct > 0.0 && daily_dd_pct >= daily_loss_limit_pct {
        is_breached = 1;
        breach_reason |= 2;
    }

    CircuitBreakerStatus {
        is_breached,
        breach_reason,
        current_drawdown_pct: current_dd_pct,
        daily_drawdown_pct: daily_dd_pct,
    }
}

// -----------------------------------------------------------------------------
// Tier 2: C-ABI Foreign Function Interface (ctypes)
// -----------------------------------------------------------------------------

#[no_mangle]
pub extern "C" fn monika_risk_drawdown_breaker_f64(
    current_equity: f64,
    peak_equity: f64,
    daily_start_equity: f64,
    max_drawdown_pct: f64,
    daily_loss_limit_pct: f64,
    out_status: *mut CircuitBreakerStatus,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if out_status.is_null() {
            return -1;
        }

        let status = evaluate_drawdown_breaker(
            current_equity,
            peak_equity,
            daily_start_equity,
            max_drawdown_pct,
            daily_loss_limit_pct,
        );

        unsafe {
            *out_status = status;
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_evaluate_drawdown_breaker_normal() {
        // Peak $10,000, Day start $9,800, Current $9,700
        // Max DD limit 5%, Daily loss limit 3%
        // Current DD: (10000 - 9700) / 10000 = 3.0% < 5% (Safe)
        // Daily DD: (9800 - 9700) / 9800 = 1.02% < 3% (Safe)
        let status = evaluate_drawdown_breaker(9700.0, 10000.0, 9800.0, 5.0, 3.0);
        assert_eq!(status.is_breached, 0);
        assert_eq!(status.breach_reason, 0);
        assert!((status.current_drawdown_pct - 3.0).abs() < 1e-4);
    }

    #[test]
    fn test_evaluate_drawdown_breaker_breached() {
        // Peak $10,000, Day start $9,500, Current $9,400
        // Max DD limit 5%, Daily loss limit 3%
        // Current DD: 6.0% >= 5% (MaxDD), Daily DD: 1.05% < 3% (Safe) -> breach_reason = 1
        let status = evaluate_drawdown_breaker(9400.0, 10000.0, 9500.0, 5.0, 3.0);
        assert_eq!(status.is_breached, 1);
        assert_eq!(status.breach_reason, 1);

        // Peak $10,000, Day start $9,800, Current $9,400 -> MaxDD 6.0% & Daily 4.08% -> Both (3)
        let both = evaluate_drawdown_breaker(9400.0, 10000.0, 9800.0, 5.0, 3.0);
        assert_eq!(both.is_breached, 1);
        assert_eq!(both.breach_reason, 3);
    }

    #[test]
    fn test_evaluate_drawdown_breaker_fail_closed_on_nan() {
        let status = evaluate_drawdown_breaker(f64::NAN, 10000.0, 9800.0, 5.0, 3.0);
        assert_eq!(status.is_breached, 1);
        assert_eq!(status.breach_reason, 4); // InvalidState fail closed

        let neg_lim = evaluate_drawdown_breaker(9900.0, 10000.0, 9900.0, -5.0, 3.0);
        assert_eq!(neg_lim.is_breached, 1);
        assert_eq!(neg_lim.breach_reason, 4);
    }

    #[test]
    fn test_drawdown_guard_c_abi_and_all_fail_closed_branches() {
        let def = CircuitBreakerStatus::default();
        assert_eq!(def.is_breached, 0);
        assert_eq!(def.breach_reason, 0);

        assert_eq!(monika_risk_drawdown_breaker_f64(9700.0, 10000.0, 9800.0, 5.0, 3.0, std::ptr::null_mut()), -1);

        let mut status = CircuitBreakerStatus::default();
        assert_eq!(monika_risk_drawdown_breaker_f64(10500.0, 10000.0, 10000.0, 5.0, 3.0, &mut status), 0);
        assert_eq!(status.is_breached, 0);
        assert_eq!(status.current_drawdown_pct, 0.0);
        assert_eq!(status.daily_drawdown_pct, 0.0);

        // Daily loss only breach
        assert_eq!(monika_risk_drawdown_breaker_f64(9600.0, 10000.0, 10000.0, 10.0, 3.0, &mut status), 0);
        assert_eq!(status.is_breached, 1);
        assert_eq!(status.breach_reason, 2);

        for bad in [0.0, -1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            for idx in 0..5 {
                let mut args = [9700.0, 10000.0, 9800.0, 5.0, 3.0];
                args[idx] = bad;
                assert_eq!(monika_risk_drawdown_breaker_f64(args[0], args[1], args[2], args[3], args[4], &mut status), 0);
                assert_eq!(status.is_breached, 1);
                assert_eq!(status.breach_reason, 4);
            }
        }
    }
}
