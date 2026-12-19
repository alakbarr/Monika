use crate::error::ffi_guard_i32;
use crate::ffi_check::valid_ptr_len;

#[inline]
fn is_emoji_codepoint(c: char) -> bool {
    let cp = c as u32;
    matches!(
        cp,
        0x1F600..=0x1F64F
            | 0x1F300..=0x1F5FF
            | 0x1F680..=0x1F6FF
            | 0x1F700..=0x1F77F
            | 0x1F780..=0x1F7FF
            | 0x1F800..=0x1F8FF
            | 0x1F900..=0x1F9FF
            | 0x1FA00..=0x1FA6F
            | 0x1FA70..=0x1FAFF
            | 0x02700..=0x027BF
            | 0x02600..=0x026FF
            | 0x02300..=0x023FF
            | 0x02B50..=0x02B55
            | 0x1F1E6..=0x1F1FF
            | 0x0FE00..=0x0FE0F
            | 0x0200D
    )
}

/// Strip ONLY the 16 Unicode emoji ranges matching `EMOJI_PATTERN`.
#[no_mangle]
pub extern "C" fn monika_strip_unicode_emojis_utf8(
    in_ptr: *const u8,
    in_len: usize,
    out_ptr: *mut u8,
    out_cap: usize,
    out_written_ptr: *mut usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if !valid_ptr_len(in_ptr, in_len)
            || !valid_ptr_len(out_ptr, out_cap)
            || !valid_ptr_len(out_written_ptr, 1)
        {
            return -1;
        }
        if in_len == 0 {
            unsafe { *out_written_ptr = 0 };
            return 0;
        }
        let bytes = unsafe { std::slice::from_raw_parts(in_ptr, in_len) };
        let Ok(text) = std::str::from_utf8(bytes) else {
            return -1;
        };
        let mut res = String::with_capacity(in_len);
        for ch in text.chars() {
            if !is_emoji_codepoint(ch) {
                res.push(ch);
            }
        }
        let res_bytes = res.as_bytes();
        unsafe { *out_written_ptr = res_bytes.len() };
        if res_bytes.len() > out_cap {
            return -2;
        }
        if !res_bytes.is_empty() {
            unsafe {
                std::slice::from_raw_parts_mut(out_ptr, res_bytes.len()).copy_from_slice(res_bytes);
            }
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_strip_unicode_emojis() {
        let s = "Hello 🚀🔥 World ✓";
        let mut out = vec![0u8; 64];
        let mut wr = 0usize;
        assert_eq!(monika_strip_unicode_emojis_utf8(s.as_ptr(), s.len(), out.as_mut_ptr(), 64, &mut wr), 0);
        assert_eq!(std::str::from_utf8(&out[..wr]).unwrap(), "Hello  World ");
        assert_eq!(monika_strip_unicode_emojis_utf8(core::ptr::null(), 0, core::ptr::null_mut(), 0, &mut wr), 0);
        assert_eq!(wr, 0);
    }
}
