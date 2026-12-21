use std::slice;
use crate::error::{MonikaError, Result};

/// Computes pairwise Pearson correlation upper-triangle and returns density of pairs >= threshold.
///
/// # Arguments
/// * `matrix` - Flattened t_rows x m_cols data matrix (row-major).
/// * `t_rows` - Number of time observations (rows), must be >= 2.
/// * `m_cols` - Number of assets / features (columns), must be >= 2.
/// * `threshold` - Absolute correlation threshold in [0.0, 1.0].
///
/// # Returns
/// Directional contagion edge density: ratio of pairs with signed correlation >= threshold.
pub fn correlation_edge_density(
    matrix: &[f64],
    t_rows: usize,
    m_cols: usize,
    threshold: f64,
) -> Result<f64> {
    if t_rows < 2
        || m_cols < 2
        || !threshold.is_finite()
        || threshold < -1.0
        || threshold > 1.0
    {
        return Err(MonikaError::InvalidDimensions(
            "t_rows and m_cols must both be >= 2 with finite threshold in [-1, 1]".into(),
        ));
    }
    let Some(slice_len) = t_rows.checked_mul(m_cols) else {
        return Err(MonikaError::InvalidDimensions("t_rows * m_cols overflow".into()));
    };
    if matrix.len() < slice_len {
        return Err(MonikaError::InvalidDimensions(format!(
            "Matrix length {} < t_rows * m_cols {}",
            matrix.len(),
            slice_len
        )));
    }
    if !matrix[..slice_len].iter().all(|v| v.is_finite()) {
        return Err(MonikaError::MathError(
            "Non-finite value in correlation matrix input".into(),
        ));
    }

    let t_f64 = t_rows as f64;
    let mut means = vec![0.0; m_cols];
    let mut stds = vec![0.0; m_cols];

    for j in 0..m_cols {
        let mut sum = 0.0;
        for t in 0..t_rows {
            sum += matrix[t * m_cols + j];
        }
        let mean = sum / t_f64;
        means[j] = mean;

        let mut sum_sq = 0.0;
        for t in 0..t_rows {
            let diff = matrix[t * m_cols + j] - mean;
            sum_sq += diff * diff;
        }
        stds[j] = (sum_sq / (t_f64 - 1.0).max(1.0)).sqrt();
    }

    let mut high_corr_count = 0usize;
    let mut total_pairs = 0usize;

    for i in 0..m_cols {
        let std_i = stds[i];
        let mean_i = means[i];
        for j in (i + 1)..m_cols {
            total_pairs += 1;
            let std_j = stds[j];
            let mean_j = means[j];

            if std_i > 1e-12 && std_j > 1e-12 {
                let mut cov = 0.0;
                for t in 0..t_rows {
                    cov += (matrix[t * m_cols + i] - mean_i) * (matrix[t * m_cols + j] - mean_j);
                }
                let denom = (t_f64 - 1.0).max(1.0) * std_i * std_j;
                let r = cov / denom;
                if r >= threshold {
                    high_corr_count += 1;
                }
            } else {
                // Zero-variance / frozen asset series -> fail closed rather than assuming 0 contagion
                return Err(MonikaError::MathError(
                    "Zero variance asset in correlation matrix".into(),
                ));
            }
        }
    }

    Ok((high_corr_count as f64) / (total_pairs as f64))
}

