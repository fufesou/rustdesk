use super::wayland_scale;
use base::platform::linux::get_wayland_displays;
use std::{env, process::Command};

const PRIMARY: (i32, i32) = (2560, 1440);
const SECONDARY: (i32, i32) = (1280, 960);

#[test]
#[ignore = "needs the private two-output Mutter compositor"]
fn live_mutter_output_density() {
    let fixture = env::var_os("PR80_WAYLAND_CONFIG").expect("Mutter display fixture");
    for scale in [1.0_f64, 1.25, 2.0, 1.0] {
        let status = Command::new("/usr/bin/python3")
            .arg(&fixture)
            .args(["set", &scale.to_string()])
            .status()
            .expect("configure the test compositor");
        assert!(status.success(), "set the target scale to {scale}");
        let displays = get_wayland_displays().expect("read the real Wayland outputs");
        assert_eq!(displays.len(), 2, "{displays:?}");
        let output = |size| {
            displays
                .iter()
                .find(|d| (d.width, d.height) == size)
                .unwrap()
        };
        let primary = output(PRIMARY);
        let secondary = output(SECONDARY);
        let logical = (
            (f64::from(PRIMARY.0) / scale) as i32,
            (f64::from(PRIMARY.1) / scale) as i32,
        );
        assert_eq!(primary.logical_size, Some(logical), "{primary:?}");
        assert_eq!(secondary.logical_size, Some(SECONDARY), "{secondary:?}");
        assert_eq!((secondary.x, secondary.y), (logical.0, 0));
        assert_eq!(wayland_scale(primary).unwrap(), scale);
        assert_eq!(wayland_scale(secondary).unwrap(), 1.0);
        println!("Wayland cursor density {scale}, primary {primary:?}, secondary {secondary:?}");
    }
}
