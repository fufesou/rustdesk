param(
    [ValidateSet('Run', 'Stage', 'StartInSession', 'DriveSecondSession', 'Prepare', 'Marker', 'CheckService', 'WaitForDisconnect')]
    [string] $Phase = 'Run',
    [string] $CaseRoot
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WaitSeconds = 40
$DirectPort = 21118
$SystemSid = 'S-1-5-18'
$ServiceFlag = '\s"?--run-as-system"?(?:\s|$)'
$ConnectionManagerFlag = '\s"?--cm"?(?:\s|$)'
$MappingArgument = '\s"?--portable-service-shmem-name=(?<name>[A-Za-z0-9_-]{1,64})"?(?:\s|$)'
$CheckMappingLifecycle = $env:RD_E2E_BUILD -eq 'pr116' -and $env:RD_E2E_SUITE -eq 'standard'
$SciterLogon = $env:RD_E2E_SUITE -eq 'sciter-logon'
$Utf8 = [Text.UTF8Encoding]::new($false)

function Wait-For([string] $Description, [scriptblock] $Check) {
    $deadline = [DateTime]::UtcNow.AddSeconds($WaitSeconds)
    do {
        if (& $Check) { return }
        Start-Sleep -Milliseconds 500
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "Timed out waiting for $Description"
}

function Initialize-HostProfile {
    $appData = [Environment]::GetFolderPath('ApplicationData')
    $appRoot = Join-Path $appData 'RustDesk'
    $config = Join-Path $appRoot 'config'
    if (Test-Path -LiteralPath $config) { throw 'Expected a fresh RustDesk profile' }
    New-Item -ItemType Directory -Path $config | Out-Null
    $password = [IO.File]::ReadAllText((Join-Path $CaseRoot 'session-password.txt'))
    [IO.File]::WriteAllText((Join-Path $config 'RustDesk.toml'), "password = '$password'`n", $Utf8)
    $options = @"
[options]
direct-server = 'Y'
direct-access-port = '$DirectPort'
custom-rendezvous-server = '127.0.0.1'
verification-method = 'use-permanent-password'
approve-mode = 'password'
"@
    [IO.File]::WriteAllText((Join-Path $config 'RustDesk2.toml'), $options, $Utf8)
    [IO.File]::WriteAllText((Join-Path $CaseRoot 'log-path.txt'), (Join-Path $appRoot 'log'), $Utf8)
}

function Show-TestMarker {
    & (Join-Path $PSScriptRoot 'marker.ps1') -CaseRoot $CaseRoot
}

function Test-HostExecutable([string] $ImagePath) {
    if (-not $SciterLogon) { return $ImagePath -eq (Join-Path $CaseRoot 'app\rustdesk.exe') }
    $ImagePath -and [IO.Path]::GetFullPath($ImagePath) -eq $env:RD_E2E_SCITER_EXE
}

function Get-StagedProcess([string] $Flag) {
    Get-CimInstance -ClassName Win32_Process -Filter "Name = 'rustdesk.exe'" |
        Where-Object { (Test-HostExecutable $_.ExecutablePath) -and $_.CommandLine -match $Flag }
}

function Test-PortableMapping([string] $MappingName) {
    try {
        $mapping = [IO.MemoryMappedFiles.MemoryMappedFile]::OpenExisting(
            $MappingName, [IO.MemoryMappedFiles.MemoryMappedFileRights]::Read)
        $mapping.Dispose()
        return $true
    } catch [IO.FileNotFoundException] {
        return $false
    }
}

function Confirm-NewPortableMapping([string] $CommandLine) {
    $argument = [regex]::Match($CommandLine, $MappingArgument)
    if (-not $argument.Success) { throw 'The staged helper has no valid mapping name' }
    $mappingName = 'Local\RustDesk.' + $argument.Groups['name'].Value
    $historyPath = Join-Path $CaseRoot 'mapping-history.txt'
    if (Test-Path -LiteralPath $historyPath) {
        $priorMappings = Get-Content -LiteralPath $historyPath
        if ($priorMappings -contains $mappingName) { throw 'The helper reused a mapping name from this test' }
        foreach ($priorMapping in $priorMappings) {
            if (Test-PortableMapping $priorMapping) { throw 'A previous launch mapping remained after restart' }
        }
        Write-Output 'PASS: The previous session-local mappings were released on restart.'
    }
    if (-not (Test-PortableMapping $mappingName)) { throw 'The active helper mapping was unavailable' }
    Add-Content -LiteralPath $historyPath -Value $mappingName
    Write-Output 'PASS: The portable helper opened a new session-local mapping.'
}

function Confirm-PortableService {
    $service = @(Get-StagedProcess $ServiceFlag)
    if ($service.Count -ne 1) { throw "Expected one portable service process, saw $($service.Count)" }
    $owner = Invoke-CimMethod -InputObject $service[0] -MethodName GetOwnerSid
    if ($owner.ReturnValue -ne 0 -or $owner.Sid -ne $SystemSid) {
        throw 'Portable service process did not run as SYSTEM'
    }
    if ($env:RD_E2E_SUITE -eq 'second-session') {
        $targetSession = [int](Get-Content -LiteralPath (Join-Path $CaseRoot 'interactive-session.txt') -Raw)
        if ($service[0].SessionId -ne $targetSession) { throw 'The portable helper ran in the wrong Windows session' }
        Write-Output 'PASS: The SYSTEM helper ran in the second interactive Windows session.'
    }
    $logRoot = [IO.File]::ReadAllText((Join-Path $CaseRoot 'log-path.txt'))
    Wait-For 'the shared-memory capturer' {
        Get-ChildItem -LiteralPath $logRoot -Recurse -Filter '*.log' -File |
            Select-String -SimpleMatch -Quiet 'Create shared memory capturer'
    }
    if ($SciterLogon) {
        Wait-For 'the Sciter portable IPC handshake' {
            Get-ChildItem -LiteralPath $logRoot -Recurse -Filter '*.log' -File |
                Select-String -SimpleMatch -Quiet 'Got portable service ipc connection'
        }
    }
    $handoff = Join-Path $env:ProgramData 'RustDesk\portable_service_shmem'
    $hasLegacyDirectory = Test-Path -LiteralPath $handoff
    $expectsLegacyDirectory = $env:RD_E2E_BUILD -eq 'master' -or $SciterLogon
    if ($hasLegacyDirectory -ne $expectsLegacyDirectory) {
        throw "Unexpected legacy shared-memory handoff directory presence: $hasLegacyDirectory"
    }
    if ($CheckMappingLifecycle) { Confirm-NewPortableMapping $service[0].CommandLine }
    Write-Output "PASS: SYSTEM portable service with shared-memory capture. Legacy handoff directory present: $hasLegacyDirectory."
}

function Start-StandardHost([string] $Exe) {
    Write-Host 'Creating temporary Windows accounts.'
    $env:RD_E2E_STANDARD_PASSWORD = 'Aa1!' + [guid]::NewGuid().ToString('N')
    $userPassword = ConvertTo-SecureString $env:RD_E2E_STANDARD_PASSWORD -AsPlainText -Force
    $standardUser = New-LocalUser -Name 'RdE2eStd' -Password $userPassword
    $env:RD_E2E_STANDARD_USER = "$env:COMPUTERNAME\$($standardUser.Name)"
    $credential = [pscredential]::new($env:RD_E2E_STANDARD_USER, $userPassword)
    $permissions = "*$($standardUser.SID):(OI)(CI)F"
    icacls.exe $CaseRoot /grant $permissions | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not grant the test account access to its staged bundle' }

    $env:RD_E2E_ADMIN_PASSWORD = 'Aa1!' + [guid]::NewGuid().ToString('N')
    $adminPassword = ConvertTo-SecureString $env:RD_E2E_ADMIN_PASSWORD -AsPlainText -Force
    $admin = New-LocalUser -Name 'RdE2eAdmin' -Password $adminPassword
    Add-LocalGroupMember -SID 'S-1-5-32-544' -Member $admin
    $env:RD_E2E_ADMIN = "$env:COMPUTERNAME\$($admin.Name)"

    $setupArgs = "-NoProfile -File `"$CaseRoot\host.ps1`" -Phase Prepare -CaseRoot `"$CaseRoot`""
    $setupErrors = Join-Path $CaseRoot 'setup-errors.txt'
    Write-Host 'Preparing the standard user profile.'
    # Start-Process with credentials loads the test user's profile through CreateProcessWithLogonW.
    $setup = Start-Process powershell.exe -ArgumentList $setupArgs -Credential $credential `
        -LoadUserProfile -WorkingDirectory $CaseRoot -WindowStyle Hidden -PassThru `
        -RedirectStandardError $setupErrors
    if (-not $setup.WaitForExit($WaitSeconds * 1000)) {
        throw 'Timed out configuring RustDesk as the standard test user'
    }
    # The child writes log-path.txt after both configuration files are ready.
    if (-not (Test-Path -LiteralPath (Join-Path $CaseRoot 'log-path.txt'))) {
        $diagnostic = [string](Get-Content -LiteralPath $setupErrors -Raw)
        throw "Standard-user configuration did not complete. $diagnostic"
    }
    if ($SciterLogon) {
        $standardProfile = Get-CimInstance -ClassName Win32_UserProfile -Filter "SID = '$($standardUser.SID.Value)'"
        if (-not $standardProfile.LocalPath) { throw 'Could not locate the standard user profile' }
        $env:RD_E2E_SCITER_EXE = Join-Path $standardProfile.LocalPath 'AppData\Local\rustdesk\rustdesk.exe'
        if (Test-Path -LiteralPath $env:RD_E2E_SCITER_EXE) { throw 'Expected a fresh Sciter extraction directory' }
    }
    Write-Host 'Launching the portable host as the standard user.'
    $hostOutput = Join-Path $CaseRoot 'host-output.txt'
    $hostErrors = Join-Path $CaseRoot 'host-errors.txt'
    $windowStyle = if ($env:RD_E2E_SUITE -eq 'credential-dialog') { 'Normal' } else { 'Hidden' }
    Start-Process -FilePath $Exe -WorkingDirectory (Split-Path $Exe) -Credential $credential `
        -LoadUserProfile -WindowStyle $windowStyle -PassThru `
        -RedirectStandardOutput $hostOutput -RedirectStandardError $hostErrors
}

function Initialize-E2eBundle {
    $bundle = Join-Path $env:RUNNER_TEMP 'portable-app'
    $source = (Get-Content -LiteralPath (Join-Path $bundle 'source-sha.txt') -Raw).Trim()
    if ($source -ne $env:RD_E2E_SOURCE) { throw 'The downloaded RustDesk bundle has the wrong source commit' }
    Write-Host "RustDesk source $source, Windows image $env:ImageOS $env:ImageVersion, case $env:RD_E2E_CASE"
    $app = Join-Path $CaseRoot 'app'
    New-Item -ItemType Directory -Path $app -Force | Out-Null
    Copy-Item -Path "$bundle\*" -Destination $app -Recurse
    Copy-Item -LiteralPath $PSCommandPath -Destination (Join-Path $CaseRoot 'host.ps1')
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'consent.ps1') -Destination $CaseRoot
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'marker.ps1') -Destination $CaseRoot
    $env:RD_E2E_PASSWORD = 'Aa1!' + [guid]::NewGuid().ToString('N')
    [IO.File]::WriteAllText((Join-Path $CaseRoot 'session-password.txt'), $env:RD_E2E_PASSWORD, $Utf8)
    $entry = if ($SciterLogon) { $env:RD_E2E_SCITER_PACKAGE } else { 'rustdesk.exe' }
    Join-Path $app $entry
}

