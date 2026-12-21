use crate::error::ffi_guard_i32;
use crate::ffi_check::{contains_ascii_ci, valid_ptr_len};

/// Returns 0 if guaranteed clean of ALL 13 static REDACTION_PATTERNS, 1 if candidate, -1 on error.
#[no_mangle]
pub extern "C" fn monika_log_redact_needs_scan_utf8(in_ptr: *const u8, in_len: usize) -> i32 {
    ffi_guard_i32(&mut || {
        if !valid_ptr_len(in_ptr, in_len) {
            return -1;
        }
        if in_len == 0 {
            return 0;
        }
        let s = unsafe { std::slice::from_raw_parts(in_ptr, in_len) };

        let mut digit_run = 0usize;
        let mut has_at = false;
        for &b in s {
            if b.is_ascii_digit() {
                digit_run += 1;
            } else {
                if b == b':' && digit_run >= 8 {
                    return 1;
                }
                digit_run = 0;
                if b == b'@' {
                    has_at = true;
                }
            }
        }
        if has_at && contains_ascii_ci(s, b"://") {
            return 1;
        }
        const TOKENS: &[&[u8]] = &[
            b"sk-",
            b"aiza",
            b"gsk_",
            b"tvly-",
            b"api_key",
            b"token",
            b"bearer",
            b"private key",
            b"password",
            b"passwd",
            b"secret",
        ];
        for &tok in TOKENS {
            if contains_ascii_ci(s, tok) {
                return 1;
            }
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_log_redactor_prefilter() {
        let clean = b"EURUSD bar closed at 1.0842 spread 0.8";
        assert_eq!(monika_log_redact_needs_scan_utf8(clean.as_ptr(), clean.len()), 0);
        let sk = b"key sk-abcdef123456";
        assert_eq!(monika_log_redact_needs_scan_utf8(sk.as_ptr(), sk.len()), 1);
        let tg = b"bot123456789:ABCDEF";
        assert_eq!(monika_log_redact_needs_scan_utf8(tg.as_ptr(), tg.len()), 1);
        let dburi = b"postgres://user:pass@localhost/db";
        assert_eq!(monika_log_redact_needs_scan_utf8(dburi.as_ptr(), dburi.len()), 1);
        assert_eq!(monika_log_redact_needs_scan_utf8(core::ptr::null(), 0), 0);
        assert_eq!(monika_log_redact_needs_scan_utf8(core::ptr::null(), 2), -1);
    }
}
