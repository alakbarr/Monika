use std::fmt;

#[derive(Debug, Clone, PartialEq)]
pub enum MonikaError {
    NullPointer,
    InvalidLength,
    InvalidDimensions(String),
    InvalidWindow,
    EmptyInput,
    MathError(String),
}

impl fmt::Display for MonikaError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            MonikaError::NullPointer => write!(f, "Null pointer provided to native kernel"),
            MonikaError::InvalidLength => write!(f, "Invalid slice length or buffer size"),
            MonikaError::InvalidDimensions(msg) => write!(f, "Invalid dimensions: {}", msg),
            MonikaError::InvalidWindow => write!(f, "Invalid rolling window or period parameter"),
            MonikaError::EmptyInput => write!(f, "Input slice is empty"),
            MonikaError::MathError(msg) => write!(f, "Mathematical computation error: {}", msg),
        }
    }
}

impl std::error::Error for MonikaError {}

pub type Result<T> = std::result::Result<T, MonikaError>;

/// Non-generic panic-catching trampoline shared across all C-ABI guards.
#[inline(never)]
fn catch_unwind_ok(f: &mut dyn FnMut()) -> bool {
    std::panic::catch_unwind(std::panic::AssertUnwindSafe(f)).is_ok()
}

/// Wrap a C-ABI boundary closure so no Rust panic can unwind into FFI callers.
#[inline]
pub fn ffi_guard<T, F>(fallback: T, f: F) -> T
where
    F: FnOnce() -> T,
{
    let mut out = fallback;
    let mut cell = Some(f);
    let _ = catch_unwind_ok(&mut || {
        cell.take().into_iter().for_each(|cb| {
            out = cb();
        });
    });
    out
}

/// Non-generic i32 C-ABI panic guard (avoids monomorphization bloat for 100% branch coverage).
#[inline(never)]
pub fn ffi_guard_i32(f: &mut dyn FnMut() -> i32) -> i32 {
    let mut out = -1;
    let _ = catch_unwind_ok(&mut || {
        out = f();
    });
    out
}

/// Non-generic f64 C-ABI panic guard (avoids monomorphization bloat for 100% branch coverage).
#[inline(never)]
pub fn ffi_guard_f64(fallback: f64, f: &mut dyn FnMut() -> f64) -> f64 {
    let mut out = fallback;
    let _ = catch_unwind_ok(&mut || {
        out = f();
    });
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::error::Error;

    #[test]
    fn test_monika_error_display_and_traits() {
        let cases = [
            (MonikaError::NullPointer, "Null pointer"),
            (MonikaError::InvalidLength, "Invalid slice length"),
            (MonikaError::InvalidDimensions("bad shape".into()), "bad shape"),
            (MonikaError::InvalidWindow, "Invalid rolling window"),
            (MonikaError::EmptyInput, "Input slice is empty"),
            (MonikaError::MathError("div zero".into()), "div zero"),
        ];
        for (err, substr) in cases {
            let msg = err.to_string();
            assert!(msg.contains(substr), "unexpected message: {msg}");
            let cloned = err.clone();
            assert_eq!(err, cloned);
            assert!(format!("{err:?}").len() > 0);
            assert!(err.source().is_none());
        }
    }

    #[test]
    fn test_ffi_guard_catches_panic_and_preserves_ok() {
        assert_eq!(ffi_guard(-1, || 0), 0);
        assert_eq!(ffi_guard(99, || 42), 42);
        assert_eq!(ffi_guard_i32(&mut || 0), 0);
        assert_eq!(ffi_guard_f64(-1.0, &mut || 3.5), 3.5);
        #[cfg(not(monika_crt_shim))]
        {
            let panicked = ffi_guard(-1, || -> i32 { panic!("simulated ffi panic") });
            assert_eq!(panicked, -1);
            let panicked_i32 = ffi_guard_i32(&mut || -> i32 { panic!("simulated i32 panic") });
            assert_eq!(panicked_i32, -1);
            let panicked_f64 = ffi_guard_f64(-99.0, &mut || -> f64 { panic!("simulated f64 panic") });
            assert_eq!(panicked_f64, -99.0);
        }
    }
}
