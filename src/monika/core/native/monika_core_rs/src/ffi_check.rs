use core::mem::{align_of, size_of};

/// Verify `(ptr, len)` is safe to view as a Rust slice of `T` (non-null when `len > 0`,
/// properly aligned for `T`, no byte-size multiplication overflow, `<= isize::MAX`, and no
/// address-space wrap-around).
#[inline]
pub fn valid_ptr_len<T>(ptr: *const T, len: usize) -> bool {
    if len == 0 {
        return true;
    }
    if ptr.is_null() {
        return false;
    }
    let addr = ptr as usize;
    if !addr.is_multiple_of(align_of::<T>()) {
        return false;
    }
    match len.checked_mul(size_of::<T>()) {
        Some(bytes) => bytes <= (isize::MAX as usize) && addr.checked_add(bytes).is_some(),
        None => false,
    }
}

/// Verify two byte ranges `[a, a + a_len*size_of::<T>())` and `[b, b + b_len*size_of::<U>())`
/// do not overlap (required before constructing aliasing `&[T]` and `&mut [U]` slices).
#[inline]
pub fn ranges_disjoint<T, U>(a: *const T, a_len: usize, b: *const U, b_len: usize) -> bool {
    if a_len == 0 || b_len == 0 {
        return true;
    }
    let a_start = a as usize;
    let b_start = b as usize;
    let (Some(a_bytes), Some(b_bytes)) = (
        a_len.checked_mul(size_of::<T>()),
        b_len.checked_mul(size_of::<U>()),
    ) else {
        return false;
    };
    let (Some(a_end), Some(b_end)) = (a_start.checked_add(a_bytes), b_start.checked_add(b_bytes))
    else {
        return false;
    };
    a_end <= b_start || b_end <= a_start
}

/// FNV-1a 64-bit hash for fast token deduplication.
#[inline]
pub fn fnv1a_64(bytes: &[u8]) -> u64 {
    let mut h = 0xcbf2_9ce4_8422_2325_u64;
    for &b in bytes {
        h ^= b as u64;
        h = h.wrapping_mul(0x0100_0000_01b3);
    }
    h
}

/// ASCII case-insensitive substring search (`needle_lower` must be lowercase ASCII).
#[inline]
pub fn contains_ascii_ci(hay: &[u8], needle_lower: &[u8]) -> bool {
    let nl = needle_lower.len();
    if nl == 0 {
        return true;
    }
    if hay.len() < nl {
        return false;
    }
    let first = needle_lower[0];
    let last_idx = hay.len() - nl;
    let mut i = 0;
    while i <= last_idx {
        if hay[i].to_ascii_lowercase() == first {
            let mut m = true;
            for k in 1..nl {
                if hay[i + k].to_ascii_lowercase() != needle_lower[k] {
                    m = false;
                    break;
                }
            }
            if m {
                return true;
            }
        }
        i += 1;
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_valid_ptr_len() {
        let buf = [1.0_f64, 2.0, 3.0];
        assert!(valid_ptr_len::<f64>(core::ptr::null(), 0));
        assert!(!valid_ptr_len::<f64>(core::ptr::null(), 1));
        assert!(valid_ptr_len(buf.as_ptr(), buf.len()));
        assert!(!valid_ptr_len(buf.as_ptr(), usize::MAX));
        let unaligned = unsafe { (buf.as_ptr() as *const u8).add(1) as *const f64 };
        assert!(!valid_ptr_len(unaligned, 1));
        let near_max = (usize::MAX - 7) as *const f64;
        assert!(!valid_ptr_len(near_max, 2));
        let align_ok_wrap = (usize::MAX - 15) as *const f64;
        assert!(!valid_ptr_len(align_ok_wrap, 2));
    }

    #[test]
    fn test_ranges_disjoint() {
        let a = [0.0_f64; 4];
        let b = [0.0_f64; 4];
        assert!(ranges_disjoint(core::ptr::null::<f64>(), 0, a.as_ptr(), 4));
        assert!(ranges_disjoint(a.as_ptr(), 4, core::ptr::null::<f64>(), 0));
        assert!(ranges_disjoint(a.as_ptr(), 2, unsafe { a.as_ptr().add(2) }, 2));
        assert!(!ranges_disjoint(a.as_ptr(), 3, unsafe { a.as_ptr().add(2) }, 2));
        assert!(!ranges_disjoint(a.as_ptr(), 4, a.as_ptr(), 4));
        assert!(ranges_disjoint(a.as_ptr(), 4, b.as_ptr(), 4));
        assert!(!ranges_disjoint(a.as_ptr(), usize::MAX, b.as_ptr(), 1));
        assert!(!ranges_disjoint((usize::MAX - 7) as *const f64, 2, b.as_ptr(), 1));
        assert!(contains_ascii_ci(b"abc", b""));
    }
}