function Start-E2eHost {
    $exe = Initialize-E2eBundle
    if ($env:RD_E2E_CASE -eq 'standard') {
        return Start-StandardHost -Exe $exe
    }
    Initialize-HostProfile
    Start-Process -FilePath $exe -WorkingDirectory (Split-Path $exe) -WindowStyle Hidden -PassThru
}

function Invoke-LoopbackController {
    Wait-For 'the desktop marker' { Test-Path -LiteralPath (Join-Path $CaseRoot 'marker-ready') }
    Write-Host 'Starting the loopback controller.'
    python -u (Join-Path $PSScriptRoot 'controller.py')
    if ($LASTEXITCODE -ne 0) { throw 'RustDesk session verification failed' }
}

function Confirm-PackedSciterStarted([Diagnostics.Process] $Package) {
    try {
        Wait-For 'Sciter at the standard user extraction path' { Get-StagedProcess '' }
    } catch {
        $packageState = if ($Package.HasExited) { 'exited' } else { 'still running' }
        $extracted = Test-Path -LiteralPath $env:RD_E2E_SCITER_EXE -PathType Leaf
        Write-Host "Sciter self-extractor: $packageState. Expected payload exists: $extracted."
        Select-String -LiteralPath (Join-Path $CaseRoot 'host-output.txt') -Pattern '^executing ' | ForEach-Object Line
        Get-CimInstance Win32_Process -Filter "Name = 'rustdesk.exe'" | Select-Object -ExpandProperty ExecutablePath
        throw
    }
    Write-Host 'PASS: The Sciter self-extractor launched RustDesk from standard user LocalAppData.'
}

