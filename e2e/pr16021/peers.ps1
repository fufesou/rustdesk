. "$PSScriptRoot/localpeer.ps1"

function New-LocalFixture {
    $secret = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(16)) + '!aA1'
    $service = Join-Path $env:WINDIR 'ServiceProfiles\LocalService\AppData\Roaming'
    $config = @"
[options]
custom-rendezvous-server = '127.0.0.1'
enable-lan-discovery = 'N'
enable-check-update = 'N'
direct-server = 'Y'
whitelist = '127.0.0.1/32'
approve-mode = 'password'
verification-method = 'use-permanent-password'
enable-keyboard = 'Y'
enable-file-transfer = 'Y'
"@
    foreach ($parent in $env:APPDATA, $service) {
        $folder = Join-Path $parent 'RustDesk\config'
        if (!(Test-Path -LiteralPath $folder)) { $null = New-Item -ItemType Directory -Path $folder }
        Set-Content -LiteralPath "$folder/RustDesk2.toml" -Value $config
    }
    $transfer = $env:VARIANT.StartsWith('transfer-')
    $port = if ($transfer) { [LocalSession]::FilePort } else { [LocalSession]::HostPort }
    $fixture = @{ Address = "127.0.0.1:$port"; Secret = $secret; Transfer = $transfer }
    if (!$transfer) { return $fixture }
    $temp = Join-Path $env:PUBLIC 'Documents\MsiTestData'
    $null = New-Item -ItemType Directory -Path $temp
    $source = Join-Path $temp 'original.bin'
    $destination = Join-Path $temp 'received.bin'
    $fileSize = 48MB
    [IO.File]::WriteAllBytes($source, [Security.Cryptography.RandomNumberGenerator]::GetBytes($fileSize))
    return $fixture + @{ From = $source; To = $destination; Pipe = [LocalSession]::PaceUpload() }
}

function Initialize-TestHost($Fixture) {
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    $tcp = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()
    while ([LocalSession]::HostPort -notin $tcp.GetActiveTcpListeners().Port) {
        if ([DateTime]::UtcNow -ge $deadline) { throw 'Direct test listener did not start' }
        Start-Sleep -Milliseconds 250
    }
    # Let the installed daemon confirm configuration, without printing the generated value or CLI output.
    $ack = Join-Path $env:RUNNER_TEMP 'local-host-setup.txt'
    $setup = Start-Process $installedExe -ArgumentList @('--password', $Fixture.Secret) -WindowStyle Hidden -PassThru -RedirectStandardOutput $ack
    $timeout = [TimeSpan]::FromSeconds(30)
    if (!$setup.WaitForExit([int]$timeout.TotalMilliseconds) -or $setup.ExitCode -or
        !(Select-String -LiteralPath $ack -Pattern '^Done!$' -Quiet)) {
        throw 'Installed service did not acknowledge local test setup'
    }
    Write-Result 'The installed service acknowledged the disposable local host configuration'
}

function Set-PeerOptions($Fixture, $Folder) {
    $peers = Join-Path $Folder 'peers'
    if (!(Test-Path $peers)) { $null = New-Item -Path $peers -ItemType Directory }
    $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Fixture.Address))
    $settings = Join-Path $peers "base64_$encoded.toml"
    if (Test-Path $settings) { throw 'Expected a new local-only test profile' }
    Set-Content "$Folder/RustDesk_local.toml" -Value @'
[options]
show-scam-warning = 'N'
disable-floating-window = 'Y'
'@
    $peer = 'lock_after_session_end = true'
    if ($Fixture.Transfer) {
        # These are the fields consumed by FileModel.loadLastJob for a resumed outgoing file.
        $job = @{
            id = 1; remote = $Fixture.To; to = $Fixture.From; file_num = 0
            show_hidden = $false; is_remote = $false; auto_start = $true
        } | ConvertTo-Json -Compress
        $peer = @"
[transfer]
write_jobs = []
read_jobs = ['$job']
"@
    }
    Set-Content -LiteralPath $settings -Value $peer
    # 1.4.8 discards recent peers with an empty platform at startup (hbb_common 387603f47).
    Add-Content -LiteralPath $settings -Value @'
