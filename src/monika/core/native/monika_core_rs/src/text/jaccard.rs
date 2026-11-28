//! Zero-dependency sorted u64 Jaccard similarity kernels for news title deduplication.

use crate::error::{ffi_guard, MonikaError, Result};

/// Compute polarity-gated Jaccard similarity between two sorted token hash slices.
///
/// Polarity convention matches `helpers._jaccard_similarity_from_tokens`:
/// negative values encode `None` (no polarity group); non-negative values identify
/// opposing/distinct sentiment groups where `grp_a != grp_b` yields `0.0`.
pub fn jaccard_pair_u64(a: &[u64], b: &[u64], grp_a: i32, grp_b: i32) -> f64 {
    if a.is_empty() || b.is_empty() {
        return 0.0;
    }
    if grp_a >= 0 && grp_b >= 0 && grp_a != grp_b {
        return 0.0;
    }

    let mut i: usize = 0;
    let mut j: usize = 0;
    let mut intersection: usize = 0;
    let mut union: usize = 0;

    while i < a.len() && j < b.len() {
        let va = a[i];
        let vb = b[j];
        while i + 1 < a.len() && a[i + 1] == va {
            i += 1;
        }
        while j + 1 < b.len() && b[j + 1] == vb {
            j += 1;
        }
        if va < vb {
            union += 1;
            i += 1;
        } else if vb < va {
            union += 1;
            j += 1;
        } else {
            intersection += 1;
            union += 1;
            i += 1;
            j += 1;
        }
    }

    while i < a.len() {
        let va = a[i];
        while i + 1 < a.len() && a[i + 1] == va {
            i += 1;
        }
        union += 1;
        i += 1;
    }
    while j < b.len() {
        let vb = b[j];
        while j + 1 < b.len() && b[j + 1] == vb {
            j += 1;
        }
        union += 1;
        j += 1;
    }

    if union == 0 {
        0.0
    } else {
        (intersection as f64) / (union as f64)
    }
}

/// Compute symmetric dense `n x n` Jaccard similarity matrix from CSR-packed sorted hashes.
pub fn jaccard_matrix_u64(
    hashes: &[u64],
    offsets: &[usize],
    polarity_groups: &[i32],
) -> Result<Vec<f64>> {
    let n = polarity_groups.len();
    if n == 0 || offsets.len() != n + 1 {
        return Err(MonikaError::InvalidDimensions(
            "offsets length must equal polarity_groups length + 1 with non-empty sets".to_string(),
        ));
    }
    if offsets[0] != 0 || offsets[n] != hashes.len() {
        return Err(MonikaError::InvalidLength);
    }

    let mut sets: Vec<&[u64]> = Vec::with_capacity(n);
    for idx in 0..n {
        let start = offsets[idx];
        let end = offsets[idx + 1];
        if start > end || end > hashes.len() {
            return Err(MonikaError::InvalidLength);
        }
        let slice = &hashes[start..end];
        if slice.windows(2).any(|w| w[0] > w[1]) {
            return Err(MonikaError::MathError("token hashes must be sorted ascending".to_string()));
        }
        sets.push(slice);
    }

    let total = n.checked_mul(n).ok_or(MonikaError::InvalidLength)?;
    let mut matrix = vec![0.0_f64; total];
    for i in 0..n {
        matrix[i * n + i] = if sets[i].is_empty() { 0.0 } else { 1.0 };
        for j in (i + 1)..n {
            let sim = jaccard_pair_u64(sets[i], sets[j], polarity_groups[i], polarity_groups[j]);
            matrix[i * n + j] = sim;
            matrix[j * n + i] = sim;
        }
    }
    Ok(matrix)
}

