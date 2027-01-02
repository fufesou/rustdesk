# A second local desktop for UI tests on a disposable Windows Server runner.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:TEST_HOSTING -ne 'github-hosted' -or
    $env:GITHUB_REPOSITORY -ne 'fufesou/rustdesk' -or $env:GITHUB_REF_NAME -ne 'e2e/flutter-unix-file-drop') {
    throw 'Only the hosted test branch may create this desktop'
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -ReferencedAssemblies System.Windows.Forms -TypeDefinition @'
public sealed class RunnerDisplay : System.Windows.Forms.AxHost {
    public RunnerDisplay() : base("8B918B82-7985-4C24-89DF-C33AD2BBFBCD") {}
    public object Client { get { return GetOcx(); } }
}
'@

function New-RunnerDisplay {
    $form = New-Object System.Windows.Forms.Form
    $form.Width = 640
    $form.Height = 480
    $form.ShowInTaskbar = $false
    $display = New-Object RunnerDisplay
    $display.Dock = 'Fill'
    $form.Controls.Add($display)
    $form.Show()
    return $form
}

function Connect-RunnerDisplay($client, $account, $password) {
    $client.Server = '127.0.0.1'
    $client.Domain = $env:COMPUTERNAME
    $client.UserName = $account
    $client.DesktopWidth = 1280
    $client.DesktopHeight = 800
    $settings = $client.AdvancedSettings9
    $settings.EnableCredSspSupport = $true
    $settings.RedirectClipboard = $false
    $settings.RedirectDrives = $false
    $settings.RedirectPrinters = $false
    $settings.RedirectSmartCards = $false
    $settings.ClearTextPassword = $password
    if ($settings.RedirectClipboard -or $settings.RedirectDrives) { throw 'Unexpected redirection' }
    $client.Connect()
    $end = [DateTime]::UtcNow.AddSeconds(90)
    do {
        [System.Windows.Forms.Application]::DoEvents()
        Start-Sleep -Milliseconds 250
        $shell = Get-Process -Name explorer -IncludeUserName -ErrorAction SilentlyContinue |
            Where-Object { $_.UserName -eq "$env:COMPUTERNAME\$account" } | Select-Object -First 1
        if ($shell) { return $shell.SessionId }
        if ($client.Connected -eq 0) { throw "Local session disconnected ($($client.ExtendedDisconnectReason))" }
    } while ([DateTime]::UtcNow -lt $end)
    throw "No Explorer in local session, state=$($client.Connected)"
}

function Set-RunnerIsolation($name) {
    # Block inbound connections on all network adapters before enabling the local desktop.
    foreach ($protocol in 'TCP', 'UDP') {
        New-NetFirewallRule -Name "$name-$protocol" -DisplayName "$name-$protocol" -Direction Inbound `
            -LocalPort 3389,21118 -Protocol $protocol -Action Block -Profile Any | Out-Null
    }
    if ($disabled) { Set-NetFirewallProfile -Name $disabled -Enabled True }
    if (Get-NetFirewallProfile -PolicyStore ActiveStore | Where-Object { $_.Enabled -ne 'True' }) {
        throw 'Runner firewall rules are not active'
    }
}

function Initialize-RunnerTest($root, $sid) {
    $owner = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    New-Item -ItemType Directory -Path $root | Out-Null
    icacls.exe $root /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*${owner}:(OI)(CI)F" "*${sid}:(OI)(CI)RX" | Out-Null
    if ($LASTEXITCODE) { throw 'Cannot isolate the test directory' }
    $sync = Join-Path $root 'exchange'
    New-Item -ItemType Directory -Path $sync | Out-Null
    icacls.exe $sync /grant "*${sid}:(OI)(CI)M" | Out-Null
    if ($LASTEXITCODE) { throw 'Cannot provision the rendezvous directory' }
    Set-Content -LiteralPath "$sync\github-actions" -Value $env:GITHUB_ACTIONS -Encoding ascii
    Copy-Item -LiteralPath "$env:RUNNER_TEMP\drop-app" -Destination "$root\drop-app" -Recurse
    Copy-Item -LiteralPath '.\drag.exe' -Destination $root
    foreach ($helper in 'windows-sessions\paired.py', 'windows-paste\paste.py', 'inbound-drop\session.py') {
        $path = Join-Path "$root\e2e" $helper
        New-Item -ItemType Directory -Path (Split-Path $path) | Out-Null
        Copy-Item -LiteralPath ".\e2e\$helper" -Destination $path
    }
}

function Invoke-RunnerTest($root, $account, $client) {
    $python = (Get-Command python.exe).Source
    $argsBase = '-B -u "' + $root + '\e2e\windows-sessions\paired.py" '
    $sync = Join-Path $root 'exchange'
    $action = New-ScheduledTaskAction -Execute $python -Argument ($argsBase + 'viewer') -WorkingDirectory $root
    $principal = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\$account" -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $account -Action $action -Principal $principal | Out-Null
    try {
        $target = Start-Process -FilePath $python -ArgumentList ($argsBase + 'target') -WorkingDirectory $root -WindowStyle Hidden -PassThru
        Start-ScheduledTask -TaskName $account
        $end = [DateTime]::UtcNow.AddSeconds(180)
        do {
            [System.Windows.Forms.Application]::DoEvents()
            Start-Sleep -Milliseconds 200
            if ($client.Connected -ne 1) { throw 'The local desktop disconnected' }
            if ([DateTime]::UtcNow -ge $end) { throw 'The paired test timed out' }
        } while (!$target.HasExited -or (Get-ScheduledTask -TaskName $account).State -eq 'Running')
        $result = (Get-ScheduledTaskInfo -TaskName $account).LastTaskResult
        if ($target.ExitCode -or $result -or !(Test-Path "$sync\viewer-passed") -or !(Test-Path "$sync\target-passed")) {
            throw "Paired test failed, target=$($target.ExitCode) viewer=$result"
        }
    } finally {
        if ($target -and !$target.HasExited) { $target.Kill() }
        Stop-ScheduledTask -TaskName $account
        Unregister-ScheduledTask -TaskName $account -Confirm:$false
        foreach ($role in 'target', 'viewer') {
            if (Test-Path "$sync\$role.log") {
                Get-Content -LiteralPath "$sync\$role.log" -Encoding UTF8 | ForEach-Object { Write-Host "[$role] $_" }
            }
        }
    }
}

$account = 'DropTest' + [guid]::NewGuid().ToString('N').Substring(0, 8)
$secret = [guid]::NewGuid().ToString('N') + '!tY9'
$ts = 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server'
$denied = Get-ItemPropertyValue -LiteralPath $ts -Name fDenyTSConnections
$disabled = @(Get-NetFirewallProfile | Where-Object Enabled -eq 'False' | Select-Object -ExpandProperty Name)
if ((Get-ItemPropertyValue -LiteralPath "$ts\WinStations\RDP-Tcp" -Name PortNumber) -ne 3389) {
    throw 'Unexpected runner desktop port'
}
try {
    Set-RunnerIsolation $account
    $testUser = New-LocalUser -Name $account -Password (ConvertTo-SecureString $secret -AsPlainText -Force)
    Add-LocalGroupMember -Group 'Remote Desktop Users' -Member $testUser
    Set-ItemProperty -LiteralPath $ts -Name fDenyTSConnections -Value 0
    Start-Service -Name TermService
    $end = [DateTime]::UtcNow.AddSeconds(30)
    while (!(Get-NetTCPConnection -State Listen -LocalPort 3389 -ErrorAction SilentlyContinue)) {
        if ([DateTime]::UtcNow -gt $end) { throw 'No local desktop listener' }
        Start-Sleep -Milliseconds 250
    }
    Write-Host 'Network access blocked. Starting local desktop with clipboard and drive redirection disabled'
    $form = New-RunnerDisplay
    $client = $form.Controls[0].Client
    $viewer = Connect-RunnerDisplay $client $account $secret
    if ($viewer -eq (Get-Process -Id $PID).SessionId) { throw 'Expected a separate desktop' }
    Write-Host 'Two distinct interactive sessions with Explorer'
    $root = Join-Path $env:SystemDrive $account
    Initialize-RunnerTest $root $testUser.SID.Value
    Invoke-RunnerTest $root $account $client
} finally {
    if ($client -and $client.Connected -eq 1) { $client.Disconnect() }
    if ($form) { $form.Dispose() }
    if ($viewer) { logoff.exe $viewer }
    Set-ItemProperty -LiteralPath $ts -Name fDenyTSConnections -Value $denied
    if ($testUser) { Remove-LocalUser -SID $testUser.SID }
    if ($disabled) { Set-NetFirewallProfile -Name $disabled -Enabled False }
    foreach ($protocol in 'TCP', 'UDP') {
        Get-NetFirewallRule -Name "$account-$protocol" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    }
}
