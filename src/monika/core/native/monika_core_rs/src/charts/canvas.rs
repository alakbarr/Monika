pub const MAX_CANVAS_W: usize = 3200;
pub const MAX_CANVAS_H: usize = 2400;

pub const COL_BG: [u8; 3] = [19, 23, 34];       // #131722
pub const COL_GRID: [u8; 3] = [37, 42, 54];     // #252A36
pub const COL_SPINE: [u8; 3] = [42, 46, 57];    // #2A2E39
pub const COL_MUTED: [u8; 3] = [149, 152, 161]; // #9598A1
pub const COL_BRIGHT: [u8; 3] = [224, 227, 235];// #E0E3EB
pub const COL_BULL: [u8; 3] = [38, 166, 154];   // #26A69A
pub const COL_BEAR: [u8; 3] = [239, 83, 80];    // #EF5350

pub struct RgbCanvas {
    pub width: usize,
    pub height: usize,
    pub pixels: Vec<u8>,
}

impl RgbCanvas {
    pub fn new(width: usize, height: usize, bg: [u8; 3]) -> Option<Self> {
        if width == 0 || height == 0 || width > MAX_CANVAS_W || height > MAX_CANVAS_H {
            return None;
        }
        // Bounded by MAX_CANVAS_W * MAX_CANVAS_H * 3 <= 23_040_000 (cannot overflow usize).
        let n_bytes = width * height * 3;
        let mut pixels = vec![0u8; n_bytes];
        for chunk in pixels.chunks_exact_mut(3) {
            chunk[0] = bg[0];
            chunk[1] = bg[1];
            chunk[2] = bg[2];
        }
        Some(Self { width, height, pixels })
    }

    #[inline]
    pub fn set_px(&mut self, x: i32, y: i32, c: [u8; 3]) {
        if x >= 0 && y >= 0 {
            let ux = x as usize;
            let uy = y as usize;
            if ux < self.width && uy < self.height {
                let off = (uy * self.width + ux) * 3;
                self.pixels[off] = c[0];
                self.pixels[off + 1] = c[1];
                self.pixels[off + 2] = c[2];
            }
        }
    }

    #[inline]
    pub fn blend_px(&mut self, x: i32, y: i32, c: [u8; 3], alpha: u8) {
        if x >= 0 && y >= 0 {
            let ux = x as usize;
            let uy = y as usize;
            if ux < self.width && uy < self.height {
                let off = (uy * self.width + ux) * 3;
                let a = alpha as u16;
                let inv = 255u16 - a;
                self.pixels[off] = ((c[0] as u16 * a + self.pixels[off] as u16 * inv) / 255) as u8;
                self.pixels[off + 1] = ((c[1] as u16 * a + self.pixels[off + 1] as u16 * inv) / 255) as u8;
                self.pixels[off + 2] = ((c[2] as u16 * a + self.pixels[off + 2] as u16 * inv) / 255) as u8;
            }
        }
    }

    pub fn fill_rect(&mut self, x0: i32, y0: i32, x1: i32, y1: i32, c: [u8; 3]) {
        let lx = x0.min(x1).max(0) as usize;
        let rx = x0.max(x1).min(self.width as i32).max(0) as usize;
        let ty = y0.min(y1).max(0) as usize;
        let by = y0.max(y1).min(self.height as i32).max(0) as usize;
        for y in ty..by {
            let row_off = y * self.width * 3;
            for x in lx..rx {
                let off = row_off + x * 3;
                self.pixels[off] = c[0];
                self.pixels[off + 1] = c[1];
                self.pixels[off + 2] = c[2];
            }
        }
    }

    pub fn blend_rect(&mut self, x0: i32, y0: i32, x1: i32, y1: i32, c: [u8; 3], alpha: u8) {
        let lx = x0.min(x1).max(0) as usize;
        let rx = x0.max(x1).min(self.width as i32).max(0) as usize;
        let ty = y0.min(y1).max(0) as usize;
        let by = y0.max(y1).min(self.height as i32).max(0) as usize;
        let a = alpha as u16;
        let inv = 255u16 - a;
        for y in ty..by {
            let row_off = y * self.width * 3;
            for x in lx..rx {
                let off = row_off + x * 3;
                self.pixels[off] = ((c[0] as u16 * a + self.pixels[off] as u16 * inv) / 255) as u8;
                self.pixels[off + 1] = ((c[1] as u16 * a + self.pixels[off + 1] as u16 * inv) / 255) as u8;
                self.pixels[off + 2] = ((c[2] as u16 * a + self.pixels[off + 2] as u16 * inv) / 255) as u8;
            }
        }
    }