[info]
platform = 'Windows'
'@
    return $settings
}

function Test-LocalLink {
    $tcp = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()
    $links = @($tcp.GetActiveTcpConnections() | Where-Object {
        $_.LocalEndPoint.Port -eq [LocalSession]::HostPort -and $_.State -eq 'Established'
    })
    foreach ($link in $links) {
        if (![Net.IPAddress]::IsLoopback($link.RemoteEndPoint.Address.MapToIPv4())) { throw 'Unexpected nonlocal peer' }
    }
    if ($links.Count -gt 1) { throw 'Unexpected additional direct connection' }
    return $links.Count -eq 1
}

function Get-LocalManager {
    $current = [Diagnostics.Process]::GetCurrentProcess().SessionId
    Get-CimInstance Win32_Process -Filter "Name='RustDesk.exe'" | Where-Object {
        $_.ExecutablePath -ieq $installedExe -and $_.SessionId -eq $current -and $_.CommandLine -match '\s--cm(\s|$)'
    }
}

function Get-ReceivedBytes($Fixture) {
    if (Test-Path -LiteralPath $Fixture.To) { return (Get-Item -LiteralPath $Fixture.To).Length }
    $part = "$($Fixture.To).download"
    if (Test-Path -LiteralPath $part) { return (Get-Item -LiteralPath $part).Length }
    return 0
}

function Test-ClientLogin {
    $folder = Join-Path $env:APPDATA 'RustDesk/log'
    if (!(Test-Path $folder)) { return $false }
    $logs = Get-ChildItem -LiteralPath $folder -File -Recurse -Filter '*.log'
    foreach ($log in $logs) {
        if (Select-String -LiteralPath $log.FullName -Pattern 'handle_peer_info :' -SimpleMatch -Quiet) { return $true }
    }
    return $false
}

function Write-PeerSetupStatus($Fixture) {
    $service = Join-Path $env:WINDIR 'ServiceProfiles\LocalService\AppData\Roaming'
    foreach ($parent in $env:APPDATA, $service) {
        $logDir = Join-Path $parent 'RustDesk/log'
        $client = $parent -eq $env:APPDATA
        if (!(Test-Path $logDir)) { Write-Result "Test log folder missing. Controller $client"; continue }
        $logs = @(Get-ChildItem $logDir -File -Recurse -Filter '*.log')
        Write-Result "Application logs. Controller $client, files $($logs.Count)"
        foreach ($label in 'handle_peer_info','restore read_job','Failed to load peer config','new read waiting job','Connection opened from','Connection closed','Connection manager error') {
            $seen = @($logs | Where-Object { Select-String -LiteralPath $_.FullName -Pattern $label -Quiet })
            Write-Result "Application event $label observed $($seen.Count -gt 0)"
        }
    }
    if ($Fixture.Transfer) { Write-Result "Local test file bytes received $(Get-ReceivedBytes $Fixture)" }
}

function Wait-ForLocalPeer($Fixture, $Settings) {
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    do {
        Start-Sleep -Milliseconds 500
        if ($Fixture.Transfer -and $Fixture.Pipe.IsFaulted) { $Fixture.Pipe.GetAwaiter().GetResult() }
        $live = Test-LocalLink
        $authorized = Test-ClientLogin
        $manager = @(Get-LocalManager).Count -eq 1
        if (!$live -or !$authorized -or !$manager) { continue }
        if (!$Fixture.Transfer -and (Select-String -LiteralPath $Settings -Pattern '^lock_after_session_end\s*=\s*true' -Quiet)) {
            Write-Result 'Direct desktop session authenticated. Connection Manager active, lock on disconnect enabled.'
            return
        }
        if ($Fixture.Transfer -and (Get-ReceivedBytes $Fixture) -gt 0) { return }
    } while ([DateTime]::UtcNow -lt $deadline)
    Write-Result "Local setup status. Connected $live, authenticated $authorized, connection manager $manager"
    Write-PeerSetupStatus $Fixture
    $active = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    $listening = [LocalSession]::HostPort -in $active.Port
    $cmCount = @(Get-LocalManager).Count
    Write-Result "Direct listener present $listening. Installed managers $cmCount. Upload test $($Fixture.Transfer)"
    throw 'Timed out waiting for the real local session or incoming file data'
}

