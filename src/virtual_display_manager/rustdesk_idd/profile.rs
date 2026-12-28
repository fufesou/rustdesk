use super::{connector, display_target, ResolutionControl, WINDOWS_MODES};
use crate::platform::win_device::{get_instance_device_path, DeviceError, DeviceHandle};
use hbb_common::{anyhow::Context, bail, ResultType};
use std::time::{Duration, Instant};
use uuid::Uuid;
use virtual_display::MonitorMode;
use winapi::shared::{
    guiddef::GUID,
    winerror::{
        ERROR_DEVICE_NOT_CONNECTED, ERROR_FILE_NOT_FOUND, ERROR_NOT_FOUND, ERROR_NOT_READY,
        ERROR_NO_MORE_ITEMS, ERROR_SHARING_VIOLATION,
    },
};

const INTERFACE: GUID = GUID {
    Data1: 0x781ef630,
    Data2: 0x72b2,
    Data3: 0x11d2,
    Data4: [0xb8, 0x52, 0x00, 0xc0, 0x4e, 0xaf, 0x52, 0x72],
};
// DeviceCreateWithLifetime uses these enumerator and instance names in SwDeviceCreate.
const DEVICE_INSTANCE: &str = r"SWD\RustDeskIddDriver\RustDeskIddDriver";
// RustDeskIddDriver/DisplayProfile.h uses METHOD_BUFFERED with read and write access.
pub(super) const fn profile_ioctl(function: u32) -> u32 {
    (winapi::um::winioctl::FILE_DEVICE_UNKNOWN << 16) | (3 << 14) | (function << 2)
}
const SESSION_PROFILE: u32 = profile_ioctl(0x805);
const PROFILE_VERSION: u32 = 1;
const ENABLED: u32 = 1;
const DEVICE_TIMEOUT: Duration = Duration::from_secs(20);
const POLL_INTERVAL: Duration = Duration::from_millis(100);
// Windows remembers the monitor by container ID. The attachment ID belongs to one lease.
const CONNECTOR_UUID_PREFIX: u128 = 0xe3e14b42_a3ca_82ec_ad45_602c00000000;

pub(super) struct Profile {
    device_path: Vec<u16>,
    index: u32,
    id: Uuid,
    attachment: Uuid,
}

impl Profile {
    pub(super) fn new(index: u32) -> Self {
        Self {
            device_path: Vec::new(),
            index,
            id: Uuid::from_u128(CONNECTOR_UUID_PREFIX | u128::from(index)),
            attachment: Uuid::new_v4(),
        }
    }

    fn packet(&self, modes: &[MonitorMode]) -> ResultType<Vec<u8>> {
        let mut ordered = modes.to_vec();
        if !modes.is_empty() {
            ordered.extend(WINDOWS_MODES.into_iter().filter(|mode| {
                !modes
                    .iter()
                    .any(|m| (m.width, m.height, m.sync) == (mode.width, mode.height, mode.sync))
            }));
        }
        let mut packet = Vec::new();
        packet.extend(self.attachment.to_bytes_le());
        packet.extend(PROFILE_VERSION.to_le_bytes());
        packet.extend(self.index.to_le_bytes());
        packet.extend(self.id.to_bytes_le());
        let flags = if modes.is_empty() { 0 } else { ENABLED };
        packet.extend(flags.to_le_bytes());
        packet.extend(u32::try_from(ordered.len())?.to_le_bytes());
        packet.extend(0u32.to_le_bytes()); // Driver-generated EDID.
        for mode in ordered {
            for field in [mode.width, mode.height, mode.sync, 1] {
                packet.extend(field.to_le_bytes());
            }
        }
        Ok(packet)
    }

