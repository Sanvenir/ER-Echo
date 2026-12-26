//! Compact party list for squads that cannot fit both side bars and names
//! in the native seven friend clips. The window thread owns all Win32 objects.
//! Only a bounded copy of names and health crosses the render-thread boundary.
use std::ptr::{null, null_mut};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use windows_sys::core::w;
use windows_sys::Win32::Foundation::{HWND, POINT, RECT, SIZE};
use windows_sys::Win32::Graphics::Gdi::*;
use windows_sys::Win32::UI::HiDpi::{
    SetThreadDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
};
use windows_sys::Win32::UI::WindowsAndMessaging::*;

use super::{roster::MAX_SLOTS, CompanionTag};

#[derive(Clone, Copy, PartialEq, Eq)]
struct Row {
    name: [u16; 48],
    hp: u32,
    max: u32,
}

impl From<&CompanionTag<'_>> for Row {
    fn from(tag: &CompanionTag<'_>) -> Self {
        let mut name = [0; 48];
        for (unit, ch) in name[..47].iter_mut().zip(tag.name.encode_utf16()) {
            *unit = ch;
        }
        Self {
            name,
            hp: tag.hp.min(tag.max_hp),
            max: tag.max_hp.max(1),
        }
    }
}

type Rows = [Option<Row>; MAX_SLOTS];
static LATEST: Mutex<Option<(Instant, Rows)>> = Mutex::new(None);
static STARTED: OnceLock<bool> = OnceLock::new();
static FAILED: AtomicBool = AtomicBool::new(false);

pub(super) fn hide() {
    if STARTED.get().is_some() {
        if let Ok(mut latest) = LATEST.try_lock() {
            *latest = None;
        }
    }
}