function Start-LocalPeer($Fixture, $Launch, $Settings) {
    if (Test-ClientLogin) { throw 'Unexpected peer activity before starting the test' }
    $option = if ($Fixture.Transfer) { 'auto_start' } else { 'lock_after_session_end' }
    if (!(Select-String -LiteralPath $Settings -Pattern $option -SimpleMatch -Quiet)) { throw 'Peer options lost on startup' }
    Write-Result 'Saved session settings are present after the main window opened. No prior login events.'
    $mode = if ($Fixture.Transfer) { '--file-transfer' } else { '--connect' }
    $arguments = "$mode $($Fixture.Address) --password $($Fixture.Secret)"
    $null = Start-Process -FilePath $installedExe -ArgumentList $arguments -WindowStyle Normal @Launch
    Wait-ForLocalPeer $Fixture $Settings
    Write-Result 'Observed a new successful login response in the client and a live local connection'
    $first = if ($Fixture.Transfer) { Get-ReceivedBytes $Fixture }
    Start-Sleep -Seconds 2
    if (!(Test-LocalLink) -or [LocalSession]::IsLocked()) { throw 'Expected a live connection on an unlocked desktop' }
    if ($Fixture.Transfer) {
        $next = Get-ReceivedBytes $Fixture
        if ($next -le $first -or (Test-Path $Fixture.To)) { throw 'The local upload is not in progress' }
        Write-Result "Before the wizard, the local upload grew from $first to $next bytes"
    }
    Write-Result 'Live loopback session and unlocked desktop confirmed before launching MSI'
}

function Write-LiveStatus($Stage) {
    Write-Result "$Stage at $([DateTime]::Now.ToString('HH:mm:ss.fff')). Direct connection $(Test-LocalLink), workstation locked $([LocalSession]::IsLocked())"
}

function Assert-UploadResult($Fixture, $Fixed) {
    $after = Get-ReceivedBytes $Fixture
    $finished = Test-Path -LiteralPath $Fixture.To
    $live = Test-LocalLink
    Write-Result "After cancellation the receiver has $after bytes. Completed $finished, connected $live"
    if (!$live -and !$finished) {
        if ($Fixed) { throw 'Cancellation interrupted the upload' }
        Write-Result 'Observed an interrupted upload before the old installation was removed'
        return
    }
    if ($Fixed -and ($finished -or !$live)) { throw 'Upload was not still active at Exit' }
    $deadline = [DateTime]::UtcNow.AddSeconds(120)
    while (!(Test-Path -LiteralPath $Fixture.To)) {
        if ($Fixture.Pipe.IsFaulted) { $Fixture.Pipe.GetAwaiter().GetResult() }
        if ([DateTime]::UtcNow -ge $deadline) { throw 'Timed out waiting for the received file' }
        Start-Sleep -Milliseconds 500
    }
    $source = Get-FileHash -LiteralPath $Fixture.From
    $received = Get-FileHash -LiteralPath $Fixture.To
    if ($source.Hash -ne $received.Hash) { throw 'Upload contents differ' }
    Write-Result 'The uploaded file completed and its SHA-256 matches the source'
}

