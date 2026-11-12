use crate::error::{MonikaError, Result};
use std::slice;

/// C-compatible 48-byte Candle representation (identical layout to NumPy CANDLE_DTYPE).
#[repr(C)]
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Candle {
    pub timestamp: i64,
    pub open: f64,
    pub high: f64,
    pub low: f64,
    pub close: f64,
    pub volume: f64,
}

/// Fixed-capacity, contiguous in-memory circular ring buffer for OHLCV bars.
#[derive(Debug, Clone)]
pub struct NativeCandleRingBuffer {
    capacity: usize,
    buffer: Vec<Candle>,
    size: usize,
    write_idx: usize,
}

impl NativeCandleRingBuffer {
    /// Creates a new NativeCandleRingBuffer with specified capacity (>= 2).
    pub fn new(capacity: usize) -> Result<Self> {
        if capacity < 2 {
            return Err(MonikaError::InvalidLength);
        }
        Ok(Self {
            capacity,
            buffer: vec![Candle::default(); capacity],
            size: 0,
            write_idx: 0,
        })
    }

    #[inline]
    pub fn len(&self) -> usize {
        self.size
    }

    #[inline]
    pub fn is_empty(&self) -> bool {
        self.size == 0
    }

    #[inline]
    pub fn capacity(&self) -> usize {
        self.capacity
    }

    pub fn clear(&mut self) {
        self.size = 0;
        self.write_idx = 0;
        for c in &mut self.buffer {
            *c = Candle::default();
        }
    }

    pub fn latest_timestamp(&self) -> Option<i64> {
        if self.size == 0 {
            return None;
        }
        let last_idx = (self.write_idx + self.capacity - 1) % self.capacity;
        Some(self.buffer[last_idx].timestamp)
    }

    /// Appends a new candle or updates the latest candle in-place if timestamps match.
    pub fn append_or_update(
        &mut self,
        timestamp: i64,
        open: f64,
        high: f64,
        low: f64,
        close: f64,
        volume: f64,
    ) {
        if self.size > 0 {
            let last_idx = (self.write_idx + self.capacity - 1) % self.capacity;
            if self.buffer[last_idx].timestamp == timestamp {
                // In-place update of current forming bar
                self.buffer[last_idx].high = self.buffer[last_idx].high.max(high);
                self.buffer[last_idx].low = self.buffer[last_idx].low.min(low);
                self.buffer[last_idx].close = close;
                self.buffer[last_idx].volume = volume;
                return;
            }
        }

        self.buffer[self.write_idx] = Candle {
            timestamp,
            open,
            high,
            low,
            close,
            volume,
        };
        self.write_idx = (self.write_idx + 1) % self.capacity;
        if self.size < self.capacity {
            self.size += 1;
        }
    }

    /// Retrieves latest candles ordered chronologically (oldest to newest).
    pub fn get_latest(&self, count: usize) -> Vec<Candle> {
        let actual = count.min(self.size);
        if actual == 0 {
            return Vec::new();
        }

        let mut out = vec![Candle::default(); actual];
        self.copy_latest_candles(actual, out.as_mut_ptr(), actual);
        out
    }

    /// Copies chronological candles into raw pointer destination buffer.
    pub fn copy_latest_candles(&self, count: usize, out_ptr: *mut Candle, max_out: usize) -> usize {
        let actual = count.min(self.size).min(max_out);
        if actual == 0 || out_ptr.is_null() {
            return 0;
        }

        let out = unsafe { slice::from_raw_parts_mut(out_ptr, actual) };

        if self.size < self.capacity {
            let start = self.write_idx - actual;
            out.copy_from_slice(&self.buffer[start..self.write_idx]);
        } else {
            let start = (self.write_idx + self.capacity - actual) % self.capacity;
            if start + actual <= self.capacity {
                out.copy_from_slice(&self.buffer[start..start + actual]);
            } else {
                let part1_len = self.capacity - start;
                let part2_len = actual - part1_len;
                out[..part1_len].copy_from_slice(&self.buffer[start..]);
                out[part1_len..actual].copy_from_slice(&self.buffer[..part2_len]);
            }
        }

        actual
    }