    pub(super) fn attach(
        mut self,
        modes: &[MonitorMode],
        cancelled: impl Fn() -> bool,
    ) -> ResultType<Self> {
        let deadline = Instant::now() + DEVICE_TIMEOUT;
        loop {
            if cancelled() {
                bail!("Virtual display preparation cancelled");
            }
            match self.try_attach(modes) {
                Ok(()) => return Ok(self),
                Err(error)
                    if error.downcast_ref().is_some_and(device_starting)
                        && Instant::now() < deadline =>
                {
                    std::thread::sleep(POLL_INTERVAL);
                }
                Err(error) => return Err(error).context("Attach RustDesk IDD monitor"),
            }
        }
    }

    fn try_attach(&mut self, modes: &[MonitorMode]) -> ResultType<()> {
        if self.device_path.is_empty() {
            self.device_path = unsafe { get_instance_device_path(&INTERFACE, DEVICE_INSTANCE)? };
        }
        let device = unsafe { DeviceHandle::open_shared(&self.device_path)? };
        self.index = connector::available(self.index, |i| connector::occupied(&device, i))?;
        device.control(SESSION_PROFILE, &self.packet(modes)?, 0)?;
        Ok(())
    }

    pub(super) fn detach(&self) -> ResultType<()> {
        let device = unsafe { DeviceHandle::open_shared(&self.device_path)? };
        device.control(SESSION_PROFILE, &self.packet(&[])?, 0)?;
        Ok(())
    }

    pub(super) fn target(&self) -> ResultType<Option<display_target::Target>> {
        let query = || {
            let device = unsafe { DeviceHandle::open_shared(&self.device_path)? };
            connector::target(&device, self.index, self.id)
        };
        match query() {
            Ok(target) => Ok(Some(target)),
            Err(error) if error.downcast_ref().is_some_and(device_starting) => Ok(None),
            Err(error) => Err(error).context("Query RustDesk IDD monitor"),
        }
    }

    pub(super) fn source(&self) -> ResultType<Option<String>> {
        match self.target()? {
            Some(target) => display_target::active_source(target),
            None => Ok(None),
        }
    }

    pub(super) fn apply_resolution(
        &self,
        source: &str,
        (width, height): (u32, u32),
        control: &ResolutionControl,
    ) -> ResultType<()> {
        let current = self.source();
        if !control.is_allowed() {
            return Ok(());
        }
        if current?.as_deref() != Some(source) {
            bail!("The virtual display source changed before applying its resolution");
        }
        crate::platform::change_resolution(source, width as _, height as _)
    }

    pub(super) fn no_longer_attached(&self) -> bool {
        self.target().is_err_and(|error| target_is_gone(&error))
    }

    pub(super) fn wait_for_source(&self) -> ResultType<String> {
        self.wait_for_source_with(|| self.source())
    }

    pub(super) fn wait_for_new_source(&self, cancelled: impl Fn() -> bool) -> ResultType<String> {
        let mut extended = false;
        self.wait_for_source_with(|| {
            if cancelled() {
                bail!("Virtual display preparation cancelled");
            }
            let Some(target) = self.target()? else {
                return Ok(None);
            };
            let source = display_target::active_source(target)?;
            if source.is_none() && !extended {
                extended = super::extend::extend_if_cloned(target)?;
            }
            Ok(source)
        })
    }

    fn wait_for_source_with(
        &self,
        mut query: impl FnMut() -> ResultType<Option<String>>,
    ) -> ResultType<String> {
        wait_for_activation(|| {
            let Some(name) = query()? else {
                return Ok(None);
            };
            Ok(crate::platform::current_resolution(&name)
                .is_ok()
                .then_some(name))
        })
        .with_context(|| format!("Waiting for RustDesk IDD connector {}", self.index))
    }
}

pub(super) fn target_is_gone(error: &hbb_common::anyhow::Error) -> bool {
    // The named query returns NOT_FOUND for both an empty slot and a different owner.
    matches!(error.downcast_ref::<DeviceError>(), Some(DeviceError::WinApiLastErr(api, e))
        if api == "DeviceIoControl" && e.raw_os_error() == Some(ERROR_NOT_FOUND as i32))
}

