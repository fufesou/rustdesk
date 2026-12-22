$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REPOSITORY -ne 'fufesou/rustdesk' -or
    $env:GITHUB_REF -ne 'refs/heads/e2e/pr16021-msi-reboot') { throw 'Requires the isolated MSI runner' }
. "$PSScriptRoot/dialogs.ps1"
. "$PSScriptRoot/disk.ps1"
if ($env:SCENARIO -eq 'managed') { . "$PSScriptRoot/managed.ps1" }
$evidence = Join-Path $env:RUNNER_TEMP 'pr16021-evidence'
$null = New-Item -ItemType Directory -Path $evidence -Force
$installedExe = Join-Path $env:ProgramFiles 'RustDesk\RustDesk.exe'

function Write-Result($Message) {
    Write-Host $Message
    Add-Content -LiteralPath "$evidence/results.md" -Value "- $Message"
    Add-Content -LiteralPath $env:GITHUB_STEP_SUMMARY -Value "- $Message"
}

function Get-ReleaseMsi($Version) {
    $pins = @{
        '1.4.8' = @{
            x86_64 = '17117c3a609445bb49cb9298c5cb53cf9c95f0bc4eae8353b81bb5b280c03307'
            aarch64 = 'ec5b7531a1aeec3baf14a536e0d3c516818d968626e3755ccacc0f86c7e81613'
        }
        '1.4.9' = @{
            x86_64 = 'c87d2f4cef2a5acd6003b6507dcfbf5d5168a256db082cd90b54d35193224aaa'
            aarch64 = '30bc8925e62c7ade52371758c2b944036ed2386f6c554e9e59f3bcfef06c7cd9'
        }
    }
    $file = Join-Path $env:RUNNER_TEMP "$Version.msi"
    $name = "rustdesk-$Version-$env:ARCH.msi"
    gh release download $Version -R rustdesk/rustdesk -p $name -O $file
    $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
    if ($hash -ne $pins[$Version][$env:ARCH]) { throw "Release digest mismatch for $name" }
    if ((Get-AuthenticodeSignature -LiteralPath $file).Status -ne 'Valid') { throw "Invalid signature for $name" }
    Write-Result "Verified signed $name SHA-256 $hash"
}

function Read-Product($File) {
    $msi = New-Object -ComObject WindowsInstaller.Installer
    $path = (Resolve-Path -LiteralPath $File).Path
    $db = $msi.OpenDatabase($path, 0)
    $view = $db.OpenView('SELECT `Property`, `Value` FROM `Property`')
    $view.Execute()
    $product = @{ File = $path }
    while ($row = $view.Fetch()) {
        if ($row.StringData(1) -in 'ProductCode','UpgradeCode','ProductVersion','ProductName') {
            $product[$row.StringData(1)] = $row.StringData(2)
        }
    }
    $view.Close()
    if ($product.ProductName -ine 'RustDesk' -or !$product.ProductCode -or !$product.UpgradeCode) {
        throw 'Unexpected MSI product'
    }
    return $product
}

function Initialize-Loopback {
    $service = Join-Path $env:WINDIR 'ServiceProfiles\LocalService\AppData\Roaming'
    foreach ($profileDir in $env:APPDATA, $service) {
        $folder = Join-Path $profileDir 'RustDesk\config'
        $null = New-Item -ItemType Directory -Path $folder -Force
        Set-Content -LiteralPath "$folder/RustDesk2.toml" -Value "[options]$([Environment]::NewLine)custom-rendezvous-server = '127.0.0.1'"
    }
}

function Write-Trace($Log) {
    if (!(Test-Path -LiteralPath $Log)) { throw 'Missing MSI verbose log' }
    $actions = 'CostFinalize|Wix4(?:CloseApplications|CheckRebootRequired)_(?:X64|A64)|InstallValidate|InstallInitialize|RemoveExistingProducts|TryStopDeleteService|TerminateProcesses|InstallFiles|InstallFinalize|LaunchApp(?:Tray)?'
    $events = "Action (?:start|ended) [\d:.]+: (?:$actions)\.(?: Return value \d+)?|Skipping action: InstallValidate|RESTART MANAGER: (?:Detected|Session opened|Failed|Will attempt)|(?:Info |Error |Note: 1: )(?:1307|1601|1603|1605|1702|1703|1732|1902|1903)\b|(?:MsiRM)?FilesInUse\. Dialog created|MainEngineThread is returning \d+"
    $events += '|MSIRESTARTMANAGERCONTROL (?:property\. Its value is .Disable.|= Disable)|RESTART MANAGER: (?:Disabled|Will not be used)'
    $events += '|Skipping action: Wix4CheckRebootRequired_(?:X64|A64)|Reboot required by deferred CustomAction\.'
    $events += '|(?:Info |Error |Note: 1: )1610\b|RESTART MANAGER: Did detect (?:that the client process|that a critical application|that a critical service|that an application|that a process)'
    $matchesFound = Select-String -LiteralPath $Log -Pattern $events
    foreach ($event in $matchesFound) {
        $line = "$($event.LineNumber) $($event.Matches[0].Value)"
        Write-Host $line
        Add-Content -LiteralPath "$evidence/events.txt" -Value $line
    }
}

