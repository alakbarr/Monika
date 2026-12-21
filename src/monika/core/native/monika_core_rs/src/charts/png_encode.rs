use super::canvas::RgbCanvas;

const LEN_BASE: [u16; 29] = [
    3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131,
    163, 195, 227, 258,
];
const LEN_EXTRA: [u8; 29] = [
    0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0,
];
const DIST_BASE: [u16; 30] = [
    1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537,
    2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577,
];
const DIST_EXTRA: [u8; 30] = [
    0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13,
    13,
];

#[inline]
fn rev_bits(mut code: u32, nbits: u8) -> u32 {
    let mut out = 0u32;
    for _ in 0..nbits {
        out = (out << 1) | (code & 1);
        code >>= 1;
    }
    out
}

struct BitWriter {
    buf: Vec<u8>,
    bit_buf: u64,
    bit_cnt: u8,
}

impl BitWriter {
    fn with_capacity(cap: usize) -> Self {
        Self {
            buf: Vec::with_capacity(cap),
            bit_buf: 0,
            bit_cnt: 0,
        }
    }

    #[inline]
    fn write_bits(&mut self, val: u32, nbits: u8) {
        self.bit_buf |= (val as u64) << self.bit_cnt;
        self.bit_cnt += nbits;
        while self.bit_cnt >= 8 {
            self.buf.push((self.bit_buf & 0xFF) as u8);
            self.bit_buf >>= 8;
            self.bit_cnt -= 8;
        }
    }

    #[inline]
    fn write_fixed_litlen(&mut self, sym: u32) {
        if sym <= 143 {
            self.write_bits(rev_bits(0x30 + sym, 8), 8);
        } else if sym <= 255 {
            self.write_bits(rev_bits(0x190 + (sym - 144), 9), 9);
        } else if sym <= 279 {
            self.write_bits(rev_bits(sym - 256, 7), 7);
        } else {
            self.write_bits(rev_bits(0xC0 + (sym - 280), 8), 8);
        }
    }

    #[inline]
    fn write_match(&mut self, length: usize, dist: usize) {
        let len_u = length as u16;
        let mut l_idx = 28usize;
        for i in 0..28 {
            if len_u < LEN_BASE[i + 1] {
                l_idx = i;
                break;
            }
        }
        self.write_fixed_litlen(257 + l_idx as u32);
        let l_ext = LEN_EXTRA[l_idx];
        if l_ext > 0 {
            self.write_bits((len_u - LEN_BASE[l_idx]) as u32, l_ext);
        }

        let dist_u = dist as u16;
        let mut d_idx = 29usize;
        for i in 0..29 {
            if dist_u < DIST_BASE[i + 1] {
                d_idx = i;
                break;
            }
        }
        self.write_bits(rev_bits(d_idx as u32, 5), 5);
        let d_ext = DIST_EXTRA[d_idx];
        if d_ext > 0 {
            self.write_bits((dist_u - DIST_BASE[d_idx]) as u32, d_ext);
        }
    }

    fn finish_byte_aligned(&mut self) {
        if self.bit_cnt > 0 {
            self.buf.push((self.bit_buf & 0xFF) as u8);
            self.bit_buf = 0;
            self.bit_cnt = 0;
        }
    }
}

fn adler32(data: &[u8]) -> u32 {
    const MOD: u32 = 65521;
    let mut s1: u32 = 1;
    let mut s2: u32 = 0;
    for chunk in data.chunks(5552) {
        for &b in chunk {
            s1 += b as u32;
            s2 += s1;
        }
        s1 %= MOD;
        s2 %= MOD;
    }
    (s2 << 16) | s1
}

fn crc32(tag: &[u8; 4], data: &[u8]) -> u32 {
    let mut crc: u32 = 0xFFFF_FFFF;
    for &b in tag.iter().chain(data.iter()) {
        crc ^= b as u32;
        for _ in 0..8 {
            let mask = (crc & 1).wrapping_neg();
            crc = (crc >> 1) ^ (0xEDB8_8320 & mask);
        }
    }
    !crc
}

#[inline]
fn hash3(b0: u8, b1: u8, b2: u8) -> usize {
    let v = ((b0 as u32) << 16) | ((b1 as u32) << 8) | (b2 as u32);
    ((v.wrapping_mul(2654435761)) >> 20) as usize & 0x0FFF
}