    pub fn stroke_rect(&mut self, x0: i32, y0: i32, x1: i32, y1: i32, c: [u8; 3]) {
        let lx = x0.min(x1);
        let rx = x0.max(x1);
        let ty = y0.min(y1);
        let by = y0.max(y1);
        self.fill_rect(lx, ty, rx, ty + 1, c);
        self.fill_rect(lx, by - 1, rx, by, c);
        self.fill_rect(lx, ty, lx + 1, by, c);
        self.fill_rect(rx - 1, ty, rx, by, c);
    }

    pub fn draw_hline_dashed(&mut self, x0: i32, x1: i32, y: i32, c: [u8; 3], dash_on: i32, dash_off: i32) {
        if y < 0 || (y as usize) >= self.height {
            return;
        }
        let lx = x0.min(x1).max(0);
        let rx = x0.max(x1).min(self.width as i32);
        let period = (dash_on + dash_off).max(1);
        let mut x = lx;
        while x < rx {
            if ((x - lx) % period) < dash_on {
                self.set_px(x, y, c);
            }
            x += 1;
        }
    }

    pub fn draw_vline(&mut self, x: i32, y0: i32, y1: i32, c: [u8; 3]) {
        let ty = y0.min(y1);
        let by = y0.max(y1) + 1;
        self.fill_rect(x, ty, x + 1, by, c);
    }

    pub fn draw_line_thick(&mut self, mut x0: i32, mut y0: i32, x1: i32, y1: i32, c: [u8; 3], thickness: u8, dashed: bool) {
        let dx = (x1 - x0).abs();
        let dy = -(y1 - y0).abs();
        let sx = if x0 < x1 { 1 } else { -1 };
        let sy = if y0 < y1 { 1 } else { -1 };
        let mut err = dx + dy;
        let rad = (thickness.clamp(1, 3) as i32 - 1) / 2;
        let extra = if thickness == 2 { 1 } else { 0 };
        let mut step = 0i32;
        loop {
            if !dashed || (step % 8) < 4 {
                for oy in -rad..=(rad + extra) {
                    for ox in -rad..=(rad + extra) {
                        self.set_px(x0 + ox, y0 + oy, c);
                    }
                }
            }
            if x0 == x1 && y0 == y1 {
                break;
            }
            let e2 = 2 * err;
            if e2 >= dy {
                err += dy;
                x0 += sx;
            }
            if e2 <= dx {
                err += dx;
                y0 += sy;
            }
            step += 1;
        }
    }

    pub fn draw_marker(&mut self, cx: i32, cy: i32, c: [u8; 3], kind: u8) {
        match kind {
            // 0 = crisp X marker (ZOMA SL pierce!)
            0 => {
                self.draw_line_thick(cx - 5, cy - 5, cx + 5, cy + 5, c, 2, false);
                self.draw_line_thick(cx - 5, cy + 5, cx + 5, cy - 5, c, 2, false);
            }
            // 1 = triangle up (BUY entry)
            1 => {
                for row in 0..=6 {
                    self.fill_rect(cx - row, cy - 3 + row, cx + row + 1, cy - 2 + row, c);
                }
            }
            // 2 = triangle down (SELL entry)
            2 => {
                for row in 0..=6 {
                    let half = 6 - row;
                    self.fill_rect(cx - half, cy - 3 + row, cx + half + 1, cy - 2 + row, c);
                }
            }
            // 3 = filled diamond/dot (swing point)
            _ => {
                self.fill_rect(cx - 3, cy - 3, cx + 4, cy + 4, c);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_blend_px_bounds_clipping() {
        let mut c = RgbCanvas::new(4, 4, [0, 0, 0]).unwrap();
        c.blend_px(-1, 0, [255, 0, 0], 128);
        c.blend_px(4, 4, [0, 255, 0], 128);
        c.blend_px(1, 1, [200, 100, 50], 128);
        assert!(c.pixels[(5) * 3] > 0);
    }
}