/// C-ABI wrapper around [`jaccard_matrix_u64`].
///
/// `offsets_ptr` MUST point to `n_sets + 1` elements, `polarity_ptr` to `n_sets`
/// elements, and `out_matrix` to `n_sets * n_sets` elements.
/// Returns `0` on success and `-1` on invalid arguments or malformed CSR offsets.
#[no_mangle]
pub extern "C" fn monika_jaccard_matrix_u64(
    hashes_ptr: *const u64,
    hashes_len: usize,
    offsets_ptr: *const usize,
    n_sets: usize,
    polarity_ptr: *const i32,
    out_matrix: *mut f64,
) -> i32 {
    if n_sets == 0 || offsets_ptr.is_null() || polarity_ptr.is_null() || out_matrix.is_null() {
        return -1;
    }
    if hashes_len > 0 && hashes_ptr.is_null() {
        return -1;
    }
    let Some(offset_len) = n_sets.checked_add(1) else {
        return -1;
    };
    let Some(matrix_len) = n_sets.checked_mul(n_sets) else {
        return -1;
    };
    ffi_guard(-1, || {
        // SAFETY: All pointers and element counts are validated non-null and overflow-checked above.
        let hashes = if hashes_len == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(hashes_ptr, hashes_len) }
        };
        // SAFETY: `offsets_ptr` points to `n_sets + 1` elements as required by C-ABI contract.
        let offsets = unsafe { std::slice::from_raw_parts(offsets_ptr, offset_len) };
        // SAFETY: `polarity_ptr` points to `n_sets` elements as required by C-ABI contract.
        let polarities = unsafe { std::slice::from_raw_parts(polarity_ptr, n_sets) };
        // SAFETY: `out_matrix` points to `n_sets * n_sets` elements as required by C-ABI contract.
        let out = unsafe { std::slice::from_raw_parts_mut(out_matrix, matrix_len) };

        match jaccard_matrix_u64(hashes, offsets, polarities) {
            Ok(mat) => {
                out.copy_from_slice(&mat);
                0
            }
            Err(_) => -1,
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_jaccard_pair_polarity_duplicates_and_empty() {
        assert_eq!(jaccard_pair_u64(&[], &[1, 2], -1, -1), 0.0);
        assert_eq!(jaccard_pair_u64(&[1, 2], &[], -1, -1), 0.0);
        assert_eq!(jaccard_pair_u64(&[1, 2], &[1, 2], 0, 1), 0.0);
        assert!((jaccard_pair_u64(&[1, 2], &[1, 2], 1, -1) - 1.0).abs() < 1e-12);
        assert!((jaccard_pair_u64(&[1, 1, 2, 5], &[2, 3, 3], 0, 0) - (1.0 / 4.0)).abs() < 1e-12);
        assert!((jaccard_pair_u64(&[1, 2], &[3, 4], -1, -1) - 0.0).abs() < 1e-12);
        assert!((jaccard_pair_u64(&[5, 6], &[1, 2, 5], -1, -1) - (1.0 / 4.0)).abs() < 1e-12);
    }

    #[test]
    fn test_jaccard_matrix_and_validation_errors() {
        let hashes = [10u64, 20, 30, 20, 30, 40];
        let offsets = [0usize, 3, 6, 6];
        let polarities = [-1i32, -1, 0];
        let mat = jaccard_matrix_u64(&hashes, &offsets, &polarities).unwrap();
        assert_eq!(mat.len(), 9);
        assert_eq!(mat[0], 1.0);
        assert!((mat[1] - 0.5).abs() < 1e-12);
        assert_eq!(mat[3], mat[1]);
        assert_eq!(mat[2], 0.0);
        assert_eq!(mat[8], 0.0);

        assert!(jaccard_matrix_u64(&hashes, &[0, 3], &[-1, -1]).is_err());
        assert!(jaccard_matrix_u64(&hashes, &[0], &[]).is_err());
        assert!(jaccard_matrix_u64(&hashes, &[1, 3, 6], &[-1, -1]).is_err());
        assert!(jaccard_matrix_u64(&hashes, &[0, 4, 6], &[-1, -1]).is_err());
        assert!(jaccard_matrix_u64(&hashes, &[0, 5, 6], &[-1, -1]).is_err());
        assert!(jaccard_matrix_u64(&hashes, &[0, 4, 2, 6], &[-1, -1, -1]).is_err());
        assert!(jaccard_matrix_u64(&hashes, &[0, 2, 6], &[-1, -1]).is_err());
        assert!(jaccard_matrix_u64(&[10, 20, 30, 40, 50, 60], &[0, 2, 6], &[-1, -1]).is_ok());
        assert!(jaccard_matrix_u64(&[20, 10], &[0, 2], &[-1]).is_err());
    }

    #[test]
    fn test_ffi_jaccard_matrix_u64_paths() {
        let hashes = [1u64, 2, 2, 3];
        let offsets = [0usize, 2, 4];
        let polarities = [0i32, 0];
        let mut out = [0.0f64; 4];

        // Null / zero checks
        assert_eq!(
            monika_jaccard_matrix_u64(hashes.as_ptr(), 4, offsets.as_ptr(), 0, polarities.as_ptr(), out.as_mut_ptr()),
            -1
        );
        assert_eq!(
            monika_jaccard_matrix_u64(hashes.as_ptr(), 4, std::ptr::null(), 2, polarities.as_ptr(), out.as_mut_ptr()),
            -1
        );
        assert_eq!(
            monika_jaccard_matrix_u64(std::ptr::null(), 4, offsets.as_ptr(), 2, polarities.as_ptr(), out.as_mut_ptr()),
            -1
        );
        assert_eq!(
            monika_jaccard_matrix_u64(hashes.as_ptr(), 4, offsets.as_ptr(), usize::MAX, polarities.as_ptr(), out.as_mut_ptr()),
            -1
        );
        assert_eq!(
            monika_jaccard_matrix_u64(hashes.as_ptr(), 4, offsets.as_ptr(), (usize::MAX / 2) + 1, polarities.as_ptr(), out.as_mut_ptr()),
            -1
        );

        // Invalid CSR data returns -1
        let bad_offsets = [0usize, 5, 4];
        assert_eq!(
            monika_jaccard_matrix_u64(hashes.as_ptr(), 4, bad_offsets.as_ptr(), 2, polarities.as_ptr(), out.as_mut_ptr()),
            -1
        );

        // All-empty sets with hashes_ptr=null and hashes_len=0 works cleanly
        let zero_offsets = [0usize, 0, 0];
        assert_eq!(
            monika_jaccard_matrix_u64(std::ptr::null(), 0, zero_offsets.as_ptr(), 2, polarities.as_ptr(), out.as_mut_ptr()),
            0
        );
        assert_eq!(out, [0.0; 4]);

        // Valid sets
        assert_eq!(
            monika_jaccard_matrix_u64(hashes.as_ptr(), 4, offsets.as_ptr(), 2, polarities.as_ptr(), out.as_mut_ptr()),
            0
        );
        assert!((out[0] - 1.0).abs() < 1e-12);
        assert!((out[1] - (1.0 / 3.0)).abs() < 1e-12);
        assert!((out[2] - (1.0 / 3.0)).abs() < 1e-12);
        assert!((out[3] - 1.0).abs() < 1e-12);
    }
}
