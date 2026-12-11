param(
    [ValidateSet('Runner', 'Desktop')] [string] $Mode,
    [string] $CaseRoot,
    [string] $Bundle,
    [ValidateSet('Installed', 'InstalledFlutter', 'Portable', 'Terminal')] [string] $Scenario
)
$ErrorActionPreference = 'Stop'
$installed = Join-Path $env:ProgramFiles 'RustDesk\rustdesk.exe'
$state = Join-Path $CaseRoot 'state'
$accountName = 'Rd119Desktop'
$application = if ($Scenario -eq 'Portable') { Join-Path $CaseRoot 'bundle\rustdesk.exe' } else { $installed }

function Wait-For([string] $Label, [scriptblock] $Check, [int] $Seconds = 60) {
    $deadline = [DateTime]::UtcNow.AddSeconds($Seconds)
    do {
        $errorFile = Join-Path $state 'desktop-error'
        if (Test-Path -LiteralPath $errorFile) { throw (Get-Content -Raw -LiteralPath $errorFile) }
        $value = & $Check
        if ($value) { return $value }
        Start-Sleep -Milliseconds 300
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "Timed out waiting for $Label"
}

function Write-Profile([string] $Directory, [string] $TestId) {
    [IO.Directory]::CreateDirectory($Directory) | Out-Null
    $profile = @("id = '$TestId'")
    $options = @(
        '[options]', "direct-server = 'Y'", "custom-rendezvous-server = '127.0.0.1'",
        "enable-lan-discovery = 'N'", "enable-clipboard = 'Y'", "enable-terminal = 'Y'"
    )
    if ($Scenario -eq 'Terminal') {
        $password = [IO.File]::ReadAllText((Join-Path $CaseRoot 'rustdesk-password'))
        $profile += "password = '$password'"
        $options += @("approve-mode = 'password'", "verification-method = 'use-permanent-password'")
    } else {
        $options += "approve-mode = 'click'"
    }
    [IO.File]::WriteAllLines((Join-Path $Directory 'RustDesk.toml'), $profile)
    [IO.File]::WriteAllLines((Join-Path $Directory 'RustDesk2.toml'), $options)
}

function Get-AppProcess([string] $Argument, [int] $Session) {
    Get-CimInstance Win32_Process -Filter "Name='rustdesk.exe' AND SessionId=$Session" |
        Where-Object { $_.CommandLine -match "(?:^|\s)$Argument(?:\s|$)" -and $_.ExecutablePath -eq $application } |
        Select-Object -First 1
}

# On both frontends the left Accept button uses the accent color and the right button is outlined.
function Find-AcceptPoint($Window, [int] $OwnerPid) {
    $box = $Window.Current.BoundingRectangle
    if ($box.Width -lt 100 -or $box.Height -lt 100) { return }
    $width = [int]$box.Width
    $height = [int]$box.Height
    $bitmap = [Drawing.Bitmap]::new($width, $height)
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    $accent = if ($Scenario -eq 'InstalledFlutter') {
        [Drawing.Color]::FromArgb(0, 113, 255)
    } else {
        [Drawing.Color]::FromArgb(44, 140, 255)
    }
    try {
        $graphics.CopyFromScreen([int]$box.Left, [int]$box.Top, 0, 0, $bitmap.Size)
        $rows = @(for ($y = $height - 2; $y -gt $height / 2; $y -= 2) {
            $left = $bitmap.GetPixel([int]($width * 0.14), $y)
            $middle = $bitmap.GetPixel([int]($width * 0.40), $y)
            $right = $bitmap.GetPixel([int]($width * 0.73), $y)
            if ((Test-ButtonColor $left $accent) -and (Test-ButtonColor $middle $accent) -and
                !(Test-ButtonColor $right $accent)) { $y }
        })
        if ($rows.Count -lt 4) { return }
        $x = [int]($box.Left + $width * 0.25)
        $y = [int]$box.Top + $rows[[int]($rows.Count / 2)]
        $point = [Windows.Point]::new($x, $y)
        if ([Windows.Automation.AutomationElement]::FromPoint($point).Current.ProcessId -eq $OwnerPid) { return $point }
    } finally {
        $graphics.Dispose()
        $bitmap.Dispose()
    }
}

function Test-ButtonColor([Drawing.Color] $Color, [Drawing.Color] $Accent) {
    [Math]::Abs([int]$Color.R - $Accent.R) -le 12 -and
        [Math]::Abs([int]$Color.G - $Accent.G) -le 12 -and $Color.B -ge 245
}

function Approve-Connection {
    Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
    $session = (Get-Process -Id $PID).SessionId
    $cm = Wait-For 'CM in the signed-in desktop' { Get-AppProcess '--cm' $session }
    $cmSid = (Invoke-CimMethod -InputObject $cm -MethodName GetOwnerSid).Sid
    if ($cmSid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {
        throw 'CM is owned by a different account'
    }
    Add-Type -AssemblyName System.Drawing, WindowsBase
    Add-Type -Name Pointer -Namespace Rd119 -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool ShowWindowAsync(System.IntPtr h, int command);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool SetForegroundWindow(System.IntPtr h);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint x, uint y, uint data, System.UIntPtr extra);
'@
    [Rd119.Pointer]::SetProcessDPIAware() | Out-Null
    $window = [IntPtr](Wait-For 'CM window' { (Get-Process -Id $cm.ProcessId).MainWindowHandle.ToInt64() })
    [Rd119.Pointer]::ShowWindowAsync($window, 9) | Out-Null
    [Rd119.Pointer]::SetForegroundWindow($window) | Out-Null
    $root = [Windows.Automation.AutomationElement]::FromHandle($window)
    $point = Wait-For 'the rendered Accept button on the CM window' { Find-AcceptPoint $root $cm.ProcessId } 25
    if (![Rd119.Pointer]::SetCursorPos($point.X, $point.Y)) { throw 'Could not point at the CM Accept button' }
    [Rd119.Pointer]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero)
    [Rd119.Pointer]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero)
}

