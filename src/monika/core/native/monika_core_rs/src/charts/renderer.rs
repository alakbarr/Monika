use super::canvas::{RgbCanvas, COL_BEAR, COL_BG, COL_BRIGHT, COL_BULL, COL_GRID, COL_MUTED, COL_SPINE};
use crate::error::ffi_guard_i32;
use crate::ffi_check::valid_ptr_len;
use super::font::{draw_pill, draw_text, text_width};
use super::png_encode::encode_png;

#[repr(C)]
pub struct CChartOverlayLine {
    pub values_ptr: *const f64,
    pub r: u8,
    pub g: u8,
    pub b: u8,
    pub thickness: u8,
    pub dashed: u8,
    pub _pad: [u8; 3],
}

#[repr(C)]
pub struct CChartZoneRect {
    pub start_bar: u32,
    pub end_bar: u32,
    pub price_low: f64,
    pub price_high: f64,
    pub r: u8,
    pub g: u8,
    pub b: u8,
    pub alpha: u8,
    pub _pad: [u8; 4],
    pub label_ptr: *const u8,
    pub label_len: usize,
}

#[repr(C)]
pub struct CChartHLine {
    pub price: f64,
    pub start_bar: u32,
    pub end_bar: u32,
    pub r: u8,
    pub g: u8,
    pub b: u8,
    pub dashed: u8,
    pub _pad: [u8; 4],
    pub label_ptr: *const u8,
    pub label_len: usize,
}

#[repr(C)]
pub struct CChartMarker {
    pub bar_idx: u32,
    pub kind: u8, // 0=X, 1=tri_up, 2=tri_down, 3=dot
    pub r: u8,
    pub g: u8,
    pub b: u8,
    pub price: f64,
}

#[repr(C)]
pub struct CChartCandlePanel {
    pub opens_ptr: *const f64,
    pub highs_ptr: *const f64,
    pub lows_ptr: *const f64,
    pub closes_ptr: *const f64,
    pub vols_ptr: *const f64,
    pub n_bars: usize,
    pub right_pad_bars: u32,
    pub show_volume: u8,
    pub price_decimals: u8,
    pub _pad: [u8; 2],
    pub title_ptr: *const u8,
    pub title_len: usize,
    pub overlays_ptr: *const CChartOverlayLine,
    pub n_overlays: usize,
    pub zones_ptr: *const CChartZoneRect,
    pub n_zones: usize,
    pub hlines_ptr: *const CChartHLine,
    pub n_hlines: usize,
    pub markers_ptr: *const CChartMarker,
    pub n_markers: usize,
}

fn fmt_price(v: f64, decimals: u8) -> String {
    let d = (decimals as usize).min(6);
    format!("{v:.prec$}", prec = d)
}

fn read_str_lossy(ptr: *const u8, len: usize) -> Option<String> {
    if len == 0 {
        return Some(String::new());
    }
    if !valid_ptr_len(ptr, len) {
        return None;
    }
    let bytes = unsafe { std::slice::from_raw_parts(ptr, len) };
    Some(String::from_utf8_lossy(bytes).into_owned())
}

