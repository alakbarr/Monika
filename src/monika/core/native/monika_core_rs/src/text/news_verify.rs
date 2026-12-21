use crate::error::ffi_guard_i32;
use crate::ffi_check::valid_ptr_len;

#[inline]
fn is_word_char(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

struct AcNode {
    next: [u32; 256],
    fail: u32,
    out_mask: u64,
    matches: Vec<(u8, u16)>,
}

impl AcNode {
    fn new() -> Self {
        Self {
            next: [0; 256],
            fail: 0,
            out_mask: 0,
            matches: Vec::new(),
        }
    }
}

struct AhoCorasick {
    nodes: Vec<AcNode>,
}

impl AhoCorasick {
    fn build(patterns: &[(&[u8], u8)]) -> Self {
        let mut nodes = vec![AcNode::new()];
        for &(pat, tag) in patterns {
            if pat.is_empty() {
                continue;
            }
            let mut cur = 0usize;
            for &b in pat {
                let idx = b as usize;
                if nodes[cur].next[idx] == 0 {
                    let nid = nodes.len() as u32;
                    nodes.push(AcNode::new());
                    nodes[cur].next[idx] = nid;
                }
                cur = nodes[cur].next[idx] as usize;
            }
            if tag < 64 {
                nodes[cur].out_mask |= 1u64 << tag;
            }
            nodes[cur].matches.push((tag, pat.len() as u16));
        }
        let mut queue = std::collections::VecDeque::new();
        for c in 0..256 {
            let nxt = nodes[0].next[c];
            if nxt != 0 {
                queue.push_back(nxt as usize);
            }
        }
        while let Some(u) = queue.pop_front() {
            let fail_u = nodes[u].fail as usize;
            let f_mask = nodes[fail_u].out_mask;
            nodes[u].out_mask |= f_mask;
            if !nodes[fail_u].matches.is_empty() {
                let extra = nodes[fail_u].matches.clone();
                nodes[u].matches.extend(extra);
            }
            for c in 0..256 {
                let v = nodes[u].next[c];
                if v != 0 {
                    nodes[v as usize].fail = nodes[fail_u].next[c];
                    queue.push_back(v as usize);
                } else {
                    nodes[u].next[c] = nodes[fail_u].next[c];
                }
            }
        }
        Self { nodes }
    }

    fn scan_word_bounded_mask(&self, text: &str) -> u32 {
        let bytes = text.as_bytes();
        let n = bytes.len();
        let mut state = 0usize;
        let mut mask = 0u32;
        for (i, &b) in bytes.iter().enumerate() {
            state = self.nodes[state].next[b.to_ascii_lowercase() as usize] as usize;
            let node_mask = self.nodes[state].out_mask as u32;
            if (node_mask & !mask) != 0 {
                for &(bit, plen) in &self.nodes[state].matches {
                    let bit_flag = 1u32 << bit;
                    if (mask & bit_flag) != 0 {
                        continue;
                    }
                    let end = i + 1;
                    let start = end - (plen as usize);
                    let left_ok = if start == 0 {
                        true
                    } else {
                        text[..start].chars().next_back().is_none_or(|ch| !is_word_char(ch))
                    };
                    let right_ok = if end == n {
                        true
                    } else {
                        text[end..].chars().next().is_none_or(|ch| !is_word_char(ch))
                    };
                    if left_ok && right_ok {
                        mask |= bit_flag;
                        if mask == 0xFF {
                            return mask;
                        }
                    }
                }
            }
        }
        mask
    }
}

const CCY_TABLES: [&[&[u8]]; 8] = [
    &[
        b"us dollar", b"usd", b"fed", b"the fed", b"fed rate", b"fed chair", b"fomc",
        b"treasury", b"us economy", b"us gdp", b"nonfarm", b"nfp", b"federal reserve",
        b"powell", b"warsh", b"us cpi", b"us ppi", b"dxy", b"greenback",
    ],
    &[b"euro", b"eur", b"ecb", b"eurozone", b"lagarde", b"european central bank"],
    &[b"pound", b"gbp", b"boe", b"bank of england", b"sterling", b"bailey"],
    &[
        b"yen", b"jpy", b"boj", b"bank of japan", b"ueda", b"kuroda", b"japanese",
        b"japan finance minister", b"japan forex", b"usdjpy",
    ],
    &[b"aussie", b"aud", b"rba", b"australia", b"reserve bank of australia", b"australian"],
    &[b"gold", b"xau", b"precious metal", b"bullion", b"xauusd"],
    &[
        b"crude oil", b"oil price", b"oil inventories", b"crude stockpiles", b"crude inventories",
        b"oil infrastructure", b"strait of hormuz", b"api crude", b"eia crude", b"wti",
        b"brent", b"opec", b"xtiusd", b"xbrusd", b"petroleum", b"energy reserves",
    ],
    &[
        b"bitcoin", b"btc", b"crypto market", b"cryptocurrency", b"btcusd", b"halving",
        b"etf btc", b"satoshi", b"digital asset",
    ],
];

fn ccy_automaton() -> &'static AhoCorasick {
    static AC: std::sync::OnceLock<AhoCorasick> = std::sync::OnceLock::new();
    AC.get_or_init(|| {
        let mut pats = Vec::new();
        for (bit, kws) in CCY_TABLES.iter().enumerate() {
            for &kw in *kws {
                pats.push((kw, bit as u8));
            }
        }
        AhoCorasick::build(&pats)
    })
}

