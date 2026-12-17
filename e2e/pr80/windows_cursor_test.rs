use super::{cursor, get_bitmap, get_cursor_data};
use std::{io, mem::size_of, ptr};
use winapi::{
    shared::windef::{HCURSOR, POINT},
    um::winuser::{
        CreateCursor, DestroyCursor, LoadCursorW, CURSORINFO, CURSOR_SHOWING, IDC_ARROW, IDC_HAND,
        IDC_IBEAM, IDC_SIZEWE,
    },
};

const SIDE: usize = 32;
const MASK_STRIDE: usize = SIDE / 8;
const BORDER: usize = 1;
const OUTLINED_SIDE: usize = SIDE + 2 * BORDER;
const RGBA_CHANNELS: usize = 4;
const HOTSPOT: (usize, usize) = (17, 9);
const INVERTED_PIXELS: [(usize, usize); 3] = [(1, 2), HOTSPOT, (28, 21)];
const TRANSPARENT: [u8; RGBA_CHANNELS] = [0, 0, 0, 0];
const BLACK: [u8; RGBA_CHANNELS] = [0, 0, 0, 255];
const WHITE: [u8; RGBA_CHANNELS] = [255; RGBA_CHANNELS];

#[test]
fn shared_system_cursors_select_the_requested_raster() {
    // The runner has one display. Supply the target scale, keeping the same shared handle.
    for (name, resource) in [
        ("arrow", IDC_ARROW),
        ("text", IDC_IBEAM),
        ("hand", IDC_HAND),
        ("resize", IDC_SIZEWE),
    ] {
        let handle = unsafe { LoadCursorW(ptr::null_mut(), resource) };
        assert!(!handle.is_null(), "LoadCursorW({name})");
        let mut initial = None;
        for (scale, side) in [(1.0, 32), (1.5, 48), (2.0, 64), (1.0, 32)] {
            let icon = cursor::icon_info(handle, scale).unwrap();
            let mask = get_bitmap(icon.0.hbmMask).unwrap();
            let height = if icon.is_color() { side } else { side * 2 };
            assert_eq!((mask.bmWidth, mask.bmHeight), (side, height), "{name}");
            let hotspot = (icon.0.xHotspot, icon.0.yHotspot);
            assert!(hotspot.0 < side as u32 && hotspot.1 < side as u32);
            if scale == 1.0 {
                assert_eq!(*initial.get_or_insert(hotspot), hotspot, "{name}");
            }
            println!("{name} target {scale}x: {side}x{side}, hotspot {hotspot:?}");
        }
    }
}

struct TestCursor(HCURSOR);

impl TestCursor {
    fn new() -> Self {
        let and_mask = [u8::MAX; MASK_STRIDE * SIDE];
        let mut xor_mask = [0_u8; MASK_STRIDE * SIDE];
        for (x, y) in INVERTED_PIXELS {
            xor_mask[y * MASK_STRIDE + x / 8] |= 0x80 >> (x % 8);
        }
        let handle = unsafe {
            CreateCursor(
                ptr::null_mut(),
                HOTSPOT.0 as i32,
                HOTSPOT.1 as i32,
                SIDE as i32,
                SIDE as i32,
                and_mask.as_ptr().cast(),
                xor_mask.as_ptr().cast(),
            )
        };
        assert!(
            !handle.is_null(),
            "CreateCursor: {}",
            io::Error::last_os_error()
        );
        Self(handle)
    }
}

impl Drop for TestCursor {
    fn drop(&mut self) {
        unsafe { DestroyCursor(self.0) };
    }
}

fn expected_pixel(x: usize, y: usize) -> [u8; RGBA_CHANNELS] {
    let mut pixel = TRANSPARENT;
    for (source_x, source_y) in INVERTED_PIXELS {
        let distance = x
            .abs_diff(source_x + BORDER)
            .max(y.abs_diff(source_y + BORDER));
        if distance == 0 {
            return BLACK;
        }
        if distance == BORDER {
            pixel = WHITE;
        }
    }
    pixel
}

#[test]
fn xor_cursor_outline_keeps_bitmap_and_hotspot_aligned() {
    let fixture = TestCursor::new();
    let info = CURSORINFO {
        cbSize: size_of::<CURSORINFO>() as u32,
        flags: CURSOR_SHOWING,
        hCursor: fixture.0,
        ptScreenPos: POINT { x: 0, y: 0 },
    };
    let id = cursor::capture(&info).expect("Capture the Win32 monochrome cursor");
    let image = get_cursor_data(id).expect("Read the outlined cursor bitmap");
    assert_eq!(
        (image.width, image.height),
        (OUTLINED_SIDE as i32, OUTLINED_SIDE as i32)
    );
    assert_eq!(
        (image.hotx, image.hoty),
        ((HOTSPOT.0 + BORDER) as i32, (HOTSPOT.1 + BORDER) as i32)
    );
    assert_eq!(
        image.colors.len(),
        OUTLINED_SIDE * OUTLINED_SIDE * RGBA_CHANNELS
    );
    for (index, pixel) in image.colors.chunks_exact(RGBA_CHANNELS).enumerate() {
        let (x, y) = (index % OUTLINED_SIDE, index / OUTLINED_SIDE);
        assert_eq!(
            pixel,
            expected_pixel(x, y),
            "Outlined cursor pixel ({x}, {y})"
        );
    }
    println!(
        "Win32 XOR cursor: {}x{}, hotspot ({}, {})",
        image.width, image.height, image.hotx, image.hoty
    );
}