fn draw_candle_panel(
    canvas: &mut RgbCanvas,
    px0: i32,
    py0: i32,
    pw: i32,
    ph: i32,
    panel: &CChartCandlePanel,
    font_scale: usize,
) -> Result<(), ()> {
    let title = read_str_lossy(panel.title_ptr, panel.title_len).ok_or(())?;
    canvas.stroke_rect(px0, py0, px0 + pw, py0 + ph, COL_SPINE);

    let header_h = (7 * font_scale as i32) + 12;
    if !title.is_empty() {
        draw_text(canvas, px0 + 10, py0 + 6, &title, COL_BRIGHT, font_scale);
    }

    if panel.n_bars == 0 {
        let msg = "NO DATA";
        let tw = text_width(msg, font_scale);
        draw_text(canvas, px0 + (pw - tw) / 2, py0 + ph / 2, msg, COL_MUTED, font_scale);
        return Ok(());
    }
    let n = panel.n_bars;
    if !valid_ptr_len(panel.opens_ptr, n)
        || !valid_ptr_len(panel.highs_ptr, n)
        || !valid_ptr_len(panel.lows_ptr, n)
        || !valid_ptr_len(panel.closes_ptr, n)
        || (panel.show_volume != 0 && !panel.vols_ptr.is_null() && !valid_ptr_len(panel.vols_ptr, n))
        || !valid_ptr_len(panel.overlays_ptr, panel.n_overlays)
        || !valid_ptr_len(panel.zones_ptr, panel.n_zones)
        || !valid_ptr_len(panel.hlines_ptr, panel.n_hlines)
        || !valid_ptr_len(panel.markers_ptr, panel.n_markers)
    {
        return Err(());
    }

    let opens = unsafe { std::slice::from_raw_parts(panel.opens_ptr, n) };
    let highs = unsafe { std::slice::from_raw_parts(panel.highs_ptr, n) };
    let lows = unsafe { std::slice::from_raw_parts(panel.lows_ptr, n) };
    let closes = unsafe { std::slice::from_raw_parts(panel.closes_ptr, n) };
    let overlays = if panel.n_overlays > 0 {
        unsafe { std::slice::from_raw_parts(panel.overlays_ptr, panel.n_overlays) }
    } else {
        &[]
    };
    let zones = if panel.n_zones > 0 {
        unsafe { std::slice::from_raw_parts(panel.zones_ptr, panel.n_zones) }
    } else {
        &[]
    };
    let hlines = if panel.n_hlines > 0 {
        unsafe { std::slice::from_raw_parts(panel.hlines_ptr, panel.n_hlines) }
    } else {
        &[]
    };
    let markers = if panel.n_markers > 0 {
        unsafe { std::slice::from_raw_parts(panel.markers_ptr, panel.n_markers) }
    } else {
        &[]
    };

    // Plot area inside panel
    let right_gutter = (font_scale as i32) * 58 + 16;
    let plot_x0 = px0 + 8;
    let plot_x1 = (px0 + pw - right_gutter).max(plot_x0 + 20);
    let plot_w = plot_x1 - plot_x0;
    let plot_y0 = py0 + header_h + 4;
    let plot_y1_all = (py0 + ph - 12).max(plot_y0 + 30);
    let has_vol = panel.show_volume != 0 && !panel.vols_ptr.is_null();
    let vol_h = if has_vol { ((plot_y1_all - plot_y0) / 5).max(16) } else { 0 };
    let price_y1 = plot_y1_all - vol_h - if has_vol { 6 } else { 0 };
    let price_h = (price_y1 - plot_y0).max(20);

    // Price range across candles + zones + hlines + markers
    let mut p_min = f64::INFINITY;
    let mut p_max = f64::NEG_INFINITY;
    for i in 0..n {
        if lows[i].is_finite() && lows[i] < p_min {
            p_min = lows[i];
        }
        if highs[i].is_finite() && highs[i] > p_max {
            p_max = highs[i];
        }
    }
    for z in zones {
        if z.price_low.is_finite() && z.price_low < p_min {
            p_min = z.price_low;
        }
        if z.price_high.is_finite() && z.price_high > p_max {
            p_max = z.price_high;
        }
    }
    for hl in hlines {
        if hl.price.is_finite() {
            if hl.price < p_min {
                p_min = hl.price;
            }
            if hl.price > p_max {
                p_max = hl.price;
            }
        }
    }
    if !p_min.is_finite() || !p_max.is_finite() {
        return Err(());
    }
    let span = (p_max - p_min).max(1e-6);
    p_min -= span * 0.06;
    p_max += span * 0.06;
    let p_span = p_max - p_min;

    let total_slots = (n + panel.right_pad_bars as usize).max(1);
    let bar_to_x = |idx: f64| -> i32 {
        plot_x0 + (((idx + 0.5) / (total_slots as f64)) * (plot_w as f64)).round() as i32
    };
    let price_to_y = |p: f64| -> i32 {
        let frac = ((p - p_min) / p_span).clamp(0.0, 1.0);
        price_y1 - (frac * (price_h as f64)).round() as i32
    };

    // Pre-collect right-gutter pills (hlines + live close) and deconflict vertically so zero overlap occurs!
    struct GutterPill {
        y: i32,
        text: String,
        bg: [u8; 3],
        fg: [u8; 3],
    }
    let mut pills: Vec<GutterPill> = Vec::new();
    for hl in hlines {
        if hl.price.is_finite() {
            let lbl = read_str_lossy(hl.label_ptr, hl.label_len).unwrap_or_default();
            if !lbl.is_empty() {
                pills.push(GutterPill {
                    y: price_to_y(hl.price),
                    text: lbl,
                    bg: [hl.r, hl.g, hl.b],
                    fg: COL_BG,
                });
            }
        }
    }
    let last_c = closes[n - 1];
    if last_c.is_finite() {
        let pill_col = if closes[n - 1] >= opens[n - 1] { COL_BULL } else { COL_BEAR };
        pills.push(GutterPill {
            y: price_to_y(last_c),
            text: fmt_price(last_c, panel.price_decimals),
            bg: pill_col,
            fg: COL_BRIGHT,
        });
    }
    let min_gap = (7 * font_scale as i32) + 8;
    pills.sort_by_key(|p| p.y);
    for i in 1..pills.len() {
        if pills[i].y < pills[i - 1].y + min_gap {
            pills[i].y = pills[i - 1].y + min_gap;
        }
    }
    // Clamp bottom up if pushed past price_y1
    let max_pill_y = (price_y1 - (7 * font_scale as i32) / 2).max(plot_y0);
    if let Some(last_p) = pills.last_mut() {
        if last_p.y > max_pill_y {
            last_p.y = max_pill_y;
        }
    }
    for i in (0..pills.len().saturating_sub(1)).rev() {
        if pills[i].y > pills[i + 1].y - min_gap {
            pills[i].y = (pills[i + 1].y - min_gap).max(plot_y0 + 6);
        }
    }

    // Horizontal grid + Y-axis price ticks (5 levels; suppress tick text if a colored pill occupies that band!)
    for g in 0..=4 {
        let frac = g as f64 / 4.0;
        let p_val = p_min + frac * p_span;
        let gy = price_to_y(p_val);
        canvas.draw_hline_dashed(plot_x0, plot_x1, gy, COL_GRID, 2, 4);
        let occluded = pills.iter().any(|p| (p.y - gy).abs() < min_gap);
        if !occluded {
            let lbl = fmt_price(p_val, panel.price_decimals);
            draw_text(canvas, plot_x1 + 6, gy - (7 * font_scale as i32) / 2, &lbl, COL_MUTED, font_scale);
        }
    }
    canvas.draw_vline(plot_x1, plot_y0, plot_y1_all, COL_SPINE);

    // 1. Zones (OB / FVG / TP / SL translucent boxes + crisp border; labels deferred above candles!)
    let mut zone_labels: Vec<(i32, i32, String, [u8; 3])> = Vec::new();
    for z in zones {
        if !z.price_low.is_finite() || !z.price_high.is_finite() {
            continue;
        }
        let sb = (z.start_bar as usize).min(total_slots);
        let eb = (z.end_bar as usize).min(total_slots).max(sb + 1);
        let x0 = bar_to_x(sb as f64 - 0.5);
        let x1 = bar_to_x(eb as f64 - 0.5).min(plot_x1);
        let y0 = price_to_y(z.price_high);
        let y1 = price_to_y(z.price_low).max(y0 + 2);
        let col = [z.r, z.g, z.b];
        canvas.blend_rect(x0, y0, x1, y1, col, z.alpha);
        canvas.stroke_rect(x0, y0, x1, y1, col);
        let lbl = read_str_lossy(z.label_ptr, z.label_len).unwrap_or_default();
        if !lbl.is_empty() {
            zone_labels.push((x0 + 6, y0 + 5, lbl, col));
        }
    }

    // 2. Volume bars
    if has_vol {
        let vols = unsafe { std::slice::from_raw_parts(panel.vols_ptr, n) };
        let mut vmax = 0.0_f64;
        for &v in vols {
            if v.is_finite() && v > vmax {
                vmax = v;
            }
        }
        if vmax > 0.0 {
            let bw = ((plot_w as f64 / total_slots as f64) * 0.65).floor().max(1.0) as i32;
            let half = bw / 2;
            for i in 0..n {
                let v = if vols[i].is_finite() && vols[i] > 0.0 { vols[i] } else { 0.0 };
                let vh = ((v / vmax) * (vol_h as f64)).round() as i32;
                let cx = bar_to_x(i as f64);
                let col = if closes[i] >= opens[i] { COL_BULL } else { COL_BEAR };
                canvas.blend_rect(cx - half, plot_y1_all - vh, cx + half + 1, plot_y1_all, col, 130);
            }
        }
    }

    // 3. Candlesticks
    let body_w = ((plot_w as f64 / total_slots as f64) * 0.68).floor().max(1.0) as i32;
    let half_bw = body_w / 2;
    for i in 0..n {
        if !opens[i].is_finite() || !highs[i].is_finite() || !lows[i].is_finite() || !closes[i].is_finite() {
            continue;
        }
        let cx = bar_to_x(i as f64);
        let y_hi = price_to_y(highs[i]);
        let y_lo = price_to_y(lows[i]);
        let y_op = price_to_y(opens[i]);
        let y_cl = price_to_y(closes[i]);
        let col = if closes[i] >= opens[i] { COL_BULL } else { COL_BEAR };
        canvas.draw_vline(cx, y_hi, y_lo, col);
        let top = y_op.min(y_cl);
        let bot = y_op.max(y_cl).max(top + 1);
        canvas.fill_rect(cx - half_bw, top, cx + half_bw + 1, bot, col);
    }

    // 4. Overlay lines (EMA / SMA / BB)
    for ov in overlays {
        if !valid_ptr_len(ov.values_ptr, n) {
            return Err(());
        }
        let vals = unsafe { std::slice::from_raw_parts(ov.values_ptr, n) };
        let col = [ov.r, ov.g, ov.b];
        let mut prev: Option<(i32, i32)> = None;
        for (i, &v) in vals.iter().enumerate() {
            if v.is_finite() {
                let pt = (bar_to_x(i as f64), price_to_y(v));
                if let Some((px, py)) = prev {
                    canvas.draw_line_thick(px, py, pt.0, pt.1, col, ov.thickness.max(1), ov.dashed != 0);
                }
                prev = Some(pt);
            } else {
                prev = None;
            }
        }
    }

    // 5. Horizontal lines (Entry / SL / TP / S/R Wall / BOS)
    for hl in hlines {
        if !hl.price.is_finite() {
            continue;
        }
        let sb = (hl.start_bar as usize).min(total_slots);
        let eb = (hl.end_bar as usize).min(total_slots).max(sb + 1);
        let x0 = bar_to_x(sb as f64 - 0.5);
        let x1 = bar_to_x(eb as f64 - 0.5).min(plot_x1);
        let y = price_to_y(hl.price);
        let col = [hl.r, hl.g, hl.b];
        if hl.dashed != 0 {
            canvas.draw_hline_dashed(x0, x1, y, col, 6, 4);
        } else {
            canvas.fill_rect(x0, y, x1, y + 2, col);
        }
    }

    // 5.5 Crisp zone labels drawn ABOVE candles with dark backdrop pill!
    for (lx, ly, lbl, col) in zone_labels {
        draw_pill(canvas, lx, ly, &lbl, COL_BG, col, font_scale.min(2));
    }

    // 6. Markers (SL pierce X, BUY/SELL entry triangles, swings)
    for m in markers {
        if !m.price.is_finite() {
            continue;
        }
        let cx = bar_to_x((m.bar_idx as usize).min(total_slots) as f64);
        let cy = price_to_y(m.price);
        canvas.draw_marker(cx, cy, [m.r, m.g, m.b], m.kind);
    }

    // 7. Deconflicted right-gutter pills (hlines + live close)
    for p in &pills {
        draw_pill(canvas, plot_x1 + 4, p.y - (7 * font_scale as i32) / 2, &p.text, p.bg, p.fg, font_scale.min(2));
    }

    Ok(())
}

