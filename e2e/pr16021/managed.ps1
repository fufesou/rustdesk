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

function Publish-TestMsi($Product, $Stage) {
    if ($Stage -notin 'previous','incoming') { throw 'Unknown assignment stage' }
    $folder = Join-Path $env:ProgramFiles "MsiUpgradeTest-$Stage"
    $null = New-Item -Path $folder -ItemType Directory
    $file = Join-Path $folder 'target.msi'
    Copy-Item -LiteralPath $Product.File -Destination $file
    if ((Get-FileHash $file).Hash -ne (Get-FileHash $Product.File).Hash) { throw 'Package copy changed' }
    $argsMsi = "/jm ""$file"" /L*V! ""$env:RUNNER_TEMP/assignment-$Stage.log"""
    $advertise = Start-Process msiexec.exe -ArgumentList $argsMsi -WindowStyle Hidden -PassThru
    if (!$advertise.WaitForExit(60000)) { throw 'Timed out assigning the test package' }
    if ($advertise.ExitCode) { throw "MSI assignment exit $($advertise.ExitCode)" }
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $advertised = 1
    if ($installer.ProductState($Product.ProductCode) -ne $advertised) { throw 'MSI was not advertised' }
    Write-Result "Administrator assigned the $Stage MSI for this machine"
    return $file
}

# Check the installed tray separately from the service PID. Allow a recreated
# callback window, but check it before the separate administrator upgrade.
function Get-RustDeskTrayCallback([string]$Stage) {
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    do {
        $processes = Get-CimInstance Win32_Process -Filter "Name='RustDesk.exe'"
        foreach ($item in $processes) {
            if ($item.ExecutablePath -ine $installedExe -or $item.CommandLine -notmatch '(?:^|\s)--tray\b') { continue }
            $handle = [InstallerWindow]::TrayCallback([int]$item.ProcessId)
            if ($handle -ne [IntPtr]::Zero) {
                Write-Result "$Stage installed tray_icon_app callback present"
                return [int]$item.ProcessId
            }
        }
        Start-Sleep -Milliseconds 250
    } while ([DateTime]::UtcNow -lt $deadline)
    return $null
}

function Assert-RustDeskTrayCallback([int]$OriginalId, [string]$Stage) {
    $currentId = Get-RustDeskTrayCallback $Stage
    if (!$currentId) {
        $alive = $OriginalId -in [Diagnostics.Process]::GetProcessesByName('RustDesk').Id
        Write-Result "$Stage missing RustDesk tray_icon_app window. Original tray process running = $alive"
        throw "$Stage missing RustDesk tray_icon_app window"
    }
}

function Start-ManagedUpgrade($Product, $Fixture) {
    $file = Publish-TestMsi $Product 'incoming'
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
    $appLaunch = $launch
    if ($Fixture) {
        $settings = Set-PeerOptions $Fixture (Join-Path $env:APPDATA 'RustDesk/config')
        $appLaunch = @{ PassThru = $true; WorkingDirectory = Split-Path $installedExe }
    }
    $trayId = $null
    if ($env:VARIANT -notin 'pr-stopped','master-stopped') {
        $app = Start-Process -FilePath $installedExe -WindowStyle Normal @appLaunch
        $deadline = [DateTime]::UtcNow.AddSeconds(30)
        while ($app.MainWindowHandle -eq [IntPtr]::Zero) {
            if ($app.HasExited -or [DateTime]::UtcNow -ge $deadline) { throw 'Standard-user UI did not open' }
            Start-Sleep -Milliseconds 250
            $app.Refresh()
        }
        if ($Fixture) { Write-Result 'The interactive runner opened the installed RustDesk main window' }
        else { Write-Result 'Standard user opened the old RustDesk main window' }
        $trayId = Get-RustDeskTrayCallback 'Before wizard'
        if (!$trayId) { throw 'Test setup failed. No installed RustDesk tray callback before upgrade.' }
    }
    if ($Fixture) { Start-LocalPeer $Fixture $appLaunch $settings }
    Write-Result 'Standard user is launching the assigned MSI with full UI'
    $log = Join-Path $homePath 'AppData/Local/upgrade.log'
    $options = "/i ""$file"" REBOOT=ReallySuppress /norestart /L*V! ""$log"""
    $process = Start-Process -FilePath msiexec.exe -ArgumentList $options -WindowStyle Normal @launch
    return @{ Process = $process; Log = $log; TrayId = $trayId }
}

