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
        let Some(bytes) = capacity.checked_mul(std::mem::size_of::<Candle>()) else {
            return Err(MonikaError::InvalidLength);
        };
        if capacity < 2 || bytes > isize::MAX as usize {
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
    ) -> Result<()> {
        if !open.is_finite()
            || !high.is_finite()
            || !low.is_finite()
            || !close.is_finite()
            || !volume.is_finite()
            || open <= 0.0
            || high <= 0.0
            || low <= 0.0
            || close <= 0.0
            || volume < 0.0
            || high < low
        {
            return Err(MonikaError::MathError("Invalid non-finite or negative OHLCV candle".into()));
        }
        if self.size > 0 {
            let last_idx = (self.write_idx + self.capacity - 1) % self.capacity;
            if self.buffer[last_idx].timestamp == timestamp {
                // In-place update of current forming bar
                self.buffer[last_idx].high = self.buffer[last_idx].high.max(high);
                self.buffer[last_idx].low = self.buffer[last_idx].low.min(low);
                self.buffer[last_idx].close = close;
                self.buffer[last_idx].volume = volume;
                return Ok(());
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
        Ok(())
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
    crate::error::ffi_guard(std::ptr::null_mut(), || {
        if capacity < 2 {
            return std::ptr::null_mut();
        }
        match NativeCandleRingBuffer::new(capacity) {
            Ok(buf) => Box::into_raw(Box::new(buf)),
            Err(_) => std::ptr::null_mut(),
        }
    })
}

#[no_mangle]
pub extern "C" fn monika_ring_buffer_free(ptr: *mut NativeCandleRingBuffer) {
    crate::error::ffi_guard((), || {
        if !ptr.is_null() {
            unsafe {
                drop(Box::from_raw(ptr));
            }
        }
    });
}

#[no_mangle]
pub extern "C" fn monika_ring_buffer_clear(ptr: *mut NativeCandleRingBuffer) -> i32 {
    crate::error::ffi_guard(-1, || {
        if ptr.is_null() {
            return -1;
        }
        let buf = unsafe { &mut *ptr };
        buf.clear();
        0
    })
}

#[no_mangle]
pub extern "C" fn monika_ring_buffer_size(ptr: *const NativeCandleRingBuffer) -> usize {
    crate::error::ffi_guard(0, || {
        if ptr.is_null() {
            return 0;
        }
        let buf = unsafe { &*ptr };
        buf.len()
    })
}

#[no_mangle]
pub extern "C" fn monika_ring_buffer_latest_timestamp(
    ptr: *const NativeCandleRingBuffer,
    out_ts: *mut i64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if ptr.is_null() || out_ts.is_null() {
            return -1;
        }
        let buf = unsafe { &*ptr };
        match buf.latest_timestamp() {
            Some(ts) => {
                unsafe {
                    *out_ts = ts;
                }
                0
            }
            None => -1,
        }
    })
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
    crate::error::ffi_guard(-1, || {
        if ptr.is_null() {
            return -1;
        }
        let buf = unsafe { &mut *ptr };
        match buf.append_or_update(timestamp, open, high, low, close, volume) {
            Ok(()) => 0,
            Err(_) => -1,
        }
    })
}