fn write_png_out(png: &[u8], out_png_ptr: *mut u8, out_cap: usize, out_written_ptr: *mut usize) -> i32 {
    unsafe { *out_written_ptr = png.len() };
    if png.len() > out_cap {
        return -2;
    }
    unsafe {
        std::slice::from_raw_parts_mut(out_png_ptr, png.len()).copy_from_slice(png);
    }
    0
}

#[no_mangle]
pub extern "C" fn monika_render_candlestick_png_f64(
    panel_ptr: *const CChartCandlePanel,
    width: u32,
    height: u32,
    out_png_ptr: *mut u8,
    out_cap: usize,
    out_written_ptr: *mut usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if !valid_ptr_len(panel_ptr, 1)
            || !valid_ptr_len(out_png_ptr, out_cap)
            || !valid_ptr_len(out_written_ptr, 1)
        {
            return -1;
        }
        let Some(mut canvas) = RgbCanvas::new(width as usize, height as usize, COL_BG) else {
            return -1;
        };
        let panel = unsafe { &*panel_ptr };
        if draw_candle_panel(&mut canvas, 4, 4, (width as i32) - 8, (height as i32) - 8, panel, 2).is_err() {
            return -1;
        }
        let png = encode_png(&canvas);
        write_png_out(&png, out_png_ptr, out_cap, out_written_ptr)
    })
}

