# ==============================================================================
# File: indicators/pattern_similarity/scanner.py
# ==============================================================================

"""
High-performance vectorized pattern similarity scanning using pure NumPy.
Implements Z-normalized Euclidean sliding window distance and constrained DTW.
Zero external library dependencies.
"""

from typing import List

import numpy as np

from .models import PatternMatch
from .normalizer import PriceNormalizer


class SimilarityScanner:
    """Vectorized pattern similarity scanning engine."""

    def find_similar_patterns(
        self,
        current_bars: np.ndarray,  # shape (W, 6): [timestamp, O, H, L, C, V]
        historical_bars: np.ndarray,  # shape (N, 6): [timestamp, O, H, L, C, V]
        window_size: int,
        top_k: int = 20,
        min_similarity: float = 0.75,
        method: str = "euclidean",  # "euclidean", "dtw", "hybrid"
    ) -> List[PatternMatch]:
        """
        Scans entire historical array for segments matching current_bars.
        Returns top-K non-overlapping matches meeting min_similarity.
        """
        n_hist = len(historical_bars)
        if n_hist < window_size * 2 or len(current_bars) < window_size:
            return []

        close_hist = historical_bars[:, 4].astype(float)
        close_curr = current_bars[-window_size:, 4].astype(float)

        curr_z = PriceNormalizer.z_normalize(close_curr)
        curr_std = float(np.std(close_curr))
        n_windows = n_hist - window_size + 1

        if np.all(np.isfinite(close_hist)) and np.all(np.isfinite(curr_z)):
            x = close_hist - float(np.mean(close_hist))
            cs = np.empty(n_hist + 1, dtype=np.float64)
            cs[0] = 0.0
            np.cumsum(x, out=cs[1:])
            cs2 = np.empty(n_hist + 1, dtype=np.float64)
            cs2[0] = 0.0
            np.cumsum(x * x, out=cs2[1:])

            means_s = (cs[window_size:] - cs[:-window_size]) / float(window_size)
            sq_means_s = (cs2[window_size:] - cs2[:-window_size]) / float(window_size)
            stds = np.sqrt(np.maximum(0.0, sq_means_s - means_s * means_s))
            stds_safe = np.where(stds < 1e-8, 1.0, stds)

            fft_len = 1 << (n_hist + window_size - 2).bit_length()
            conv = np.fft.irfft(
                np.fft.rfft(x, n=fft_len) * np.fft.rfft(curr_z[::-1], n=fft_len),
                n=fft_len,
            )
            dots = conv[window_size - 1 : n_hist]
            dots_z = (dots - means_s * float(np.sum(curr_z))) / stds_safe
            win_norm2 = float(window_size) * (stds / stds_safe) ** 2
            curr_norm2 = float(np.dot(curr_z, curr_z))
            sq_dist = np.maximum(0.0, win_norm2 + curr_norm2 - 2.0 * dots_z)
            norm_dist = np.sqrt(sq_dist) / (2.0 * np.sqrt(window_size))
        else:
            windows = np.lib.stride_tricks.sliding_window_view(close_hist, window_size)
            means = windows.mean(axis=1, keepdims=True)
            stds_2d = windows.std(axis=1, keepdims=True)
            stds_safe = np.where(stds_2d < 1e-8, 1.0, stds_2d)
            windows_z = (windows - means) / stds_safe
            diff = windows_z - curr_z[np.newaxis, :]
            norm_dist = np.sqrt(np.sum(diff**2, axis=1)) / (2.0 * np.sqrt(window_size))
            stds = stds_2d.squeeze(axis=1)

        similarities = np.clip(1.0 - norm_dist, 0.0, 1.0)
        similarities = np.where(np.isfinite(similarities), similarities, 0.0)

        # -------------------------------------------------------------
        # Filters:
        # 1. Exclusion Zone: Exclude the last 2x window_size bars (prevent self-match)
        # -------------------------------------------------------------
        exclusion_zone = min(window_size * 2, n_windows)
        similarities[-exclusion_zone:] = 0.0

        # 2. Flat Window Filter: Ignore windows with negligible volatility
        flat_threshold = curr_std * 0.30 if curr_std > 1e-6 else 1e-4
        flat_mask = stds < flat_threshold
        similarities[flat_mask] = 0.0

        # 3. Minimum Similarity Threshold Filter
        similarities[similarities < min_similarity] = 0.0

        # Extract top-K non-overlapping matches greedily
        matches = self._extract_non_overlapping_topk(
            similarities=similarities,
            window_size=window_size,
            top_k=top_k,
            historical_bars=historical_bars,
        )

        # Optional DTW refinement for top matches if hybrid method requested
        if method == "hybrid" and matches:
            for m in matches:
                cand_close = close_hist[m.start_index : m.end_index]
                cand_z = PriceNormalizer.z_normalize(cand_close)
                dtw_dist = self.compute_dtw_distance(curr_z, cand_z, sakoe_chiba_radius=4)
                dtw_sim = float(1.0 / (1.0 + dtw_dist))
                # Blended similarity: 70% Euclidean + 30% DTW
                m.similarity = float(0.70 * m.similarity + 0.30 * dtw_sim)

            matches.sort(key=lambda x: x.similarity, reverse=True)

        return matches

    def _extract_non_overlapping_topk(
        self,
        similarities: np.ndarray,
        window_size: int,
        top_k: int,
        historical_bars: np.ndarray,
    ) -> List[PatternMatch]:
        """Greedily extracts the best non-overlapping pattern matches."""
        sims = np.where(np.isfinite(similarities), similarities, 0.0)
        matches: List[PatternMatch] = []

        while len(matches) < top_k:
            if not np.any(sims >= 0.01):
                break
            best_idx = int(np.argmax(sims))
            best_sim = float(sims[best_idx])

            match = PatternMatch(
                start_index=best_idx,
                end_index=best_idx + window_size,
                similarity=best_sim,
                start_time=float(historical_bars[best_idx, 0]),
                end_time=float(historical_bars[best_idx + window_size - 1, 0]),
            )
            matches.append(match)

            # Zero out the overlapping interval in the similarity array
            left = max(0, best_idx - window_size + 1)
            right = min(len(sims), best_idx + window_size)
            sims[left:right] = 0.0

        return matches

    def compute_dtw_distance(
        self,
        series_a: np.ndarray,
        series_b: np.ndarray,
        sakoe_chiba_radius: int = 5,
    ) -> float:
        """
        Computes Dynamic Time Warping (DTW) distance with Sakoe-Chiba constraint band.
        Accelerated via Rust native kernel with transparent fallback to pure NumPy.
        """
        try:
            from monika.core.native.rust_bridge import dtw_distance_f64

            rust_res = dtw_distance_f64(series_a, series_b, radius=sakoe_chiba_radius)
            if rust_res is not None:
                return rust_res
        except Exception as exc:
            import logging as _logging

            _logging.getLogger(__name__).debug("Rust DTW acceleration unavailable; falling back to NumPy: %s", exc)

        n = len(series_a)
        m = len(series_b)
        r = sakoe_chiba_radius

        dtw = np.full((n + 1, m + 1), np.inf, dtype=float)
        dtw[0, 0] = 0.0

        for i in range(1, n + 1):
            j_lo = max(1, i - r)
            j_hi = min(m, i + r) + 1
            for j in range(j_lo, j_hi):
                cost = (series_a[i - 1] - series_b[j - 1]) ** 2
                dtw[i, j] = cost + min(
                    dtw[i - 1, j],  # insertion
                    dtw[i, j - 1],  # deletion
                    dtw[i - 1, j - 1],  # match
                )

        return float(np.sqrt(dtw[n, m]) / np.sqrt(max(1, n)))