#[no_mangle]
pub extern "C" fn monika_ring_buffer_get_latest_candles(
    ptr: *const NativeCandleRingBuffer,
    count: usize,
    out_candles_ptr: *mut Candle,
    max_out: usize,
) -> usize {
    crate::error::ffi_guard(0, || {
        if ptr.is_null() || out_candles_ptr.is_null() || max_out == 0 {
            return 0;
        }
        let buf = unsafe { &*ptr };
        buf.copy_latest_candles(count, out_candles_ptr, max_out)
    })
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
    crate::error::ffi_guard(0, || {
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
    })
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
        buf.append_or_update(1000, 10.0, 12.0, 9.0, 11.0, 100.0).unwrap();
        buf.append_or_update(1060, 11.0, 13.0, 10.5, 12.5, 150.0).unwrap();
        buf.append_or_update(1120, 12.5, 14.0, 12.0, 13.0, 200.0).unwrap();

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
        buf.append_or_update(1000, 10.0, 11.0, 9.5, 10.5, 50.0).unwrap();
        assert_eq!(buf.len(), 1);

        // Update same bar with higher high, lower low, new close & volume
        buf.append_or_update(1000, 10.0, 12.5, 9.0, 12.0, 80.0).unwrap();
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
            buf.append_or_update(1000 + i * 60, 10.0 + i as f64, 15.0, 5.0, 11.0, 10.0).unwrap();
        }

        assert_eq!(buf.len(), 3);
        let latest = buf.get_latest(3);
        assert_eq!(latest[0].timestamp, 1180);
        assert_eq!(latest[1].timestamp, 1240);
        assert_eq!(latest[2].timestamp, 1300);

        // Wrap-around split copy (write_idx=0 -> append 1 more so write_idx=1, get_latest(3))
        buf.append_or_update(1360, 16.0, 17.0, 15.0, 16.5, 12.0).unwrap();
        let wrapped = buf.get_latest(3);
        assert_eq!(wrapped[0].timestamp, 1240);
        assert_eq!(wrapped[2].timestamp, 1360);
    }

    #[test]
    fn test_c_abi_pointers_and_fail_closed_guards() {
        assert!(NativeCandleRingBuffer::new(1).is_err());
        assert!(NativeCandleRingBuffer::new(usize::MAX).is_err());
        assert!(monika_ring_buffer_create(1).is_null());
        assert!(monika_ring_buffer_create(usize::MAX).is_null());

        // Null pointer guards for all C-ABI exports
        monika_ring_buffer_free(std::ptr::null_mut());
        assert_eq!(monika_ring_buffer_clear(std::ptr::null_mut()), -1);
        assert_eq!(monika_ring_buffer_size(std::ptr::null()), 0);
        let mut out_ts_single = 0i64;
        assert_eq!(monika_ring_buffer_latest_timestamp(std::ptr::null(), &mut out_ts_single), -1);
        assert_eq!(monika_ring_buffer_append_or_update(std::ptr::null_mut(), 1000, 1.0, 2.0, 0.5, 1.5, 10.0), -1);
        let mut dummy_candle = [Candle::default(); 1];
        assert_eq!(monika_ring_buffer_get_latest_candles(std::ptr::null(), 1, dummy_candle.as_mut_ptr(), 1), 0);
        assert_eq!(monika_ring_buffer_get_latest_arrays(std::ptr::null(), 1, std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut(), 1), 0);

        let ptr = monika_ring_buffer_create(5);
        assert!(!ptr.is_null());
        assert_eq!(monika_ring_buffer_latest_timestamp(ptr, std::ptr::null_mut()), -1);
        assert_eq!(monika_ring_buffer_latest_timestamp(ptr, &mut out_ts_single), -1); // empty
        assert_eq!(monika_ring_buffer_get_latest_candles(ptr, 1, std::ptr::null_mut(), 1), 0);
        assert_eq!(monika_ring_buffer_get_latest_candles(ptr, 1, dummy_candle.as_mut_ptr(), 0), 0);
        assert_eq!(monika_ring_buffer_get_latest_arrays(ptr, 0, &mut out_ts_single, std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut(), 1), 0);
        assert_eq!(monika_ring_buffer_get_latest_arrays(ptr, 1, &mut out_ts_single, std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut(), 0), 0);

        // Reject NaN / +Inf / -Inf / <=0 prices / negative volume / high < low
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY, 0.0, -1.0] {
            assert_eq!(monika_ring_buffer_append_or_update(ptr, 1000, bad, 2.0, 0.5, 1.5, 10.0), -1);
            assert_eq!(monika_ring_buffer_append_or_update(ptr, 1000, 1.0, bad, 0.5, 1.5, 10.0), -1);
            assert_eq!(monika_ring_buffer_append_or_update(ptr, 1000, 1.0, 2.0, bad, 1.5, 10.0), -1);
            assert_eq!(monika_ring_buffer_append_or_update(ptr, 1000, 1.0, 2.0, 0.5, bad, 10.0), -1);
        }
        for bad_v in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY, -0.1] {
            assert_eq!(monika_ring_buffer_append_or_update(ptr, 1000, 1.0, 2.0, 0.5, 1.5, bad_v), -1);
        }
        assert_eq!(monika_ring_buffer_append_or_update(ptr, 1000, 1.0, 0.4, 0.5, 1.5, 10.0), -1); // high < low
        assert_eq!(monika_ring_buffer_size(ptr), 0);

        assert_eq!(monika_ring_buffer_append_or_update(ptr, 1000, 1.0, 2.0, 0.5, 1.5, 10.0), 0);
        assert_eq!(monika_ring_buffer_append_or_update(ptr, 1060, 1.5, 2.5, 1.0, 2.0, 20.0), 0);
        assert_eq!(monika_ring_buffer_latest_timestamp(ptr, &mut out_ts_single), 0);
        assert_eq!(out_ts_single, 1060);
        assert_eq!(monika_ring_buffer_size(ptr), 2);

        let mut out_ts = [0i64; 2];
        let mut out_o = [0.0f64; 2];
        let mut out_h = [0.0f64; 2];
        let mut out_l = [0.0f64; 2];
        let mut out_c = [0.0f64; 2];
        let mut out_v = [0.0f64; 2];
        let read = monika_ring_buffer_get_latest_arrays(
            ptr,
            2,
            out_ts.as_mut_ptr(),
            out_o.as_mut_ptr(),
            out_h.as_mut_ptr(),
            out_l.as_mut_ptr(),
            out_c.as_mut_ptr(),
            out_v.as_mut_ptr(),
            2,
        );
        assert_eq!(read, 2);
        assert_eq!(out_ts, [1000, 1060]);
        assert_eq!(out_o, [1.0, 1.5]);
        assert_eq!(out_h, [2.0, 2.5]);
        assert_eq!(out_l, [0.5, 1.0]);
        assert_eq!(out_c, [1.5, 2.0]);
        assert_eq!(out_v, [10.0, 20.0]);

        assert_eq!(monika_ring_buffer_clear(ptr), 0);
        assert_eq!(monika_ring_buffer_size(ptr), 0);
        unsafe { assert_eq!((*ptr).capacity(), 5); }
        unsafe { assert!((*ptr).get_latest(2).is_empty()); }

        monika_ring_buffer_free(ptr);
    }

    #[test]
    fn test_monika_ring_buffer_create_free_clear_size_c_abi() {
        assert!(monika_ring_buffer_create(1).is_null());
        monika_ring_buffer_free(std::ptr::null_mut());
        assert_eq!(monika_ring_buffer_clear(std::ptr::null_mut()), -1);
        assert_eq!(monika_ring_buffer_size(std::ptr::null()), 0);
        let p = monika_ring_buffer_create(2);
        assert!(!p.is_null());
        assert_eq!(monika_ring_buffer_append_or_update(p, 100, 1.0, 2.0, 0.5, 1.5, 10.0), 0);
        assert_eq!(monika_ring_buffer_size(p), 1);
        assert_eq!(monika_ring_buffer_clear(p), 0);
        assert_eq!(monika_ring_buffer_size(p), 0);
        monika_ring_buffer_free(p);
    }

    #[test]
    fn test_monika_ring_buffer_latest_and_append_c_abi() {
        let p = monika_ring_buffer_create(2);
        let mut ts = 0i64;
        assert_eq!(monika_ring_buffer_latest_timestamp(p, &mut ts), -1);
        assert_eq!(monika_ring_buffer_append_or_update(p, 100, f64::NEG_INFINITY, 2.0, 0.5, 1.5, 10.0), -1);
        assert_eq!(monika_ring_buffer_append_or_update(p, 100, 1.0, 2.0, 0.5, 1.5, 0.0), 0);
        assert_eq!(monika_ring_buffer_latest_timestamp(p, &mut ts), 0);
        assert_eq!(ts, 100);
        monika_ring_buffer_free(p);
    }

    #[test]
    fn test_monika_ring_buffer_get_latest_candles_and_arrays_c_abi() {
        let p = monika_ring_buffer_create(2);
        assert_eq!(monika_ring_buffer_append_or_update(p, 100, 1.0, 2.0, 0.5, 1.5, 5.0), 0);
        let mut out_c = [Candle::default(); 2];
        assert_eq!(monika_ring_buffer_get_latest_candles(p, 2, out_c.as_mut_ptr(), 2), 1);
        assert_eq!(out_c[0].timestamp, 100);
        let mut t = [0i64; 1];
        let mut o = [0.0; 1];
        let mut h = [0.0; 1];
        let mut l = [0.0; 1];
        let mut c = [0.0; 1];
        let mut v = [0.0; 1];
        assert_eq!(monika_ring_buffer_get_latest_arrays(p, 1, t.as_mut_ptr(), o.as_mut_ptr(), h.as_mut_ptr(), l.as_mut_ptr(), c.as_mut_ptr(), v.as_mut_ptr(), 1), 1);
        assert_eq!(t[0], 100);
        monika_ring_buffer_free(p);
    }
}
