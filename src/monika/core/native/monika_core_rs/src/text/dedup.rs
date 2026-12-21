use crate::error::ffi_guard_i32;
use crate::ffi_check::{fnv1a_64, valid_ptr_len};

const SHORT_TOKENS: &[&str] = &[
    "fed", "boe", "ecb", "boj", "rba", "snb", "cpi", "ppi", "pce", "gdp", "pmi", "oil", "gas",
    "cut", "wti", "btc", "xau", "usd", "eur", "gbp", "jpy", "aud", "cad", "chf", "nzd", "jobs",
    "war",
];

const DOVISH_DOWN: &[&str] = &[
    "cut", "cuts", "cutting", "falls", "fell", "drop", "drops", "dropping", "plunge", "plunges",
    "slump", "slumps",
];
const HAWKISH_UP: &[&str] = &[
    "hike", "hikes", "hiking", "rise", "rises", "rising", "rose", "jump", "jumps", "jumping",
    "surge", "surges", "surging",
];
const NEUTRAL_HOLD: &[&str] = &["hold", "holds", "holding", "pause", "pauses", "pausing"];

#[inline]
fn is_ascii_punct(c: char) -> bool {
    c.is_ascii_punctuation()
}

fn tokenize_title(s: &str) -> (Vec<u64>, u8) {
    let lower = s.to_lowercase();
    let mut hashes: Vec<u64> = Vec::new();
    let mut has_dov = false;
    let mut has_hawk = false;
    let mut has_neut = false;

    for raw in lower.split_whitespace() {
        let clean = raw.trim_matches(is_ascii_punct);
        if clean.chars().count() > 3 || SHORT_TOKENS.contains(&clean) {
            hashes.push(fnv1a_64(clean.as_bytes()));
            if !has_dov && DOVISH_DOWN.contains(&clean) {
                has_dov = true;
            }
            if !has_hawk && HAWKISH_UP.contains(&clean) {
                has_hawk = true;
            }
            if !has_neut && NEUTRAL_HOLD.contains(&clean) {
                has_neut = true;
            }
        }
    }
    hashes.sort_unstable();
    hashes.dedup();
    let grp = if hashes.is_empty() {
        0
    } else if has_dov {
        1
    } else if has_hawk {
        2
    } else if has_neut {
        3
    } else {
        0
    };
    (hashes, grp)
}

#[inline]
fn sorted_intersection_len(a: &[u64], b: &[u64]) -> usize {
    let (mut i, mut j, mut inter) = (0usize, 0usize, 0usize);
    while i < a.len() && j < b.len() {
        if a[i] == b[j] {
            inter += 1;
            i += 1;
            j += 1;
        } else if a[i] < b[j] {
            i += 1;
        } else {
            j += 1;
        }
    }
    inter
}

#[no_mangle]
pub extern "C" fn monika_dedup_titles_utf8(
    bytes_ptr: *const u8,
    total_bytes: usize,
    offsets_ptr: *const usize,
    n_items: usize,
    threshold: f64,
    out_keep_mask_ptr: *mut u8,
    out_cap: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if !threshold.is_finite()
            || out_cap < n_items
            || !valid_ptr_len(bytes_ptr, total_bytes)
            || !valid_ptr_len(offsets_ptr, n_items + 1)
            || !valid_ptr_len(out_keep_mask_ptr, out_cap)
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
        if offs[0] != 0 || offs[n_items] != total_bytes {
            return -1;
        }
        for i in 0..n_items {
            if offs[i] > offs[i + 1] {
                return -1;
            }
        }
        let out = unsafe { std::slice::from_raw_parts_mut(out_keep_mask_ptr, n_items) };
        let mut kept_lens: Vec<usize> = Vec::with_capacity(n_items);
        let mut kept_grps: Vec<u8> = Vec::with_capacity(n_items);
        let mut inv_index: std::collections::HashMap<u64, Vec<usize>> = std::collections::HashMap::new();
        let mut hit_counts: Vec<(u32, u32)> = Vec::new();

        for i in 0..n_items {
            let Ok(title) = std::str::from_utf8(&buf[offs[i]..offs[i + 1]]) else {
                return -1;
            };
            let (toks, grp) = tokenize_title(title);
            let mut is_dup = false;
            let gen = (i as u32) + 1;
            if !toks.is_empty() {
                for &h in &toks {
                    if let Some(postings) = inv_index.get(&h) {
                        for &kid in postings {
                            let entry = &mut hit_counts[kid];
                            let inter = if entry.0 == gen {
                                entry.1 += 1;
                                entry.1 as usize
                            } else {
                                entry.0 = gen;
                                entry.1 = 1;
                                1usize
                            };
                            let k_grp = kept_grps[kid];
                            if grp != 0 && k_grp != 0 && grp != k_grp {
                                continue;
                            }
                            let uni = toks.len() + kept_lens[kid] - inter;
                            if (inter as f64) / (uni as f64) > threshold {
                                is_dup = true;
                                break;
                            }
                        }
                        if is_dup {
                            break;
                        }
                    }
                }
            }
            if is_dup {
                out[i] = 0;
            } else {
                out[i] = 1;
                let kid = kept_lens.len();
                kept_lens.push(toks.len());
                kept_grps.push(grp);
                hit_counts.push((0, 0));
                for h in toks {
                    inv_index.entry(h).or_default().push(kid);
                }
            }
        }
        0
    })
}