pub(super) fn supports_resolution(name: &str, size: (u32, u32)) -> bool {
    crate::platform::resolutions(name)
        .iter()
        .any(|r| (r.width as u32, r.height as u32) == size)
}

fn wait_for_activation(
    mut query: impl FnMut() -> ResultType<Option<String>>,
) -> ResultType<String> {
    let deadline = Instant::now() + DEVICE_TIMEOUT;
    loop {
        if let Some(active) = query()? {
            return Ok(active);
        }
        if Instant::now() >= deadline {
            bail!("Windows did not activate the virtual display before the deadline");
        }
        std::thread::sleep(POLL_INTERVAL);
    }
}

fn device_starting(error: &DeviceError) -> bool {
    let DeviceError::WinApiLastErr(_, error) = error else {
        return false;
    };
    matches!(
        error.raw_os_error().map(|n| n as u32),
        Some(
            ERROR_NOT_READY
                | ERROR_NO_MORE_ITEMS
                | ERROR_FILE_NOT_FOUND
                | ERROR_DEVICE_NOT_CONNECTED
                | ERROR_SHARING_VIOLATION
        )
    )
}

#[cfg(test)]
mod tests {
    use super::super::DEFAULT_MODE;
    use super::*;

    #[test]
    fn peer_and_privacy_profiles_use_driver_connectors() {
        for logical in [4, super::super::privacy::CONNECTOR] {
            let packet = Profile::new(logical).packet(&[DEFAULT_MODE]).unwrap();
            assert_eq!(
                u32::from_le_bytes(packet[20..24].try_into().unwrap()),
                logical
            );
        }
    }

    #[test]
    fn new_monitor_advertises_the_three_windows_sizes_at_60_hz() {
        let packet = Profile::new(0).packet(&[DEFAULT_MODE]).unwrap();
        let modes: Vec<_> = packet[52..]
            .chunks_exact(4)
            .map(|field| u32::from_le_bytes(field.try_into().unwrap()))
            .collect();
        assert_eq!(
            modes,
            [1920, 1080, 60, 1, 2560, 1440, 60, 1, 3840, 2160, 60, 1]
        );
    }

    #[test]
    fn virtual_display_reconnect_keeps_the_windows_monitor_identity() {
        let first = Profile::new(1).packet(&[]).unwrap();
        let reconnect = Profile::new(1).packet(&[]).unwrap();
        let other = Profile::new(2).packet(&[]).unwrap();
        assert_eq!(&first[24..40], &reconnect[24..40]);
        assert_ne!(&first[24..40], &other[24..40]);
        assert_ne!(&first[..16], &reconnect[..16]);
    }

    #[test]
    fn waits_for_a_monitor_that_activates_after_three_enumerations() {
        let mut sources = [None, None, None, Some("DISPLAY7".to_owned())].into_iter();
        let name = wait_for_activation(|| Ok(sources.next().unwrap())).unwrap();
        assert_eq!(name, "DISPLAY7");
    }

    #[test]
    fn custom_size_is_advertised_in_the_session_profile() {
        let profile = Profile::new(2);
        let custom = MonitorMode {
            height: 1200,
            ..DEFAULT_MODE
        };
        let packet = profile.packet(&[custom]).unwrap();
        assert_eq!(&packet[..16], &profile.attachment.to_bytes_le());
        assert_eq!(&packet[24..40], &profile.id.to_bytes_le());
        let fields: Vec<_> = packet[40..]
            .chunks_exact(4)
            .map(|b| u32::from_le_bytes(b.try_into().unwrap()))
            .collect();
        assert_eq!(fields[..7], [ENABLED, 4, 0, 1920, 1200, 60, 1]);
        assert_eq!(profile.packet(&[]).unwrap()[40..], [0; 12]);
    }
}
