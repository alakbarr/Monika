//! Zero-dependency UTF-8 HTML stripper and entity decoder for RSS feeds.

use crate::error::{ffi_guard, MonikaError, Result};

const MAX_ENTITY_BYTES: usize = 12;

#[inline]
fn is_html_tag_starter(b: u8) -> bool {
    b.is_ascii_alphabetic() || matches!(b, b'/' | b'!' | b'?')
}

#[inline]
fn eq_ignore_ascii_tag(bytes: &[u8], idx: usize, name: &[u8]) -> bool {
    let end = idx + name.len();
    if end > bytes.len() || !bytes[idx..end].eq_ignore_ascii_case(name) {
        return false;
    }
    end == bytes.len()
        || bytes[end].is_ascii_whitespace()
        || matches!(bytes[end], b'>' | b'/')
}

fn find_subslice(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.is_empty() || haystack.len() < needle.len() {
        return None;
    }
    haystack.windows(needle.len()).position(|w| w == needle)
}

fn find_closing_block_end(bytes: &[u8], start: usize, tag_name: &[u8]) -> usize {
    let mut i = start;
    while i + 2 + tag_name.len() <= bytes.len() {
        if bytes[i] == b'<' && bytes[i + 1] == b'/' && eq_ignore_ascii_tag(bytes, i + 2, tag_name) {
            if let Some(rel_gt) = bytes[i + 2 + tag_name.len()..].iter().position(|&b| b == b'>') {
                return i + 2 + tag_name.len() + rel_gt + 1;
            }
            return bytes.len();
        }
        i += 1;
    }
    bytes.len()
}

fn decode_entity(ent: &str) -> Option<char> {
    if let Some(hex) = ent.strip_prefix("#x").or_else(|| ent.strip_prefix("#X")) {
        if hex.is_empty() {
            return None;
        }
        let code = u32::from_str_radix(hex, 16).ok()?;
        return if code > 0 { char::from_u32(code) } else { None };
    }
    if let Some(dec) = ent.strip_prefix('#') {
        if dec.is_empty() {
            return None;
        }
        let code = dec.parse::<u32>().ok()?;
        return if code > 0 { char::from_u32(code) } else { None };
    }
    match ent {
        "amp" => Some('&'),
        "lt" => Some('<'),
        "gt" => Some('>'),
        "quot" => Some('"'),
        "apos" => Some('\''),
        "nbsp" => Some(' '),
        "mdash" => Some('\u{2014}'),
        "ndash" => Some('\u{2013}'),
        "rsquo" => Some('\u{2019}'),
        "lsquo" => Some('\u{2018}'),
        "rdquo" => Some('\u{201D}'),
        "ldquo" => Some('\u{201C}'),
        "hellip" => Some('\u{2026}'),
        "bull" => Some('\u{2022}'),
        "euro" => Some('\u{20AC}'),
        "pound" => Some('\u{00A3}'),
        "yen" => Some('\u{00A5}'),
        "copy" => Some('\u{00A9}'),
        "reg" => Some('\u{00AE}'),
        "trade" => Some('\u{2122}'),
        "deg" => Some('\u{00B0}'),
        "times" => Some('\u{00D7}'),
        "divide" => Some('\u{00F7}'),
        _ => None,
    }
}

