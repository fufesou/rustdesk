use hbb_common::{
    anyhow::{anyhow, ensure},
    config::{store_path, unix_unlock_pin, Config},
    toml, ResultType,
};
use std::{io::ErrorKind, path::Path, process::Command};

fn read_user_settings(reader: &mut Command) -> ResultType<String> {
    let output = reader.output()?;
    ensure!(
        output.status.success(),
        "Could not read user settings ({})",
        output.status
    );
    Ok(String::from_utf8(output.stdout)?)
}

pub fn install_daemon_config(prefix: &str, reader: impl Fn() -> Command) -> ResultType<()> {
    let primary = format!("{prefix}.toml");
    let secondary = format!("{prefix}2.toml");
    let identity = if Path::new(&primary).try_exists()? {
        let contents = read_user_settings(reader().arg(&primary))?;
        let table: toml::Table = toml::from_str(&contents)
            .map_err(|_| anyhow!("Invalid user identity configuration"))?;
        ensure!(!table.is_empty(), "Empty user identity configuration");
        Some(table)
    } else {
        None
    };
    let settings = std::fs::metadata(&secondary);
    let missing_settings = matches!(&settings, Err(err) if err.kind() == ErrorKind::NotFound);
    if identity.is_some() || !missing_settings || cfg!(target_os = "macos") {
        // The old service PIN must migrate before either configuration is replaced.
        unix_unlock_pin::install_daemon_config(|| {
            if let Some(table) = identity {
                store_path(Config::file(), toml::Value::Table(table))?;
            }
            match settings {
                Ok(file) if cfg!(target_os = "linux") || file.is_file() => {
                    read_user_settings(reader().arg(secondary))
                }
                Err(err) if !missing_settings => Err(err.into()),
                _ => Ok(String::new()),
            }
        })?;
    }
    #[cfg(target_os = "linux")]
    if missing_settings && hbb_common::config::Config2::file().try_exists()? {
        ensure!(
            Config::get_option("stop-service") != "Y",
            "The retained service configuration requests a stop"
        );
    }
    Ok(())
}

#[cfg(target_os = "linux")]
pub(crate) fn install_linux_config(args: &[String]) -> ResultType<()> {
    use std::os::unix::process::CommandExt;

    let [uid, prefix] = args else {
        hbb_common::bail!("Expected the login UID and configuration prefix");
    };
    let uid = uid.parse()?;
    let user =
        hbb_common::users::get_user_by_uid(uid).ok_or_else(|| anyhow!("Unknown login UID"))?;
    install_daemon_config(prefix, || {
        let mut reader = Command::new("/bin/cat");
        reader.arg("--").gid(user.primary_group_id()).uid(uid);
        reader
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn incomplete_user_settings_are_discarded() {
        let mut reader = Command::new("/bin/sh");
        reader.args(["-c", "printf 'serial = 9\\n'; exit 7"]);
        assert!(read_user_settings(&mut reader).is_err());
    }
}