/// 8-bit currency/asset bitmask: USD, EUR, GBP, JPY, AUD, XAU, XTI, BTC.
#[no_mangle]
pub extern "C" fn monika_currency_tags_utf8(
    in_ptr: *const u8,
    in_len: usize,
    out_bitmask_ptr: *mut u32,
) -> i32 {
    ffi_guard_i32(&mut || {
        if !valid_ptr_len(in_ptr, in_len) || !valid_ptr_len(out_bitmask_ptr, 1) {
            return -1;
        }
        if in_len == 0 {
            unsafe { *out_bitmask_ptr = 0 };
            return 0;
        }
        let bytes = unsafe { std::slice::from_raw_parts(in_ptr, in_len) };
        let Ok(text) = std::str::from_utf8(bytes) else {
            return -1;
        };
        unsafe { *out_bitmask_ptr = ccy_automaton().scan_word_bounded_mask(text) };
        0
    })
}

/// Batch news fallback classifier using zero-dep Aho-Corasick DFA built from Python SSOT keywords.
#[no_mangle]
pub extern "C" fn monika_keyword_classify_batch_utf8(
    bytes_ptr: *const u8,
    total_bytes: usize,
    offsets_ptr: *const usize,
    n_items: usize,
    shock_bytes_ptr: *const u8,
    shock_total: usize,
    shock_offsets_ptr: *const usize,
    n_shock: usize,
    high_bytes_ptr: *const u8,
    high_total: usize,
    high_offsets_ptr: *const usize,
    n_high: usize,
    out_impact_ptr: *mut u8,
    out_ccy_masks_ptr: *mut u32,
    out_cap: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if out_cap < n_items
            || !valid_ptr_len(bytes_ptr, total_bytes)
            || !valid_ptr_len(offsets_ptr, n_items + 1)
            || !valid_ptr_len(shock_bytes_ptr, shock_total)
            || !valid_ptr_len(shock_offsets_ptr, n_shock + 1)
            || !valid_ptr_len(high_bytes_ptr, high_total)
            || !valid_ptr_len(high_offsets_ptr, n_high + 1)
            || !valid_ptr_len(out_impact_ptr, out_cap)
            || !valid_ptr_len(out_ccy_masks_ptr, out_cap)
        {
            return -1;
        }
        if n_items == 0 {
            return 0;
        }
        let buf = if total_bytes == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(bytes_ptr, total_bytes) }
        };
        let offs = unsafe { std::slice::from_raw_parts(offsets_ptr, n_items + 1) };
        let s_buf = if shock_total == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(shock_bytes_ptr, shock_total) }
        };
        let s_off = unsafe { std::slice::from_raw_parts(shock_offsets_ptr, n_shock + 1) };
        let h_buf = if high_total == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(high_bytes_ptr, high_total) }
        };
        let h_off = unsafe { std::slice::from_raw_parts(high_offsets_ptr, n_high + 1) };

        let mut nodes = vec![AcNode::new()];
        let mut insert = |pat: &[u8], kind: u8, kw_id: u16| {
            if pat.is_empty() {
                return;
            }
            let mut cur = 0usize;
            for &b in pat {
                let idx = b as usize;
                if nodes[cur].next[idx] == 0 {
                    let nid = nodes.len() as u32;
                    nodes.push(AcNode::new());
                    nodes[cur].next[idx] = nid;
                }
                cur = nodes[cur].next[idx] as usize;
            }
            nodes[cur].matches.push((kind, kw_id));
        };
        for k in 0..n_shock {
            insert(&s_buf[s_off[k]..s_off[k + 1]], 1, k as u16);
        }
        for k in 0..n_high {
            insert(&h_buf[h_off[k]..h_off[k + 1]], 2, k as u16);
        }
        let mut queue = std::collections::VecDeque::new();
        for c in 0..256 {
            let nxt = nodes[0].next[c];
            if nxt != 0 {
                queue.push_back(nxt as usize);
            }
        }
        while let Some(u) = queue.pop_front() {
            let fail_u = nodes[u].fail as usize;
            if !nodes[fail_u].matches.is_empty() {
                let extra = nodes[fail_u].matches.clone();
                nodes[u].matches.extend(extra);
            }
            for c in 0..256 {
                let v = nodes[u].next[c];
                if v != 0 {
                    nodes[v as usize].fail = nodes[fail_u].next[c];
                    queue.push_back(v as usize);
                } else {
                    nodes[u].next[c] = nodes[fail_u].next[c];
                }
            }
        }

        let ccy_ac = ccy_automaton();
        let out_imp = unsafe { std::slice::from_raw_parts_mut(out_impact_ptr, n_items) };
        let out_ccy = unsafe { std::slice::from_raw_parts_mut(out_ccy_masks_ptr, n_items) };
        let mut seen_high_gen = vec![0u32; n_high];

        for i in 0..n_items {
            let Ok(text) = std::str::from_utf8(&buf[offs[i]..offs[i + 1]]) else {
                return -1;
            };
            let gen = (i as u32) + 1;
            let mut state = 0usize;
            let mut shock_hit = false;
            let mut high_hits = 0usize;
            for &b in text.as_bytes() {
                state = nodes[state].next[b.to_ascii_lowercase() as usize] as usize;
                if !nodes[state].matches.is_empty() {
                    for &(kind, kw_id) in &nodes[state].matches {
                        if kind == 1 {
                            shock_hit = true;
                            break;
                        } else if seen_high_gen[kw_id as usize] != gen {
                            seen_high_gen[kw_id as usize] = gen;
                            high_hits += 1;
                        }
                    }
                    if shock_hit || high_hits >= 2 {
                        break;
                    }
                }
            }
            out_imp[i] = if shock_hit || high_hits >= 2 {
                2u8
            } else if high_hits >= 1 {
                1u8
            } else {
                0u8
            };
            out_ccy[i] = ccy_ac.scan_word_bounded_mask(text);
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
    fn test_currency_and_keyword_classify() {
        let mut mask = 0u32;
        let msg = b"Fed holds rates as Gold and Bitcoin rally";
        assert_eq!(monika_currency_tags_utf8(msg.as_ptr(), msg.len(), &mut mask), 0);
        assert_eq!(mask, (1 << 0) | (1 << 5) | (1 << 7));

        let (ibuf, ioff) = pack(&["War breaks out in Hormuz", "CPI release today", "Quiet session"]);
        let (sbuf, soff) = pack(&["war"]);
        let (hbuf, hoff) = pack(&["cpi", "fomc"]);
        let mut imp = [0u8; 3];
        let mut ccy = [0u32; 3];
        assert_eq!(
            monika_keyword_classify_batch_utf8(
                ibuf.as_ptr(), ibuf.len(), ioff.as_ptr(), 3,
                sbuf.as_ptr(), sbuf.len(), soff.as_ptr(), 1,
                hbuf.as_ptr(), hbuf.len(), hoff.as_ptr(), 2,
                imp.as_mut_ptr(), ccy.as_mut_ptr(), 3
            ),
            0
        );
        assert_eq!(imp, [2, 1, 0]);
        assert_eq!(ccy[0], 0);

        // Cover all 8 currency bits + duplicate hit + non-word boundary + empty pattern + invalid UTF-8 + empty batch
        let all_msg = b"usd eur gbp jpy aud xau wti btc eth oil gold fed";
        assert_eq!(monika_currency_tags_utf8(all_msg.as_ptr(), all_msg.len(), &mut mask), 0);
        assert_eq!(mask, 0xFF);
        assert_eq!(monika_currency_tags_utf8(core::ptr::null(), 0, &mut mask), 0);
        assert_eq!(mask, 0);
        assert_eq!(monika_currency_tags_utf8(core::ptr::null(), 2, &mut mask), -1);
        let bad_utf8 = [0xFFu8, 0xFE];
        assert_eq!(monika_currency_tags_utf8(bad_utf8.as_ptr(), 2, &mut mask), -1);

        // Empty batch, null ptr, empty buffers, empty pattern, prefix overlap (fail link match), bad UTF-8
        assert_eq!(
            monika_keyword_classify_batch_utf8(
                core::ptr::null(), 0, core::ptr::null(), 0,
                core::ptr::null(), 0, core::ptr::null(), 0,
                core::ptr::null(), 0, core::ptr::null(), 0,
                core::ptr::null_mut(), core::ptr::null_mut(), 0
            ),
            -1
        );
        let zoff = [0usize];
        assert_eq!(
            monika_keyword_classify_batch_utf8(
                core::ptr::null(), 0, zoff.as_ptr(), 0,
                core::ptr::null(), 0, zoff.as_ptr(), 0,
                core::ptr::null(), 0, zoff.as_ptr(), 0,
                core::ptr::null_mut(), core::ptr::null_mut(), 0
            ),
            0
        );
        assert_eq!(
            monika_keyword_classify_batch_utf8(
                core::ptr::null(), 1, ioff.as_ptr(), 1,
                sbuf.as_ptr(), sbuf.len(), soff.as_ptr(), 1,
                hbuf.as_ptr(), hbuf.len(), hoff.as_ptr(), 2,
                imp.as_mut_ptr(), ccy.as_mut_ptr(), 1
            ),
            -1
        );
        let (ibuf2, ioff2) = pack(&["cpi fomc", "fomc fomc", ""]);
        let (sbuf2, soff2) = pack(&[""]);
        let (hbuf2, hoff2) = pack(&["", "cp", "pi", "cpi", "fomc"]);
        let mut imp2 = [0u8; 3];
        let mut ccy2 = [0u32; 3];
        assert_eq!(
            monika_keyword_classify_batch_utf8(
                ibuf2.as_ptr(), ibuf2.len(), ioff2.as_ptr(), 3,
                sbuf2.as_ptr(), sbuf2.len(), soff2.as_ptr(), 1,
                hbuf2.as_ptr(), hbuf2.len(), hoff2.as_ptr(), 5,
                imp2.as_mut_ptr(), ccy2.as_mut_ptr(), 3
            ),
            0
        );
        assert_eq!(imp2[0], 2);
        assert_eq!(imp2[1], 1);
        // Overlapping patterns where one bit is already set on a shared fail-link node + partial-word boundary
        let dup_ac = AhoCorasick::build(&[(b"", 0), (b"x", 65), (b"usd", 0), (b"sd", 1), (b"gold", 5)]);
        assert_eq!(dup_ac.scan_word_bounded_mask("sd usd xusd goldx gold"), (1 << 0) | (1 << 1) | (1 << 5));
        let empty_b: [u8; 0] = [];
        assert_eq!(
            monika_keyword_classify_batch_utf8(
                empty_b.as_ptr(), 0, [0usize, 0].as_ptr(), 1,
                empty_b.as_ptr(), 0, [0usize].as_ptr(), 0,
                empty_b.as_ptr(), 0, [0usize].as_ptr(), 0,
                imp2.as_mut_ptr(), ccy2.as_mut_ptr(), 1
            ),
            0
        );
        assert_eq!(
            monika_keyword_classify_batch_utf8(
                bad_utf8.as_ptr(), 2, [0usize, 2].as_ptr(), 1,
                empty_b.as_ptr(), 0, [0usize].as_ptr(), 0,
                empty_b.as_ptr(), 0, [0usize].as_ptr(), 0,
                imp2.as_mut_ptr(), ccy2.as_mut_ptr(), 1
            ),
            -1
        );
    }
}
