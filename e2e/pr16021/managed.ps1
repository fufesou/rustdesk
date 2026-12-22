if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REPOSITORY -ne 'fufesou/rustdesk' -or
    $env:GITHUB_REF -ne 'refs/heads/e2e/pr16021-msi-reboot' -or $env:SCENARIO -ne 'managed') {
    throw 'Requires the isolated standard-user runner'
}

function New-TestUser {
    $random = [Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
    $password = ConvertTo-SecureString ($random + '!aA1') -AsPlainText -Force
    $user = New-LocalUser -Name 'MsiStandard' -Password $password
    $users = 'S-1-5-32-545'
    $admins = 'S-1-5-32-544'
    if ($user.SID -notin (Get-LocalGroupMember -SID $users).SID) {
        Add-LocalGroupMember -SID $users -Member $user
    }
    if ($user.SID -in (Get-LocalGroupMember -SID $admins).SID) { throw 'Unexpected administrator' }
    $credential = [PSCredential]::new("$env:COMPUTERNAME\$($user.Name)", $password)
    return @{ Credential = $credential; Sid = $user.SID.Value }
}

function Publish-TestMsi($Product) {
    $folder = Join-Path $env:ProgramFiles 'MsiUpgradeTest'
    $null = New-Item -Path $folder -ItemType Directory
    $file = Join-Path $folder 'target.msi'
    Copy-Item -LiteralPath $Product.File -Destination $file
    if ((Get-FileHash $file).Hash -ne (Get-FileHash $Product.File).Hash) { throw 'Package copy changed' }
    $argsMsi = "/jm ""$file"" /L*V! ""$env:RUNNER_TEMP/assignment.log"""
    $advertise = Start-Process msiexec.exe -ArgumentList $argsMsi -WindowStyle Hidden -PassThru
    if (!$advertise.WaitForExit(60000)) { throw 'Timed out assigning the test package' }
    if ($advertise.ExitCode) { throw "MSI assignment exit $($advertise.ExitCode)" }
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $advertised = 1
    if ($installer.ProductState($Product.ProductCode) -ne $advertised) { throw 'MSI was not advertised' }
    Write-Result 'Administrator assigned only the incoming MSI for this machine'
    return $file
}

function Start-ManagedUpgrade($Product) {
    $file = Publish-TestMsi $Product
    $user = New-TestUser
    $launch = @{
        Credential = $user.Credential
        LoadUserProfile = $true
        WorkingDirectory = Split-Path $file
        PassThru = $true
    }
    $check = '-NoProfile -NonInteractive -Command "$p=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent()); if ($p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 1 }"'
    $probe = Start-Process -FilePath powershell.exe -ArgumentList $check -WindowStyle Hidden @launch
    if (!$probe.WaitForExit(30000) -or $probe.ExitCode) { throw 'Expected a standard-user profile' }
    $homePath = (Get-CimInstance Win32_UserProfile | Where-Object SID -eq $user.Sid).LocalPath
    if (!$homePath -or $homePath -eq $env:USERPROFILE) { throw 'Expected a distinct profile' }
    $config = Join-Path $homePath 'AppData/Roaming/RustDesk/config'
    $null = New-Item -Path $config -ItemType Directory
    Set-Content "$config/RustDesk2.toml" -Value "[options]$([Environment]::NewLine)custom-rendezvous-server = '127.0.0.1'"
    $app = Start-Process -FilePath $installedExe -WindowStyle Normal @launch
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while ($app.MainWindowHandle -eq [IntPtr]::Zero) {
        if ($app.HasExited -or [DateTime]::UtcNow -ge $deadline) { throw 'Standard-user UI did not open' }
        Start-Sleep -Milliseconds 250
        $app.Refresh()
    }
    Write-Result 'Standard user opened RustDesk and is launching the assigned MSI with full UI'
    $log = Join-Path $homePath 'AppData/Local/upgrade.log'
    $options = "/i ""$file"" REBOOT=ReallySuppress /norestart /L*V! ""$log"""
    $process = Start-Process -FilePath msiexec.exe -ArgumentList $options -WindowStyle Normal @launch
    return @{ Process = $process; Log = $log }
}

function Get-ManagedPolicy($Log) {
    $text = Get-Content -LiteralPath $Log -Raw
    $initial = ($text -split 'Action start [\d:.]+: InstallInitialize\.', 2)[0]
    $server = ($initial -split '\r?\n' | Where-Object { $_ -match '^MSI \(s\)' }) -join "`n"
    $restricted = $initial -match 'RestrictedUserControl property|Ignoring disallowed property'
    $ignored = $server -match 'Ignoring disallowed property MSIRESTARTMANAGERCONTROL'
    $received = $server -match "MSIRESTARTMANAGERCONTROL property\. Its value is 'Disable'"
    $disabled = $server -match 'RESTART MANAGER: Disabled'
    Write-Result "Restricted property list $restricted, override ignored $ignored, server received Disable $received, Restart Manager disabled $disabled"
    return $restricted -and !$ignored -and $received -and $disabled
}
