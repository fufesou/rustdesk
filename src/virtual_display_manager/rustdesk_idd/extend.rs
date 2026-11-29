use super::display_target::{configuration, path_target, Target};
use hbb_common::{anyhow::Context, bail, ResultType};
use windows::Win32::{
    Devices::Display::{
        SetDisplayConfig, DISPLAYCONFIG_MODE_INFO, DISPLAYCONFIG_MODE_INFO_TYPE_SOURCE,
        DISPLAYCONFIG_PATH_INFO, QDC_ONLY_ACTIVE_PATHS, QDC_VIRTUAL_MODE_AWARE, SDC_ALLOW_CHANGES,
        SDC_APPLY, SDC_USE_SUPPLIED_DISPLAY_CONFIG, SDC_VIRTUAL_MODE_AWARE,
    },
    Foundation::POINTL,
};

pub(super) fn extend_if_cloned(target: Target) -> ResultType<bool> {
    // The legacy query presents a cross-adapter clone as another target on the physical GPU.
    let Some((paths, mut modes)) = configuration(QDC_ONLY_ACTIVE_PATHS | QDC_VIRTUAL_MODE_AWARE)?
    else {
        return Ok(false);
    };
    if !extend_clone(&paths, &mut modes, target)? {
        return Ok(false);
    }
    let flags =
        SDC_APPLY | SDC_USE_SUPPLIED_DISPLAY_CONFIG | SDC_VIRTUAL_MODE_AWARE | SDC_ALLOW_CHANGES;
    let status = unsafe { SetDisplayConfig(Some(&paths), Some(&modes), flags) };
    if status != 0 {
        return Err(std::io::Error::from_raw_os_error(status))
            .context("Extend the RustDesk IDD desktop");
    }
    Ok(true)
}

fn extend_clone(
    paths: &[DISPLAYCONFIG_PATH_INFO],
    modes: &mut [DISPLAYCONFIG_MODE_INFO],
    target: Target,
) -> ResultType<bool> {
    let Some(path) = paths.iter().find(|p| path_target(p) == target) else {
        return Ok(false);
    };
    let source = &path.sourceInfo;
    let Some(index) = modes.iter().position(|m| {
        m.infoType == DISPLAYCONFIG_MODE_INFO_TYPE_SOURCE
            && m.adapterId == source.adapterId
            && m.id == source.id
    }) else {
        return Ok(false);
    };
    let origin = unsafe { modes[index].Anonymous.sourceMode.position };
    let others = modes.iter().enumerate().filter_map(|(i, mode)| {
        (i != index && mode.infoType == DISPLAYCONFIG_MODE_INFO_TYPE_SOURCE)
            .then(|| unsafe { mode.Anonymous.sourceMode })
    });
    if !others.clone().any(|m| m.position == origin) {
        return Ok(false);
    }
    if paths.iter().any(|p| {
        path_target(p) != target
            && p.sourceInfo.adapterId == source.adapterId
            && p.sourceInfo.id == source.id
    }) {
        bail!("The RustDesk IDD desktop source is shared with another target");
    }
    let Some((right, top)) = others
        .map(|m| (i64::from(m.position.x) + i64::from(m.width), m.position.y))
        .max()
    else {
        return Ok(false);
    };
    modes[index].Anonymous.sourceMode.position = POINTL {
        x: right.try_into()?,
        y: top,
    };
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use windows::Win32::{
        Devices::Display::{DISPLAYCONFIG_MODE_INFO_0, DISPLAYCONFIG_SOURCE_MODE},
        Foundation::LUID,
    };

    #[test]
    fn newly_cloned_idd_gets_a_separate_desktop_without_moving_the_laptop_screen() {
        // Windows exposes the cloned IDD on its own adapter at the laptop's desktop position.
        let physical = LUID {
            LowPart: 7,
            HighPart: 0,
        };
        let idd = LUID {
            LowPart: 9,
            HighPart: 1,
        };
        let mut paths = [DISPLAYCONFIG_PATH_INFO::default(); 2];
        let mut modes = [DISPLAYCONFIG_MODE_INFO::default(); 2];
        for (index, adapter) in [physical, idd].into_iter().enumerate() {
            paths[index].targetInfo.adapterId = adapter;
            paths[index].sourceInfo.adapterId = adapter;
            modes[index].adapterId = adapter;
            modes[index].infoType = DISPLAYCONFIG_MODE_INFO_TYPE_SOURCE;
            modes[index].Anonymous = DISPLAYCONFIG_MODE_INFO_0 {
                sourceMode: DISPLAYCONFIG_SOURCE_MODE {
                    width: 2880,
                    height: 1800,
                    ..Default::default()
                },
            };
        }
        paths[1].targetInfo.id = 257;
        let target = (idd, 257);
        assert!(extend_clone(&paths, &mut modes, target).unwrap());
        assert_eq!(
            unsafe { modes[0].Anonymous.sourceMode.position },
            POINTL::default()
        );
        assert_eq!(
            unsafe { modes[1].Anonymous.sourceMode.position },
            POINTL { x: 2880, y: 0 }
        );
        assert!(!extend_clone(&paths, &mut modes, target).unwrap());
    }
}
