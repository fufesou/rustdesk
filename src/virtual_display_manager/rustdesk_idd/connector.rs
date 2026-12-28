use super::{display_target, profile::profile_ioctl};
use crate::platform::win_device::{DeviceError, DeviceHandle};
use hbb_common::{bail, ResultType};
use uuid::Uuid;
use winapi::shared::winerror::ERROR_NOT_FOUND;

// The driver exposes six connectors. Keep slots 4 and 5 reserved for future use.
pub(super) const ACTIVE_COUNT: u32 = 4;
const QUERY_CONNECTOR: u32 = profile_ioctl(0x807);
const QUERY_COLOR: u32 = profile_ioctl(0x803);
const STATE_BYTES: usize = std::mem::size_of::<[u8; 16]>() + std::mem::size_of::<u64>();

pub(super) fn available(
    preferred: u32,
    mut occupied: impl FnMut(u32) -> Result<bool, DeviceError>,
) -> Result<u32, DeviceError> {
    for offset in 0..ACTIVE_COUNT {
        let index = (preferred + offset) % ACTIVE_COUNT;
        if !occupied(index)? {
            return Ok(index);
        }
    }
    Err(DeviceError::Raw("No free RustDesk IDD connector".into()))
}

pub(super) fn occupied(device: &DeviceHandle, index: u32) -> Result<bool, DeviceError> {
    match state(device, index) {
        Ok(_) => Ok(true),
        Err(DeviceError::WinApiLastErr(_, e))
            if e.raw_os_error() == Some(ERROR_NOT_FOUND as i32) =>
        {
            Ok(false)
        }
        Err(error) => Err(error),
    }
}

fn state(device: &DeviceHandle, index: u32) -> Result<[u8; STATE_BYTES], DeviceError> {
    let bytes = device.control(QUERY_CONNECTOR, &index.to_le_bytes(), STATE_BYTES)?;
    bytes
        .try_into()
        .map_err(|_| DeviceError::Raw("Invalid RustDesk IDD connector state".into()))
}

pub(super) fn target(
    device: &DeviceHandle,
    index: u32,
    container: Uuid,
) -> ResultType<display_target::Target> {
    let before = state(device, index)?;
    let mut identity = index.to_le_bytes().to_vec();
    identity.extend(container.to_bytes_le());
    let reply = device.control(QUERY_COLOR, &identity, display_target::REPLY_SIZE)?;
    let after = state(device, index)?;
    // A replacement can reuse the container and color generation, but not Arrival.
    if before != after || !after.starts_with(&container.to_bytes_le()) {
        bail!("The RustDesk IDD attachment changed during the target query");
    }
    display_target::target_id(&reply)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn headless_peer_and_privacy_displays_leave_slots_four_and_five_unused() {
        let mut used = Vec::new();
        for preferred in [0, 1, 4, 5] {
            used.push(available(preferred, |i| Ok(used.contains(&i))).unwrap());
        }
        assert_eq!(used, [0, 1, 2, 3]);
        assert!(available(2, |i| Ok(used.contains(&i))).is_err());
    }
}
