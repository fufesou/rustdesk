use super::*;

#[cfg(all(target_os = "macos", feature = "flutter"))]
#[test]
fn macos_local_settings_pin_survives_restart_without_a_daemon() -> ResultType<()> {
    use hbb_common::config::APP_NAME;
    use std::{env, fs, process::Command};

    const STEP: &str = "RUSTDESK_TEST_LOCAL_SETTINGS_PIN";
    if let Ok(step) = env::var(STEP) {
        let dir = env::current_dir()?;
        *APP_NAME.write().unwrap() = dir.join("Client").to_str().unwrap().to_owned();
        assert_eq!(Config2::file(), dir.join("Client2.toml"));
        if step == "set" {
            assert_eq!(gui_request("unlock-method")?, "local-admin");
            return set("4321".into());
        }
        // A GUI reopening beside the user server applies this configuration snapshot.
        let snapshot = Data::SyncConfig(Some((Config::get(), Config2::get()).into()));
        let Data::SyncConfig(Some(configs)) =
            serde_json::from_slice(&serde_json::to_vec(&snapshot)?)?
        else {
            panic!("missing user configuration");
        };
        Config2::set(configs.1);
        assert_eq!(gui_request("configured")?, "true");
        assert_eq!(gui_request("unlock-method")?, "pin");
        assert_eq!(gui_request("pin:1234")?, "false");
        assert_eq!(gui_request("pin:4321")?, "true");
        check_read_only_pin_removal(&dir)?;
        set(String::new())?;
        assert_eq!(gui_request("configured")?, "false");
        assert_eq!(gui_request("pin:")?, "false");
        return Ok(());
    }

    let dir = std::path::Path::new("/tmp").join(uuid::Uuid::new_v4().simple().to_string());
    fs::create_dir(&dir)?;
    let test =
        "ipc::unix_unlock_pin::tests::macos_local_settings_pin_survives_restart_without_a_daemon";
    let results = ["set", "verify"].map(|step| {
        Command::new(env::current_exe()?)
            .args(["--exact", test, "--nocapture"])
            .env(STEP, step)
            .current_dir(&dir)
            .output()
    });
    fs::remove_dir_all(dir)?;
    for result in results {
        let output = result?;
        assert!(output.status.success(), "{output:?}");
    }
    Ok(())
}

#[cfg(all(target_os = "macos", feature = "flutter"))]
fn check_read_only_pin_removal(dir: &std::path::Path) -> ResultType<()> {
    use std::{fs, os::unix::fs::PermissionsExt};

    let original = fs::read(Config2::file())?;
    let permissions = fs::metadata(dir)?.permissions();
    fs::set_permissions(dir, fs::Permissions::from_mode(0o500))?;
    let result = set(String::new());
    fs::set_permissions(dir, permissions)?;
    assert!(result.is_err(), "Removing a read-only PIN must fail");
    assert_eq!(fs::read(Config2::file())?, original);
    assert_eq!(gui_request("pin:4321")?, "true");
    Ok(())
}

#[test]
fn network_pin_verification_does_not_authorize_pin_changes() {
    let uid = 1000;
    let token = [42; 32];
    for key in [None, Some(digest(&token))] {
        let mut grants = Grants::default();
        assert!(grants.verify(uid, key, || Ok(true)).unwrap());
        assert_eq!(grants.authorized(uid, &token), key.is_some());
    }
}

#[test]
fn security_unlock_reports_a_full_grant_table() {
    let uid = 1000;
    let new_key = Some([u8::MAX; 32]);
    for (valid, key, expected) in [
        (true, new_key, Err("Please try later".to_owned())),
        (false, new_key, Ok(false)),
        (true, None, Ok(true)),
    ] {
        let mut grants = Grants::default();
        for index in 0..MAX_GRANTS {
            assert!(grants.approve(uid, [index as u8; 32]));
        }
        let result = grants.verify(uid, key, || Ok(valid));
        assert_eq!(result.map_err(|err| err.to_string()), expected);
    }
}

#[test]
fn pin_management_requires_the_users_own_approved_token() {
    let token = [42; 32];
    let mut grants = Grants::default();
    let owner = 1000;
    assert!(!grants.authorized(owner, &token));
    assert!(!grants.admin_approve(owner, owner, digest(&token)));
    assert!(grants.admin_approve(0, owner, digest(&token)));
    assert!(!grants.authorized(owner + 1, &token));
    assert!(!grants.authorized(owner, &digest(&token)));
    assert!(grants.authorized(owner, &token));
}

#[test]
fn pin_changes_require_the_current_console_user_or_root() {
    let uid = 1000;
    let change = Request::Set(Some([42; 32]), "fixture".into());
    assert!(change.check_active_user(uid, || Some(uid)).is_ok());
    for active in [Some(uid + 1), None] {
        let error = change.check_active_user(uid, || active).unwrap_err();
        assert_eq!(error.to_string(), REQUIRED);
    }
    assert!(change.check_active_user(0, || None).is_ok());
}
