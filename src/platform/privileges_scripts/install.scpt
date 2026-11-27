on run {daemon_file, agent_file, user}

  set prefs_dir to "/Users/" & user & "/Library/Preferences/com.carriez.RustDesk/"
  set prefs_prefix to quoted form of (prefs_dir & "RustDesk")

  set sh1 to "echo " & quoted form of daemon_file & " > /Library/LaunchDaemons/com.carriez.RustDesk_service.plist && chown root:wheel /Library/LaunchDaemons/com.carriez.RustDesk_service.plist;"

  set sh2 to "echo " & quoted form of agent_file & " > /Library/LaunchAgents/com.carriez.RustDesk_server.plist && chown root:wheel /Library/LaunchAgents/com.carriez.RustDesk_server.plist;"

  set service_bin to "/usr/bin/env -u HOME " & quoted form of "/Applications/RustDesk.app/Contents/MacOS/service"
  set import_settings to service_bin & " --install-daemon-config " & quoted form of user & " " & prefs_prefix & " || /usr/bin/logger " & quoted form of "RustDesk couldn’t finish copying your settings to the background service. Installation will continue." & ";"

  set sh5 to "launchctl bootout system/com.carriez.RustDesk_service 2>/dev/null || launchctl unload -w /Library/LaunchDaemons/com.carriez.RustDesk_service.plist 2>/dev/null || true; launchctl bootstrap system /Library/LaunchDaemons/com.carriez.RustDesk_service.plist 2>/dev/null || launchctl load -w /Library/LaunchDaemons/com.carriez.RustDesk_service.plist;"

  set sh to sh1 & sh2 & import_settings & sh5

  do shell script sh with prompt "RustDesk wants to install daemon and agent" with administrator privileges
end run