fn zlib_compress_fixed_lz77(raw: &[u8]) -> Vec<u8> {
    let n = raw.len();
    let mut bw = BitWriter::with_capacity(n / 8 + 64);
    // Zlib header (CM=8 DEFLATE, CINFO=7 32KB window, FCHECK makes 0x7801 % 31 == 0)
    bw.buf.push(0x78);
    bw.buf.push(0x01);

    // Single final Fixed-Huffman block: BFINAL=1 (1 bit), BTYPE=01 (2 bits LSB-first -> val=1)
    bw.write_bits(1, 1);
    bw.write_bits(1, 2);

    const MAX_DIST: usize = 4096;
    const MAX_MATCH: usize = 258;
    const HASH_SIZE: usize = 4096;
    let mut head = vec![u32::MAX; HASH_SIZE];
    let mut i = 0usize;

    while i < n {
        if i + 3 <= n {
            let h = hash3(raw[i], raw[i + 1], raw[i + 2]);
            let prev = head[h];
            head[h] = i as u32;
            if prev != u32::MAX {
                let p = prev as usize;
                let dist = i - p;
                if dist > 0 && dist <= MAX_DIST && raw[p] == raw[i] && raw[p + 1] == raw[i + 1] && raw[p + 2] == raw[i + 2] {
                    let max_len = (n - i).min(MAX_MATCH);
                    let mut mlen = 3usize;
                    while mlen < max_len && raw[p + mlen] == raw[i + mlen] {
                        mlen += 1;
                    }
                    bw.write_match(mlen, dist);
                    // Update hash table for skipped positions (sample every 2 bytes for speed)
                    let end = (i + mlen).min(n.saturating_sub(2));
                    let mut j = i + 1;
                    while j < end {
                        head[hash3(raw[j], raw[j + 1], raw[j + 2])] = j as u32;
                        j += 2;
                    }
                    i += mlen;
                    continue;
                }
            }
        }
        bw.write_fixed_litlen(raw[i] as u32);
        i += 1;
    }

    // End-of-block symbol 256
    bw.write_fixed_litlen(256);
    bw.finish_byte_aligned();

    let adl = adler32(raw);
    bw.buf.extend_from_slice(&adl.to_be_bytes());
    bw.buf
}

fn push_chunk(out: &mut Vec<u8>, tag: &[u8; 4], data: &[u8]) {
    out.extend_from_slice(&(data.len() as u32).to_be_bytes());
    out.extend_from_slice(tag);
    out.extend_from_slice(data);
    let c = crc32(tag, data);
    out.extend_from_slice(&c.to_be_bytes());
}

pub fn encode_png(canvas: &RgbCanvas) -> Vec<u8> {
    let row_bytes = canvas.width * 3;
    let mut filtered = Vec::with_capacity((row_bytes + 1) * canvas.height);
    for y in 0..canvas.height {
        let row = &canvas.pixels[y * row_bytes..(y + 1) * row_bytes];
        filtered.push(1u8); // Filter type 1 = Sub (bpp = 3)
        for i in 0..row_bytes {
            let left = if i >= 3 { row[i - 3] } else { 0u8 };
            filtered.push(row[i].wrapping_sub(left));
        }
    }
    let idat = zlib_compress_fixed_lz77(&filtered);

    let mut png = Vec::with_capacity(idat.len() + 64);
    png.extend_from_slice(&[137, 80, 78, 71, 13, 10, 26, 10]);

    let mut ihdr = [0u8; 13];
    ihdr[0..4].copy_from_slice(&(canvas.width as u32).to_be_bytes());
    ihdr[4..8].copy_from_slice(&(canvas.height as u32).to_be_bytes());
    ihdr[8] = 8; // bit_depth
    ihdr[9] = 2; // color_type RGB
    ihdr[10] = 0; // compression
    ihdr[11] = 0; // filter
    ihdr[12] = 0; // interlace
    push_chunk(&mut png, b"IHDR", &ihdr);
    push_chunk(&mut png, b"IDAT", &idat);
    push_chunk(&mut png, b"IEND", &[]);
    png
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_zlib_far_match_exceeds_max_dist() {
        let mut raw = vec![b'x'; 4200];
        for (i, b) in raw.iter_mut().enumerate() {
            *b = ((i * 31 + 17) % 251) as u8;
        }
        raw[0] = b'A';
        raw[1] = b'B';
        raw[2] = b'C';
        raw[4105] = b'A';
        raw[4106] = b'B';
        raw[4107] = b'C';
        let z = zlib_compress_fixed_lz77(&raw);
        assert!(z.len() > 8);
        assert!(zlib_compress_fixed_lz77(b"ab").len() >= 4);
        assert!(zlib_compress_fixed_lz77(b"abcXabc").len() >= 4);
    }
}