function Assert-QuietInstall($Log) {
    # The old package can attempt LaunchAppTray while uninstalling. Its action line alone
    # does not prove a launch, and it does not belong to the incoming package.
    $text = Get-Content -LiteralPath $Log -Raw
    $parts = $text -split 'Action ended [\d:.]+: RemoveExistingProducts\. Return value \d+'
    if ($parts[-1] -match 'Action start [\d:.]+: LaunchApp(Tray)?\.') {
        throw 'The incoming package requested a quiet UI or tray launch'
    }
    $running = Get-CimInstance Win32_Process -Filter "Name='RustDesk.exe'"
    $tray = $running | Where-Object { $_.ExecutablePath -ieq $installedExe -and $_.CommandLine -match '(?:^|\s)--tray\b' }
    if ($tray) { throw 'RustDesk tray is running after silent install' }
    Write-Result 'Quiet installation did not launch the UI or leave a tray running'
}

function Assert-NoPendingFiles {
    $key = Get-Item -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager'
    foreach ($name in 'PendingFileRenameOperations','PendingFileRenameOperations2') {
        if ($key.GetValue($name) -match '(?i)\\RustDesk\\') { throw 'RustDesk file operation pending at reboot' }
    }
    Write-Result 'No RustDesk file replacements pending at reboot'
}

function Assert-RestartScope($Log) {
    if ($env:VARIANT -in 'reboot','candidate' -and $env:SCENARIO -ne 'low') {
        $text = Get-Content -LiteralPath $Log -Raw
        $events = ($text -split 'Action ended [\d:.]+: RemoveExistingProducts\. Return value \d+')[-1]
        if ($events -match 'Action start [\d:.]+: Wix4CheckRebootRequired_|Reboot required by deferred CustomAction') {
            throw 'Unexpected WiX reboot check after installation'
        }
        if ($events -notmatch 'Skipping action: Wix4CheckRebootRequired_(X64|A64)') {
            throw 'Missing evidence that Windows Installer skipped the WiX reboot check'
        }
        Write-Result 'Windows Installer skipped the WiX reboot check'
    }
    $defaultPolicy = $env:MSI_UI -eq 'quiet' -or $env:SCENARIO -eq 'fresh'
    if (!$defaultPolicy -and $env:SCENARIO -ne 'low') { return }
    $text = Get-Content -LiteralPath $Log -Raw
    $incoming = ($text -split 'Action start [\d:.]+: InstallInitialize\.', 2)[0]
    if ($incoming -match 'Action start [\d:.]+: Wix4CloseApplications_') {
        throw 'The installer tried to close RustDesk outside the intended wizard upgrade'
    }
    if ($defaultPolicy -and $incoming -match "MSIRESTARTMANAGERCONTROL property\. Its value is 'Disable'") {
        throw 'The package set a default Restart Manager policy for a fresh or silent install'
    }
    Write-Result 'No early window close outside the eligible upgrade path'
}

