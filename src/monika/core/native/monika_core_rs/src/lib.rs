use std::slice;

#[no_mangle]
pub extern "C" fn monika_vpin_fractional_f64(
    prices_ptr: *const f64,
    volumes_ptr: *const f64,
    len: usize,
    bucket_volume: f64,
    n_buckets: usize,
) -> f64 {
    if prices_ptr.is_null() || volumes_ptr.is_null() || len < 2 || bucket_volume <= 0.0 || !bucket_volume.is_finite() {
        return f64::NAN;
    }
    let prices = unsafe { slice::from_raw_parts(prices_ptr, len) };
    let volumes = unsafe { slice::from_raw_parts(volumes_ptr, len) };

    let mut bucket_buys: Vec<f64> = Vec::with_capacity(n_buckets.max(64));
    let mut bucket_sells: Vec<f64> = Vec::with_capacity(n_buckets.max(64));

    let mut curr_b = 0.0_f64;
    let mut curr_s = 0.0_f64;
    let mut rem_space = bucket_volume;

    for i in 0..len {
        let tot_v = volumes[i];
        if !(tot_v > 0.0) || !tot_v.is_finite() || !prices[i].is_finite() {
            continue;
        }
        let dp = if i == 0 { 0.0 } else { prices[i] - prices[i - 1] };
        let buy_pct = if dp > 0.0 {
            1.0
        } else if dp < 0.0 {
            0.0
        } else {
            0.5
        };
        let mut b_left = tot_v * buy_pct;
        let mut s_left = tot_v * (1.0 - buy_pct);
        let mut v_left = tot_v;

        while v_left >= rem_space {
            let frac = rem_space / v_left;
            curr_b += b_left * frac;
            curr_s += s_left * frac;
            bucket_buys.push(curr_b);
            bucket_sells.push(curr_s);

            b_left -= b_left * frac;
            s_left -= s_left * frac;
            v_left -= rem_space;

            curr_b = 0.0;
            curr_s = 0.0;
            rem_space = bucket_volume;
        }

        if v_left > 0.0 {
            curr_b += b_left;
            curr_s += s_left;
            rem_space -= v_left;
        }
    }

    let min_req = if n_buckets < 10 { n_buckets } else { 10 };
    if bucket_buys.len() < min_req {
        return 0.5;
    }

    let start = bucket_buys.len().saturating_sub(n_buckets);
    let mut sum_imb = 0.0_f64;
    let mut denom = 0.0_f64;
    for idx in start..bucket_buys.len() {
        let b = bucket_buys[idx];
        let s = bucket_sells[idx];
        sum_imb += (b - s).abs();
        denom += b + s;
    }

    if denom <= 1e-12 {
        return 0.5;
    }
    (sum_imb / denom).clamp(0.0, 1.0)
}