#[no_mangle]
pub extern "C" fn monika_render_multi_tf_png_f64(
    panels_ptr: *const CChartCandlePanel,
    n_panels: usize,
    width: u32,
    height: u32,
    header_ptr: *const u8,
    header_len: usize,
    out_png_ptr: *mut u8,
    out_cap: usize,
    out_written_ptr: *mut usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if n_panels == 0
            || n_panels > 4
            || !valid_ptr_len(panels_ptr, n_panels)
            || !valid_ptr_len(out_png_ptr, out_cap)
            || !valid_ptr_len(out_written_ptr, 1)
        {
            return -1;
        }
        let Some(header) = read_str_lossy(header_ptr, header_len) else {
            return -1;
        };
        let Some(mut canvas) = RgbCanvas::new(width as usize, height as usize, COL_BG) else {
            return -1;
        };
        let top_h = if header.is_empty() { 8 } else { 32 };
        if !header.is_empty() {
            draw_text(&mut canvas, 14, 10, &header, COL_BRIGHT, 2);
        }
        let panels = unsafe { std::slice::from_raw_parts(panels_ptr, n_panels) };
        let w = width as i32;
        let h = height as i32 - top_h;
        let pw = (w - 18) / 2;
        let ph = (h - 18) / 2;
        for (idx, panel) in panels.iter().enumerate() {
            let col = (idx % 2) as i32;
            let row = (idx / 2) as i32;
            let x0 = 6 + col * (pw + 6);
            let y0 = top_h + 4 + row * (ph + 6);
            if draw_candle_panel(&mut canvas, x0, y0, pw, ph, panel, 2).is_err() {
                return -1;
            }
        }
        let png = encode_png(&canvas);
        write_png_out(&png, out_png_ptr, out_cap, out_written_ptr)
    })
}

