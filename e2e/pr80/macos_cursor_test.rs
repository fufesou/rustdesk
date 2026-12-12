use super::{cursor, CursorData};
use cocoa::{
    base::{id, nil, BOOL, YES},
    foundation::{NSPoint, NSSize},
};
use hbb_common::protobuf::Message;
use objc::{class, msg_send, rc::autoreleasepool, sel, sel_impl};
use std::{env, fs, path::Path};

const CHANNELS: usize = 4;

extern "C" {
    fn NSApplicationLoad() -> BOOL;
}

fn check_representation(data: &CursorData, points: NSSize, hotspot: NSPoint, scale: f64) {
    let width = (points.width * scale).round() as i32;
    let height = (points.height * scale).round() as i32;
    assert_eq!((data.width, data.height), (width, height));
    let x = (hotspot.x * f64::from(width) / points.width).round() as i32;
    let y = (hotspot.y * f64::from(height) / points.height).round() as i32;
    assert_eq!(
        (data.hotx, data.hoty),
        (x.min(width - 1), y.min(height - 1))
    );
    assert_eq!(data.scale, scale);
    assert_eq!(
        data.colors.len(),
        width as usize * height as usize * CHANNELS
    );
    assert!(data.colors.chunks_exact(CHANNELS).any(|p| p[3] > 0));
    assert!(data.colors.chunks_exact(CHANNELS).any(|p| p[3] == 0));
}

#[test]
fn appkit_cursor_artwork_at_one_and_two_x() {
    let directory = env::var_os("PR80_MACOS_RESULTS").expect("report directory");
    autoreleasepool(|| unsafe {
        // The test executable skips the AppKit startup that initializes the standard cursors.
        assert_eq!(NSApplicationLoad(), YES, "initialize AppKit");
        let arrow: id = msg_send![class!(NSCursor), arrowCursor];
        let text: id = msg_send![class!(NSCursor), IBeamCursor];
        let hand: id = msg_send![class!(NSCursor), pointingHandCursor];
        let resize: id = msg_send![class!(NSCursor), resizeLeftRightCursor];
        for (name, shape) in [
            ("arrow", arrow),
            ("ibeam", text),
            ("hand", hand),
            ("resize", resize),
        ] {
            assert_ne!(shape, nil, "AppKit cursor {name}");
            let image: id = msg_send![shape, image];
            let points: NSSize = msg_send![image, size];
            let hotspot: NSPoint = msg_send![shape, hotSpot];
            let packet = cursor::data(shape, 1, 2.0).expect("capture the AppKit cursor");
            let retina = packet
                .high_resolution
                .as_ref()
                .expect("Retina representation");
            check_representation(&packet, points, hotspot, 1.0);
            check_representation(retina, points, hotspot, 2.0);
            let single = cursor::data(shape, 1, 1.0).expect("capture the 1x cursor");
            assert_eq!(single.colors, packet.colors);
            assert!(single.high_resolution.is_none());
            for (density, data) in [("1x", single), ("2x", packet)] {
                let path = Path::new(&directory).join(format!("{name}-{density}.pb"));
                fs::write(path, data.write_to_bytes().unwrap()).unwrap();
            }
            println!(
                "{name}: {}x{} points, hotspot ({}, {})",
                points.width, points.height, hotspot.x, hotspot.y
            );
        }
    });
}