#[no_mangle]
pub extern "C" fn monika_kyle_lambda_ols_f64(
    y_ptr: *const f64,
    x_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    if y_ptr.is_null() || x_ptr.is_null() || out_ptr.is_null() || len < window || window < 3 {
        return -1;
    }
    let y = unsafe { slice::from_raw_parts(y_ptr, len) };
    let x = unsafe { slice::from_raw_parts(x_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = 0.0;
    }

    let w_f = window as f64;
    for i in (window - 1)..len {
        let start = i + 1 - window;
        let y_sl = &y[start..=i];
        let x_sl = &x[start..=i];

        let mut x_sum = 0.0_f64;
        let mut y_sum = 0.0_f64;
        for k in 0..window {
            x_sum += x_sl[k];
            y_sum += y_sl[k];
        }
        let x_mean = x_sum / w_f;
        let y_mean = y_sum / w_f;

        let mut denom = 0.0_f64;
        let mut num = 0.0_f64;
        for k in 0..window {
            let x_dm = x_sl[k] - x_mean;
            let y_dm = y_sl[k] - y_mean;
            denom += x_dm * x_dm;
            num += x_dm * y_dm;
        }
        if denom < 1e-12 || !denom.is_finite() || !num.is_finite() {
            out[i] = 0.0;
        } else {
            out[i] = num / denom;
        }
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_tick_rule_cvd_f64(
    prices_ptr: *const f64,
    volumes_ptr: *const f64,
    len: usize,
    out_cvd_ptr: *mut f64,
) -> i32 {
    if prices_ptr.is_null() || volumes_ptr.is_null() || out_cvd_ptr.is_null() || len == 0 {
        return -1;
    }
    let prices = unsafe { slice::from_raw_parts(prices_ptr, len) };
    let volumes = unsafe { slice::from_raw_parts(volumes_ptr, len) };
    let out_cvd = unsafe { slice::from_raw_parts_mut(out_cvd_ptr, len) };

    let mut cvd = 0.0_f64;
    let mut prev_dir = 1.0_f64;
    for i in 0..len {
        let p = prices[i];
        let vol = volumes[i];
        let dir = if i == 0 {
            1.0
        } else if p > prices[i - 1] {
            1.0
        } else if p < prices[i - 1] {
            -1.0
        } else {
            prev_dir
        };
        prev_dir = dir;
        cvd += dir * vol;
        out_cvd[i] = cvd;
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_find_swings_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    len: usize,
    window: usize,
    out_high_mask: *mut u8,
    out_low_mask: *mut u8,
) -> i32 {
    if highs_ptr.is_null() || lows_ptr.is_null() || out_high_mask.is_null() || out_low_mask.is_null() {
        return -1;
    }
    let n = window.max(1);
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let h_mask = unsafe { slice::from_raw_parts_mut(out_high_mask, len) };
    let l_mask = unsafe { slice::from_raw_parts_mut(out_low_mask, len) };

    for i in 0..len {
        h_mask[i] = 0;
        l_mask[i] = 0;
    }
    if len < 2 * n + 1 {
        return 0;
    }

    for i in n..(len - n) {
        if highs[i] <= highs[i - 1] && lows[i] >= lows[i - 1] {
            continue;
        }
        let h_val = highs[i];
        let l_val = lows[i];

        let mut is_sh = true;
        for k in (i - n)..i {
            if highs[k] >= h_val {
                is_sh = false;
                break;
            }
        }
        if is_sh {
            for k in (i + 1)..=(i + n) {
                if highs[k] >= h_val {
                    is_sh = false;
                    break;
                }
            }
        }
        if is_sh {
            h_mask[i] = 1;
        }

        let mut is_sl = true;
        for k in (i - n)..i {
            if lows[k] <= l_val {
                is_sl = false;
                break;
            }
        }
        if is_sl {
            for k in (i + 1)..=(i + n) {
                if lows[k] <= l_val {
                    is_sl = false;
                    break;
                }
            }
        }
        if is_sl {
            l_mask[i] = 1;
        }
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_find_swing_pivots_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    len: usize,
    order: usize,
    out_indices: *mut usize,
    out_types: *mut u8,
    out_prices: *mut f64,
) -> isize {
    if highs_ptr.is_null() || lows_ptr.is_null() || out_indices.is_null() || out_types.is_null() || out_prices.is_null() {
        return -1;
    }
    let ord = order.max(1);
    if len <= 2 * ord {
        return 0;
    }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let indices = unsafe { slice::from_raw_parts_mut(out_indices, len) };
    let types = unsafe { slice::from_raw_parts_mut(out_types, len) };
    let prices = unsafe { slice::from_raw_parts_mut(out_prices, len) };

    let mut count: usize = 0;

    for i in ord..(len - ord) {
        let h_i = highs[i];
        let mut is_peak = true;
        for k in 1..=ord {
            if h_i < highs[i - k] || h_i < highs[i + k] {
                is_peak = false;
                break;
            }
        }
        let mut p_type: u8 = 0;
        let mut p_price: f64 = 0.0;
        if is_peak {
            p_type = 1; // high
            p_price = h_i;
        } else {
            let l_i = lows[i];
            let mut is_trough = true;
            for k in 1..=ord {
                if l_i > lows[i - k] || l_i > lows[i + k] {
                    is_trough = false;
                    break;
                }
            }
            if is_trough {
                p_type = 2; // low
                p_price = l_i;
            }
        }

        if p_type != 0 {
            if count == 0 {
                indices[0] = i;
                types[0] = p_type;
                prices[0] = p_price;
                count = 1;
            } else {
                let last_idx = count - 1;
                if types[last_idx] == p_type {
                    if (p_type == 1 && p_price > prices[last_idx])
                        || (p_type == 2 && p_price < prices[last_idx])
                    {
                        indices[last_idx] = i;
                        prices[last_idx] = p_price;
                    }
                } else {
                    indices[count] = i;
                    types[count] = p_type;
                    prices[count] = p_price;
                    count += 1;
                }
            }
        }
    }
    count as isize
}

#[no_mangle]
pub extern "C" fn monika_eval_equity_paths_f64(
    sampled_matrix_ptr: *const f64,
    num_simulations: usize,
    n_trades: usize,
    initial_equity: f64,
    ruin_drawdown_pct: f64,
    out_max_dds_ptr: *mut f64,
    out_final_eqs_ptr: *mut f64,
    out_ruin_count_ptr: *mut usize,
) -> i32 {
    if sampled_matrix_ptr.is_null()
        || out_max_dds_ptr.is_null()
        || out_final_eqs_ptr.is_null()
        || out_ruin_count_ptr.is_null()
        || num_simulations == 0
        || n_trades == 0
    {
        return -1;
    }
    let mat = unsafe { slice::from_raw_parts(sampled_matrix_ptr, num_simulations * n_trades) };
    let out_max_dds = unsafe { slice::from_raw_parts_mut(out_max_dds_ptr, num_simulations) };
    let out_final_eqs = unsafe { slice::from_raw_parts_mut(out_final_eqs_ptr, num_simulations) };

    let ruin_barrier = initial_equity * (1.0 - ruin_drawdown_pct);
    let mut ruin_count: usize = 0;

    for sim in 0..num_simulations {
        let row = &mat[sim * n_trades..(sim + 1) * n_trades];
        let mut eq = initial_equity;
        let mut running_max = initial_equity;
        let mut max_dd = 0.0_f64;
        let mut min_eq = initial_equity;

        for &r in row {
            let mult = (1.0 + r).max(0.0);
            eq *= mult;
            if eq > running_max {
                running_max = eq;
            }
            if eq < min_eq {
                min_eq = eq;
            }
            if running_max > 0.0 {
                let dd = (running_max - eq) / running_max;
                if dd > max_dd {
                    max_dd = dd;
                }
            }
        }

        out_final_eqs[sim] = eq;
        out_max_dds[sim] = max_dd * 100.0;
        if max_dd >= ruin_drawdown_pct || min_eq < ruin_barrier {
            ruin_count += 1;
        }
    }

    unsafe {
        *out_ruin_count_ptr = ruin_count;
    }
    0
}

struct SplitMix64 {
    state: u64,
}

impl SplitMix64 {
    #[inline]
    fn new(seed: u64) -> Self {
        Self { state: seed }
    }
    #[inline]
    fn next_u64(&mut self) -> u64 {
        self.state = self.state.wrapping_add(0x9e3779b97f4a7c15);
        let mut z = self.state;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
        z ^ (z >> 31)
    }
    #[inline]
    fn next_usize(&mut self, bound: usize) -> usize {
        (self.next_u64() as usize) % bound
    }
}

#[no_mangle]
pub extern "C" fn monika_monte_carlo_simulate_f64(
    returns_ptr: *const f64,
    n_trades: usize,
    num_simulations: usize,
    initial_equity: f64,
    ruin_drawdown_pct: f64,
    mode_code: u32,
    block_size: usize,
    seed: u64,
    out_max_dds_ptr: *mut f64,
    out_final_eqs_ptr: *mut f64,
    out_ruin_count_ptr: *mut usize,
) -> i32 {
    if returns_ptr.is_null()
        || out_max_dds_ptr.is_null()
        || out_final_eqs_ptr.is_null()
        || out_ruin_count_ptr.is_null()
        || n_trades == 0
        || num_simulations == 0
    {
        return -1;
    }
    let returns = unsafe { slice::from_raw_parts(returns_ptr, n_trades) };
    let out_max_dds = unsafe { slice::from_raw_parts_mut(out_max_dds_ptr, num_simulations) };
    let out_final_eqs = unsafe { slice::from_raw_parts_mut(out_final_eqs_ptr, num_simulations) };

    let mut rng = SplitMix64::new(seed ^ 0xA5A5_5A5A_F0F0_0F0F);
    let mut buf = returns.to_vec();
    let ruin_barrier = initial_equity * (1.0 - ruin_drawdown_pct);
    let mut ruin_count: usize = 0;
    let b_size = block_size.max(2);

    for sim in 0..num_simulations {
        let mut eq = initial_equity;
        let mut running_max = initial_equity;
        let mut max_dd = 0.0_f64;
        let mut min_eq = initial_equity;

        if mode_code == 0 {
            // Permutation (Fisher-Yates in-place shuffle)
            for i in (1..n_trades).rev() {
                let j = rng.next_usize(i + 1);
                buf.swap(i, j);
            }
            for &r in &buf {
                let mult = (1.0 + r).max(0.0);
                eq *= mult;
                if eq > running_max {
                    running_max = eq;
                }
                if eq < min_eq {
                    min_eq = eq;
                }
                if running_max > 0.0 {
                    let dd = (running_max - eq) / running_max;
                    if dd > max_dd {
                        max_dd = dd;
                    }
                }
            }
        } else if mode_code == 1 {
            // Bootstrap with replacement
            for _ in 0..n_trades {
                let r = returns[rng.next_usize(n_trades)];
                let mult = (1.0 + r).max(0.0);
                eq *= mult;
                if eq > running_max {
                    running_max = eq;
                }
                if eq < min_eq {
                    min_eq = eq;
                }
                if running_max > 0.0 {
                    let dd = (running_max - eq) / running_max;
                    if dd > max_dd {
                        max_dd = dd;
                    }
                }
            }
        } else {
            // Circular Block Bootstrap
            let mut generated = 0usize;
            while generated < n_trades {
                let start_idx = rng.next_usize(n_trades);
                for b in 0..b_size {
                    if generated >= n_trades {
                        break;
                    }
                    let r = returns[(start_idx + b) % n_trades];
                    let mult = (1.0 + r).max(0.0);
                    eq *= mult;
                    if eq > running_max {
                        running_max = eq;
                    }
                    if eq < min_eq {
                        min_eq = eq;
                    }
                    if running_max > 0.0 {
                        let dd = (running_max - eq) / running_max;
                        if dd > max_dd {
                            max_dd = dd;
                        }
                    }
                    generated += 1;
                }
            }
        }

        out_final_eqs[sim] = eq;
        out_max_dds[sim] = max_dd * 100.0;
        if max_dd >= ruin_drawdown_pct || min_eq < ruin_barrier {
            ruin_count += 1;
        }
    }

    unsafe {
        *out_ruin_count_ptr = ruin_count;
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_cscv_pbo_from_chunks_f64(
    chunk_sums_ptr: *const f64,
    chunk_sq_sums_ptr: *const f64,
    chunk_counts_ptr: *const usize,
    n_partitions: usize,
    n_strats: usize,
    is_combos_ptr: *const usize,
    n_combos: usize,
    half_s: usize,
    out_oos_ranks_ptr: *mut f64,
) -> isize {
    if chunk_sums_ptr.is_null()
        || chunk_sq_sums_ptr.is_null()
        || chunk_counts_ptr.is_null()
        || is_combos_ptr.is_null()
        || out_oos_ranks_ptr.is_null()
    {
        return -1;
    }
    let chunk_sums = unsafe { slice::from_raw_parts(chunk_sums_ptr, n_partitions * n_strats) };
    let chunk_sq_sums = unsafe { slice::from_raw_parts(chunk_sq_sums_ptr, n_partitions * n_strats) };
    let chunk_counts = unsafe { slice::from_raw_parts(chunk_counts_ptr, n_partitions) };
    let is_combos = unsafe { slice::from_raw_parts(is_combos_ptr, n_combos * half_s) };
    let out_ranks = unsafe { slice::from_raw_parts_mut(out_oos_ranks_ptr, n_combos) };

    // Precompute total sums across all partitions per strategy
    let mut tot_sums = vec![0.0_f64; n_strats];
    let mut tot_sq_sums = vec![0.0_f64; n_strats];
    let mut tot_count: usize = 0;
    for c in 0..n_partitions {
        tot_count += chunk_counts[c];
        let base = c * n_strats;
        for j in 0..n_strats {
            tot_sums[j] += chunk_sums[base + j];
            tot_sq_sums[j] += chunk_sq_sums[base + j];
        }
    }

    let mut is_sum = vec![0.0_f64; n_strats];
    let mut is_sq = vec![0.0_f64; n_strats];
    let mut oos_sr = vec![f64::NEG_INFINITY; n_strats];
    let mut underperforming: isize = 0;

    for combo_idx in 0..n_combos {
        is_sum.fill(0.0);
        is_sq.fill(0.0);
        let mut is_n: usize = 0;
        let combo_slice = &is_combos[combo_idx * half_s..(combo_idx + 1) * half_s];
        for &c_idx in combo_slice {
            is_n += chunk_counts[c_idx];
            let base = c_idx * n_strats;
            for j in 0..n_strats {
                is_sum[j] += chunk_sums[base + j];
                is_sq[j] += chunk_sq_sums[base + j];
            }
        }
        let oos_n = tot_count - is_n;
        let is_nf = is_n as f64;
        let oos_nf = oos_n as f64;

        let mut best_is_strat: usize = 0;
        let mut best_is_sr = f64::NEG_INFINITY;

        for j in 0..n_strats {
            let mean_is = is_sum[j] / is_nf;
            let var_is = ((is_sq[j] - (is_sum[j] * mean_is)) / (is_nf - 1.0)).max(0.0);
            let std_is = var_is.sqrt();
            let sr_is = if std_is > 1e-12 { mean_is / std_is } else { f64::NEG_INFINITY };
            if sr_is > best_is_sr {
                best_is_sr = sr_is;
                best_is_strat = j;
            }

            let sum_oos = tot_sums[j] - is_sum[j];
            let sq_oos = tot_sq_sums[j] - is_sq[j];
            let mean_oos = sum_oos / oos_nf;
            let var_oos = ((sq_oos - (sum_oos * mean_oos)) / (oos_nf - 1.0)).max(0.0);
            let std_oos = var_oos.sqrt();
            oos_sr[j] = if std_oos > 1e-12 { mean_oos / std_oos } else { f64::NEG_INFINITY };
        }

        let target_oos = oos_sr[best_is_strat];
        let mut valid_count = 0usize;
        let mut le_count = 0usize;
        for &val in &oos_sr {
            if val.is_finite() {
                valid_count += 1;
                if val <= target_oos {
                    le_count += 1;
                }
            }
        }
        let rank = if valid_count > 0 {
            (le_count as f64) / (valid_count as f64)
        } else {
            0.5
        };
        out_ranks[combo_idx] = rank;
        if rank <= 0.50 {
            underperforming += 1;
        }
    }

    underperforming
}

#[no_mangle]
pub extern "C" fn monika_ts_rank_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    if arr_ptr.is_null() || out_ptr.is_null() || len < window || window == 0 {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    let w_f = window as f64;
    for t in (window - 1)..len {
        let win_start = t + 1 - window;
        let last = arr[t];
        if !last.is_finite() {
            out[t] = f64::NAN;
            continue;
        }

        let mut has_nan = false;
        let mut count_less = 0usize;
        let mut count_eq = 0usize;

        for i in win_start..=t {
            let v = arr[i];
            if !v.is_finite() {
                has_nan = true;
                break;
            }
            if v < last {
                count_less += 1;
            } else if v == last {
                count_eq += 1;
            }
        }

        if has_nan {
            out[t] = f64::NAN;
        } else {
            out[t] = (count_less as f64 + 0.5 * (count_eq as f64 + 1.0)) / w_f;
        }
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_decay_linear_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    if arr_ptr.is_null() || out_ptr.is_null() || len < window || window == 0 {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    let sum_w = (window * (window + 1) / 2) as f64;

    for t in (window - 1)..len {
        let win_start = t + 1 - window;
        let mut has_nan = false;
        let mut weighted_sum = 0.0_f64;

        for k in 0..window {
            let v = arr[win_start + k];
            if !v.is_finite() {
                has_nan = true;
                break;
            }
            let w = (k + 1) as f64;
            weighted_sum += v * w;
        }

        if has_nan {
            out[t] = f64::NAN;
        } else {
            out[t] = weighted_sum / sum_w;
        }
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_rolling_corr_f64(
    x_ptr: *const f64,
    y_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    if x_ptr.is_null() || y_ptr.is_null() || out_ptr.is_null() || len < window || window < 2 {
        return -1;
    }
    let x = unsafe { slice::from_raw_parts(x_ptr, len) };
    let y = unsafe { slice::from_raw_parts(y_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    let w_f = window as f64;
    let denom_deg = (window - 1) as f64;

    for t in (window - 1)..len {
        let win_start = t + 1 - window;
        let mut has_nan = false;
        let mut sum_x = 0.0_f64;
        let mut sum_y = 0.0_f64;

        for i in win_start..=t {
            let xi = x[i];
            let yi = y[i];
            if !xi.is_finite() || !yi.is_finite() {
                has_nan = true;
                break;
            }
            sum_x += xi;
            sum_y += yi;
        }

        if has_nan {
            out[t] = f64::NAN;
            continue;
        }

        let mean_x = sum_x / w_f;
        let mean_y = sum_y / w_f;

        let mut var_x = 0.0_f64;
        let mut var_y = 0.0_f64;
        let mut cov_xy = 0.0_f64;

        for i in win_start..=t {
            let dx = x[i] - mean_x;
            let dy = y[i] - mean_y;
            var_x += dx * dx;
            var_y += dy * dy;
            cov_xy += dx * dy;
        }

        let var_x_sample = var_x / denom_deg;
        let var_y_sample = var_y / denom_deg;

        if var_x_sample <= 1e-14 || var_y_sample <= 1e-14 {
            out[t] = f64::NAN;
        } else {
            let std_prod = (var_x_sample * var_y_sample).sqrt();
            let cov_sample = cov_xy / denom_deg;
            let corr = (cov_sample / std_prod).clamp(-1.0, 1.0);
            out[t] = corr;
        }
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_sma_f64(
    arr_ptr: *const f64,
    len: usize,
    period: usize,
    out_ptr: *mut f64,
) -> i32 {
    if arr_ptr.is_null() || out_ptr.is_null() || len < period || period == 0 {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(period - 1) {
        out[i] = f64::NAN;
    }

    let p_f = period as f64;
    let mut sum = 0.0_f64;
    for i in 0..period {
        sum += arr[i];
    }
    out[period - 1] = sum / p_f;

    for i in period..len {
        sum += arr[i] - arr[i - period];
        out[i] = sum / p_f;
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_ema_f64(
    arr_ptr: *const f64,
    len: usize,
    period: usize,
    out_ptr: *mut f64,
) -> i32 {
    if arr_ptr.is_null() || out_ptr.is_null() || len < period || period == 0 {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(period - 1) {
        out[i] = f64::NAN;
    }

    let alpha = 2.0_f64 / (period as f64 + 1.0_f64);
    let mut curr = arr[0];

    for t in 1..(period - 1) {
        curr = alpha * arr[t] + (1.0_f64 - alpha) * curr;
    }

    for t in (period - 1)..len {
        curr = alpha * arr[t] + (1.0_f64 - alpha) * curr;
        out[t] = curr;
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_rsi_f64(
    arr_ptr: *const f64,
    len: usize,
    period: usize,
    out_ptr: *mut f64,
) -> i32 {
    if arr_ptr.is_null() || out_ptr.is_null() || len < period || period == 0 {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(period - 1) {
        out[i] = f64::NAN;
    }

    let alpha = 1.0_f64 / (period as f64);
    let mut curr_up = 0.0_f64;
    let mut curr_dn = 0.0_f64;

    for t in 1..len {
        let diff = arr[t] - arr[t - 1];
        let up = if diff > 0.0 { diff } else { 0.0 };
        let dn = if diff < 0.0 { -diff } else { 0.0 };
        curr_up = alpha * up + (1.0_f64 - alpha) * curr_up;
        curr_dn = alpha * dn + (1.0_f64 - alpha) * curr_dn;

        if t >= period - 1 {
            if curr_dn == 0.0 {
                out[t] = 100.0;
            } else {
                let rs = curr_up / curr_dn;
                out[t] = 100.0 - (100.0 / (1.0 + rs));
            }
        }
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_atr_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    period: usize,
    out_ptr: *mut f64,
) -> i32 {
    if highs_ptr.is_null() || lows_ptr.is_null() || closes_ptr.is_null() || out_ptr.is_null() || len < period || period == 0 {
        return -1;
    }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(period - 1) {
        out[i] = 0.0;
    }

    let mut tr_sum = 0.0_f64;
    let mut prev_atr = 0.0_f64;
    let p_f = period as f64;

    for i in 0..len {
        let h = highs[i];
        let l = lows[i];
        let tr = if i == 0 {
            h - l
        } else {
            let cp = closes[i - 1];
            (h - l).max((h - cp).abs()).max((l - cp).abs())
        };

        if i < period {
            tr_sum += tr;
            if i == period - 1 {
                prev_atr = tr_sum / p_f;
                out[i] = prev_atr;
            }
        } else {
            prev_atr = (prev_atr * (p_f - 1.0) + tr) / p_f;
            out[i] = prev_atr;
        }
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_bollinger_bands_f64(
    arr_ptr: *const f64,
    len: usize,
    period: usize,
    num_std: f64,
    out_mid_ptr: *mut f64,
    out_upper_ptr: *mut f64,
    out_lower_ptr: *mut f64,
) -> i32 {
    if arr_ptr.is_null() || out_mid_ptr.is_null() || out_upper_ptr.is_null() || out_lower_ptr.is_null() || len < period || period == 0 {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out_mid = unsafe { slice::from_raw_parts_mut(out_mid_ptr, len) };
    let out_upper = unsafe { slice::from_raw_parts_mut(out_upper_ptr, len) };
    let out_lower = unsafe { slice::from_raw_parts_mut(out_lower_ptr, len) };

    for i in 0..(period - 1) {
        out_mid[i] = f64::NAN;
        out_upper[i] = f64::NAN;
        out_lower[i] = f64::NAN;
    }

    let p_f = period as f64;

    for i in (period - 1)..len {
        let start = i + 1 - period;
        let mut sum = 0.0_f64;
        let mut sq_sum = 0.0_f64;
        for k in start..=i {
            let v = arr[k];
            sum += v;
            sq_sum += v * v;
        }
        let mean = sum / p_f;
        let var = ((sq_sum / p_f) - (mean * mean)).max(0.0);
        let std = var.sqrt();

        out_mid[i] = mean;
        out_upper[i] = mean + num_std * std;
        out_lower[i] = mean - num_std * std;
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_find_fvg_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    atr_ptr: *const f64,
    len: usize,
    min_atr_factor: f64,
    out_indices_ptr: *mut usize,
    out_types_ptr: *mut u8,
    out_gap_high_ptr: *mut f64,
    out_gap_low_ptr: *mut f64,
    out_filled_idx_ptr: *mut isize,
) -> isize {
    if highs_ptr.is_null()
        || lows_ptr.is_null()
        || atr_ptr.is_null()
        || out_indices_ptr.is_null()
        || out_types_ptr.is_null()
        || out_gap_high_ptr.is_null()
        || out_gap_low_ptr.is_null()
        || out_filled_idx_ptr.is_null()
        || len < 3
    {
        return -1;
    }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let atr = unsafe { slice::from_raw_parts(atr_ptr, len) };

    let out_indices = unsafe { slice::from_raw_parts_mut(out_indices_ptr, len) };
    let out_types = unsafe { slice::from_raw_parts_mut(out_types_ptr, len) };
    let out_gap_high = unsafe { slice::from_raw_parts_mut(out_gap_high_ptr, len) };
    let out_gap_low = unsafe { slice::from_raw_parts_mut(out_gap_low_ptr, len) };
    let out_filled_idx = unsafe { slice::from_raw_parts_mut(out_filled_idx_ptr, len) };

    let mut count = 0usize;

    for i in 0..(len - 2) {
        let c1_h = highs[i];
        let c1_l = lows[i];
        let c3_h = highs[i + 2];
        let c3_l = lows[i + 2];
        let current_atr = atr[i + 2];

        // Bullish FVG: candle_3_low > candle_1_high
        if c3_l > c1_h {
            let gap_low = c1_h;
            let gap_high = c3_l;
            let gap_size = gap_high - gap_low;

            if gap_size >= current_atr * min_atr_factor {
                let gap_mid = (gap_high + gap_low) / 2.0;
                let mut filled: isize = -1;
                for j in (i + 3)..len {
                    if lows[j] <= gap_mid {
                        filled = j as isize;
                        break;
                    }
                }
                out_indices[count] = i + 2;
                out_types[count] = 1; // 1 = bullish
                out_gap_high[count] = gap_high;
                out_gap_low[count] = gap_low;
                out_filled_idx[count] = filled;
                count += 1;
            }
        } else if c3_h < c1_l {
            // Bearish FVG: candle_3_high < candle_1_low
            let gap_high = c1_l;
            let gap_low = c3_h;
            let gap_size = gap_high - gap_low;

            if gap_size >= current_atr * min_atr_factor {
                let gap_mid = (gap_high + gap_low) / 2.0;
                let mut filled: isize = -1;
                for j in (i + 3)..len {
                    if highs[j] >= gap_mid {
                        filled = j as isize;
                        break;
                    }
                }
                out_indices[count] = i + 2;
                out_types[count] = 2; // 2 = bearish
                out_gap_high[count] = gap_high;
                out_gap_low[count] = gap_low;
                out_filled_idx[count] = filled;
                count += 1;
            }
        }
    }

    count as isize
}

#[no_mangle]
pub extern "C" fn monika_yang_zhang_f64(
    opens_ptr: *const f64,
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    if opens_ptr.is_null()
        || highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || out_ptr.is_null()
        || len < window + 1
        || window < 2
    {
        return -1;
    }
    let opens = unsafe { slice::from_raw_parts(opens_ptr, len) };
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..len {
        out[i] = f64::NAN;
    }

    let n = window;
    let n_f = n as f64;
    let k = 0.34 / (1.34 + ((n_f + 1.0) / (n_f - 1.0)));

    let mut log_oc = vec![0.0_f64; len];
    let mut log_co = vec![0.0_f64; len];
    let mut rs_term = vec![0.0_f64; len];

    for i in 0..len {
        let op = opens[i].max(1e-6);
        let hp = highs[i].max(op);
        let lp = lows[i].max(1e-6);
        let cp = closes[i].max(1e-6);

        log_oc[i] = (cp / (op + 1e-12)).ln();

        if i > 0 {
            let cp_prev = closes[i - 1].max(1e-6);
            log_co[i] = (op / (cp_prev + 1e-12)).ln();
        }

        let lho = (hp / (op + 1e-12)).ln();
        let llo = (lp / (op + 1e-12)).ln();
        let lhc = (hp / (cp + 1e-12)).ln();
        let llc = (lp / (cp + 1e-12)).ln();
        rs_term[i] = lho * lhc + llo * llc;
    }

    for i in n..len {
        let mut rs_sum = 0.0_f64;
        let mut co_sum = 0.0_f64;
        let mut oc_sum = 0.0_f64;
        for j in (i - n + 1)..=i {
            rs_sum += rs_term[j];
            co_sum += log_co[j];
            oc_sum += log_oc[j];
        }
        let rs_mean = rs_sum / n_f;
        let co_mean = co_sum / n_f;
        let oc_mean = oc_sum / n_f;

        let mut co_var_sum = 0.0_f64;
        let mut oc_var_sum = 0.0_f64;
        for j in (i - n + 1)..=i {
            let d_co = log_co[j] - co_mean;
            co_var_sum += d_co * d_co;
            let d_oc = log_oc[j] - oc_mean;
            oc_var_sum += d_oc * d_oc;
        }
        let co_var = co_var_sum / (n_f - 1.0);
        let oc_var = oc_var_sum / (n_f - 1.0);

        let yz_var = co_var + (oc_var * k) + (rs_mean * (1.0 - k));
        out[i] = if yz_var > 0.0 { yz_var.sqrt() } else { 0.0 };
    }

    0
}

#[no_mangle]
pub extern "C" fn monika_stochastic_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    k_period: usize,
    d_period: usize,
    out_k_ptr: *mut f64,
    out_d_ptr: *mut f64,
) -> i32 {
    if highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || out_k_ptr.is_null()
        || out_d_ptr.is_null()
        || len < k_period
        || k_period == 0
        || d_period == 0
    {
        return -1;
    }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out_k = unsafe { slice::from_raw_parts_mut(out_k_ptr, len) };
    let out_d = unsafe { slice::from_raw_parts_mut(out_d_ptr, len) };

    for i in 0..len {
        out_k[i] = f64::NAN;
        out_d[i] = f64::NAN;
    }

    for i in (k_period - 1)..len {
        let mut min_l = f64::INFINITY;
        let mut max_h = f64::NEG_INFINITY;
        for j in (i - k_period + 1)..=i {
            if lows[j] < min_l {
                min_l = lows[j];
            }
            if highs[j] > max_h {
                max_h = highs[j];
            }
        }
        let diff = max_h - min_l;
        out_k[i] = if diff.abs() > 1e-12 {
            100.0 * (closes[i] - min_l) / diff
        } else {
            50.0
        };
    }

    let min_d_idx = k_period - 1 + d_period - 1;
    if len > min_d_idx {
        for i in min_d_idx..len {
            let mut sum_k = 0.0_f64;
            for j in (i - d_period + 1)..=i {
                sum_k += out_k[j];
            }
            out_d[i] = sum_k / (d_period as f64);
        }
    }

    0
}

#[no_mangle]
pub extern "C" fn monika_macd_f64(
    closes_ptr: *const f64,
    len: usize,
    fast_period: usize,
    slow_period: usize,
    signal_period: usize,
    out_macd_ptr: *mut f64,
    out_signal_ptr: *mut f64,
    out_hist_ptr: *mut f64,
) -> i32 {
    if closes_ptr.is_null()
        || out_macd_ptr.is_null()
        || out_signal_ptr.is_null()
        || out_hist_ptr.is_null()
        || len < slow_period
        || fast_period == 0
        || slow_period <= fast_period
        || signal_period == 0
    {
        return -1;
    }
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out_macd = unsafe { slice::from_raw_parts_mut(out_macd_ptr, len) };
    let out_signal = unsafe { slice::from_raw_parts_mut(out_signal_ptr, len) };
    let out_hist = unsafe { slice::from_raw_parts_mut(out_hist_ptr, len) };

    for i in 0..len {
        out_macd[i] = f64::NAN;
        out_signal[i] = f64::NAN;
        out_hist[i] = f64::NAN;
    }

    let fast_alpha = 2.0_f64 / (fast_period as f64 + 1.0_f64);
    let slow_alpha = 2.0_f64 / (slow_period as f64 + 1.0_f64);
    let signal_alpha = 2.0_f64 / (signal_period as f64 + 1.0_f64);

    let mut fast_curr = closes[0];
    let mut slow_curr = closes[0];

    let mut fast_ema = vec![f64::NAN; len];

    for t in 1..(fast_period - 1) {
        fast_curr = fast_alpha * closes[t] + (1.0_f64 - fast_alpha) * fast_curr;
    }
    for t in (fast_period - 1)..len {
        fast_curr = fast_alpha * closes[t] + (1.0_f64 - fast_alpha) * fast_curr;
        fast_ema[t] = fast_curr;
    }

    for t in 1..(slow_period - 1) {
        slow_curr = slow_alpha * closes[t] + (1.0_f64 - slow_alpha) * slow_curr;
    }
    for t in (slow_period - 1)..len {
        slow_curr = slow_alpha * closes[t] + (1.0_f64 - slow_alpha) * slow_curr;
        out_macd[t] = fast_ema[t] - slow_curr;
    }

    let t0 = slow_period - 1;
    let mut sig_curr = out_macd[t0];

    for t in (t0 + 1)..(t0 + signal_period - 1) {
        if t < len {
            sig_curr = signal_alpha * out_macd[t] + (1.0_f64 - signal_alpha) * sig_curr;
        }
    }

    let sig_start = t0 + signal_period - 1;
    for t in sig_start..len {
        sig_curr = signal_alpha * out_macd[t] + (1.0_f64 - signal_alpha) * sig_curr;
        out_signal[t] = sig_curr;
        out_hist[t] = out_macd[t] - sig_curr;
    }

    0
}

#[no_mangle]
pub extern "C" fn monika_ts_argmax_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    if arr_ptr.is_null() || out_ptr.is_null() || len < window || window < 1 {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    for i in (window - 1)..len {
        let start = i - window + 1;
        let mut max_val = f64::NEG_INFINITY;
        let mut max_idx = 0usize;
        let mut has_nan = false;

        for offset in 0..window {
            let v = arr[start + offset];
            if v.is_nan() {
                has_nan = true;
                break;
            }
            if v > max_val {
                max_val = v;
                max_idx = offset;
            }
        }
        out[i] = if has_nan { f64::NAN } else { max_idx as f64 };
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_ts_argmin_f64(
    arr_ptr: *const f64,
    len: usize,
    window: usize,
    out_ptr: *mut f64,
) -> i32 {
    if arr_ptr.is_null() || out_ptr.is_null() || len < window || window < 1 {
        return -1;
    }
    let arr = unsafe { slice::from_raw_parts(arr_ptr, len) };
    let out = unsafe { slice::from_raw_parts_mut(out_ptr, len) };

    for i in 0..(window - 1) {
        out[i] = f64::NAN;
    }

    for i in (window - 1)..len {
        let start = i - window + 1;
        let mut min_val = f64::INFINITY;
        let mut min_idx = 0usize;
        let mut has_nan = false;

        for offset in 0..window {
            let v = arr[start + offset];
            if v.is_nan() {
                has_nan = true;
                break;
            }
            if v < min_val {
                min_val = v;
                min_idx = offset;
            }
        }
        out[i] = if has_nan { f64::NAN } else { min_idx as f64 };
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_donchian_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    len: usize,
    window: usize,
    out_upper_ptr: *mut f64,
    out_lower_ptr: *mut f64,
    out_mid_ptr: *mut f64,
) -> i32 {
    if highs_ptr.is_null()
        || lows_ptr.is_null()
        || out_upper_ptr.is_null()
        || out_lower_ptr.is_null()
        || out_mid_ptr.is_null()
        || len < window
        || window < 2
    {
        return -1;
    }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let out_upper = unsafe { slice::from_raw_parts_mut(out_upper_ptr, len) };
    let out_lower = unsafe { slice::from_raw_parts_mut(out_lower_ptr, len) };
    let out_mid = unsafe { slice::from_raw_parts_mut(out_mid_ptr, len) };

    for i in 0..(window - 1) {
        out_upper[i] = f64::NAN;
        out_lower[i] = f64::NAN;
        out_mid[i] = f64::NAN;
    }

    for i in (window - 1)..len {
        let start = i + 1 - window;
        let mut max_h = f64::NEG_INFINITY;
        let mut min_l = f64::INFINITY;
        let mut has_nan = false;

        for k in start..=i {
            let h = highs[k];
            let l = lows[k];
            if h.is_nan() || l.is_nan() {
                has_nan = true;
                break;
            }
            if h > max_h {
                max_h = h;
            }
            if l < min_l {
                min_l = l;
            }
        }

        if has_nan {
            out_upper[i] = f64::NAN;
            out_lower[i] = f64::NAN;
            out_mid[i] = f64::NAN;
        } else {
            out_upper[i] = max_h;
            out_lower[i] = min_l;
            out_mid[i] = (max_h + min_l) / 2.0;
        }
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_supertrend_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    period: usize,
    multiplier: f64,
    out_st_ptr: *mut f64,
    out_dir_ptr: *mut i32,
) -> i32 {
    if highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || out_st_ptr.is_null()
        || out_dir_ptr.is_null()
        || len < period
        || period < 2
        || multiplier <= 0.0
    {
        return -1;
    }
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out_st = unsafe { slice::from_raw_parts_mut(out_st_ptr, len) };
    let out_dir = unsafe { slice::from_raw_parts_mut(out_dir_ptr, len) };

    // Compute ATR via Wilder's smoothing
    let mut atr = vec![0.0_f64; len];
    let mut tr_sum = 0.0_f64;
    let mut prev_atr = 0.0_f64;
    let p_f = period as f64;

    for i in 0..len {
        let h = highs[i];
        let l = lows[i];
        let tr = if i == 0 {
            h - l
        } else {
            let cp = closes[i - 1];
            (h - l).max((h - cp).abs()).max((l - cp).abs())
        };

        if i < period {
            tr_sum += tr;
            if i == period - 1 {
                prev_atr = tr_sum / p_f;
                atr[i] = prev_atr;
            }
        } else {
            prev_atr = (prev_atr * (p_f - 1.0) + tr) / p_f;
            atr[i] = prev_atr;
        }
    }

    let start_idx = period - 1;
    for i in 0..start_idx {
        out_st[i] = f64::NAN;
        out_dir[i] = 1;
    }

    let mut final_upper = vec![0.0_f64; len];
    let mut final_lower = vec![0.0_f64; len];

    let hl2_0 = (highs[start_idx] + lows[start_idx]) / 2.0;
    let bu_0 = hl2_0 + multiplier * atr[start_idx];
    let bl_0 = hl2_0 - multiplier * atr[start_idx];
    final_upper[start_idx] = bu_0;
    final_lower[start_idx] = bl_0;

    if closes[start_idx] <= final_upper[start_idx] {
        out_st[start_idx] = final_upper[start_idx];
        out_dir[start_idx] = -1;
    } else {
        out_st[start_idx] = final_lower[start_idx];
        out_dir[start_idx] = 1;
    }

    for i in (start_idx + 1)..len {
        let hl2 = (highs[i] + lows[i]) / 2.0;
        let bu = hl2 + multiplier * atr[i];
        let bl = hl2 - multiplier * atr[i];

        if bu < final_upper[i - 1] || closes[i - 1] > final_upper[i - 1] {
            final_upper[i] = bu;
        } else {
            final_upper[i] = final_upper[i - 1];
        }

        if bl > final_lower[i - 1] || closes[i - 1] < final_lower[i - 1] {
            final_lower[i] = bl;
        } else {
            final_lower[i] = final_lower[i - 1];
        }

        let prev_st = out_st[i - 1];
        let prev_fu = final_upper[i - 1];

        if prev_st == prev_fu {
            if closes[i] <= final_upper[i] {
                out_st[i] = final_upper[i];
                out_dir[i] = -1;
            } else {
                out_st[i] = final_lower[i];
                out_dir[i] = 1;
            }
        } else {
            if closes[i] >= final_lower[i] {
                out_st[i] = final_lower[i];
                out_dir[i] = 1;
            } else {
                out_st[i] = final_upper[i];
                out_dir[i] = -1;
            }
        }
    }

    0
}

#[no_mangle]
pub extern "C" fn monika_find_order_blocks_f64(
    opens_ptr: *const f64,
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    atr: f64,
    out_indices_ptr: *mut usize,
    out_directions_ptr: *mut u8,
    out_price_high_ptr: *mut f64,
    out_price_low_ptr: *mut f64,
    out_confirmed_ptr: *mut usize,
    out_mitigated_ptr: *mut isize,
) -> isize {
    if opens_ptr.is_null()
        || highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || out_indices_ptr.is_null()
        || out_directions_ptr.is_null()
        || out_price_high_ptr.is_null()
        || out_price_low_ptr.is_null()
        || out_confirmed_ptr.is_null()
        || out_mitigated_ptr.is_null()
        || len < 10
        || atr <= 0.0
    {
        return -1;
    }

    let opens = unsafe { slice::from_raw_parts(opens_ptr, len) };
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };

    let out_indices = unsafe { slice::from_raw_parts_mut(out_indices_ptr, len) };
    let out_directions = unsafe { slice::from_raw_parts_mut(out_directions_ptr, len) };
    let out_price_high = unsafe { slice::from_raw_parts_mut(out_price_high_ptr, len) };
    let out_price_low = unsafe { slice::from_raw_parts_mut(out_price_low_ptr, len) };
    let out_confirmed = unsafe { slice::from_raw_parts_mut(out_confirmed_ptr, len) };
    let out_mitigated = unsafe { slice::from_raw_parts_mut(out_mitigated_ptr, len) };

    let mut count = 0usize;

    for i in 2..(len.saturating_sub(5)) {
        let c_open = opens[i];
        let c_close = closes[i];
        let c_high = highs[i];
        let c_low = lows[i];
        let impulse_end = (i + 5).min(len - 1);

        // Bullish OB: bearish candle followed by impulse bullish move
        if c_close < c_open {
            let body_size = c_open - c_close;
            let mut impulse_high = highs[i + 1];
            for k in (i + 2)..=impulse_end {
                if highs[k] > impulse_high {
                    impulse_high = highs[k];
                }
            }
            let impulse_move = impulse_high - c_high;

            if impulse_move > (body_size * 2.0).max(atr * 1.5) {
                let confirm_idx = (i + 10).min(len - 1);
                let mut post_impulse_low = lows[i + 1];
                for k in (i + 2)..=confirm_idx {
                    if lows[k] < post_impulse_low {
                        post_impulse_low = lows[k];
                    }
                }
                if post_impulse_low > c_low {
                    let ob_mid = (c_high + c_low) / 2.0;
                    let mut mitigated: isize = -1;
                    for k in (i + 1)..len {
                        if lows[k] <= ob_mid {
                            mitigated = k as isize;
                            break;
                        }
                    }

                    out_indices[count] = i;
                    out_directions[count] = 1; // 1 = bullish
                    out_price_high[count] = c_high;
                    out_price_low[count] = c_low;
                    out_confirmed[count] = confirm_idx;
                    out_mitigated[count] = mitigated;
                    count += 1;
                }
            }
        } else if c_close > c_open {
            // Bearish OB: bullish candle followed by impulse bearish move
            let body_size = c_close - c_open;
            let mut impulse_low = lows[i + 1];
            for k in (i + 2)..=impulse_end {
                if lows[k] < impulse_low {
                    impulse_low = lows[k];
                }
            }
            let impulse_move = c_low - impulse_low;

            if impulse_move > (body_size * 2.0).max(atr * 1.5) {
                let confirm_idx = (i + 10).min(len - 1);
                let mut post_impulse_high = highs[i + 1];
                for k in (i + 2)..=confirm_idx {
                    if highs[k] > post_impulse_high {
                        post_impulse_high = highs[k];
                    }
                }
                if post_impulse_high < c_high {
                    let ob_mid = (c_high + c_low) / 2.0;
                    let mut mitigated: isize = -1;
                    for k in (i + 1)..len {
                        if highs[k] >= ob_mid {
                            mitigated = k as isize;
                            break;
                        }
                    }

                    out_indices[count] = i;
                    out_directions[count] = 2; // 2 = bearish
                    out_price_high[count] = c_high;
                    out_price_low[count] = c_low;
                    out_confirmed[count] = confirm_idx;
                    out_mitigated[count] = mitigated;
                    count += 1;
                }
            }
        }
    }

    count as isize
}

#[no_mangle]
pub extern "C" fn monika_find_sr_zones_f64(
    prices_ptr: *const f64,
    timestamps_ptr: *const f64,
    len: usize,
    tolerance: f64,
    min_touches: usize,
    out_price_high_ptr: *mut f64,
    out_price_low_ptr: *mut f64,
    out_touches_ptr: *mut usize,
    out_last_touched_ptr: *mut f64,
) -> isize {
    if prices_ptr.is_null()
        || timestamps_ptr.is_null()
        || out_price_high_ptr.is_null()
        || out_price_low_ptr.is_null()
        || out_touches_ptr.is_null()
        || out_last_touched_ptr.is_null()
        || len == 0
    {
        return -1;
    }

    let prices = unsafe { slice::from_raw_parts(prices_ptr, len) };
    let timestamps = unsafe { slice::from_raw_parts(timestamps_ptr, len) };

    let out_price_high = unsafe { slice::from_raw_parts_mut(out_price_high_ptr, len) };
    let out_price_low = unsafe { slice::from_raw_parts_mut(out_price_low_ptr, len) };
    let out_touches = unsafe { slice::from_raw_parts_mut(out_touches_ptr, len) };
    let out_last_touched = unsafe { slice::from_raw_parts_mut(out_last_touched_ptr, len) };

    // Pair (price, timestamp) and sort by price ascending
    let mut points: Vec<(f64, f64)> = Vec::with_capacity(len);
    for i in 0..len {
        points.push((prices[i], timestamps[i]));
    }
    points.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));

    let mut used = vec![false; len];
    let mut zone_count = 0usize;

    for i in 0..len {
        if used[i] {
            continue;
        }

        let price_i = points[i].0;
        let ts_i = points[i].1;
        used[i] = true;

        let mut cluster_p_min = price_i;
        let mut cluster_p_max = price_i;
        let mut cluster_touches = 1usize;
        let mut cluster_last_ts = ts_i;

        for j in (i + 1)..len {
            if used[j] {
                continue;
            }
            let price_j = points[j].0;
            let ts_j = points[j].1;

            let denom = if price_i.abs() > 1e-8 { price_i.abs() } else { 1e-8 };
            if (price_j - price_i).abs() / denom <= tolerance {
                used[j] = true;
                cluster_touches += 1;
                if price_j < cluster_p_min { cluster_p_min = price_j; }
                if price_j > cluster_p_max { cluster_p_max = price_j; }
                if ts_j > cluster_last_ts { cluster_last_ts = ts_j; }
            } else {
                break;
            }
        }

        if cluster_touches >= min_touches {
            out_price_high[zone_count] = cluster_p_max;
            out_price_low[zone_count] = cluster_p_min;
            out_touches[zone_count] = cluster_touches;
            out_last_touched[zone_count] = cluster_last_ts;
            zone_count += 1;
        }
    }

    zone_count as isize
}

#[no_mangle]
pub extern "C" fn monika_detect_structure_breaks_f64(
    closes_ptr: *const f64,
    len: usize,
    swing_indices_ptr: *const usize,
    swing_prices_ptr: *const f64,
    swing_types_ptr: *const u8,
    n_swings: usize,
    out_break_indices_ptr: *mut usize,
    out_break_types_ptr: *mut u8,
    out_directions_ptr: *mut u8,
    out_prices_ptr: *mut f64,
) -> isize {
    if closes_ptr.is_null()
        || swing_indices_ptr.is_null()
        || swing_prices_ptr.is_null()
        || swing_types_ptr.is_null()
        || out_break_indices_ptr.is_null()
        || out_break_types_ptr.is_null()
        || out_directions_ptr.is_null()
        || out_prices_ptr.is_null()
        || len == 0
        || n_swings == 0
    {
        return -1;
    }

    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let swing_indices = unsafe { slice::from_raw_parts(swing_indices_ptr, n_swings) };
    let swing_prices = unsafe { slice::from_raw_parts(swing_prices_ptr, n_swings) };
    let swing_types = unsafe { slice::from_raw_parts(swing_types_ptr, n_swings) };

    let out_break_indices = unsafe { slice::from_raw_parts_mut(out_break_indices_ptr, n_swings) };
    let out_break_types = unsafe { slice::from_raw_parts_mut(out_break_types_ptr, n_swings) };
    let out_directions = unsafe { slice::from_raw_parts_mut(out_directions_ptr, n_swings) };
    let out_prices = unsafe { slice::from_raw_parts_mut(out_prices_ptr, n_swings) };

    // 0 = ranging, 1 = bullish, 2 = bearish
    let mut current_trend = 0u8;
    let mut last_high: Option<f64> = None;
    let mut last_high_idx: usize = 0;
    let mut last_low: Option<f64> = None;
    let mut last_low_idx: usize = 0;

    let mut break_count = 0usize;

    for s in 0..n_swings {
        let s_idx = swing_indices[s];
        let price = swing_prices[s];
        let typ = swing_types[s]; // 1 = high, 2 = low

        if typ == 1 {
            if let Some(lh) = last_high {
                if price > lh {
                    let start_i = last_high_idx;
                    let end_i = s_idx.min(len);
                    let mut break_idx: Option<usize> = None;

                    for c in start_i..end_i {
                        if closes[c] > lh {
                            break_idx = Some(c);
                            break;
                        }
                    }
                    if break_idx.is_none() {
                        for c in start_i..len {
                            if closes[c] > lh {
                                break_idx = Some(c);
                                break;
                            }
                        }
                    }

                    if let Some(b_idx) = break_idx {
                        let b_type = if current_trend == 2 { 2u8 } else { 1u8 }; // 2 = CHoCH, 1 = BOS
                        out_break_indices[break_count] = b_idx;
                        out_break_types[break_count] = b_type;
                        out_directions[break_count] = 1; // 1 = bullish
                        out_prices[break_count] = lh;
                        break_count += 1;
                        current_trend = 1;
                    }
                } else if price < lh {
                    current_trend = 2;
                }
            }
            last_high = Some(price);
            last_high_idx = s_idx;
        } else {
            if let Some(ll) = last_low {
                if price < ll {
                    let start_i = last_low_idx;
                    let end_i = s_idx.min(len);
                    let mut break_idx: Option<usize> = None;

                    for c in start_i..end_i {
                        if closes[c] < ll {
                            break_idx = Some(c);
                            break;
                        }
                    }
                    if break_idx.is_none() {
                        for c in start_i..len {
                            if closes[c] < ll {
                                break_idx = Some(c);
                                break;
                            }
                        }
                    }

                    if let Some(b_idx) = break_idx {
                        let b_type = if current_trend == 1 { 2u8 } else { 1u8 }; // 2 = CHoCH, 1 = BOS
                        out_break_indices[break_count] = b_idx;
                        out_break_types[break_count] = b_type;
                        out_directions[break_count] = 2; // 2 = bearish
                        out_prices[break_count] = ll;
                        break_count += 1;
                        current_trend = 2;
                    }
                } else if price > ll {
                    current_trend = 1;
                }
            }
            last_low = Some(price);
            last_low_idx = s_idx;
        }
    }

    break_count as isize
}

// ============================================================================
// PHASE 1, 2 & 3 ACCELERATOR EXTENSIONS
// ============================================================================

/// Fast Wick-to-Wick Implied FVG Detection (smc_advanced.py)
/// High-speed scan over contiguous High/Low arrays with zero DataFrame allocations.
#[no_mangle]
pub extern "C" fn monika_find_wick_fvg_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    len: usize,
    min_atr: f64,
    out_indices_ptr: *mut usize,
    out_types_ptr: *mut u8,       // 1 = bullish, 2 = bearish
    out_gap_lows_ptr: *mut f64,
    out_gap_highs_ptr: *mut f64,
    out_midpoints_ptr: *mut f64,
    max_out: usize,
) -> isize {
    if highs_ptr.is_null()
        || lows_ptr.is_null()
        || out_indices_ptr.is_null()
        || out_types_ptr.is_null()
        || out_gap_lows_ptr.is_null()
        || out_gap_highs_ptr.is_null()
        || out_midpoints_ptr.is_null()
        || len < 3
        || max_out == 0
    {
        return -1;
    }

    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let out_indices = unsafe { slice::from_raw_parts_mut(out_indices_ptr, max_out) };
    let out_types = unsafe { slice::from_raw_parts_mut(out_types_ptr, max_out) };
    let out_gap_lows = unsafe { slice::from_raw_parts_mut(out_gap_lows_ptr, max_out) };
    let out_gap_highs = unsafe { slice::from_raw_parts_mut(out_gap_highs_ptr, max_out) };
    let out_midpoints = unsafe { slice::from_raw_parts_mut(out_midpoints_ptr, max_out) };

    let atr_thresh = if min_atr > 0.0 { min_atr * 0.2 } else { 0.0 };
    let mut count = 0usize;

    for i in 2..len {
        if count >= max_out {
            break;
        }
        let c1_h = highs[i - 2];
        let c1_l = lows[i - 2];
        let c3_h = highs[i];
        let c3_l = lows[i];

        if !c1_h.is_finite() || !c1_l.is_finite() || !c3_h.is_finite() || !c3_l.is_finite() {
            continue;
        }

        // Bullish Implied FVG: c3.low > c1.high
        if c3_l > c1_h {
            let gap_size = c3_l - c1_h;
            if gap_size >= atr_thresh {
                out_indices[count] = i;
                out_types[count] = 1;
                out_gap_lows[count] = c1_h;
                out_gap_highs[count] = c3_l;
                out_midpoints[count] = (c1_h + c3_l) * 0.5;
                count += 1;
            }
        }
        // Bearish Implied FVG: c3.high < c1.low
        else if c3_h < c1_l {
            let gap_size = c1_l - c3_h;
            if gap_size >= atr_thresh {
                out_indices[count] = i;
                out_types[count] = 2;
                out_gap_lows[count] = c3_h;
                out_gap_highs[count] = c1_l;
                out_midpoints[count] = (c1_l + c3_h) * 0.5;
                count += 1;
            }
        }
    }

    count as isize
}

/// Dynamic Time Warping (DTW) Distance with Sakoe-Chiba constraint band.
/// O(N * 2R) time complexity with bounded linear matrix allocation.
#[no_mangle]
pub extern "C" fn monika_dtw_distance_f64(
    a_ptr: *const f64,
    a_len: usize,
    b_ptr: *const f64,
    b_len: usize,
    radius: usize,
    out_dist: *mut f64,
) -> i32 {
    if a_ptr.is_null() || b_ptr.is_null() || out_dist.is_null() || a_len == 0 || b_len == 0 {
        return -1;
    }

    let a = unsafe { slice::from_raw_parts(a_ptr, a_len) };
    let b = unsafe { slice::from_raw_parts(b_ptr, b_len) };

    let n = a_len;
    let m = b_len;
    let r = radius;

    let stride = m + 1;
    let mut dtw = vec![f64::INFINITY; (n + 1) * stride];
    dtw[0] = 0.0;

    for i in 1..=n {
        let j_lo = if i > r { i - r } else { 1 };
        let j_hi = (i + r).min(m);
        let a_val = a[i - 1];

        let row_curr = i * stride;
        let row_prev = (i - 1) * stride;

        for j in j_lo..=j_hi {
            let cost = (a_val - b[j - 1]).powi(2);
            let ins = dtw[row_prev + j];
            let del = dtw[row_curr + (j - 1)];
            let mch = dtw[row_prev + (j - 1)];

            let min_prev = ins.min(del).min(mch);
            dtw[row_curr + j] = cost + min_prev;
        }
    }

    let raw_dtw = dtw[n * stride + m];
    let norm = (raw_dtw.sqrt()) / (n.max(1) as f64).sqrt();
    unsafe {
        *out_dist = norm;
    }
    0
}

/// Wilder's Average Directional Index (ADX) & Directional Movement (+DI, -DI)
/// 100% numerical parity with compute_adx_polars
#[no_mangle]
pub extern "C" fn monika_adx_f64(
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    len: usize,
    period: usize,
    out_adx_ptr: *mut f64,
    out_plus_di_ptr: *mut f64,
    out_minus_di_ptr: *mut f64,
) -> i32 {
    if highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || out_adx_ptr.is_null()
        || out_plus_di_ptr.is_null()
        || out_minus_di_ptr.is_null()
        || len == 0
        || period < 1
        || len < period * 2
    {
        return -1;
    }

    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let out_adx = unsafe { slice::from_raw_parts_mut(out_adx_ptr, len) };
    let out_plus_di = unsafe { slice::from_raw_parts_mut(out_plus_di_ptr, len) };
    let out_minus_di = unsafe { slice::from_raw_parts_mut(out_minus_di_ptr, len) };

    out_adx.fill(0.0);
    out_plus_di.fill(0.0);
    out_minus_di.fill(0.0);

    let n = len;
    let p_float = period as f64;
    let trs_len = n - (period - 1);

    let mut valid_dm = vec![0.0; n - 1];
    let mut pos = vec![0.0; n - 1];
    let mut neg = vec![0.0; n - 1];

    for k in 0..(n - 1) {
        let h = highs[k + 1];
        let l = lows[k + 1];
        let c_prev = closes[k];

        let pdm = h.max(c_prev);
        let pdn = l.min(c_prev);
        valid_dm[k] = pdm - pdn;

        let diff_up = highs[k + 1] - highs[k];
        let diff_down = lows[k] - lows[k + 1];

        pos[k] = if diff_up > diff_down && diff_up > 0.0 { diff_up } else { 0.0 };
        neg[k] = if diff_down > diff_up && diff_down > 0.0 { diff_down } else { 0.0 };
    }

    let mut trs = vec![0.0; trs_len];
    let mut dip = vec![0.0; trs_len];
    let mut din = vec![0.0; trs_len];

    let mut sum_dm = 0.0;
    let mut sum_pos = 0.0;
    let mut sum_neg = 0.0;
    for k in 0..period {
        sum_dm += valid_dm[k];
        sum_pos += pos[k];
        sum_neg += neg[k];
    }
    trs[0] = sum_dm;
    dip[0] = sum_pos;
    din[0] = sum_neg;

    if trs_len > 1 {
        for i in 1..(trs_len - 1) {
            let dm_val = valid_dm[period - 1 + i];
            trs[i] = trs[i - 1] - (trs[i - 1] / p_float) + dm_val;

            let pos_val = pos[period - 1 + i];
            dip[i] = dip[i - 1] - (dip[i - 1] / p_float) + pos_val;

            let neg_val = neg[period - 1 + i];
            din[i] = din[i - 1] - (din[i - 1] / p_float) + neg_val;
        }
    }

    let mut dx = vec![0.0; trs_len];
    for i in 0..trs_len {
        let (dip_pct, din_pct) = if trs[i] != 0.0 {
            (100.0 * (dip[i] / trs[i]), 100.0 * (din[i] / trs[i]))
        } else {
            (0.0, 0.0)
        };
        let sum_di = dip_pct + din_pct;
        dx[i] = if sum_di != 0.0 {
            100.0 * (dip_pct - din_pct).abs() / sum_di
        } else {
            0.0
        };
    }

    let mut adx_series = vec![0.0; trs_len];
    let mut sum_dx = 0.0;
    for k in 0..period {
        sum_dx += dx[k];
    }
    adx_series[period] = sum_dx / p_float;

    for i in (period + 1)..trs_len {
        adx_series[i] = ((adx_series[i - 1] * (p_float - 1.0)) + dx[i - 1]) / p_float;
    }

    for k in (period - 1)..n {
        out_adx[k] = adx_series[k - (period - 1)];
    }

    if trs_len > 1 {
        for i in 1..(trs_len - 1) {
            if trs[i] != 0.0 && (i + period) < n {
                out_plus_di[i + period] = 100.0 * (dip[i] / trs[i]);
                out_minus_di[i + period] = 100.0 * (din[i] / trs[i]);
            }
        }
    }

    0
}

/// Equal Risk Contribution (ERC) Risk Parity via Cyclical Coordinate Descent
#[no_mangle]
pub extern "C" fn monika_solve_risk_parity_f64(
    cov_ptr: *const f64,
    n: usize,
    max_iter: usize,
    out_weights_ptr: *mut f64,
) -> i32 {
    if cov_ptr.is_null() || out_weights_ptr.is_null() || n == 0 {
        return -1;
    }

    if n == 1 {
        unsafe { *out_weights_ptr = 1.0; }
        return 0;
    }

    let cov = unsafe { slice::from_raw_parts(cov_ptr, n * n) };
    let out_weights = unsafe { slice::from_raw_parts_mut(out_weights_ptr, n) };

    let mut w = vec![1.0 / (n as f64); n];
    let b = 1.0 / (n as f64);

    let iters = if max_iter == 0 { 100 } else { max_iter };

    for _ in 0..iters {
        for i in 0..n {
            let mut cov_w_i = 0.0;
            let row_offset = i * n;
            for j in 0..n {
                cov_w_i += cov[row_offset + j] * w[j];
            }

            let a = cov[row_offset + i];
            let big_b = cov_w_i - a * w[i];
            let disc = big_b * big_b + 4.0 * a * b;

            if disc >= 0.0 && a > 1e-12 {
                w[i] = (-big_b + disc.sqrt()) / (2.0 * a);
            }
        }
    }

    let mut sum_w = 0.0;
    for i in 0..n {
        if w[i] < 1e-6 {
            w[i] = 1e-6;
        }
        sum_w += w[i];
    }

    if sum_w > 1e-12 {
        for i in 0..n {
            out_weights[i] = w[i] / sum_w;
        }
    } else {
        for i in 0..n {
            out_weights[i] = 1.0 / (n as f64);
        }
    }

    0
}

fn project_vector_bounded_simplex_rs(v: &[f64], upper_bounds: &[f64], out_w: &mut [f64]) {
    let n = v.len();
    if n == 0 {
        return;
    }
    let u_sum: f64 = upper_bounds.iter().sum();
    if u_sum < 1.0 - 1e-9 {
        if u_sum > 0.0 {
            for i in 0..n {
                out_w[i] = upper_bounds[i] / u_sum;
            }
        } else {
            out_w.fill(1.0 / (n as f64));
        }
        return;
    }

    let mut min_v = f64::INFINITY;
    let mut max_v = f64::NEG_INFINITY;
    for &val in v {
        if val < min_v { min_v = val; }
        if val > max_v { max_v = val; }
    }
    let mut low = min_v - 2.0;
    let mut high = max_v + 2.0;
    let mut mid = 0.0;

    for _ in 0..60 {
        mid = (low + high) * 0.5;
        let mut s = 0.0;
        for i in 0..n {
            let clipped = (v[i] - mid).clamp(0.0, upper_bounds[i]);
            s += clipped;
        }
        if (s - 1.0).abs() < 1e-12 {
            break;
        }
        if s > 1.0 {
            low = mid;
        } else {
            high = mid;
        }
    }

    let mut sum_w = 0.0;
    for i in 0..n {
        let clipped = (v[i] - mid).clamp(0.0, upper_bounds[i]);
        out_w[i] = clipped;
        sum_w += clipped;
    }
    if sum_w > 0.0 {
        for i in 0..n {
            out_w[i] /= sum_w;
        }
    } else {
        out_w.fill(1.0 / (n as f64));
    }
}

fn project_with_groups_rs(
    w_in: &[f64],
    asset_bounds: &[f64],
    group_indices: &[usize],
    group_caps: &[f64],
    num_groups: usize,
    n: usize,
    out_w: &mut [f64],
) {
    let mut temp = vec![0.0; n];
    project_vector_bounded_simplex_rs(w_in, asset_bounds, &mut temp);

    let mut headroom = vec![0.0; n];
    for _ in 0..20 {
        let mut violated = false;
        for grp in 0..num_groups {
            let cap = group_caps[grp];
            let mut grp_sum = 0.0;
            for i in 0..n {
                if group_indices[i] == grp {
                    grp_sum += temp[i];
                }
            }
            if grp_sum > cap + 1e-6 {
                violated = true;
                let excess = grp_sum - cap;
                let scale = cap / grp_sum;
                for i in 0..n {
                    if group_indices[i] == grp {
                        temp[i] *= scale;
                    }
                }

                let mut hr_sum = 0.0;
                let mut other_count = 0usize;
                for i in 0..n {
                    if group_indices[i] != grp {
                        let hr = (asset_bounds[i] - temp[i]).max(0.0);
                        headroom[i] = hr;
                        hr_sum += hr;
                        other_count += 1;
                    } else {
                        headroom[i] = 0.0;
                    }
                }

                if other_count > 0 {
                    if hr_sum > 1e-9 {
                        for i in 0..n {
                            if group_indices[i] != grp {
                                temp[i] += excess * (headroom[i] / hr_sum);
                            }
                        }
                    } else {
                        let share = excess / (other_count as f64);
                        for i in 0..n {
                            if group_indices[i] != grp {
                                temp[i] += share;
                            }
                        }
                    }
                }
            }
        }
        if !violated {
            break;
        }
    }

    project_vector_bounded_simplex_rs(&temp, asset_bounds, out_w);
}

/// Turnover-Aware Quadratic Utility Optimizer
/// min_w  - w'mu + lambda * w'Sigma w + gamma * ||w - w_prev||_1
/// subject to sum(w) = 1, 0 <= w_i <= asset_bounds[i], and group caps.
#[no_mangle]
pub extern "C" fn monika_solve_turnover_aware_f64(
    returns_ptr: *const f64,
    cov_ptr: *const f64,
    w_prev_ptr: *const f64,
    asset_bounds_ptr: *const f64,
    group_indices_ptr: *const usize,
    group_caps_ptr: *const f64,
    num_groups: usize,
    n: usize,
    churn_penalty: f64,
    lambda_risk: f64,
    max_iter: usize,
    out_weights_ptr: *mut f64,
) -> i32 {
    if returns_ptr.is_null()
        || cov_ptr.is_null()
        || w_prev_ptr.is_null()
        || asset_bounds_ptr.is_null()
        || group_indices_ptr.is_null()
        || group_caps_ptr.is_null()
        || out_weights_ptr.is_null()
        || n == 0
        || max_iter == 0
    {
        return -1;
    }

    let returns = unsafe { slice::from_raw_parts(returns_ptr, n) };
    let cov = unsafe { slice::from_raw_parts(cov_ptr, n * n) };
    let w_prev = unsafe { slice::from_raw_parts(w_prev_ptr, n) };
    let asset_bounds = unsafe { slice::from_raw_parts(asset_bounds_ptr, n) };
    let group_indices = unsafe { slice::from_raw_parts(group_indices_ptr, n) };
    let group_caps = unsafe { slice::from_raw_parts(group_caps_ptr, num_groups) };
    let out_weights = unsafe { slice::from_raw_parts_mut(out_weights_ptr, n) };

    let mut w = vec![0.0; n];
    project_with_groups_rs(w_prev, asset_bounds, group_indices, group_caps, num_groups, n, &mut w);

    let mut grad = vec![0.0; n];
    let mut w_next = vec![0.0; n];
    let lr = 0.02;

    for t in 0..max_iter {
        let step_size = lr / (1.0 + (t as f64) * 0.1).sqrt();

        for i in 0..n {
            let row = i * n;
            let mut sigma_w_i = 0.0;
            for j in 0..n {
                sigma_w_i += cov[row + j] * w[j];
            }
            let diff = w[i] - w_prev[i];
            let sign = if diff > 1e-12 {
                1.0
            } else if diff < -1e-12 {
                -1.0
            } else {
                0.0
            };

            grad[i] = -returns[i] + (2.0 * lambda_risk * sigma_w_i) + (churn_penalty * sign);
            w_next[i] = w[i] - step_size * grad[i];
        }

        project_with_groups_rs(&w_next, asset_bounds, group_indices, group_caps, num_groups, n, &mut w);
    }

    project_with_groups_rs(&w, asset_bounds, group_indices, group_caps, num_groups, n, out_weights);

    0
}

/// Correlation Edge Density Kernel
/// Computes pairwise Pearson correlation upper-triangle and returns density of pairs >= threshold
#[no_mangle]
pub extern "C" fn monika_correlation_edge_density_f64(
    matrix_ptr: *const f64,
    t_rows: usize,
    m_cols: usize,
    threshold: f64,
    out_density_ptr: *mut f64,
) -> i32 {
    if matrix_ptr.is_null() || out_density_ptr.is_null() || t_rows < 2 || m_cols < 2 {
        return -1;
    }

    let matrix = unsafe { slice::from_raw_parts(matrix_ptr, t_rows * m_cols) };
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
                let r = (cov / denom).abs();
                if r >= threshold {
                    high_corr_count += 1;
                }
            }
        }
    }

    if total_pairs == 0 {
        unsafe { *out_density_ptr = 0.0; }
    } else {
        unsafe { *out_density_ptr = (high_corr_count as f64) / (total_pairs as f64); }
    }

    0
}

/// Candle Resampling Kernel
/// Resamples continuous OHLCV arrays by integer aggregation factor (e.g. 4 for H1 -> H4)
#[no_mangle]
pub extern "C" fn monika_resample_candles_f64(
    timestamps_ptr: *const i64,
    opens_ptr: *const f64,
    highs_ptr: *const f64,
    lows_ptr: *const f64,
    closes_ptr: *const f64,
    volumes_ptr: *const f64,
    len: usize,
    factor: usize,
    out_timestamps_ptr: *mut i64,
    out_opens_ptr: *mut f64,
    out_highs_ptr: *mut f64,
    out_lows_ptr: *mut f64,
    out_closes_ptr: *mut f64,
    out_volumes_ptr: *mut f64,
    max_out: usize,
) -> isize {
    if timestamps_ptr.is_null()
        || opens_ptr.is_null()
        || highs_ptr.is_null()
        || lows_ptr.is_null()
        || closes_ptr.is_null()
        || volumes_ptr.is_null()
        || out_timestamps_ptr.is_null()
        || out_opens_ptr.is_null()
        || out_highs_ptr.is_null()
        || out_lows_ptr.is_null()
        || out_closes_ptr.is_null()
        || out_volumes_ptr.is_null()
        || len == 0
        || factor == 0
        || max_out == 0
    {
        return -1;
    }

    let timestamps = unsafe { slice::from_raw_parts(timestamps_ptr, len) };
    let opens = unsafe { slice::from_raw_parts(opens_ptr, len) };
    let highs = unsafe { slice::from_raw_parts(highs_ptr, len) };
    let lows = unsafe { slice::from_raw_parts(lows_ptr, len) };
    let closes = unsafe { slice::from_raw_parts(closes_ptr, len) };
    let volumes = unsafe { slice::from_raw_parts(volumes_ptr, len) };

    let out_ts = unsafe { slice::from_raw_parts_mut(out_timestamps_ptr, max_out) };
    let out_o = unsafe { slice::from_raw_parts_mut(out_opens_ptr, max_out) };
    let out_h = unsafe { slice::from_raw_parts_mut(out_highs_ptr, max_out) };
    let out_l = unsafe { slice::from_raw_parts_mut(out_lows_ptr, max_out) };
    let out_c = unsafe { slice::from_raw_parts_mut(out_closes_ptr, max_out) };
    let out_v = unsafe { slice::from_raw_parts_mut(out_volumes_ptr, max_out) };

    let mut out_count = 0usize;
    let mut i = 0usize;

    while i + factor <= len && out_count < max_out {
        let chunk_end = i + factor;
        let c_open = opens[i];
        let mut c_high = highs[i];
        let mut c_low = lows[i];
        let mut c_vol = 0.0;

        for k in i..chunk_end {
            if highs[k] > c_high { c_high = highs[k]; }
            if lows[k] < c_low { c_low = lows[k]; }
            c_vol += volumes[k];
        }

        let c_close = closes[chunk_end - 1];
        let c_ts = timestamps[chunk_end - 1];

        out_ts[out_count] = c_ts;
        out_o[out_count] = c_open;
        out_h[out_count] = c_high;
        out_l[out_count] = c_low;
        out_c[out_count] = c_close;
        out_v[out_count] = c_vol;

        out_count += 1;
        i += factor;
    }

    out_count as isize
}