function Write-RemovalEvidence($Text) {
    $section = [regex]::Match($Text, '(?s)Action start [\d:.]+: RemoveExistingProducts\.(.*?)Action ended [\d:.]+: RemoveExistingProducts\.')
    if (!$section.Success) { return }
    $events = $section.Groups[1].Value -split '\r?\n'
    $markers = 'MSI_LUA|elevat(?:ed|ion)|credentials?|prompt(?:ing)?|consent|authoriz(?:ed|ation)|required|denied|cancelled|canceled|failed|timeout|privileges|managed|uninstall|administrator|user|system|not|returning|1602|1603|1625|1730'
    foreach ($line in $events) {
        if ($line -notmatch 'MSI_LUA:|prompt|consent|credentials?|denied|cancelled|canceled|returning [0-9]+') { continue }
        $words = [regex]::Matches($line, "(?i)\b($markers)\b").Value
        if ($words) { Write-Result "Old product removal event $($words -join ' ')" }
    }
}

function Get-ManagedPolicy($Log) {
    $text = Get-Content -LiteralPath $Log -Raw
    Write-RemovalEvidence $text
    $initial = ($text -split 'Action start [\d:.]+: InstallInitialize\.', 2)[0]
    $server = ($initial -split '\r?\n' | Where-Object { $_ -match '^MSI \(s\)' }) -join "`n"
    $restricted = $initial -match 'RestrictedUserControl property|Ignoring disallowed property'
    $ignored = $server -match 'Ignoring disallowed property MSIRESTARTMANAGERCONTROL'
    $received = $server -match "MSIRESTARTMANAGERCONTROL property\. Its value is 'Disable'"
    $disabled = $server -match 'RESTART MANAGER: Disabled'
    Write-Result "Restricted property list $restricted, override ignored $ignored, server received Disable $received, Restart Manager disabled $disabled"
    return $restricted -and !$ignored -and $received -and $disabled
}

function Assert-PreviousVersion($Old, $Before) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $installed = 5
    if ($installer.ProductState($Old.ProductCode) -ne $installed) { throw 'Previous product no longer registered' }
    $service = Get-CimInstance Win32_Service -Filter "Name='RustDesk'"
    if (!$service -or $service.ProcessId -ne $Before.ServiceId -or $service.State -ne $Before.State) {
        throw 'Cancelling separate elevation changed service state'
    }
    if ((Get-FileHash -LiteralPath $installedExe).Hash -ne $Before.Hash) { throw 'Previous EXE changed' }
    $output = Join-Path $env:RUNNER_TEMP 'previous-version.txt'
    $check = Start-Process -FilePath $installedExe -ArgumentList '--version' -WindowStyle Hidden -PassThru -RedirectStandardOutput $output
    $versionTimeout = [TimeSpan]::FromSeconds(30)
    if (!$check.WaitForExit([int]$versionTimeout.TotalMilliseconds) -or $check.ExitCode -ne 0) { throw 'Old binary version check failed' }
    $expected = ([version]$Old.ProductVersion).ToString(3)
    if ((Get-Content $output -Raw).Trim() -notmatch ('^' + [regex]::Escape($expected) + '\b')) { throw 'Previous executable version changed' }
    Assert-NoPendingFiles
    Write-Result "After cancellation the old registration, service and EXE are intact. RustDesk reports $expected."
}

function Test-ManagedCancellation($Old, $New) {
    $service = Get-CimInstance Win32_Service -Filter "Name='RustDesk'"
    $before = @{ Hash = (Get-FileHash $installedExe).Hash; ServiceId = $service.ProcessId; State = $service.State }
    $run = Start-ManagedUpgrade $New
    try {
        $exitCode = Wait-Installer $run.Process wizard msiexec
    } catch {
        if ($env:VARIANT -eq 'master-active' -and $_.Exception.Message -eq 'Visible installer dialog RebootWarning') {
            Assert-RustDeskTrayCallback $run.TrayId 'At master warning'
        }
        throw
    } finally {
        Write-Trace $run.Log
        $policy = Get-ManagedPolicy $run.Log
    }
    if ($policy -ne ($env:VARIANT -ne 'master-stopped')) { throw 'Unexpected installer service policy' }
    $text = Get-Content -LiteralPath $run.Log -Raw
    $cancelled = 1602
    if ($exitCode -ne $cancelled -or $text -notmatch 'RemoveExistingProducts\. Return value 2') {
        throw 'Expected cancellation during old product removal without administrator consent'
    }
    Assert-RestartScope $run.Log
    Assert-NoRestartPrompt $text
    if ($text -notmatch 'InstallValidate\. Return value 1') { throw 'The incoming MSI did not pass validation' }
    if ($text -notmatch 'MSI_LUA:.*Elevation.*required.*prompt.*credentials' -or $text -notmatch 'User cancelled') {
        throw 'Missing Windows Installer evidence of a separate credential prompt and cancellation'
    }
    Write-Result 'Standard-user attempt ended at the separate administrator prompt (1602).'
    Assert-PreviousVersion $Old $before
    if ($run.TrayId) { Assert-RustDeskTrayCallback $run.TrayId 'After cancellation' }
    Write-Result 'Starting a separate installation as the runner administrator using the verified MSI.'
}