pub(super) fn publish(party: &[Option<CompanionTag<'_>>; MAX_SLOTS]) -> bool {
    let started = *STARTED.get_or_init(|| {
        std::thread::Builder::new()
            .name("ER Echo party HUD".into())
            .spawn(|| {
                let result = unsafe { worker() };
                FAILED.store(true, Ordering::Release);
                if let Err(error) = result {
                    log::warn!("party HUD: using native fallback ({error})");
                }
            })
            .is_ok()
    });
    if !started || FAILED.load(Ordering::Acquire) {
        return false;
    }
    if let Ok(mut latest) = LATEST.try_lock() {
        *latest = Some((
            Instant::now(),
            party.each_ref().map(|tag| tag.as_ref().map(Row::from)),
        ));
    }
    true
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Layout {
    x: i32,
    y: i32,
    width: i32,
    pitch: i32,
}

// Fit inside the actual 16:9 image, including on a letterboxed monitor.
// The ten-row stack ends above the weapon skill and quick item panels.
fn layout(width: i32, height: i32) -> Layout {
    let w = width.min(height * 16 / 9);
    let h = height.min(width * 9 / 16);
    let px = |n| (h * n + 540) / 1080;
    Layout {
        x: (width - w) / 2 + px(104),
        y: (height - h) / 2 + px(204),
        width: px(246),
        pitch: px(40),
    }
}

unsafe fn foreground_game() -> Option<(HWND, Layout)> {
    let game = GetForegroundWindow();
    let mut pid = 0;
    let mut r = RECT::default();
    let mut origin = POINT::default();
    if game.is_null()
        || GetWindowThreadProcessId(game, &mut pid) == 0
        || pid != std::process::id()
        || IsIconic(game) != 0
        || GetClientRect(game, &mut r) == 0
        || ClientToScreen(game, &mut origin) == 0
        || !(640..=16384).contains(&r.right)
        || !(360..=16384).contains(&r.bottom)
    {
        return None;
    }
    let mut pos = layout(r.right, r.bottom);
    pos.x += origin.x;
    pos.y += origin.y;
    Some((game, pos))
}

struct Panel {
    game: HWND,
    window: HWND,
    last: Option<(Layout, Rows)>,
}

impl Drop for Panel {
    fn drop(&mut self) {
        unsafe {
            DestroyWindow(self.window);
        }
    }
}

impl Panel {
    unsafe fn create(game: HWND) -> std::io::Result<Self> {
        // An owned, click-through popup cannot become the game's main window.
        // The system STATIC class avoids installing a window proc in the game.
        let window = CreateWindowExW(
            WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_TOOLWINDOW,
            w!("STATIC"),
            w!("ER Echo Party HUD"),
            WS_POPUP | WS_DISABLED,
            0,
            0,
            1,
            1,
            game,
            null_mut(),
            null_mut(),
            null(),
        );
        if window.is_null() {
            return Err(std::io::Error::last_os_error());
        }
        log::info!("party HUD: window={window:p} owner={game:p}");
        Ok(Self {
            game,
            window,
            last: None,
        })
    }

    unsafe fn show(&mut self, pos: Layout, rows: Rows) -> std::io::Result<()> {
        let hidden = self.last.is_none() || IsWindowVisible(self.window) == 0;
        if !hidden && self.last == Some((pos, rows)) {
            return Ok(());
        }
        let count = rows.iter().flatten().count();
        let size = SIZE {
            cx: pos.width,
            cy: pos.pitch * count as i32,
        };
        let bitmap = Canvas::draw(size, pos.pitch, &rows)?;
        let blend = BLENDFUNCTION {
            BlendOp: AC_SRC_OVER as u8,
            BlendFlags: 0,
            SourceConstantAlpha: 255,
            AlphaFormat: AC_SRC_ALPHA as u8,
        };
        if UpdateLayeredWindow(
            self.window,
            null_mut(),
            &POINT { x: pos.x, y: pos.y },
            &size,
            bitmap.dc,
            &POINT::default(),
            0,
            &blend,
            ULW_ALPHA,
        ) == 0
        {
            return Err(std::io::Error::last_os_error());
        }
        if hidden
            && SetWindowPos(
                self.window,
                HWND_TOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER | SWP_SHOWWINDOW,
            ) == 0
        {
            return Err(std::io::Error::last_os_error());
        }
        if self
            .last
            .as_ref()
            .is_none_or(|(_, old)| old.iter().flatten().count() != count)
        {
            log::info!(
                "party HUD: rows={count} x={} y={} size={}x{}",
                pos.x,
                pos.y,
                size.cx,
                size.cy
            );
        }
        self.last = Some((pos, rows));
        Ok(())
    }
}

unsafe fn worker() -> std::io::Result<()> {
    SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    let mut panel: Option<Panel> = None;
    loop {
        let mut msg = MSG::default();
        while PeekMessageW(&mut msg, null_mut(), 0, 0, PM_REMOVE) != 0 {
            if msg.message == WM_QUIT {
                return Ok(());
            }
            DispatchMessageW(&msg);
        }
        // The game stops calling the draw hook while loading or leaving a world.
        // Never keep stale bars when the player switches applications.
        let latest = *LATEST.lock().unwrap_or_else(|e| e.into_inner());
        let frame = latest
            .filter(|(at, _)| at.elapsed() < Duration::from_millis(250))
            .and_then(|(_, rows)| foreground_game().map(|(game, pos)| (game, pos, rows)));
        if let Some((game, pos, rows)) = frame {
            if panel
                .as_ref()
                .is_none_or(|p| p.game != game || IsWindow(p.window) == 0)
            {
                panel = Some(Panel::create(game)?);
            }
            if let Some(p) = panel.as_mut() {
                p.show(pos, rows)?;
            }
        } else if let Some(p) = panel.as_mut() {
            if p.last.take().is_some() {
                ShowWindow(p.window, SW_HIDE);
            }
        }
        std::thread::sleep(Duration::from_millis(if frame.is_some() {
            33
        } else {
            100
        }));
    }
}

struct Canvas {
    dc: HDC,
    bitmap: HBITMAP,
    font: HFONT,
}

impl Drop for Canvas {
    fn drop(&mut self) {
        unsafe {
            DeleteDC(self.dc);
            DeleteObject(self.font);
            DeleteObject(self.bitmap);
        }
    }
}

impl Canvas {
    // Draw white glyph coverage to a top-down 32-bit DIB. GDI does not write
    // alpha, so compose premultiplied pixels after flushing its drawing queue.
    unsafe fn draw(size: SIZE, pitch: i32, rows: &Rows) -> std::io::Result<Self> {
        let info = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: size.cx,
                biHeight: -size.cy,
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB,
                ..Default::default()
            },
            ..Default::default()
        };
        let mut bits = null_mut();
        let dc = CreateCompatibleDC(null_mut());
        let canvas = Self {
            dc,
            bitmap: CreateDIBSection(dc, &info, DIB_RGB_COLORS, &mut bits, null_mut(), 0),
            font: CreateFontW(
                -(pitch / 2),
                0,
                0,
                0,
                FW_MEDIUM as i32,
                0,
                0,
                0,
                DEFAULT_CHARSET.into(),
                OUT_DEFAULT_PRECIS.into(),
                CLIP_DEFAULT_PRECIS.into(),
                ANTIALIASED_QUALITY.into(),
                DEFAULT_PITCH.into(),
                w!("Microsoft YaHei UI"),
            ),
        };
        if dc.is_null()
            || bits.is_null()
            || canvas.bitmap.is_null()
            || canvas.font.is_null()
            || SelectObject(dc, canvas.bitmap).is_null()
            || SelectObject(dc, canvas.font).is_null()
        {
            return Err(std::io::Error::last_os_error());
        }
        let len = (size.cx * size.cy) as usize;
        std::ptr::write_bytes(bits.cast::<u32>(), 0, len);
        SetBkMode(dc, TRANSPARENT as i32);
        SetTextColor(dc, 0xffffff);
        let mut top = 0;
        let margin = pitch / 4;
        for (slot, row) in rows
            .iter()
            .enumerate()
            .filter_map(|(i, r)| Some((i, r.as_ref()?)))
        {
            let draw = |label: &[u16], left, right, align| {
                let mut r = RECT {
                    left,
                    top,
                    right,
                    bottom: top + pitch * 2 / 3,
                };
                DrawTextW(
                    dc,
                    label.as_ptr(),
                    label.len() as i32,
                    &mut r,
                    DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX | DT_END_ELLIPSIS | align,
                );
            };
            let number: Vec<u16> = format!("{:02}", slot + 1).encode_utf16().collect();
            let percent: Vec<u16> = format!("{}%", (row.hp as u64 * 100).div_ceil(row.max as u64))
                .encode_utf16()
                .collect();
            let n = row
                .name
                .iter()
                .position(|&unit| unit == 0)
                .unwrap_or(row.name.len());
            draw(&number, margin, pitch, DT_LEFT);
            draw(
                &row.name[..n],
                pitch + margin / 2,
                size.cx - 2 * pitch,
                DT_LEFT,
            );
            draw(&percent, size.cx - 2 * pitch, size.cx - margin, DT_RIGHT);
            top += pitch;
        }
        GdiFlush();
        let pixels = std::slice::from_raw_parts_mut(bits.cast::<u32>(), len);
        for (area, row) in pixels
            .chunks_exact_mut((size.cx * pitch) as usize)
            .zip(rows.iter().flatten())
        {
            paint_row(area, size.cx as usize, pitch as usize, row);
        }
        Ok(canvas)
    }
}