function Invoke-Install($Product, $Mode, $Stage) {
    $log = Join-Path $env:RUNNER_TEMP "$Stage.log"
    $argsMsi = "/i ""$($Product.File)"" REBOOT=ReallySuppress /norestart /L*V! ""$log"""
    if ($Mode -eq 'quiet') { $argsMsi += ' /qn LAUNCH_TRAY_APP=N' }
    if ($Stage -eq 'target' -and $env:REVIEW_POLICY) {
        if ($env:REVIEW_POLICY -cnotin 'Disable','disable','DISABLE') { throw 'Unexpected review policy' }
        Write-Result "Explicit MSIRESTARTMANAGERCONTROL=$env:REVIEW_POLICY"
        $argsMsi += " MSIRESTARTMANAGERCONTROL=$env:REVIEW_POLICY"
    }
    $lowSpace = $Stage -eq 'target' -and $env:SCENARIO -eq 'low'
    if ($lowSpace) { $argsMsi += ' INSTALLFOLDER=V:\RustDesk' }
    $style = if ($Mode -eq 'quiet') { 'Hidden' } else { 'Normal' }
    if ($Stage -eq 'target' -and $env:SCENARIO -eq 'client') {
        $engine = 'MsiInstallProduct'
        Write-Result 'Running native MsiInstallProduct with full UI, REBOOT=ReallySuppress and an open read handle'
        $arguments = "-NoProfile -STA -File ""$PSScriptRoot\client.ps1"""
        $process = Start-Process pwsh.exe -ArgumentList $arguments -WindowStyle Hidden -PassThru
    } else {
        $engine = 'msiexec'
        Write-Result "Running $Stage $($Product.ProductVersion) $Mode with REBOOT=ReallySuppress /norestart"
        $process = Start-Process msiexec.exe -ArgumentList $argsMsi -WindowStyle $style -PassThru
    }
    try {
        $exitCode = Wait-Installer $process $Mode $engine
    } catch {
        Write-Result $_.Exception.Message
        throw
    } finally {
        Write-Trace $log
    }
    if ($Stage -eq 'target') { Assert-RestartScope $log }
    if ($lowSpace) {
        Assert-SpaceRejection $log $exitCode $Mode
        return $log
    }
    if ($exitCode -ne 0) { throw "Unexpected $Stage installer exit $exitCode" }
    if ($Mode -eq 'quiet') { Assert-QuietInstall $log }
    Assert-NoPendingFiles
    return $log
}

function Test-AlternateSpelling($Package) {
    try {
        Test-Upgrade $Package
    } catch {
        if ($_.Exception.Message -cne 'Visible installer dialog MsiRMFilesInUse') { throw }
        $log = Get-Content -LiteralPath "$env:RUNNER_TEMP/target.log" -Raw
        if (!$log.Contains("MSIRESTARTMANAGERCONTROL property. Its value is '$env:REVIEW_POLICY'")) {
            throw 'The explicit override did not reach the installer'
        }
        if ($log -notmatch 'RESTART MANAGER: Session opened' -or $log -match 'Action start [\d:.]+: Wix4CloseApplications_') {
            throw 'Unexpected Restart Manager or close behavior'
        }
        Write-Result 'Observed Restart Manager dialog for noncanonical spelling. Upgrade stopped at the prompt.'
        return
    }
    throw 'Expected a Restart Manager dialog for the noncanonical spelling'
}

