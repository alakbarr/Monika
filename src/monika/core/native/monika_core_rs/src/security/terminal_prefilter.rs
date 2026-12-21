use crate::error::ffi_guard_i32;
use crate::ffi_check::{contains_ascii_ci, valid_ptr_len};

/// Returns 0 if guaranteed free of ALL 35 HARDLINE_BLOCKLIST_PATTERNS, 1 if candidate, -1 on error.
#[no_mangle]
pub extern "C" fn monika_terminal_guard_needs_check_utf8(in_ptr: *const u8, in_len: usize) -> i32 {
    ffi_guard_i32(&mut || {
        if !valid_ptr_len(in_ptr, in_len) {
            return -1;
        }
        if in_len == 0 {
            return 0;
        }
        let s = unsafe { std::slice::from_raw_parts(in_ptr, in_len) };
        for &b in s {
            if matches!(b, b'|' | b'>' | b':' | b'`' | b'$' | b'^' | b'\n' | b'\r' | b'\t') {
                return 1;
            }
        }
        const SUBSTR_TOKENS: &[&[u8]] = &[
            b"remove-item", b"mkfs", b"format", b"shutdown", b"reboot", b"poweroff", b"halt",
            b"stop-computer", b"restart-computer", b"taskkill", b"stop-process", b"spps", b"sudo",
            b"get-content", b"python", b"node", b"ruby", b"perl", b"php", b"powershell", b"pwsh",
            b"bash", b"zsh", b".env", b".pem", b".key", b".ssh/id_", b"id_rsa", b"id_ed25519",
            b"vault.", b"settings.yaml", b"credentials", b"/etc/", b"169.254.", b"metadata.google",
            b"100.100.100.200", b"2852039166", b"/dev/", b"ncat", b"base64", b"openssl", b"invoke-",
            b"system.io.file", b"clear-content", b"set-content", b"add-content", b"out-file",
            b"shred", b"srm", b"wipe", b"alembic", b"os.environ", b"os.getenv", b"process.env",
            b"127.0.0.1", b"localhost", b"0.0.0.0", b"paper_trading", b"hooks", b"aiagent_ea",
            b"kill_switch", b"compress-archive", b"robocopy", b"xcopy", b"curl", b"wget",
            b"certutil", b"copy-item", b"move-item", b"select-string", b"findstr",
        ];
        for &tok in SUBSTR_TOKENS {
            if contains_ascii_ci(s, tok) {
                return 1;
            }
        }
        const WORD_TOKENS: &[&[u8]] = &[
            b"ri", b"rm", b"del", b"erase", b"rd", b"rmdir", b"dd", b"kill",
            b"cat", b"type", b"more", b"less", b"head", b"tail", b"gc",
            b"py", b"sh", b"nc", b"iex", b"irm", b"iwr", b"git",
            b"cp", b"mv", b"copy", b"move",
            b"tar", b"zip", b"scp", b"ftp", b"tee", b"rg", b"grep", b"open",
        ];
        let n = s.len();
        let mut i = 0;
        while i < n {
            if s[i].is_ascii_alphanumeric() || s[i] == b'_' {
                let start = i;
                while i < n && (s[i].is_ascii_alphanumeric() || s[i] == b'_') {
                    i += 1;
                }
                let wlen = i - start;
                if (2..=5).contains(&wlen) {
                    let mut lower = [0u8; 5];
                    for k in 0..wlen {
                        lower[k] = s[start + k].to_ascii_lowercase();
                    }
                    let slice = &lower[..wlen];
                    for &wt in WORD_TOKENS {
                        if slice == wt {
                            return 1;
                        }
                    }
                }
            } else {
                i += 1;
            }
        }
        0
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_terminal_guard_prefilter() {
        let safe = b"ls -la src/";
        assert_eq!(monika_terminal_guard_needs_check_utf8(safe.as_ptr(), safe.len()), 0);
        let tab = b"echo\thello";
        assert_eq!(monika_terminal_guard_needs_check_utf8(tab.as_ptr(), tab.len()), 1);
        let rm = b"rm -f foo";
        assert_eq!(monika_terminal_guard_needs_check_utf8(rm.as_ptr(), rm.len()), 1);
        let env = b"ls env:";
        assert_eq!(monika_terminal_guard_needs_check_utf8(env.as_ptr(), env.len()), 1);
        assert_eq!(monika_terminal_guard_needs_check_utf8(core::ptr::null(), 0), 0);
        assert_eq!(monika_terminal_guard_needs_check_utf8(core::ptr::null(), 2), -1);
        assert_eq!(monika_terminal_guard_needs_check_utf8(b"curl foo".as_ptr(), 8), 1);
        assert_eq!(monika_terminal_guard_needs_check_utf8(b"rm -f".as_ptr(), 5), 1);
        assert_eq!(monika_terminal_guard_needs_check_utf8(b"a_b_c_d".as_ptr(), 7), 0);
    }
}