const LESSON_STOPWORDS: &[&str] = &[
    "the", "a", "an", "and", "or", "in", "on", "at", "to", "for", "of", "with", "by", "from", "is",
    "was", "are", "were", "be", "been", "trade", "next", "win", "loss", "breakeven", "whatif",
    "entry", "exit", "should", "could", "would", "market", "price", "dan", "di", "ke", "dari",
    "yang", "untuk", "pada", "dengan", "ini", "itu", "atau", "adalah", "posisi",
];

fn tokenize_lesson(s: &str) -> Vec<u64> {
    let lower = s.to_lowercase();
    let bytes = lower.as_bytes();
    let n = bytes.len();
    let mut hashes: Vec<u64> = Vec::new();
    let is_token_byte = |b: u8| b.is_ascii_alphanumeric() || b == b'_' || b == b'-';

    let mut i = 0;
    while i < n {
        if is_token_byte(bytes[i]) {
            let start = i;
            while i < n && is_token_byte(bytes[i]) {
                i += 1;
            }
            let mut s_idx = start;
            let mut e_idx = i;
            while s_idx < e_idx && bytes[s_idx] == b'-' {
                s_idx += 1;
            }
            while e_idx > s_idx && bytes[e_idx - 1] == b'-' {
                e_idx -= 1;
            }
            if e_idx - s_idx >= 3 {
                let tok = &lower[s_idx..e_idx];
                if !LESSON_STOPWORDS.contains(&tok) {
                    hashes.push(fnv1a_64(tok.as_bytes()));
                }
            }
        } else {
            i += 1;
        }
    }
    hashes.sort_unstable();
    hashes.dedup();
    hashes
}