function Assert-Installed($Product) {
    $msi = New-Object -ComObject WindowsInstaller.Installer
    $installed = 5
    if ($msi.ProductState($Product.ProductCode) -ne $installed) { throw 'Wrong installed product' }
    if (!(Test-Path -LiteralPath $installedExe -PathType Leaf)) { throw 'Missing installed binary' }
    $service = Get-Service -Name RustDesk
    $service.WaitForStatus('Running', [TimeSpan]::FromSeconds(30))
    $path = (Get-CimInstance Win32_Service -Filter "Name='RustDesk'").PathName
    if ($path -ine """$installedExe"" --service") { throw 'Unexpected service executable' }
    Write-Result 'Product registered, executable present, expected service running'
}

function Initialize-Upgrade($Old, $New) {
    if ($Old.ProductCode -eq $New.ProductCode -or $Old.UpgradeCode -ne $New.UpgradeCode) {
        throw 'Test requires distinct products in the same upgrade family'
    }
    $same = ([version]$Old.ProductVersion).ToString(3) -eq ([version]$New.ProductVersion).ToString(3)
    if ($same -ne ($env:SCENARIO -eq 'same')) { throw 'Unexpected source and target version relationship' }
    Write-Result "Distinct ProductCodes, matching UpgradeCode, same three-field version $same"
    $setup = if ($env:VARIANT -eq 'both-assigned') {
        Read-Product (Publish-TestMsi $Old 'previous')
    } else { $Old }
    $null = Invoke-Install $setup quiet setup
    Assert-Installed $Old
    if ($env:SCENARIO -in 'low','service') { return }
    if ($env:SCENARIO -eq 'stopped' -or $env:VARIANT -in 'pr-stopped','master-stopped') {
        Stop-Service -Name RustDesk
        $deadline = [DateTime]::UtcNow.AddSeconds(30)
        while ([Diagnostics.Process]::GetProcessesByName('rustdesk').Count -gt 0) {
            if ([DateTime]::UtcNow -ge $deadline) { throw 'RustDesk processes remain after stopping service' }
            Start-Sleep -Milliseconds 250
        }
        Write-Result 'Old service stopped and RustDesk processes exited'
        if ($env:SCENARIO -ne 'managed') { return }
    }
    if ($env:SCENARIO -eq 'managed') {
        Test-ManagedCancellation $Old $New
        return
    }
    $app = Start-Process -FilePath $installedExe -WindowStyle Normal -PassThru
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while ($app.MainWindowHandle -eq [IntPtr]::Zero) {
        if ($app.HasExited -or [DateTime]::UtcNow -ge $deadline) { throw 'Old RustDesk UI did not open' }
        Start-Sleep -Milliseconds 250
        $app.Refresh()
    }
    Write-Result 'Old service and RustDesk main window active'
}

function Test-Upgrade($File) {
    Write-Result "$env:GITHUB_SHA on $env:ImageOS $env:ImageVersion $env:ARCH $env:SCENARIO $env:MSI_UI"
    if (Test-Path -LiteralPath $installedExe) { throw 'Runner already has RustDesk installed' }
    Initialize-Loopback
    $new = Read-Product $File
    if ($env:SCENARIO -ne 'fresh') {
        $previous = if ($env:SCENARIO -eq 'same') { '1.4.9' } else { '1.4.8' }
        $old = Read-Product "$env:RUNNER_TEMP/$previous.msi"
        Initialize-Upgrade $old $new
    }
    if ($env:SCENARIO -eq 'low') {
        New-LowSpaceTarget
        $before = (Get-FileHash -LiteralPath $installedExe).Hash
        $service = Get-CimInstance Win32_Service -Filter "Name='RustDesk'"
        $null = Invoke-Install $new $env:MSI_UI target
        Assert-Installed $old
        $current = Get-CimInstance Win32_Service -Filter "Name='RustDesk'"
        if ((Get-FileHash -LiteralPath $installedExe).Hash -ne $before -or $service.ProcessId -ne $current.ProcessId) {
            throw 'Low-space rejection disrupted the old executable or service'
        }
        Write-Result 'PASS original product, executable and running service survived disk-space rejection'
        return
    }
    $log = Invoke-Install $new $env:MSI_UI target
    $text = Get-Content -LiteralPath $log -Raw
    # The old product runs its own uninstaller inside RemoveExistingProducts.
    $preflight = ($text -split 'Action start [\d:.]+: InstallInitialize\.', 2)[0]
    if ($preflight -notmatch 'Action ended [\d:.]+: InstallValidate\. Return value 1') {
        throw 'Incoming package did not complete InstallValidate before InstallInitialize'
    }
    if ($text -match '(?:MsiRM)?FilesInUse\. Dialog created|(?:Info |Error |Note: 1: )(?:1610|1902|1903)\b') {
        throw 'Unexpected prompt or delayed file operation'
    }
    if ($old) {
        if ($text -notmatch 'WIX_UPGRADE_DETECTED.*' + [regex]::Escape($old.ProductCode)) { throw 'Old MSI was not detected' }
        $msi = New-Object -ComObject WindowsInstaller.Installer
        if ($msi.ProductState($old.ProductCode) -ne -1) { throw 'Old product still registered' }
    }
    Assert-Installed $new
    if ($env:MSI_SOURCE) {
        $payload = Get-ChildItem -LiteralPath "$env:RUNNER_TEMP/application" -Recurse -File -Filter RustDesk.exe
        foreach ($binary in 'RustDesk.exe','librustdesk.dll') {
            $expected = Get-FileHash -LiteralPath (Join-Path $payload.DirectoryName $binary)
            $actual = Get-FileHash -LiteralPath (Join-Path (Split-Path $installedExe) $binary)
            if ($actual.Hash -ne $expected.Hash) { throw "Installed $binary differs from the target payload" }
        }
        Write-Result 'Verified installed RustDesk.exe and librustdesk.dll against the target payload'
    }
    Write-Result 'PASS validation, user interaction, exit code and installed state'
}
