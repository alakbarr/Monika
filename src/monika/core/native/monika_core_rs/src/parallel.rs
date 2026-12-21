//! Lightweight zero-dependency thread-pool helpers built on `std::thread::scope`.

/// Resolve bounded worker count honoring `MONIKA_RUST_THREADS` (clamped to `1..=8`).
pub fn resolve_thread_count(work_items: usize, min_items_per_thread: usize) -> usize {
    if min_items_per_thread == 0 || work_items < min_items_per_thread.saturating_mul(2) {
        return 1;
    }
    let cap = match std::env::var("MONIKA_RUST_THREADS") {
        Ok(raw) => raw.trim().parse::<usize>().ok().filter(|&v| v >= 1).unwrap_or(1),
        Err(_) => std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1),
    }
    .min(8);
    cap.min(work_items / min_items_per_thread).max(1)
}

/// Partition `0..total` into contiguous `[start, end)` chunks executed across scoped threads.
pub fn parallel_for_chunks<F>(total: usize, min_chunk: usize, f: F)
where
    F: Fn(usize, usize) + Sync,
{
    let n_threads = resolve_thread_count(total, min_chunk);
    if n_threads <= 1 {
        f(0, total);
        return;
    }
    let chunk = total.div_ceil(n_threads);
    std::thread::scope(|s| {
        let f_ref = &f;
        let mut start = 0usize;
        while start < total {
            let end = (start + chunk).min(total);
            s.spawn(move || f_ref(start, end));
            start = end;
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[test]
    fn test_resolve_and_parallel_chunks() {
        assert_eq!(resolve_thread_count(10, 0), 1);
        assert_eq!(resolve_thread_count(3, 2), 1);
        let acc = AtomicUsize::new(0);
        parallel_for_chunks(16, 4, |s, e| {
            let sum: usize = (s..e).sum();
            acc.fetch_add(sum, Ordering::Relaxed);
        });
        assert_eq!(acc.load(Ordering::Relaxed), (0..16).sum::<usize>());
        std::env::set_var("MONIKA_RUST_THREADS", "2");
        assert_eq!(resolve_thread_count(16, 4), 2);
        std::env::remove_var("MONIKA_RUST_THREADS");
    }
}