function Assert-DesktopResult($Fixed) {
    if ($Fixed -and (!(Test-LocalLink) -or [LocalSession]::IsLocked())) { throw 'Cancellation disrupted the desktop' }
    if (!(Test-LocalLink)) {
        Write-Result "The desktop session disconnected during the old attempt. Locked $([LocalSession]::IsLocked())"
        return
    }
    if ([LocalSession]::IsLocked()) { throw 'Unexpected lock with an active connection' }
    $cm = @(Get-LocalManager)
    if ($cm.Count -ne 1) { throw 'Expected one running connection manager after cancellation' }
    # Only after all cancellation assertions, close the disposable connection to prove the lock setting.
    Write-Result 'Positive control after cancellation. Closing the test Connection Manager window now.'
    $process = [Diagnostics.Process]::GetProcessById($cm[0].ProcessId)
    if (!$process.CloseMainWindow()) { throw 'Cannot close the local Connection Manager' }
    $deadline = [DateTime]::UtcNow.AddSeconds(20)
    while ((Test-LocalLink) -or ![LocalSession]::IsLocked()) {
        if ([DateTime]::UtcNow -ge $deadline) {
            Write-LiveStatus 'Positive control timeout'
            throw 'The positive control did not disconnect and lock'
        }
        Start-Sleep -Milliseconds 250
    }
    Write-LiveStatus 'Positive control after intentional disconnect'
}

function Test-PeerCancellation($File) {
    Write-Result "$env:GITHUB_SHA on $env:ImageOS $env:ImageVersion $env:ARCH $env:VARIANT wizard"
    if ((Test-Path $installedExe) -or [LocalSession]::IsLocked()) { throw 'Expected a clean unlocked runner' }
    $fixed = $env:VARIANT.EndsWith('-fixed')
    $sameUser = $env:PEER_SAME_USER -eq 'true'
    if ($sameUser) { . "$PSScriptRoot/sameuser.ps1" }
    $fixture = New-LocalFixture
    $old = Read-Product "$env:RUNNER_TEMP/1.4.8.msi"
    $new = Read-Product $File
    if ($old.UpgradeCode -ne $new.UpgradeCode -or $old.ProductCode -eq $new.ProductCode) { throw 'Invalid upgrade family' }
    $null = Invoke-Install $old quiet setup
    Assert-Installed $old
    Initialize-TestHost $fixture
    $service = Get-CimInstance Win32_Service -Filter "Name='RustDesk'"
    $before = @{ Hash = (Get-FileHash $installedExe).Hash; ServiceId = $service.ProcessId; State = $service.State }
    $run = if ($sameUser) { Start-SameUserUpgrade $new $fixture } else { Start-ManagedUpgrade $new $fixture }
    try {
        $code = if ($sameUser -and !$fixed) { Wait-PreviousWizard $run } else { Wait-Installer $run.Process wizard msiexec }
    } finally {
        Write-LiveStatus 'After installer attempt'
        Write-Trace $run.Log
        $policy = if ($sameUser) { Test-SameUserPolicy $run.Log } else { Get-ManagedPolicy $run.Log }
    }
    $cancelled = 1602
    $text = Get-Content -LiteralPath $run.Log -Raw
    $classic = (Get-Content "$evidence/results.md" -Raw) -match 'Wizard FilesInUse Exit'
    if (!$policy -or $code -ne $cancelled) { throw 'Missing user cancellation or expected policy' }
    Assert-NoRestartPrompt $text
    if ($fixed) {
        Assert-RestartScope $run.Log
        if (!$classic -or $text -match 'Action start [\d:.]+: InstallInitialize\.') { throw 'Expected early Exit' }
        Assert-RustDeskTrayCallback $run.TrayId 'After cancellation'
    } else {
        if ($text -notmatch 'Action start [\d:.]+: Wix4CloseApplications_') { throw 'Old WiX action did not run' }
        if (!$sameUser -and !$classic -and $text -notmatch 'RemoveExistingProducts\. Return value 2') { throw 'Unknown cancellation' }
    }
    Assert-PreviousVersion $old $before
    Write-LiveStatus 'Before any control action'
    if ($fixture.Transfer) { Assert-UploadResult $fixture $fixed } else { Assert-DesktopResult $fixed }
    Write-Result "PASS $env:VARIANT cancellation observations"
}