#[no_mangle]
pub extern "C" fn monika_cluster_lessons_utf8(
    bytes_ptr: *const u8,
    total_bytes: usize,
    offsets_ptr: *const usize,
    n_items: usize,
    threshold: f64,
    out_cluster_ids_ptr: *mut i32,
    out_cap: usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if !threshold.is_finite()
            || out_cap < n_items
            || !valid_ptr_len(bytes_ptr, total_bytes)
            || !valid_ptr_len(offsets_ptr, n_items + 1)
            || !valid_ptr_len(out_cluster_ids_ptr, out_cap)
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
        if offs[0] != 0 || offs[n_items] != total_bytes {
            return -1;
        }
        let out = unsafe { std::slice::from_raw_parts_mut(out_cluster_ids_ptr, n_items) };
        let mut clusters: Vec<Vec<Vec<u64>>> = Vec::new();

        for i in 0..n_items {
            let Ok(text) = std::str::from_utf8(&buf[offs[i]..offs[i + 1]]) else {
                return -1;
            };
            let toks = tokenize_lesson(text);
            if toks.is_empty() {
                out[i] = -1;
                continue;
            }
            let mut assigned = false;
            for (cid, cluster) in clusters.iter_mut().enumerate() {
                let mut sim_sum = 0.0;
                for c_toks in cluster.iter() {
                    let inter = sorted_intersection_len(&toks, c_toks);
                    let m = toks.len().min(c_toks.len());
                    sim_sum += (inter as f64) / (m as f64);
                }
                let avg = sim_sum / (cluster.len() as f64);
                if avg >= threshold {
                    cluster.push(toks.clone());
                    out[i] = cid as i32;
                    assigned = true;
                    break;
                }
            }
            if !assigned {
                out[i] = clusters.len() as i32;
                clusters.push(vec![toks]);
            }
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
    fn test_dedup_polarity_and_lesson_clusters() {
        let (buf, offs) = pack(&[
            "Fed cuts rates sharply today",
            "Fed cuts rates sharply",
            "Fed hikes rates sharply today",
        ]);
        let mut keep = [0u8; 3];
        assert_eq!(
            monika_dedup_titles_utf8(buf.as_ptr(), buf.len(), offs.as_ptr(), 3, 0.7, keep.as_mut_ptr(), 3),
            0
        );
        assert_eq!(keep, [1, 0, 1]);

        let (lbuf, loffs) = pack(&["", "avoid breakout chase london", "avoid breakout chase london session"]);
        let mut cids = [0i32; 3];
        assert_eq!(
            monika_cluster_lessons_utf8(lbuf.as_ptr(), lbuf.len(), loffs.as_ptr(), 3, 0.6, cids.as_mut_ptr(), 3),
            0
        );
        assert_eq!(cids, [-1, 0, 0]);

        // Cover empty/neutral/polarity branches, hyphen trimming, non-UTF8, bad offsets, n_items=0, overflow
        let (ebuf, eoffs) = pack(&[
            "",
            "Fed pauses rates today",
            "Oil holds steady price",
            "Dollar drops --weak-- today",
            "Dollar drops weak today",
            "a b",
        ]);
        let mut ekeep = [0u8; 6];
        assert_eq!(
            monika_dedup_titles_utf8(ebuf.as_ptr(), ebuf.len(), eoffs.as_ptr(), 6, 0.7, ekeep.as_mut_ptr(), 6),
            0
        );
        assert_eq!(monika_dedup_titles_utf8(core::ptr::null(), 0, eoffs.as_ptr(), 0, 0.7, ekeep.as_mut_ptr(), 0), 0);
        assert_eq!(monika_dedup_titles_utf8(core::ptr::null(), 1, eoffs.as_ptr(), 1, 0.7, ekeep.as_mut_ptr(), 0), -1);
        assert_eq!(
            monika_dedup_titles_utf8(ebuf.as_ptr(), ebuf.len(), [1usize, 2].as_ptr(), 1, 0.7, ekeep.as_mut_ptr(), 1),
            -1
        );
        assert_eq!(
            monika_dedup_titles_utf8(ebuf.as_ptr(), ebuf.len(), [0usize, 5, 2].as_ptr(), 2, 0.7, ekeep.as_mut_ptr(), 2),
            -1
        );
        assert_eq!(
            monika_dedup_titles_utf8(ebuf.as_ptr(), ebuf.len(), [0usize, ebuf.len() + 1, ebuf.len()].as_ptr(), 2, 0.7, ekeep.as_mut_ptr(), 2),
            -1
        );
        let (pbuf, poffs) = pack(&["Fed cuts and hikes rates", "Neutral quiet market"]);
        let mut pkeep = [0u8; 2];
        assert_eq!(
            monika_dedup_titles_utf8(pbuf.as_ptr(), pbuf.len(), poffs.as_ptr(), 2, 0.7, pkeep.as_mut_ptr(), 2),
            0
        );
        let bad_utf8 = [0xFFu8, 0xFE];
        assert_eq!(
            monika_dedup_titles_utf8(bad_utf8.as_ptr(), 2, [0usize, 2].as_ptr(), 1, 0.7, ekeep.as_mut_ptr(), 1),
            -1
        );
        let empty_buf: [u8; 0] = [];
        assert_eq!(
            monika_dedup_titles_utf8(empty_buf.as_ptr(), 0, [0usize, 0].as_ptr(), 1, 0.7, ekeep.as_mut_ptr(), 1),
            0
        );

        // Lesson cluster error & empty branches
        assert_eq!(monika_cluster_lessons_utf8(core::ptr::null(), 0, eoffs.as_ptr(), 0, 0.6, cids.as_mut_ptr(), 0), 0);
        assert_eq!(monika_cluster_lessons_utf8(core::ptr::null(), 1, eoffs.as_ptr(), 1, 0.6, cids.as_mut_ptr(), 0), -1);
        assert_eq!(
            monika_cluster_lessons_utf8(empty_buf.as_ptr(), 0, [0usize, 0].as_ptr(), 1, 0.6, cids.as_mut_ptr(), 1),
            0
        );
        assert_eq!(
            monika_cluster_lessons_utf8(lbuf.as_ptr(), lbuf.len(), [1usize, 2].as_ptr(), 1, 0.6, cids.as_mut_ptr(), 1),
            -1
        );
        assert_eq!(
            monika_cluster_lessons_utf8(bad_utf8.as_ptr(), 2, [0usize, 2].as_ptr(), 1, 0.6, cids.as_mut_ptr(), 1),
            -1
        );
        let (lbuf2, loffs2) = pack(&["a b the --alpha-- beta gamma", "alpha beta delta", "completely different lesson"]);
        assert_eq!(
            monika_cluster_lessons_utf8(lbuf2.as_ptr(), lbuf2.len(), loffs2.as_ptr(), 3, 0.4, cids.as_mut_ptr(), 3),
            0
        );
    }
}