/// Strip HTML tags, scripts/styles, and comments, decode common entities,
/// collapse whitespace to single ASCII spaces, and cap at `max_chars` Unicode scalar values.
pub fn strip_html_utf8(input: &[u8], max_chars: usize) -> Result<String> {
    let text = std::str::from_utf8(input).map_err(|_| MonikaError::InvalidLength)?;
    if text.is_empty() || max_chars == 0 {
        return Ok(String::new());
    }

    let bytes = text.as_bytes();
    let len = bytes.len();
    let mut out = String::with_capacity(len.min(max_chars.saturating_mul(4)));
    let mut char_count: usize = 0;
    let mut started = false;
    let mut pending_space = false;
    let mut i: usize = 0;

    let emit_char = |ch: char,
                     out: &mut String,
                     char_count: &mut usize,
                     started: &mut bool,
                     pending_space: &mut bool|
     -> bool {
        if ch.is_whitespace() {
            if *started {
                *pending_space = true;
            }
            return true;
        }
        if *pending_space {
            if *char_count + 1 >= max_chars {
                return false;
            }
            out.push(' ');
            *char_count += 1;
            *pending_space = false;
        }
        out.push(ch);
        *char_count += 1;
        *started = true;
        *char_count < max_chars
    };

    while i < len {
        if bytes[i] == b'<' {
            if bytes[i..].starts_with(b"<!--") {
                if started {
                    pending_space = true;
                }
                i = match find_subslice(&bytes[i + 4..], b"-->") {
                    Some(rel) => i + 4 + rel + 3,
                    None => len,
                };
                continue;
            }
            if i + 1 < len && is_html_tag_starter(bytes[i + 1]) {
                if eq_ignore_ascii_tag(bytes, i + 1, b"script") {
                    if started {
                        pending_space = true;
                    }
                    let body_start = match bytes[i + 1..].iter().position(|&b| b == b'>') {
                        Some(rel) => i + 1 + rel + 1,
                        None => len,
                    };
                    i = find_closing_block_end(bytes, body_start, b"script");
                    continue;
                }
                if eq_ignore_ascii_tag(bytes, i + 1, b"style") {
                    if started {
                        pending_space = true;
                    }
                    let body_start = match bytes[i + 1..].iter().position(|&b| b == b'>') {
                        Some(rel) => i + 1 + rel + 1,
                        None => len,
                    };
                    i = find_closing_block_end(bytes, body_start, b"style");
                    continue;
                }
                if let Some(rel_gt) = bytes[i + 1..].iter().position(|&b| b == b'>') {
                    if started {
                        pending_space = true;
                    }
                    i = i + 1 + rel_gt + 1;
                    continue;
                }
            }
        }

        if bytes[i] == b'&' {
            let search_end = len.min(i + 1 + MAX_ENTITY_BYTES);
            let mut semi_pos = None;
            let mut j = i + 1;
            while j < search_end {
                let b = bytes[j];
                if b == b';' {
                    semi_pos = Some(j);
                    break;
                }
                if b.is_ascii_whitespace() || b == b'&' || b == b'<' {
                    break;
                }
                j += 1;
            }
            if let Some(semi) = semi_pos {
                if let Some(decoded) = decode_entity(&text[i + 1..semi]) {
                    i = semi + 1;
                    if !emit_char(decoded, &mut out, &mut char_count, &mut started, &mut pending_space) {
                        break;
                    }
                    continue;
                }
            }
        }

        for ch in text[i..].chars().take(1) {
            i += ch.len_utf8();
            if !emit_char(ch, &mut out, &mut char_count, &mut started, &mut pending_space) {
                i = len;
            }
        }
    }

    Ok(out)
}