    /// Copies chronological OHLCV columns into individual contiguous slices.
    #[allow(clippy::too_many_arguments)]
    pub fn copy_latest_arrays(
        &self,
        count: usize,
        out_timestamps: *mut i64,
        out_opens: *mut f64,
        out_highs: *mut f64,
        out_lows: *mut f64,
        out_closes: *mut f64,
        out_volumes: *mut f64,
        max_out: usize,
    ) -> usize {
        let actual = count.min(self.size).min(max_out);
        if actual == 0 {
            return 0;
        }

        // Temporary scratch buffer for linear candles
        let mut temp = vec![Candle::default(); actual];
        self.copy_latest_candles(actual, temp.as_mut_ptr(), actual);

        unsafe {
            if !out_timestamps.is_null() {
                let s = slice::from_raw_parts_mut(out_timestamps, actual);
                for (i, c) in temp.iter().enumerate() {
                    s[i] = c.timestamp;
                }
            }
            if !out_opens.is_null() {
                let s = slice::from_raw_parts_mut(out_opens, actual);
                for (i, c) in temp.iter().enumerate() {
                    s[i] = c.open;
                }
            }
            if !out_highs.is_null() {
                let s = slice::from_raw_parts_mut(out_highs, actual);
                for (i, c) in temp.iter().enumerate() {
                    s[i] = c.high;
                }
            }
            if !out_lows.is_null() {
                let s = slice::from_raw_parts_mut(out_lows, actual);
                for (i, c) in temp.iter().enumerate() {
                    s[i] = c.low;
                }
            }
            if !out_closes.is_null() {
                let s = slice::from_raw_parts_mut(out_closes, actual);
                for (i, c) in temp.iter().enumerate() {
                    s[i] = c.close;
                }
            }
            if !out_volumes.is_null() {
                let s = slice::from_raw_parts_mut(out_volumes, actual);
                for (i, c) in temp.iter().enumerate() {
                    s[i] = c.volume;
                }
            }
        }

        actual
    }
}

// ---------------------------------------------------------------------------
// Tier 2: Zero-Cost C-ABI Extern "C" Wrappers
// ---------------------------------------------------------------------------

#[no_mangle]
pub extern "C" fn monika_ring_buffer_create(capacity: usize) -> *mut NativeCandleRingBuffer {
    if capacity < 2 {
        return std::ptr::null_mut();
    }
    match NativeCandleRingBuffer::new(capacity) {
        Ok(buf) => Box::into_raw(Box::new(buf)),
        Err(_) => std::ptr::null_mut(),
    }
}

#[no_mangle]
pub extern "C" fn monika_ring_buffer_free(ptr: *mut NativeCandleRingBuffer) {
    if !ptr.is_null() {
        unsafe { drop(Box::from_raw(ptr)); }
    }
}

#[no_mangle]
pub extern "C" fn monika_ring_buffer_clear(ptr: *mut NativeCandleRingBuffer) -> i32 {
    if ptr.is_null() {
        return -1;
    }
    let buf = unsafe { &mut *ptr };
    buf.clear();
    0
}

#[no_mangle]
pub extern "C" fn monika_ring_buffer_size(ptr: *const NativeCandleRingBuffer) -> usize {
    if ptr.is_null() {
        return 0;
    }
    let buf = unsafe { &*ptr };
    buf.len()
}

#[no_mangle]
pub extern "C" fn monika_ring_buffer_latest_timestamp(
    ptr: *const NativeCandleRingBuffer,
    out_ts: *mut i64,
) -> i32 {
    if ptr.is_null() || out_ts.is_null() {
        return -1;
    }
    let buf = unsafe { &*ptr };
    match buf.latest_timestamp() {
        Some(ts) => {
            unsafe { *out_ts = ts; }
            0
        }
        None => -1,
    }
}

#[no_mangle]
pub extern "C" fn monika_ring_buffer_append_or_update(
    ptr: *mut NativeCandleRingBuffer,
    timestamp: i64,
    open: f64,
    high: f64,
    low: f64,
    close: f64,
    volume: f64,
) -> i32 {
    if ptr.is_null() {
        return -1;
    }
    let buf = unsafe { &mut *ptr };
    buf.append_or_update(timestamp, open, high, low, close, volume);
    0
}

