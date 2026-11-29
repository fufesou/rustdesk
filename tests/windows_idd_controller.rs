#![cfg(all(windows, feature = "flutter"))]

use winapi::um::libloaderapi::{
    SetDefaultDllDirectories, LOAD_LIBRARY_SEARCH_SYSTEM32, LOAD_LIBRARY_SEARCH_USER_DIRS,
};

#[test]
fn loads_the_bundled_idd_controller_with_restricted_dll_search() {
    // The release loader policy is process-wide, so this is a standalone integration test.
    let flags = LOAD_LIBRARY_SEARCH_SYSTEM32 | LOAD_LIBRARY_SEARCH_USER_DIRS;
    assert_ne!(unsafe { SetDefaultDllDirectories(flags) }, 0);
    assert_eq!(
        virtual_display::get_driver_install_path(),
        Some(dylib_virtual_display::win10::DRIVER_INSTALL_PATH),
    );
}