/// C-ABI wrapper around [`strip_html_utf8`].
///
/// Returns `0` on success (`*out_written` set to UTF-8 byte count), `-2` if `out_cap`
/// is smaller than the required bytes (`*out_written` set to required byte count),
/// and `-1` on null pointers, overlapping invalid state, or invalid UTF-8 input.
#[no_mangle]
pub extern "C" fn monika_strip_html_utf8(
    in_ptr: *const u8,
    in_len: usize,
    max_chars: usize,
    out_ptr: *mut u8,
    out_cap: usize,
    out_written: *mut usize,
) -> i32 {
    if out_written.is_null() {
        return -1;
    }
    if in_len > 0 && in_ptr.is_null() {
        return -1;
    }
    if out_cap > 0 && out_ptr.is_null() {
        return -1;
    }
    ffi_guard(-1, || {
        // SAFETY: Both pointers are checked non-null for non-zero byte lengths above.
        let in_slice = if in_len == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(in_ptr, in_len) }
        };
        let stripped = match strip_html_utf8(in_slice, max_chars) {
            Ok(s) => s,
            Err(_) => return -1,
        };
        let bytes = stripped.as_bytes();
        let needed = bytes.len();
        // SAFETY: `out_written` was checked non-null before entering `ffi_guard`.
        unsafe {
            *out_written = needed;
        }
        if needed > out_cap {
            return -2;
        }
        if needed > 0 {
            // SAFETY: `needed <= out_cap` implies `out_cap > 0`, and `out_ptr` is non-null.
            unsafe {
                std::ptr::copy_nonoverlapping(bytes.as_ptr(), out_ptr, needed);
            }
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_strip_html_basic_tags_and_whitespace() {
        let html = b"<p>Hello   <b>world</b>!</p>\n\t<div>  Second&nbsp;line </div>";
        assert_eq!(strip_html_utf8(html, 1000).unwrap(), "Hello world ! Second line");
    }

    #[test]
    fn test_strip_html_scripts_styles_comments() {
        let html = b"Lead<!-- hidden comment --><script type=\"text/javascript\">var x = 'secret';</script>Mid<STYLE>body{display:none}</STYLE>Tail";
        assert_eq!(strip_html_utf8(html, 1000).unwrap(), "Lead Mid Tail");
    }

    #[test]
    fn test_strip_html_unclosed_blocks_and_literal_lt() {
        assert_eq!(strip_html_utf8(b"EURUSD < 1.10 today", 1000).unwrap(), "EURUSD < 1.10 today");
        assert_eq!(strip_html_utf8(b"Alpha <script>alert(1)", 1000).unwrap(), "Alpha");
        assert_eq!(strip_html_utf8(b"Alpha <style>p{color:red}", 1000).unwrap(), "Alpha");
        assert_eq!(strip_html_utf8(b"Alpha<!-- unclosed", 1000).unwrap(), "Alpha");
        assert_eq!(strip_html_utf8(b"Alpha <unclosed", 1000).unwrap(), "Alpha <unclosed");
        assert_eq!(
            strip_html_utf8(b"A<script>x</script extra", 1000).unwrap(),
            "A"
        );
        assert_eq!(
            strip_html_utf8(b"A<script", 1000).unwrap(),
            "A"
        );
        assert_eq!(
            strip_html_utf8(b"A<style", 1000).unwrap(),
            "A"
        );
    }

    #[test]
    fn test_strip_html_entities_and_unicode() {
        let html = b"Fed &amp; ECB: &lt;rate&gt; &quot;hold&quot; &apos;now&apos; &#39;ok&#39; &mdash;&ndash; &rsquo;&lsquo;&rdquo;&ldquo;&hellip;&bull;&euro;&pound;&yen;&copy;&reg;&trade;&deg;&times;&divide; &#x1F600; &unknown; &bad ; &no_semi";
        let got = strip_html_utf8(html, 1000).unwrap();
        assert!(got.contains("Fed & ECB: <rate> \"hold\" 'now' 'ok'"));
        assert!(got.contains("\u{2014}\u{2013}"));
        assert!(got.contains("\u{20AC}\u{00A3}\u{00A5}\u{00A9}\u{00AE}\u{2122}\u{00B0}\u{00D7}\u{00F7}"));
        assert!(got.contains('\u{1F600}'));
        assert!(got.contains("&unknown;"));
        assert!(got.contains("&bad ;"));
        assert!(got.contains("&no_semi"));
        assert_eq!(strip_html_utf8(b"&#0; &#x0; &#; &#x; &#bad; &#99999999;", 1000).unwrap(), "&#0; &#x0; &#; &#x; &#bad; &#99999999;");
        assert_eq!(strip_html_utf8(b"&#X41; &#66;", 1000).unwrap(), "A B");
    }

    #[test]
    fn test_strip_html_truncation_and_errors() {
        assert_eq!(strip_html_utf8(b"", 100).unwrap(), "");
        assert_eq!(strip_html_utf8(b"<p>abc</p>", 0).unwrap(), "");
        assert_eq!(strip_html_utf8(b"a b", 2).unwrap(), "a");
        assert_eq!(strip_html_utf8(b"a b", 3).unwrap(), "a b");
        assert_eq!(strip_html_utf8(b"hello world", 5).unwrap(), "hello");
        assert_eq!(strip_html_utf8(b"   <b> </b>  ", 10).unwrap(), "");
        assert_eq!(strip_html_utf8(b"a<br/>b <p>c</p><div>d</div>", 100).unwrap(), "a b c d");
        assert_eq!(strip_html_utf8(b"a &amp; b", 3).unwrap(), "a &");
        assert_eq!(strip_html_utf8("a <p>b</p>".as_bytes(), 1).unwrap(), "a");
        assert_eq!(strip_html_utf8(b"a<br>b<p>c</p><p>d</p>", 2).unwrap(), "a");
        assert_eq!(strip_html_utf8(b"<p>a</p><div>b</div><br/>c", 1).unwrap(), "a");
        assert_eq!(strip_html_utf8(b"a\n\nb   c\td", 10).unwrap(), "a b c d");
        assert_eq!(strip_html_utf8(b"a <script>x</script> b", 20).unwrap(), "a b");
        assert_eq!(strip_html_utf8(b"a&amp;b&nbsp;&lt;c&gt;", 2).unwrap(), "a&");
        assert_eq!(find_subslice(b"abc", b""), None);
        assert_eq!(strip_html_utf8("€£¥".as_bytes(), 2).unwrap(), "€£");
        assert_eq!(strip_html_utf8(b"a<!--c-->b<script>x</script>c<style>y</style>d", 100).unwrap(), "a b c d");
        assert_eq!(strip_html_utf8(b"<!--c--><script>x</script><style>y</style>ok", 100).unwrap(), "ok");
        assert_eq!(strip_html_utf8(b"<a/>x", 100).unwrap(), "x");
        assert_eq!(strip_html_utf8(b"<script/>ok", 100).unwrap(), "");
        assert_eq!(strip_html_utf8(b"<scriptx>ok</scriptx>", 100).unwrap(), "ok");
        assert_eq!(strip_html_utf8(b"&#xZZ;", 100).unwrap(), "&#xZZ;");
        assert_eq!(strip_html_utf8(b"a <b>b</b>", 2).unwrap(), "a");
        assert_eq!(strip_html_utf8(b"a <p>b</p>", 2).unwrap(), "a");
        assert_eq!(strip_html_utf8(b"a<p>b</p>", 2).unwrap(), "a");
        assert_eq!(strip_html_utf8(b"a<script>x</script>", 1).unwrap(), "a");
        assert_eq!(strip_html_utf8(b"a<style>x</style>", 1).unwrap(), "a");
        assert_eq!(strip_html_utf8(b"&#x41;", 10).unwrap(), "A");
        assert!(strip_html_utf8(&[0xFF, 0xFE], 10).is_err());
    }

    #[test]
    fn test_ffi_strip_html_utf8_paths() {
        let mut written: usize = 999;
        let mut out = [0u8; 64];

        // Null guards
        assert_eq!(monika_strip_html_utf8(b"a".as_ptr(), 1, 10, out.as_mut_ptr(), 64, std::ptr::null_mut()), -1);
        assert_eq!(monika_strip_html_utf8(std::ptr::null(), 1, 10, out.as_mut_ptr(), 64, &mut written), -1);
        assert_eq!(monika_strip_html_utf8(b"a".as_ptr(), 1, 10, std::ptr::null_mut(), 64, &mut written), -1);

        // Invalid UTF-8
        let bad = [0xFFu8, 0x80u8];
        assert_eq!(monika_strip_html_utf8(bad.as_ptr(), bad.len(), 10, out.as_mut_ptr(), 64, &mut written), -1);

        // Empty input succeeds cleanly
        assert_eq!(monika_strip_html_utf8(std::ptr::null(), 0, 10, std::ptr::null_mut(), 0, &mut written), 0);
        assert_eq!(written, 0);

        // Buffer too small -> -2 with required byte size
        let html = b"<p>Hello world</p>";
        let mut small = [0u8; 4];
        assert_eq!(monika_strip_html_utf8(html.as_ptr(), html.len(), 100, small.as_mut_ptr(), small.len(), &mut written), -2);
        assert_eq!(written, 11);

        // Sufficient buffer -> 0
        assert_eq!(monika_strip_html_utf8(html.as_ptr(), html.len(), 100, out.as_mut_ptr(), out.len(), &mut written), 0);
        assert_eq!(written, 11);
        assert_eq!(&out[..written], b"Hello world");
    }
}