#[no_mangle]
pub extern "C" fn monika_ring_buffer_get_latest_candles(
    ptr: *const NativeCandleRingBuffer,
    count: usize,
    out_candles_ptr: *mut Candle,
    max_out: usize,
) -> usize {
    if ptr.is_null() || out_candles_ptr.is_null() || max_out == 0 {
        return 0;
    }
    let buf = unsafe { &*ptr };
    buf.copy_latest_candles(count, out_candles_ptr, max_out)
}

#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub extern "C" fn monika_ring_buffer_get_latest_arrays(
    ptr: *const NativeCandleRingBuffer,
    count: usize,
    out_timestamps: *mut i64,
    out_opens: *mut f64,
    out_highs: *mut f64,
    out_lows: *mut f64,
    out_closes: *mut f64,
    out_volumes: *mut f64,
    max_out: usize,
) -> usize {
    if ptr.is_null() || max_out == 0 {
        return 0;
    }
    let buf = unsafe { &*ptr };
    buf.copy_latest_arrays(
        count,
        out_timestamps,
        out_opens,
        out_highs,
        out_lows,
        out_closes,
        out_volumes,
        max_out,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_ring_buffer_lifecycle() {
        let mut buf = NativeCandleRingBuffer::new(5).unwrap();
        assert_eq!(buf.len(), 0);
        assert!(buf.is_empty());
        assert_eq!(buf.latest_timestamp(), None);

        // Append 3 candles
        buf.append_or_update(1000, 10.0, 12.0, 9.0, 11.0, 100.0);
        buf.append_or_update(1060, 11.0, 13.0, 10.5, 12.5, 150.0);
        buf.append_or_update(1120, 12.5, 14.0, 12.0, 13.0, 200.0);

        assert_eq!(buf.len(), 3);
        assert_eq!(buf.latest_timestamp(), Some(1120));

        let latest = buf.get_latest(2);
        assert_eq!(latest.len(), 2);
        assert_eq!(latest[0].timestamp, 1060);
        assert_eq!(latest[1].timestamp, 1120);
    }

    #[test]
    fn test_ring_buffer_in_place_update() {
        let mut buf = NativeCandleRingBuffer::new(5).unwrap();
        buf.append_or_update(1000, 10.0, 11.0, 9.5, 10.5, 50.0);
        assert_eq!(buf.len(), 1);

        // Update same bar with higher high, lower low, new close & volume
        buf.append_or_update(1000, 10.0, 12.5, 9.0, 12.0, 80.0);
        assert_eq!(buf.len(), 1);

        let latest = buf.get_latest(1);
        assert_eq!(latest[0].high, 12.5);
        assert_eq!(latest[0].low, 9.0);
        assert_eq!(latest[0].close, 12.0);
        assert_eq!(latest[0].volume, 80.0);
    }

    #[test]
    fn test_ring_buffer_circular_wrap() {
        let mut buf = NativeCandleRingBuffer::new(3).unwrap();
        for i in 0..6 {
            buf.append_or_update(1000 + i * 60, 10.0 + i as f64, 15.0, 5.0, 11.0, 10.0);
        }

        assert_eq!(buf.len(), 3);
        let latest = buf.get_latest(3);
        assert_eq!(latest[0].timestamp, 1180);
        assert_eq!(latest[1].timestamp, 1240);
        assert_eq!(latest[2].timestamp, 1300);
    }

    #[test]
    fn test_c_abi_pointers() {
        let ptr = monika_ring_buffer_create(5);
        assert!(!ptr.is_null());

        monika_ring_buffer_append_or_update(ptr, 1000, 1.0, 2.0, 0.5, 1.5, 10.0);
        monika_ring_buffer_append_or_update(ptr, 1060, 1.5, 2.5, 1.0, 2.0, 20.0);

        assert_eq!(monika_ring_buffer_size(ptr), 2);

        let mut out_ts = [0i64; 2];
        let mut out_c = [0.0f64; 2];
        let read = monika_ring_buffer_get_latest_arrays(
            ptr,
            2,
            out_ts.as_mut_ptr(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            out_c.as_mut_ptr(),
            std::ptr::null_mut(),
            2,
        );
        assert_eq!(read, 2);
        assert_eq!(out_ts[0], 1000);
        assert_eq!(out_ts[1], 1060);
        assert_eq!(out_c[0], 1.5);
        assert_eq!(out_c[1], 2.0);

        monika_ring_buffer_free(ptr);
    }
}