function Invoke-Desktop {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if ($identity.Name.Split('\')[-1] -ne $accountName -or
        $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'The desktop is not running under the expected standard account'
    }
    $session = (Get-Process -Id $PID).SessionId
    if (!$session) { throw 'The desktop helper started in service session zero' }
    [IO.File]::WriteAllText((Join-Path $state 'session'), [string]$session)
    $hostId = [IO.File]::ReadAllText((Join-Path $CaseRoot 'test-id'))
    $localId = [string]([int]$hostId + 1)
    if ($Scenario -eq 'Portable') {
        Write-Profile (Join-Path $env:APPDATA 'RustDesk\config') $localId
        Start-Process -FilePath $application -WorkingDirectory (Split-Path $application)
    } else {
        Wait-For 'installed SYSTEM host' { Test-Path -LiteralPath (Join-Path $state 'server') } 210 | Out-Null
        Write-Profile (Join-Path $env:APPDATA 'RustDesk\config') $localId
        $reply = (& $application --get-id | Out-String).Trim()
        if ($reply -ne $hostId) { throw 'The standard-user client did not read the live host test ID' }
        [IO.File]::WriteAllText((Join-Path $state 'main-ok'), 'ok')
    }
    if ($Scenario -eq 'Terminal') {
        $helper = Wait-For 'new terminal helper under the standard account' { Get-AppProcess '--terminal-helper' $session }
        $helperSid = (Invoke-CimMethod -InputObject $helper -MethodName GetOwnerSid).Sid
        if ($helperSid -ne $identity.User.Value) { throw 'The terminal helper is owned by a different account' }
        $hostPid = [int]([IO.File]::ReadAllText((Join-Path $state 'server')))
        if ($helper.ParentProcessId -ne $hostPid) { throw 'The terminal helper was not launched by the installed host' }
        [IO.File]::WriteAllText((Join-Path $state 'helper-ok'), 'ok')
        return
    }
    Wait-For 'controller waiting for manual approval' { Test-Path -LiteralPath (Join-Path $state 'pending') } | Out-Null
    Approve-Connection
    if ($Scenario -in @('Installed', 'InstalledFlutter')) {
        Wait-For 'approved controller to request a fresh copy' { Test-Path -LiteralPath (Join-Path $state 'copy') } | Out-Null
        Set-Clipboard -Value ([IO.File]::ReadAllText((Join-Path $state 'copy')))
    }
    if ($Scenario -eq 'InstalledFlutter') {
        Receive-ControllerClipboard
    }
}

function Receive-ControllerClipboard {
    $expectedPath = Join-Path $state 'copy-to-host'
    Wait-For 'approved controller to send fresh clipboard text' { Test-Path -LiteralPath $expectedPath } | Out-Null
    $expected = [IO.File]::ReadAllText($expectedPath)
    Wait-For 'the signed-in desktop to receive the exact controller clipboard text' {
        (Get-Clipboard -Raw) -ceq $expected
    } | Out-Null
    [IO.File]::WriteAllText((Join-Path $state 'copy-to-host-ok'), 'ok')
}

function Start-StandardDesktop {
    $password = 'Rd1!' + [Guid]::NewGuid().ToString('N')
    $user = New-LocalUser -Name $accountName -Password (ConvertTo-SecureString $password -AsPlainText -Force)
    Add-LocalGroupMember -SID 'S-1-5-32-555' -Member $user
    $account = "$env:COMPUTERNAME\$accountName"
    & icacls.exe $state /grant "*$($user.SID):(OI)(CI)M" | Out-Null
    if ($LASTEXITCODE) { throw 'The desktop user could not be granted access to test signals' }
    $desktopScript = Join-Path $CaseRoot 'desktop.ps1'
    Copy-Item -LiteralPath $PSCommandPath -Destination $desktopScript
    $argument = '-NoProfile -STA -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "{0}" -Mode Desktop -CaseRoot "{1}" -Scenario {2}' -f $desktopScript,$CaseRoot,$Scenario
    $action = New-ScheduledTaskAction -Execute powershell.exe -Argument $argument
    $principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName 'Rd119DesktopTest' -Action $action -Principal $principal | Out-Null
    Set-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server' -Name fDenyTSConnections -Value 0
    Start-Service TermService
    Wait-For 'local RDP listener' { Get-NetTCPConnection -LocalPort 3389 -State Listen -ErrorAction SilentlyContinue } 30 | Out-Null
    $client = Get-Item -LiteralPath 'C:\msys64\ucrt64\bin\wfreerdp.exe'
    $rdp = Start-Process -FilePath $client.FullName -ArgumentList @(
        "/v:$env:COMPUTERNAME", "/u:$accountName", "/d:$env:COMPUTERNAME", "/p:$password",
        '/cert:tofu', '/w:1280', '/h:800', '/log-level:INFO'
    ) -WindowStyle Hidden -PassThru -RedirectStandardError (Join-Path $CaseRoot 'rdp-errors.txt') -RedirectStandardOutput (Join-Path $CaseRoot 'rdp-output.txt')
    try {
        $shell = Wait-For 'Explorer under the signed-in standard account' {
            $desktop = Get-Process -Name explorer -IncludeUserName -ErrorAction SilentlyContinue |
                Where-Object UserName -eq $account | Select-Object -First 1
            if ($desktop) { return $desktop }
            if ($rdp.HasExited) { throw "The RDP client exited before logon (code $($rdp.ExitCode))" }
        } 80
        Start-ScheduledTask -TaskName 'Rd119DesktopTest'
        Wait-For 'ordinary user desktop task' { Test-Path -LiteralPath (Join-Path $state 'session') } 30 | Out-Null
        $session = [uint32]([IO.File]::ReadAllText((Join-Path $state 'session')))
        $explorerSession = (Get-CimInstance Win32_Process -Filter "ProcessId=$($shell.Id)").SessionId
        if (!$session -or $session -ne $explorerSession) { throw 'The desktop task did not share the user shell session' }
        Add-Type -Name DesktopSession -Namespace Rd119 -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll")]
public static extern uint WTSGetActiveConsoleSessionId();
[System.Runtime.InteropServices.DllImport("wtsapi32.dll", CharSet=System.Runtime.InteropServices.CharSet.Unicode, SetLastError=true)]
public static extern bool WTSConnectSessionW(uint session, uint console, string password, bool wait);
'@
        $console = [Rd119.DesktopSession]::WTSGetActiveConsoleSessionId()
        if ($console -eq [uint32]::MaxValue -or $console -eq 0) { throw 'No console is attached to this runner' }
        if ($console -ne $session) {
            if (![Rd119.DesktopSession]::WTSConnectSessionW($session, $console, $password, $true)) {
                $nativeError = [Runtime.InteropServices.Marshal]::GetLastWin32Error()
                throw "Windows could not attach the authenticated test desktop to the console (Win32 $nativeError)"
            }
        }
        Wait-For 'the standard user on the active console' { [Rd119.DesktopSession]::WTSGetActiveConsoleSessionId() -eq $session } 25 | Out-Null
    } catch {
        Write-Output ('Desktop task result: ' + (Get-ScheduledTaskInfo 'Rd119DesktopTest').LastTaskResult) | Out-Host
        foreach ($logName in @('rdp-errors.txt','rdp-output.txt')) {
            $logText = Get-Content -Raw -LiteralPath (Join-Path $CaseRoot $logName) -ErrorAction SilentlyContinue
            if ($logText) {
                $codes = [regex]::Matches($logText,'ERRCONNECT_[A-Z_]+|STATUS_[A-Z_]+|SEC_[EI]_[A-Z_]+|0x[0-9a-fA-F]{8}|com\.freerdp\.[a-z.]+') |
                    ForEach-Object Value | Select-Object -Unique
                Write-Output ("FreeRDP diagnostics: " + ($codes -join ', ')) | Out-Host
            }
        }
        $query = (quser.exe $accountName 2>&1 | Out-String)
        Write-Output ("Standard account appears in WTS: " + ($query -match [regex]::Escape($accountName) -and $query -notmatch 'No User exists')) | Out-Host
        foreach ($channel in @('Microsoft-Windows-TerminalServices-RemoteConnectionManager/Operational','Microsoft-Windows-TerminalServices-LocalSessionManager/Operational')) {
            $events = Get-WinEvent -FilterHashtable @{LogName=$channel; StartTime=(Get-Date).AddMinutes(-3)} -ErrorAction SilentlyContinue
            Write-Output ("RDP server event IDs: " + (($events.Id | Select-Object -Unique) -join ', ')) | Out-Host
        }
        throw
    }
    return $session
}

function Install-Host([string] $TestId) {
    Write-Profile (Join-Path $env:APPDATA 'RustDesk\config') $TestId
    Write-Profile (Join-Path $env:WINDIR 'ServiceProfiles\LocalService\AppData\Roaming\RustDesk\config') $TestId
    $installer = Join-Path $Bundle 'rustdesk.exe'
    $process = Start-Process -FilePath $installer -ArgumentList @('--silent-install','printer=0') -PassThru -WindowStyle Hidden
    if (!$process.WaitForExit(120000)) { throw 'The test installation did not finish within two minutes' }
    if ($process.ExitCode -ne 0) { throw "Installation failed with exit code $($process.ExitCode)" }
    $service = Get-CimInstance Win32_Service -Filter "Name='RustDesk'"
    if (!$service -or $service.StartName -ne 'LocalSystem' -or $service.State -ne 'Running') {
        throw 'The installed RustDesk service is not running as LocalSystem'
    }
    if ((Get-FileHash $installer).Hash -ne (Get-FileHash $installed).Hash) { throw 'Installed binary differs from the PR build' }
    if ($Scenario -eq 'InstalledFlutter') {
        $engine = 'flutter_windows.dll'
        if ((Get-FileHash (Join-Path $Bundle $engine)).Hash -ne
            (Get-FileHash (Join-Path (Split-Path $installed) $engine)).Hash) {
            throw 'Installed Flutter engine differs from the PR build'
        }
    }
}

function Invoke-Runner {
    if ($env:GITHUB_ACTIONS -ne 'true' -or $env:GITHUB_REPOSITORY -ne 'fufesou/rustdesk') {
        throw 'This fixture requires the disposable GitHub runner'
    }
    [IO.Directory]::CreateDirectory($state) | Out-Null
    $testId = [string](Get-Random -Minimum 100000000 -Maximum 900000000)
    [IO.File]::WriteAllText((Join-Path $CaseRoot 'test-id'), $testId)
    if ($Scenario -eq 'Terminal') {
        [IO.File]::WriteAllText((Join-Path $CaseRoot 'rustdesk-password'), [Guid]::NewGuid().ToString('N'))
    }
    if ($Scenario -eq 'Portable') {
        Copy-Item -LiteralPath $Bundle -Destination $CaseRoot -Recurse
        $service = Get-Service -Name RustDesk -ErrorAction SilentlyContinue
        if ($service) { throw 'The portable test requires a clean runner without an installed service' }
    }
    $session = Start-StandardDesktop
    Write-Output 'The disposable standard account signed in to the console.'
    if ($Scenario -ne 'Portable') {
        Install-Host $testId
        $server = Wait-For 'installed server in the signed-in session' { Get-AppProcess '--server' $session }
        if ((Invoke-CimMethod -InputObject $server -MethodName GetOwnerSid).Sid -ne 'S-1-5-18') {
            throw 'The interactive --server process is not LocalSystem'
        }
        Wait-For 'direct listener owned by this host' {
            Get-NetTCPConnection -LocalPort 21118 -State Listen -OwningProcess $server.ProcessId -ErrorAction SilentlyContinue
        } | Out-Null
        [IO.File]::WriteAllText((Join-Path $state 'server'), [string]$server.ProcessId)
        Wait-For 'main IPC response to the standard user' { Test-Path -LiteralPath (Join-Path $state 'main-ok') } | Out-Null
        Write-Output 'PASS: the ordinary user read the distinct live test ID from the interactive LocalSystem host.'
    } else {
        $userSid = (Get-LocalUser -Name $accountName).SID.Value
        Wait-For 'direct listener owned by the standard user portable host' {
            $listener = Get-NetTCPConnection -LocalPort 21118 -State Listen -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if (!$listener) { return }
            $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
            $process.SessionId -eq $session -and $process.ExecutablePath -eq $application -and
                (Invoke-CimMethod -InputObject $process -MethodName GetOwnerSid).Sid -eq $userSid
        } | Out-Null
    }
    python -u (Join-Path $PSScriptRoot 'windows_controller.py') $state $Scenario
    if ($LASTEXITCODE) {
        if (Test-Path -LiteralPath (Join-Path $state 'desktop-error')) { throw (Get-Content -Raw -LiteralPath (Join-Path $state 'desktop-error')) }
        throw "The $Scenario desktop session check failed"
    }
}

if ($Mode -eq 'Desktop') {
    try { Invoke-Desktop } catch {
        [IO.File]::WriteAllText((Join-Path $state 'desktop-error'), $_.Exception.Message)
        exit 1
    }
} else {
    Invoke-Runner
}