fn paint_row(area: &mut [u32], width: usize, pitch: usize, row: &Row) {
    let pad = pitch / 4;
    let edge = (pitch / 34).max(1);
    let bar = pad + edge..width - pad - edge;
    let end = bar.start + (bar.len() as u64 * row.hp as u64).div_ceil(row.max as u64) as usize;
    let track = pitch * 2 / 3..pitch * 7 / 8;
    for (y, line) in area.chunks_exact_mut(width).enumerate() {
        for (x, pixel) in line.iter_mut().enumerate() {
            let coverage = *pixel & 255;
            *pixel = if track.contains(&y) && (pad..width - pad).contains(&x) {
                if !bar.contains(&x) || y < track.start + edge || y >= track.end - edge {
                    0xf397815a
                } else if x >= end {
                    0xee241915
                } else if y == track.start + edge {
                    0xffe5896d
                } else {
                    0xffab3029
                }
            } else {
                // Left and right edges fade into the world, with a quiet gold
                // slot number and an ivory name on a dark translucent ground.
                let fade = x.min(width - x - 1).min(pad) as u32;
                let alpha = 154 * fade / pad as u32;
                let tint = if x < pitch {
                    [222, 190, 129]
                } else {
                    [251, 245, 224]
                };
                let mix = |a: u32, b: u32| (a * (255 - coverage) + b * coverage) / 255;
                (mix(alpha, 255) << 24)
                    | (mix(alpha / 12, tint[0]) << 16)
                    | (mix(alpha / 14, tint[1]) << 8)
                    | mix(alpha / 18, tint[2])
            };
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wide_and_letterboxed_viewports_keep_the_party_above_equipment() {
        let p = layout(1920, 1080);
        assert!(p.y + 10 * p.pitch < 660);
        assert_eq!(layout(2560, 1080), Layout { x: p.x + 320, ..p });
        assert_eq!(layout(1920, 1200), Layout { y: p.y + 60, ..p });
    }

    #[test]
    fn a_half_full_bar_shows_damage_and_uses_premultiplied_alpha() {
        let mut pixels = vec![0u32; 246 * 40];
        let row = Row {
            name: [0; 48],
            hp: 500,
            max: 1000,
        };
        paint_row(&mut pixels, 246, 40, &row);
        assert_eq!(pixels[30 * 246 + 122], 0xffab3029);
        assert_eq!(pixels[30 * 246 + 123], 0xee241915);
        for p in pixels {
            assert!([p & 255, p >> 8 & 255, p >> 16 & 255]
                .into_iter()
                .all(|c| c <= p >> 24));
        }
    }
}