/// Correlation Edge Density Kernel (C-ABI)
#[no_mangle]
pub extern "C" fn monika_correlation_edge_density_f64(
    matrix_ptr: *const f64,
    t_rows: usize,
    m_cols: usize,
    threshold: f64,
    out_density_ptr: *mut f64,
) -> i32 {
    crate::error::ffi_guard(-1, || {
        if matrix_ptr.is_null() || out_density_ptr.is_null() || t_rows < 2 || m_cols < 2 {
            return -1;
        }
        let Some(slice_len) = t_rows.checked_mul(m_cols) else {
            return -1;
        };

        let matrix = unsafe { slice::from_raw_parts(matrix_ptr, slice_len) };

        match correlation_edge_density(matrix, t_rows, m_cols, threshold) {
            Ok(density) => {
                unsafe {
                    *out_density_ptr = density;
                }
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
    fn test_correlation_edge_density_perfect() {
        // 3 time steps, 2 columns perfectly correlated
        let matrix = [
            1.0, 2.0,
            2.0, 4.0,
            3.0, 6.0,
        ];
        let density = correlation_edge_density(&matrix, 3, 2, 0.9).unwrap();
        assert!((density - 1.0).abs() < 1e-6);

        let density_strict = correlation_edge_density(&matrix, 3, 2, 0.999).unwrap();
        assert!((density_strict - 1.0).abs() < 1e-6);
    }

    #[test]
    fn test_correlation_edge_density_uncorrelated() {
        // Orthogonal series: (1, 0), (0, 1), (-1, 0), (0, -1)
        let matrix = [
            1.0, 0.0,
            0.0, 1.0,
            -1.0, 0.0,
            0.0, -1.0,
        ];
        let density = correlation_edge_density(&matrix, 4, 2, 0.5).unwrap();
        assert!((density - 0.0).abs() < 1e-6);
    }

    #[test]
    fn test_correlation_edge_density_negative_hedge_and_nan_fail_closed() {
        // Perfectly negatively correlated hedge assets must NOT trigger positive contagion
        let hedge_matrix = [
            1.0, -2.0,
            2.0, -4.0,
            3.0, -6.0,
        ];
        let density = correlation_edge_density(&hedge_matrix, 3, 2, 0.65).unwrap();
        assert!((density - 0.0).abs() < 1e-6);

        // Non-finite input must fail closed with Err
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            let bad_matrix = [1.0, bad, 2.0, 4.0, 3.0, 6.0];
            assert!(correlation_edge_density(&bad_matrix, 3, 2, 0.65).is_err());
            let mut out = 0.0;
            assert_eq!(monika_correlation_edge_density_f64(bad_matrix.as_ptr(), 3, 2, 0.65, &mut out), -1);
            assert_eq!(monika_correlation_edge_density_f64(hedge_matrix.as_ptr(), 3, 2, bad, &mut out), -1);
        }

        // Threshold outside [-1, 1], overflow, zero-variance, nulls, len=0
        let mut out = 0.0;
        assert_eq!(monika_correlation_edge_density_f64(std::ptr::null(), 3, 2, 0.5, &mut out), -1);
        assert_eq!(monika_correlation_edge_density_f64(hedge_matrix.as_ptr(), 3, 2, 0.5, std::ptr::null_mut()), -1);
        assert_eq!(monika_correlation_edge_density_f64(hedge_matrix.as_ptr(), 0, 2, 0.5, &mut out), -1);
        assert_eq!(monika_correlation_edge_density_f64(hedge_matrix.as_ptr(), 3, 1, 0.5, &mut out), -1);
        assert_eq!(monika_correlation_edge_density_f64(hedge_matrix.as_ptr(), usize::MAX, 2, 0.5, &mut out), -1);
        assert_eq!(monika_correlation_edge_density_f64(hedge_matrix.as_ptr(), 3, 2, 1.5, &mut out), -1);
        assert_eq!(monika_correlation_edge_density_f64(hedge_matrix.as_ptr(), 3, 2, -1.5, &mut out), -1);

        let frozen = [1.0, 2.0, 1.0, 4.0, 1.0, 6.0];
        assert!(correlation_edge_density(&frozen, 3, 2, 0.5).is_err());
        assert_eq!(monika_correlation_edge_density_f64(frozen.as_ptr(), 3, 2, 0.5, &mut out), -1);
        assert!(correlation_edge_density(&[1.0, 2.0], 3, 2, 0.5).is_err());
        assert!(correlation_edge_density(&frozen, usize::MAX, 2, 0.5).is_err());
        assert_eq!(monika_correlation_edge_density_f64(hedge_matrix.as_ptr(), 3, 2, 0.65, &mut out), 0);
        assert!((out - 0.0).abs() < 1e-6);
    }
}