#[no_mangle]
pub extern "C" fn monika_render_equity_png_f64(
    equity_ptr: *const f64,
    n_points: usize,
    width: u32,
    height: u32,
    title_ptr: *const u8,
    title_len: usize,
    out_png_ptr: *mut u8,
    out_cap: usize,
    out_written_ptr: *mut usize,
) -> i32 {
    ffi_guard_i32(&mut || {
        if !valid_ptr_len(equity_ptr, n_points)
            || !valid_ptr_len(out_png_ptr, out_cap)
            || !valid_ptr_len(out_written_ptr, 1)
        {
            return -1;
        }
        let Some(title) = read_str_lossy(title_ptr, title_len) else {
            return -1;
        };
        let Some(mut canvas) = RgbCanvas::new(width as usize, height as usize, COL_BG) else {
            return -1;
        };
        let w = width as i32;
        let h = height as i32;
        if !title.is_empty() {
            draw_text(&mut canvas, 14, 10, &title, COL_BRIGHT, 2);
        }
        if n_points == 0 {
            let msg = "No closed trades recorded yet";
            let tw = text_width(msg, 2);
            draw_text(&mut canvas, (w - tw) / 2, h / 2 - 7, msg, COL_MUTED, 2);
            let png = encode_png(&canvas);
            return write_png_out(&png, out_png_ptr, out_cap, out_written_ptr);
        }
        let eq = unsafe { std::slice::from_raw_parts(equity_ptr, n_points) };
        if eq.iter().any(|v| !v.is_finite()) {
            return -1;
        }
        let mut peaks = Vec::with_capacity(n_points);
        let mut dds = Vec::with_capacity(n_points);
        let mut pk = eq[0];
        let mut min_eq = eq[0];
        let mut max_eq = eq[0];
        let mut max_dd = 0.0_f64;
        for &e in eq {
            if e > pk {
                pk = e;
            }
            if e < min_eq {
                min_eq = e;
            }
            if e > max_eq {
                max_eq = e;
            }
            let dd = if pk > 0.0 { ((pk - e) / pk) * 100.0 } else { 0.0 };
            if dd > max_dd {
                max_dd = dd;
            }
            peaks.push(pk);
            dds.push(dd);
        }

        let x0 = 16;
        let x1 = (w - 110).max(x0 + 40);
        let pw = x1 - x0;
        let eq_y0 = 38;
        let eq_y1 = eq_y0 + ((h - 60) * 3) / 4;
        let dd_y0 = eq_y1 + 14;
        let dd_y1 = h - 16;
        canvas.stroke_rect(x0, eq_y0, x1, eq_y1, COL_SPINE);
        canvas.stroke_rect(x0, dd_y0, x1, dd_y1, COL_SPINE);

        let eq_span = (max_eq - min_eq).max(1e-6);
        let e_lo = min_eq - eq_span * 0.05;
        let e_hi = max_eq + eq_span * 0.05;
        let dd_max = max_dd.max(1.0) * 1.1;

        let idx_to_x = |i: usize| -> i32 {
            x0 + ((i as f64 / (n_points - 1) as f64) * (pw as f64)).round() as i32
        };
        let eq_to_y = |v: f64| -> i32 {
            eq_y1 - (((v - e_lo) / (e_hi - e_lo)).clamp(0.0, 1.0) * ((eq_y1 - eq_y0) as f64)).round() as i32
        };
        let dd_to_y = |v: f64| -> i32 {
            dd_y0 + ((v / dd_max).clamp(0.0, 1.0) * ((dd_y1 - dd_y0) as f64)).round() as i32
        };

        for i in 1..n_points {
            let px = idx_to_x(i - 1);
            let cx = idx_to_x(i);
            let ye0 = eq_to_y(eq[i - 1]);
            let ye1 = eq_to_y(eq[i]);
            let yp0 = eq_to_y(peaks[i - 1]);
            let yp1 = eq_to_y(peaks[i]);
            let yd0 = dd_to_y(dds[i - 1]);
            let yd1 = dd_to_y(dds[i]);
            let dx = (cx - px).max(1);
            let end_x = if i == n_points - 1 { cx + 1 } else { cx };
            for x in px..end_x {
                let t = (x - px) as f64 / (dx as f64);
                let ye = ye0 + ((ye1 - ye0) as f64 * t).round() as i32;
                let yp = yp0 + ((yp1 - yp0) as f64 * t).round() as i32;
                let yd = yd0 + ((yd1 - yd0) as f64 * t).round() as i32;
                if ye > yp {
                    canvas.blend_rect(x, yp, x + 1, ye, COL_BEAR, 45);
                }
                if yd > dd_y0 {
                    canvas.blend_rect(x, dd_y0, x + 1, yd, COL_BEAR, 90);
                }
            }
            canvas.draw_line_thick(px, yp0, cx, yp1, COL_MUTED, 1, true);
            canvas.draw_line_thick(px, ye0, cx, ye1, [0, 230, 118], 2, false);
            canvas.draw_line_thick(px, yd0, cx, yd1, COL_BEAR, 1, false);
        }
        draw_text(&mut canvas, x1 + 6, eq_y0, &format!("{max_eq:.1}"), COL_MUTED, 2);
        draw_text(&mut canvas, x1 + 6, eq_y1 - 14, &format!("{min_eq:.1}"), COL_MUTED, 2);
        draw_text(&mut canvas, x1 + 6, dd_y1 - 14, &format!("-{max_dd:.1}%"), COL_BEAR, 2);

        let png = encode_png(&canvas);
        write_png_out(&png, out_png_ptr, out_cap, out_written_ptr)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_canvas_and_font_edge_branches() {
        assert!(RgbCanvas::new(0, 10, COL_BG).is_none());
        assert!(RgbCanvas::new(10, 0, COL_BG).is_none());
        assert!(RgbCanvas::new(super::super::canvas::MAX_CANVAS_W + 1, 10, COL_BG).is_none());
        assert!(RgbCanvas::new(10, super::super::canvas::MAX_CANVAS_H + 1, COL_BG).is_none());

        let mut c = RgbCanvas::new(64, 64, COL_BG).unwrap();
        c.set_px(-1, 0, COL_BULL);
        c.set_px(100, 0, COL_BULL);
        c.set_px(5, 5, COL_BULL);
        c.blend_px(-1, 0, COL_BEAR, 128);
        c.blend_px(5, 5, COL_BEAR, 128);
        c.draw_hline_dashed(0, 50, -2, COL_GRID, 2, 2);
        c.draw_hline_dashed(0, 50, 99, COL_GRID, 2, 2);
        c.draw_hline_dashed(0, 50, 10, COL_GRID, 2, 2);
        c.draw_line_thick(2, 2, 20, 18, COL_BULL, 1, false);
        c.draw_line_thick(20, 18, 2, 2, COL_BEAR, 2, true);
        c.draw_line_thick(10, 30, 30, 10, COL_BRIGHT, 3, false);
        for kind in 0..=3 {
            c.draw_marker(32, 32, COL_BRIGHT, kind);
        }
        assert_eq!(text_width("", 2), 0);
        assert!(text_width("AB", 0) > 0);
        draw_text(&mut c, 2, 2, "A\u{2014}B\u{2013}\u{20AC}", COL_BRIGHT, 1);
        draw_pill(&mut c, 4, 20, "OK", COL_BULL, COL_BG, 1);
    }

    #[test]
    fn test_chart_renderers_png_and_empty_data() {
        let mut buf = vec![0u8; 512 * 1024];
        let mut wr = 0usize;
        let eq = [100.0, 102.0, 99.0, 105.0, 104.0, 108.0];
        assert_eq!(
            monika_render_equity_png_f64(eq.as_ptr(), eq.len(), 640, 360, b"EQ".as_ptr(), 2, buf.as_mut_ptr(), 16, &mut wr),
            -2
        );
        assert!(wr > 64);
        assert_eq!(
            monika_render_equity_png_f64(eq.as_ptr(), eq.len(), 640, 360, b"EQ".as_ptr(), 2, buf.as_mut_ptr(), buf.len(), &mut wr),
            0
        );
        assert_eq!(&buf[..8], &[137, 80, 78, 71, 13, 10, 26, 10]);

        // Equity edge & fail-closed branches: single point, zero/neg peak, empty title, NaN, null/bad dims
        let eq_one = [0.0];
        assert_eq!(
            monika_render_equity_png_f64(eq_one.as_ptr(), 1, 320, 200, core::ptr::null(), 0, buf.as_mut_ptr(), buf.len(), &mut wr),
            0
        );
        let eq_neg = [-5.0, -2.0, -8.0];
        assert_eq!(
            monika_render_equity_png_f64(eq_neg.as_ptr(), eq_neg.len(), 320, 200, b"NEG".as_ptr(), 3, buf.as_mut_ptr(), buf.len(), &mut wr),
            0
        );
        let eq_nan = [1.0, f64::NAN];
        assert_eq!(
            monika_render_equity_png_f64(eq_nan.as_ptr(), 2, 320, 200, b"EQ".as_ptr(), 2, buf.as_mut_ptr(), buf.len(), &mut wr),
            -1
        );
        assert_eq!(
            monika_render_equity_png_f64(eq.as_ptr(), 2, 0, 200, b"EQ".as_ptr(), 2, buf.as_mut_ptr(), buf.len(), &mut wr),
            -1
        );
        assert_eq!(
            monika_render_equity_png_f64(eq.as_ptr(), 2, 320, 200, core::ptr::null(), 2, buf.as_mut_ptr(), buf.len(), &mut wr),
            -1
        );
        assert_eq!(
            monika_render_equity_png_f64(core::ptr::null(), 2, 320, 200, b"EQ".as_ptr(), 2, buf.as_mut_ptr(), buf.len(), &mut wr),
            -1
        );
        assert_eq!(
            monika_render_equity_png_f64(core::ptr::null(), 0, 400, 240, b"EMPTY".as_ptr(), 5, buf.as_mut_ptr(), buf.len(), &mut wr),
            0
        );

        let empty_panel = CChartCandlePanel {
            opens_ptr: core::ptr::null(),
            highs_ptr: core::ptr::null(),
            lows_ptr: core::ptr::null(),
            closes_ptr: core::ptr::null(),
            vols_ptr: core::ptr::null(),
            n_bars: 0,
            right_pad_bars: 0,
            show_volume: 0,
            price_decimals: 2,
            _pad: [0; 2],
            title_ptr: b"EMPTY".as_ptr(),
            title_len: 5,
            overlays_ptr: core::ptr::null(),
            n_overlays: 0,
            zones_ptr: core::ptr::null(),
            n_zones: 0,
            hlines_ptr: core::ptr::null(),
            n_hlines: 0,
            markers_ptr: core::ptr::null(),
            n_markers: 0,
        };
        assert_eq!(
            monika_render_candlestick_png_f64(&empty_panel, 640, 360, buf.as_mut_ptr(), buf.len(), &mut wr),
            0
        );
        assert_eq!(&buf[..8], &[137, 80, 78, 71, 13, 10, 26, 10]);
    }

    #[test]
    fn test_full_candlestick_multi_tf_and_fail_closed_paths() {
        let mut buf = vec![0u8; 512 * 1024];
        let mut wr = 0usize;

        let opens = [100.0, 102.0, 101.0, f64::NAN, 104.0, 106.0];
        let highs = [103.0, 104.0, 103.5, f64::NAN, 107.0, 107.5];
        let lows = [99.0, 100.0, 99.5, f64::NAN, 103.0, 103.0];
        let closes = [102.0, 101.0, 103.0, f64::NAN, 106.0, 104.0];
        let vols = [100.0, 0.0, f64::NAN, 50.0, 200.0, 120.0];
        let ov1_vals = [100.5, 101.2, f64::NAN, 102.0, 104.0, 105.0];
        let ov2_vals = [99.8, 100.5, 101.5, 102.5, 103.5, 104.5];
        let overlays = [
            CChartOverlayLine { values_ptr: ov1_vals.as_ptr(), r: 255, g: 200, b: 0, thickness: 2, dashed: 0, _pad: [0; 3] },
            CChartOverlayLine { values_ptr: ov2_vals.as_ptr(), r: 100, g: 180, b: 255, thickness: 1, dashed: 1, _pad: [0; 3] },
        ];
        let zones = [
            CChartZoneRect {
                start_bar: 0, end_bar: 4, price_low: 98.5, price_high: 101.0,
                r: 38, g: 166, b: 154, alpha: 60, _pad: [0; 4],
                label_ptr: b"OB".as_ptr(), label_len: 2,
            },
            CChartZoneRect {
                start_bar: 1, end_bar: 5, price_low: f64::NAN, price_high: 108.0,
                r: 239, g: 83, b: 80, alpha: 60, _pad: [0; 4],
                label_ptr: core::ptr::null(), label_len: 0,
            },
            CChartZoneRect {
                start_bar: 2, end_bar: 6, price_low: 105.0, price_high: 108.0,
                r: 120, g: 120, b: 255, alpha: 40, _pad: [0; 4],
                label_ptr: core::ptr::null(), label_len: 0,
            },
        ];
        // Include overlapping hline pills near bottom & top plus NaN and unlabeled hlines
        let hlines = [
            CChartHLine {
                price: 90.0, start_bar: 0, end_bar: 6, r: 239, g: 83, b: 80, dashed: 1, _pad: [0; 4],
                label_ptr: b"SL1".as_ptr(), label_len: 3,
            },
            CChartHLine {
                price: 98.6, start_bar: 0, end_bar: 6, r: 239, g: 83, b: 80, dashed: 0, _pad: [0; 4],
                label_ptr: b"SL2".as_ptr(), label_len: 3,
            },
            CChartHLine {
                price: 120.0, start_bar: 0, end_bar: 6, r: 38, g: 166, b: 154, dashed: 0, _pad: [0; 4],
                label_ptr: b"TP1".as_ptr(), label_len: 3,
            },
            CChartHLine {
                price: 104.1, start_bar: 0, end_bar: 6, r: 255, g: 193, b: 7, dashed: 1, _pad: [0; 4],
                label_ptr: core::ptr::null(), label_len: 0,
            },
            CChartHLine {
                price: f64::NAN, start_bar: 0, end_bar: 6, r: 0, g: 0, b: 0, dashed: 0, _pad: [0; 4],
                label_ptr: core::ptr::null(), label_len: 0,
            },
        ];
        let markers = [
            CChartMarker { bar_idx: 0, kind: 0, r: 239, g: 83, b: 80, price: 99.5 },
            CChartMarker { bar_idx: 1, kind: 1, r: 38, g: 166, b: 154, price: 101.0 },
            CChartMarker { bar_idx: 2, kind: 2, r: 239, g: 83, b: 80, price: 103.5 },
            CChartMarker { bar_idx: 4, kind: 3, r: 255, g: 255, b: 255, price: 106.0 },
            CChartMarker { bar_idx: 5, kind: 0, r: 255, g: 255, b: 255, price: f64::NAN },
        ];

        let full_panel = CChartCandlePanel {
            opens_ptr: opens.as_ptr(), highs_ptr: highs.as_ptr(), lows_ptr: lows.as_ptr(), closes_ptr: closes.as_ptr(),
            vols_ptr: vols.as_ptr(), n_bars: opens.len(), right_pad_bars: 2, show_volume: 1, price_decimals: 2,
            _pad: [0; 2], title_ptr: b"XAUUSD H1".as_ptr(), title_len: 9,
            overlays_ptr: overlays.as_ptr(), n_overlays: overlays.len(),
            zones_ptr: zones.as_ptr(), n_zones: zones.len(),
            hlines_ptr: hlines.as_ptr(), n_hlines: hlines.len(),
            markers_ptr: markers.as_ptr(), n_markers: markers.len(),
        };
        assert_eq!(monika_render_candlestick_png_f64(&full_panel, 640, 360, buf.as_mut_ptr(), buf.len(), &mut wr), 0);
        assert_eq!(&buf[..8], &[137, 80, 78, 71, 13, 10, 26, 10]);
        // Small height forces right-gutter pill bottom clamp + upward deconfliction cascade
        assert_eq!(monika_render_candlestick_png_f64(&full_panel, 420, 140, buf.as_mut_ptr(), buf.len(), &mut wr), 0);

        // Zero-volume & no-overlay/zone/hline/marker + bullish last bar
        let bull_closes = [101.0, 103.0];
        let zero_vols = [0.0, 0.0];
        let make_simple = || CChartCandlePanel {
            opens_ptr: opens.as_ptr(), highs_ptr: highs.as_ptr(), lows_ptr: lows.as_ptr(), closes_ptr: bull_closes.as_ptr(),
            vols_ptr: zero_vols.as_ptr(), n_bars: 2, right_pad_bars: 0, show_volume: 1, price_decimals: 5,
            _pad: [0; 2], title_ptr: core::ptr::null(), title_len: 0,
            overlays_ptr: core::ptr::null(), n_overlays: 0, zones_ptr: core::ptr::null(), n_zones: 0,
            hlines_ptr: core::ptr::null(), n_hlines: 0, markers_ptr: core::ptr::null(), n_markers: 0,
        };
        let simple_panel = make_simple();
        assert_eq!(monika_render_candlestick_png_f64(&simple_panel, 480, 280, buf.as_mut_ptr(), buf.len(), &mut wr), 0);

        // No-volume panel + NaN last close (empty gutter pills branch)
        let nan_last_c = [101.0, f64::NAN];
        let no_vol_nan_panel = CChartCandlePanel {
            show_volume: 0,
            vols_ptr: core::ptr::null(),
            closes_ptr: nan_last_c.as_ptr(),
            ..make_simple()
        };
        assert_eq!(monika_render_candlestick_png_f64(&no_vol_nan_panel, 480, 280, buf.as_mut_ptr(), buf.len(), &mut wr), 0);
        assert_eq!(monika_render_candlestick_png_f64(&full_panel, 480, 280, buf.as_mut_ptr(), 10, &mut wr), -2);

        // Multi-TF 2-panel with header and empty header
        let panels = [full_panel, simple_panel];
        assert_eq!(
            monika_render_multi_tf_png_f64(panels.as_ptr(), 2, 800, 500, b"MTF".as_ptr(), 3, buf.as_mut_ptr(), buf.len(), &mut wr),
            0
        );
        assert_eq!(
            monika_render_multi_tf_png_f64(panels.as_ptr(), 1, 640, 360, core::ptr::null(), 0, buf.as_mut_ptr(), buf.len(), &mut wr),
            0
        );

        // Fail-closed paths
        let sp = make_simple();
        assert_eq!(monika_render_candlestick_png_f64(core::ptr::null(), 640, 360, buf.as_mut_ptr(), buf.len(), &mut wr), -1);
        assert_eq!(monika_render_candlestick_png_f64(&sp, 0, 360, buf.as_mut_ptr(), buf.len(), &mut wr), -1);
        assert_eq!(monika_render_multi_tf_png_f64(panels.as_ptr(), 0, 640, 360, core::ptr::null(), 0, buf.as_mut_ptr(), buf.len(), &mut wr), -1);
        assert_eq!(monika_render_multi_tf_png_f64(panels.as_ptr(), 5, 640, 360, core::ptr::null(), 0, buf.as_mut_ptr(), buf.len(), &mut wr), -1);
        assert_eq!(monika_render_multi_tf_png_f64(panels.as_ptr(), 1, 640, 360, core::ptr::null(), 2, buf.as_mut_ptr(), buf.len(), &mut wr), -1);
        assert_eq!(monika_render_multi_tf_png_f64(panels.as_ptr(), 1, 0, 360, core::ptr::null(), 0, buf.as_mut_ptr(), buf.len(), &mut wr), -1);

        let bad_ptr_panel = CChartCandlePanel { opens_ptr: core::ptr::null(), ..make_simple() };
        assert_eq!(monika_render_candlestick_png_f64(&bad_ptr_panel, 640, 360, buf.as_mut_ptr(), buf.len(), &mut wr), -1);
        assert_eq!(monika_render_multi_tf_png_f64(&bad_ptr_panel, 1, 640, 360, core::ptr::null(), 0, buf.as_mut_ptr(), buf.len(), &mut wr), -1);

        let bad_ov = CChartOverlayLine { values_ptr: core::ptr::null(), r: 0, g: 0, b: 0, thickness: 1, dashed: 0, _pad: [0; 3] };
        let bad_ov_panel = CChartCandlePanel { overlays_ptr: &bad_ov, n_overlays: 1, ..make_simple() };
        assert_eq!(monika_render_candlestick_png_f64(&bad_ov_panel, 640, 360, buf.as_mut_ptr(), buf.len(), &mut wr), -1);

        let all_nan = [f64::NAN, f64::NAN];
        let nan_panel = CChartCandlePanel { highs_ptr: all_nan.as_ptr(), lows_ptr: all_nan.as_ptr(), ..make_simple() };
        assert_eq!(monika_render_candlestick_png_f64(&nan_panel, 640, 360, buf.as_mut_ptr(), buf.len(), &mut wr), -1);

        let bad_title_panel = CChartCandlePanel { title_ptr: core::ptr::null(), title_len: 3, ..make_simple() };
        assert_eq!(monika_render_candlestick_png_f64(&bad_title_panel, 640, 360, buf.as_mut_ptr(), buf.len(), &mut wr), -1);
    }
}
