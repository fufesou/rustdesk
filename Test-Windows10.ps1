#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('1909', '22H2', 'HostedCheck')]
    [string] $Target = '1909',
    [ValidateSet('Administrator', 'Standard')]
    [string] $ExpectedRole
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$trials = 600
$timeoutMs = 60000
$pin = 'ec28b6db15852b358bdfd7fd5a6327072fc3173b'

function Get-ProbeRole {
    $os = Get-CimInstance -ClassName Win32_OperatingSystem
    $cpu = Get-CimInstance -ClassName Win32_Processor | Select-Object -First 1
    $revision = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion').UBR
    $build = @{ '1909' = '18363'; '22H2' = '19045'; 'HostedCheck' = '20348' }
    $product = if ($Target -eq 'HostedCheck') { 3 } else { 1 }
    if ($os.ProductType -ne $product -or $os.BuildNumber -ne $build[$Target]) {
        throw "Wrong OS for $Target. Found build $($os.BuildNumber).$revision, product type $($os.ProductType)."
    }
    if ($cpu.Architecture -ne 9 -or ![Environment]::Is64BitProcess) {
        throw 'This comparison requires x64 Windows and 64-bit PowerShell.'
    }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    $elevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    $role = if ($elevated) { 'Administrator' } else { 'Standard' }
    if ($ExpectedRole -and $ExpectedRole -ne $role) {
        throw "Expected $ExpectedRole, running as $role."
    }
    Write-Host "target=$Target build=$($os.BuildNumber).$revision role=$role arch=x64"
    return $role
}

function Invoke-NativeProbe([string] $Variant, [string] $Digest) {
    $path = Join-Path $PSScriptRoot "native-$Variant.exe"
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $hash = $sha.ComputeHash([System.IO.File]::ReadAllBytes($path))
    } finally {
        $sha.Dispose()
    }
    if ([BitConverter]::ToString($hash).Replace('-', '') -ne $Digest) {
        throw "SHA-256 mismatch for $Variant."
    }
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo.FileName = $path
    $process.StartInfo.Arguments = 'native'
    $process.StartInfo.UseShellExecute = $false
    $process.StartInfo.CreateNoWindow = $true
    $process.StartInfo.RedirectStandardOutput = $true
    $process.StartInfo.RedirectStandardError = $true
    try {
        if (!$process.Start()) { throw "Could not start $Variant." }
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (!$process.WaitForExit($timeoutMs)) {
            $process.Kill()
            throw "$Variant exceeded the $timeoutMs ms process limit."
        }
        if ($process.ExitCode -ne 0 -or $stderr.Result.Length -gt 0) {
            throw "$Variant exited with code $($process.ExitCode). $($stderr.Result.Trim())"
        }
        return $stdout.Result.Trim() -split '\r?\n'
    } finally {
        $process.Dispose()
    }
}

function Read-TrialCounts([string[]] $Lines, [string] $Role) {
    $admin = ($Role -eq 'Administrator').ToString().ToLowerInvariant()
    if ($Lines.Count -ne 8 -or $Lines[0] -cne "admin=$admin arch=x86_64 mode=native") {
        throw 'Incomplete output or unexpected probe account, architecture or mode.'
    }
    $late = 0
    $index = 1
    foreach ($size in 1, 4096, 65536) {
        if ($Lines[$index++] -notmatch "^Win32 size=$size sync536=(\d+) pending_then_536=(\d+)$") {
            throw "Missing Win32 results for $size bytes."
        }
        if ([int]$Matches[1] + [int]$Matches[2] -ne $trials) { throw 'Win32 count mismatch.' }
        $late += [int]$Matches[2]
    }
    $failed = 0
    foreach ($order in 'ClientFirst', 'AcceptFirst', 'RegisterAfterOpen') {
        if ($Lines[$index++] -notmatch "^$order roundtrip_ok=(\d+) first_read_536_client_eof=(\d+)$") {
            throw "Missing IPC results for $order."
        }
        if ([int]$Matches[1] + [int]$Matches[2] -ne $trials) { throw "Count mismatch for $order." }
        if ($order -eq 'RegisterAfterOpen' -and [int]$Matches[2] -ne 0) { throw 'Control failed.' }
        $failed += [int]$Matches[2]
    }
    if ($Lines[$index] -cne "total_first_read_536_client_eof=$failed") {
        throw 'First-read counts do not match the probe summary.'
    }
    return [pscustomobject]@{ Late = $late; Failed = $failed }
}

$role = Get-ProbeRole
$manifest = Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot 'manifest.json') | ConvertFrom-Json
if ($manifest.mio -ne $pin) { throw 'Mio revision mismatch.' }
Write-Host "probe=$($manifest.probe) mio=$pin"
$results = @{}
foreach ($variant in 'stock', 'backport', 'latest') {
    $lines = Invoke-NativeProbe $variant $manifest.sha256.$variant
    $counts = Read-TrialCounts $lines $role
    $results[$variant] = $counts
    Write-Host "$variant pending_then_536=$($counts.Late)/1800 first_read_536_eof=$($counts.Failed)/1200 register_after_open=600/600"
}
if ($results.backport.Failed -gt 0) { throw 'A first read failed with 536 on the patched build.' }
if ($results.stock.Failed -gt 0) {
    Write-Host 'result=stock_failed_backport_passed'
} else {
    Write-Host 'result=stock_failure_not_reproduced'
}
