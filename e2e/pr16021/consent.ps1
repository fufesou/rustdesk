if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REPOSITORY -ne 'fufesou/rustdesk' -or
    $env:GITHUB_REF -ne 'refs/heads/e2e/pr16021-msi-reboot' -or $env:VARIANT -ne 'consent' -or
    $env:SCENARIO -ne 'managed' -or $env:MSI_UI -ne 'wizard') {
    throw 'Requires an isolated administrator consent runner'
}

function New-AdministratorLaunch($Folder) {
    $policy = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
    Write-Result "Existing policy EnableLUA=$($policy.EnableLUA), ConsentPromptBehaviorAdmin=$($policy.ConsentPromptBehaviorAdmin), PromptOnSecureDesktop=$($policy.PromptOnSecureDesktop)"
    $user = New-TestUser
    $users = 'S-1-5-32-545'
    $admins = 'S-1-5-32-544'
    $account = Get-LocalGroupMember -SID $users | Where-Object { $_.SID.Value -eq $user.Sid }
    if (!$account) { throw 'Temporary local user missing' }
    Add-LocalGroupMember -SID $admins -Member $account
    if ($user.Sid -notin (Get-LocalGroupMember -SID $admins).SID.Value) { throw 'Temporary administrator missing' }
    $launch = @{
        Credential = $user.Credential
        LoadUserProfile = $true
        WorkingDirectory = $Folder
        PassThru = $true
    }
    $check = '-NoProfile -NonInteractive -Command "$p=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent()); if ($p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 10 } else { exit 0 }"'
    $probe = Start-Process -FilePath powershell.exe -ArgumentList $check -WindowStyle Hidden @launch
    $fullAdmin = 10
    if (!$probe.WaitForExit(30000) -or $probe.ExitCode -notin 0,$fullAdmin) { throw 'Could not check the administrator token' }
    Write-Result "Local Administrators membership verified, profile probe has active administrator role $($probe.ExitCode -eq $fullAdmin)"
    $profilePath = (Get-CimInstance Win32_UserProfile | Where-Object SID -eq $user.Sid).LocalPath
    if (!$profilePath -or $profilePath -eq $env:USERPROFILE) { throw 'Expected a distinct administrator profile' }
    $config = Join-Path $profilePath 'AppData/Roaming/RustDesk/config'
    $null = New-Item -Path $config -ItemType Directory
    Set-Content "$config/RustDesk2.toml" -Value "[options]$([Environment]::NewLine)custom-rendezvous-server = '127.0.0.1'"
    return @{ Options = $launch; Log = Join-Path $profilePath 'AppData/Local/upgrade.log' }
}

function Invoke-ConsentWizard($File) {
    $folder = Join-Path $env:ProgramFiles 'MsiConsentTest'
    $null = New-Item -Path $folder -ItemType Directory
    $copy = Join-Path $folder 'target.msi'
    Copy-Item -LiteralPath $File -Destination $copy
    if ((Get-FileHash $copy).Hash -ne (Get-FileHash $File).Hash) { throw 'Package copy changed' }
    $profileInfo = New-AdministratorLaunch $folder
    $launch = $profileInfo.Options
    $app = Start-Process -FilePath $installedExe -WindowStyle Normal @launch
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while ($app.MainWindowHandle -eq [IntPtr]::Zero) {
        if ($app.HasExited -or [DateTime]::UtcNow -ge $deadline) { throw 'Administrator UI did not open' }
        Start-Sleep -Milliseconds 250
        $app.Refresh()
    }
    Write-Result 'Temporary administrator opened the old RustDesk UI and is launching the unassigned MSI'
    $log = $profileInfo.Log
    $options = "/i ""$copy"" REBOOT=ReallySuppress /norestart /L*V! ""$log"""
    $process = Start-Process -FilePath msiexec.exe -ArgumentList $options -WindowStyle Normal @launch
    try {
        $code = Wait-Installer $process wizard msiexec
    } finally {
        Write-Trace $log
        $null = Get-ManagedPolicy $log
    }
    return @{ Code = $code; Log = $log }
}

function Assert-ConsentSuccess($Old, $New, $Log) {
    $text = Get-Content -LiteralPath $Log -Raw
    $preflight = ($text -split 'Action start [\d:.]+: InstallInitialize\.', 2)[0]
    if ($preflight -notmatch 'InstallValidate\. Return value 1' -or $preflight -notmatch 'RESTART MANAGER: Disabled') {
        throw 'Unassigned upgrade did not apply the policy before validation'
    }
    if ($text -notmatch 'Skipping action: Wix4CheckRebootRequired_' -or $text -notmatch 'RemoveExistingProducts\. Return value 1') {
        throw 'Missing old product removal or reboot check skip'
    }
    $msi = New-Object -ComObject WindowsInstaller.Installer
    if ($msi.ProductState($Old.ProductCode) -ne -1) { throw 'Old product still registered' }
    Assert-Installed $New
    Assert-NoPendingFiles
    $payload = Get-ChildItem -LiteralPath "$env:RUNNER_TEMP/application" -Recurse -File -Filter RustDesk.exe
    foreach ($binary in 'RustDesk.exe','librustdesk.dll') {
        $expected = Get-FileHash -LiteralPath (Join-Path $payload.DirectoryName $binary)
        $actual = Get-FileHash -LiteralPath (Join-Path (Split-Path $installedExe) $binary)
        if ($actual.Hash -ne $expected.Hash) { throw "Wrong $binary after unassigned upgrade" }
    }
    Write-Result 'PASS unassigned administrator upgrade completed without supplying an interactive UAC response'
}

function Test-AdministratorConsent($File) {
    Write-Result "$env:GITHUB_SHA on $env:ImageOS $env:ImageVersion $env:ARCH unassigned administrator wizard"
    if (Test-Path -LiteralPath $installedExe) { throw 'Runner already has RustDesk installed' }
    Initialize-Loopback
    $old = Read-Product "$env:RUNNER_TEMP/1.4.8.msi"
    $new = Read-Product $File
    $null = Invoke-Install $old quiet setup
    Assert-Installed $old
    $msi = New-Object -ComObject WindowsInstaller.Installer
    if ($msi.ProductState($new.ProductCode) -ne -1) { throw 'Incoming product already assigned or installed' }
    $service = Get-CimInstance Win32_Service -Filter "Name='RustDesk'"
    $before = @{ Hash = (Get-FileHash $installedExe).Hash; ServiceId = $service.ProcessId; State = $service.State }
    $run = Invoke-ConsentWizard $new.File
    $text = Get-Content -LiteralPath $run.Log -Raw
    if ($text -match 'Note: 1: 1610|FilesInUse\. Dialog created') { throw 'Unexpected restart or files in use dialog' }
    if ($run.Code -eq 0) {
        Assert-ConsentSuccess $old $new $run.Log
        return
    }
    $cancelled = 1602
    if ($run.Code -ne $cancelled -or $text -notmatch 'MSI_LUA:.*(prompt|consent|elevation)' -or $text -notmatch 'User cancel[l]?ed') {
        throw "Unexplained administrator exit $($run.Code)"
    }
    $validated = $text -match 'InstallValidate\. Return value 1'
    Write-Result "Administrator elevation cancelled with no answer, InstallValidate completed $validated"
    Assert-PreviousVersion $old $before
    Write-Result 'PASS cancellation on the unassigned administrator path left the previous installation intact'
}
