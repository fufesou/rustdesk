use librustdesk::*;

#[cfg(not(target_os = "macos"))]
fn main() {}

#[cfg(target_os = "macos")]
fn main() {
    let args: Vec<String> = std::env::args().collect();
    crate::common::load_custom_client();
    if args.get(1).map(String::as_str) == Some("--install-daemon-config") {
        if let Err(err) = install_daemon_config(&args[2..]) {
            eprintln!("Failed to install daemon configuration: {err}");
            std::process::exit(1);
        }
        return;
    }
    if args.len() > 1 && args[1] == "--write-plists" {
        if let Err(e) = librustdesk::platform::write_plists() {
            eprintln!("Failed to write plists: {}", e);
            std::process::exit(1);
        }
        std::process::exit(0);
    }
    hbb_common::init_log(false, "service");
    crate::start_os_service();
}

#[cfg(target_os = "macos")]
fn install_daemon_config(args: &[String]) -> hbb_common::ResultType<()> {
    let [user, prefix] = args else {
        hbb_common::bail!("Expected the login user and configuration prefix");
    };
    crate::common::init_sodium();
    crate::platform::unix_service_config::install_daemon_config(prefix, || {
        let mut reader = std::process::Command::new("/usr/bin/sudo");
        reader.args(["-n", "-u", user, "--", "/bin/cat"]);
        reader
    })
}