function Assert-UpgradeFiles($Same) {
    $payload = Get-ChildItem -LiteralPath "$env:RUNNER_TEMP/application" -Recurse -File -Filter RustDesk.exe
    $sameBytes = $true
    foreach ($name in 'RustDesk.exe','librustdesk.dll') {
        $source = Get-FileHash -LiteralPath (Join-Path (Split-Path $installedExe) $name)
        $target = Get-FileHash -LiteralPath (Join-Path $payload.DirectoryName $name)
        $sameBytes = $sameBytes -and $source.Hash -eq $target.Hash
    }
    Write-Result "Source and target EXE and DLL both match before the wizard $sameBytes"
    if ($sameBytes -ne $Same) { throw 'Wrong application files for this cancellation scenario' }
}

function Assert-CancellationPoint($Text, $Same) {
    $exitClicked = (Get-Content "$evidence/results.md" -Raw) -match 'Wizard FilesInUse Exit'
    if (!$Same) {
        if (!$exitClicked -or $Text -notmatch 'InstallValidate\. Return value 2' -or
            $Text -match 'Action start [\d:.]+: InstallInitialize\.') {
            throw 'Expected classic Exit during validation before installation'
        }
        return
    }
    if ($exitClicked -or $Text -notmatch 'InstallValidate\. Return value 1' -or
        $Text -notmatch 'RemoveExistingProducts\. Return value 2' -or
        $Text -notmatch 'MSI_LUA:.*Elevation.*required.*prompt.*credentials' -or $Text -notmatch 'User cancelled') {
        throw 'Expected the same-payload upgrade to stop at the credential prompt without a file dialog'
    }
    Write-Result 'Same application files. No classic prompt. Cancellation occurred at administrator elevation.'
}

function Test-OpenWindowCancellation($File) {
    Write-Result "$env:GITHUB_SHA on $env:ImageOS $env:ImageVersion $env:ARCH $env:VARIANT wizard"
    if (Test-Path -LiteralPath $installedExe) { throw 'Unexpected initial installation' }
    Initialize-Loopback
    $same = $env:VARIANT -eq 'exit-same'
    $version = if ($same) { '1.4.9' } else { '1.4.8' }
    $old = Read-Product "$env:RUNNER_TEMP/$version.msi"
    $new = Read-Product $File
    if ($old.UpgradeCode -ne $new.UpgradeCode -or $old.ProductCode -eq $new.ProductCode) { throw 'Invalid upgrade family' }
    $null = Invoke-Install $old quiet setup
    Assert-Installed $old
    Assert-UpgradeFiles $same
    $service = Get-CimInstance Win32_Service -Filter "Name='RustDesk'"
    $before = @{ Hash = (Get-FileHash $installedExe).Hash; ServiceId = $service.ProcessId; State = $service.State }
    $run = Start-ManagedUpgrade $new
    try {
        $code = Wait-Installer $run.Process wizard msiexec
    } finally {
        Write-Trace $run.Log
        $policy = Get-ManagedPolicy $run.Log
    }
    $cancelled = 1602
    $text = Get-Content -LiteralPath $run.Log -Raw
    Assert-NoRestartPrompt $text
    Assert-RestartScope $run.Log
    if (!$policy -or $code -ne $cancelled) { throw 'Expected policy and cancellation exit 1602' }
    Assert-CancellationPoint $text $same
    Assert-RustDeskTrayCallback $run.TrayId 'After cancellation'
    if (@(Get-DisplayedRustDeskMain).Count -ne 1) { throw 'Missing main window after cancellation' }
    Assert-PreviousVersion $old $before
    Write-Result 'PASS cancellation preserved the old main window, tray callback, executable and service'
}
