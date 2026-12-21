use crate::error::ffi_guard_i32;
use crate::ffi_check::valid_ptr_len;

/// Score pre-parsed lowercase markdown sections (substring match matching `doc_index_tool.py`).
#[no_mangle]
pub extern "C" fn monika_score_sections_utf8(
    path_low_ptr: *const u8,
    path_low_len: usize,
    head_bytes_ptr: *const u8,
    head_total: usize,
    head_offsets_ptr: *const usize,
    body_bytes_ptr: *const u8,
    body_total: usize,
    body_offsets_ptr: *const usize,
    n_sections: usize,
    term_bytes_ptr: *const u8,
    term_total: usize,
    term_offsets_ptr: *const usize,
    n_terms: usize,
    out_scores_ptr: *mut f64,
    out_cap: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if out_cap < n_sections
            || !valid_ptr_len(path_low_ptr, path_low_len)
            || !valid_ptr_len(head_bytes_ptr, head_total)
            || !valid_ptr_len(head_offsets_ptr, n_sections + 1)
            || !valid_ptr_len(body_bytes_ptr, body_total)
            || !valid_ptr_len(body_offsets_ptr, n_sections + 1)
            || !valid_ptr_len(term_bytes_ptr, term_total)
            || !valid_ptr_len(term_offsets_ptr, n_terms + 1)
            || !valid_ptr_len(out_scores_ptr, out_cap)
        {
            return -1;
        }
        if n_sections == 0 {
            return 0;
        }
        let path_bytes = if path_low_len == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(path_low_ptr, path_low_len) }
        };
        let Ok(path_low) = std::str::from_utf8(path_bytes) else {
            return -1;
        };
        let h_buf = if head_total == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(head_bytes_ptr, head_total) }
        };
        let h_off = unsafe { std::slice::from_raw_parts(head_offsets_ptr, n_sections + 1) };
        let b_buf = if body_total == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(body_bytes_ptr, body_total) }
        };
        let b_off = unsafe { std::slice::from_raw_parts(body_offsets_ptr, n_sections + 1) };
        let t_buf = if term_total == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(term_bytes_ptr, term_total) }
        };
        let t_off = unsafe { std::slice::from_raw_parts(term_offsets_ptr, n_terms + 1) };
        let mut terms: Vec<&str> = Vec::with_capacity(n_terms);
        for k in 0..n_terms {
            let Ok(ts) = std::str::from_utf8(&t_buf[t_off[k]..t_off[k + 1]]) else {
                return -1;
            };
            if !ts.is_empty() {
                terms.push(ts);
            }
        }
        let path_bonus = terms.iter().filter(|&&t| path_low.contains(t)).count() as f64 * 2.0;
        let out = unsafe { std::slice::from_raw_parts_mut(out_scores_ptr, n_sections) };
        for i in 0..n_sections {
            let Ok(head_low) = std::str::from_utf8(&h_buf[h_off[i]..h_off[i + 1]]) else {
                return -1;
            };
            let Ok(body_low) = std::str::from_utf8(&b_buf[b_off[i]..b_off[i + 1]]) else {
                return -1;
            };
            let mut score = path_bonus;
            for &t in &terms {
                if head_low.contains(t) {
                    score += 3.0;
                }
                let hits = body_low.matches(t).count();
                if hits > 0 {
                    score += (1.0 + 0.5 * (hits as f64)).min(3.0);
                }
            }
            out[i] = (score * 100.0).round() / 100.0;
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pack(items: &[&str]) -> (Vec<u8>, Vec<usize>) {
        let mut buf = Vec::new();
        let mut offs = vec![0usize];
        for &s in items {
            buf.extend_from_slice(s.as_bytes());
            offs.push(buf.len());
        }
        (buf, offs)
    }

    #[test]
    fn test_score_sections() {
        let (hb, ho) = pack(&["risk gate", "other"]);
        let (bb, bo) = pack(&["risk check risk", "nothing here"]);
        let (tb, to) = pack(&["risk"]);
        let mut out = [0.0; 2];
        assert_eq!(
            monika_score_sections_utf8(
                b"docs/risk.md".as_ptr(), 12,
                hb.as_ptr(), hb.len(), ho.as_ptr(),
                bb.as_ptr(), bb.len(), bo.as_ptr(), 2,
                tb.as_ptr(), tb.len(), to.as_ptr(), 1,
                out.as_mut_ptr(), 2
            ),
            0
        );
        assert_eq!(out[0], 7.0); // 2 path + 3 head + 2 body (1.0 + 0.5 * 2)
        assert_eq!(out[1], 2.0); // 2 path only

        // Cover null, n_sections=0, empty path/head/body/term, invalid UTF-8 on all 4 strings
        let mut o1 = [0.0; 1];
        let eb: [u8; 0] = [];
        let zoff = [0usize];
        let bad = [0xFFu8, 0xFE];
        assert_eq!(
            monika_score_sections_utf8(core::ptr::null(), 1, hb.as_ptr(), hb.len(), ho.as_ptr(), bb.as_ptr(), bb.len(), bo.as_ptr(), 2, tb.as_ptr(), tb.len(), to.as_ptr(), 1, out.as_mut_ptr(), 2),
            -1
        );
        assert_eq!(
            monika_score_sections_utf8(core::ptr::null(), 0, core::ptr::null(), 0, zoff.as_ptr(), core::ptr::null(), 0, zoff.as_ptr(), 0, core::ptr::null(), 0, zoff.as_ptr(), 0, core::ptr::null_mut(), 0),
            0
        );
        assert_eq!(
            monika_score_sections_utf8(eb.as_ptr(), 0, eb.as_ptr(), 0, [0usize, 0].as_ptr(), eb.as_ptr(), 0, [0usize, 0].as_ptr(), 1, eb.as_ptr(), 0, [0usize, 0].as_ptr(), 1, o1.as_mut_ptr(), 1),
            0
        );
        assert_eq!(
            monika_score_sections_utf8(bad.as_ptr(), 2, eb.as_ptr(), 0, [0usize, 0].as_ptr(), eb.as_ptr(), 0, [0usize, 0].as_ptr(), 1, eb.as_ptr(), 0, zoff.as_ptr(), 0, o1.as_mut_ptr(), 1),
            -1
        );
        assert_eq!(
            monika_score_sections_utf8(eb.as_ptr(), 0, eb.as_ptr(), 0, [0usize, 0].as_ptr(), eb.as_ptr(), 0, [0usize, 0].as_ptr(), 1, bad.as_ptr(), 2, [0usize, 2].as_ptr(), 1, o1.as_mut_ptr(), 1),
            -1
        );
        assert_eq!(
            monika_score_sections_utf8(eb.as_ptr(), 0, bad.as_ptr(), 2, [0usize, 2].as_ptr(), eb.as_ptr(), 0, [0usize, 0].as_ptr(), 1, eb.as_ptr(), 0, zoff.as_ptr(), 0, o1.as_mut_ptr(), 1),
            -1
        );
        assert_eq!(
            monika_score_sections_utf8(eb.as_ptr(), 0, eb.as_ptr(), 0, [0usize, 0].as_ptr(), bad.as_ptr(), 2, [0usize, 2].as_ptr(), 1, eb.as_ptr(), 0, zoff.as_ptr(), 0, o1.as_mut_ptr(), 1),
            -1
        );
    }
}