function Invoke-SessionTest {
    Write-Host 'Waiting for direct access on the portable host.'
    Wait-For 'RustDesk direct access to listen' {
        [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
            Where-Object Port -eq $DirectPort
    }
    if ($env:RD_E2E_SUITE -eq 'credential-dialog') {
        & (Join-Path $PSScriptRoot 'credentials.ps1') -CaseRoot $CaseRoot -Port $DirectPort
        Wait-For 'the portable service started by the GUI' { Get-StagedProcess $ServiceFlag }
        Confirm-PortableService
        Write-Output 'PASS: The RustDesk credential dialog elevated the standard-user session.'
        return
    }
    if ($env:RD_E2E_SUITE -eq 'second-session') {
        Invoke-LoopbackController
        return
    }
    $markerArgs = "-NoProfile -File `"$CaseRoot\host.ps1`" -Phase Marker -CaseRoot `"$CaseRoot`""
    $marker = Start-Process powershell.exe -ArgumentList $markerArgs -WindowStyle Hidden -PassThru
    try {
        Invoke-LoopbackController
        if ($SciterLogon) { Write-Host 'PASS: Remote mouse and keyboard changed the elevated Sciter marker.' }
    } finally {
        if (-not $marker.HasExited) { Stop-Process -Id $marker.Id }
    }
}

function Stop-StagedHost([int] $ProcessId) {
    $process = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $ProcessId"
    if (Test-HostExecutable $process.ExecutablePath) {
        $result = Invoke-CimMethod -InputObject $process -MethodName Terminate -Arguments @{ Reason = [uint32]0 }
        if ($result.ReturnValue -ne 0) { throw "Could not stop the staged host: $($result.ReturnValue)" }
    }
}

function Confirm-FinalMappingReleased {
    Get-StagedProcess '.' | ForEach-Object { Stop-StagedHost $_.ProcessId }
    $lastMapping = Get-Content -LiteralPath (Join-Path $CaseRoot 'mapping-history.txt') -Tail 1
    Wait-For 'the final portable mapping to be released' { -not (Test-PortableMapping $lastMapping) }
    Write-Output 'PASS: The final session-local mapping was released after host shutdown.'
}

switch ($Phase) {
    'Stage' { Initialize-E2eBundle | Out-Null }
    'StartInSession' {
        Initialize-HostProfile
        $exe = Join-Path $CaseRoot 'app\rustdesk.exe'
        Start-Process -FilePath $exe -WorkingDirectory (Split-Path $exe) -WindowStyle Hidden
        $sessionId = (Get-Process -Id $PID).SessionId
        [IO.File]::WriteAllText((Join-Path $CaseRoot 'interactive-session.txt'), [string]$sessionId)
        Show-TestMarker
    }
    'DriveSecondSession' { Invoke-SessionTest }
    'Prepare' { Initialize-HostProfile }
    'Marker' { Show-TestMarker }
    'CheckService' { Confirm-PortableService }
    'WaitForDisconnect' {
        Wait-For 'the connection manager to close the previous session' {
            -not (Get-StagedProcess $ConnectionManagerFlag)
        }
        if ($env:RD_E2E_CASE -eq 'standard') {
            Wait-For 'the portable service to close after disconnect' { -not (Get-StagedProcess $ServiceFlag) }
            Write-Output 'PASS: Portable service exited after the standard-user session disconnected.'
        }
    }
    'Run' {
        $CaseRoot = Join-Path $env:ProgramData "rustdesk-e2e-$env:GITHUB_RUN_ID-$env:GITHUB_RUN_ATTEMPT"
        $env:RD_E2E_CASE_ROOT = $CaseRoot
        $hostProcess = Start-E2eHost
        try {
            if ($SciterLogon) { Confirm-PackedSciterStarted $hostProcess }
            Invoke-SessionTest
        } finally {
            if ($SciterLogon) {
                Get-StagedProcess '.' | ForEach-Object { Stop-StagedHost $_.ProcessId }
            } else {
                Stop-StagedHost $hostProcess.Id
            }
        }
        if ($CheckMappingLifecycle) { Confirm-FinalMappingReleased }
    }
}
