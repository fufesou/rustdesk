if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REPOSITORY -ne 'fufesou/rustdesk' -or
    $env:GITHUB_REF -ne 'refs/heads/e2e/pr16021-msi-reboot' -or $env:SCENARIO -ne 'fresh' -or
    $env:VARIANT -notin 'marker-master','marker-previous','marker-fixed') {
    throw 'Requires an isolated MSI reboot marker runner'
}

Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;

public static class RebootMarker {
    [DllImport("kernel32.dll", ExactSpelling = true, CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern ushort GlobalAddAtomW(string name);

    [DllImport("kernel32.dll", ExactSpelling = true, CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern ushort GlobalFindAtomW(string name);

    [DllImport("kernel32.dll", ExactSpelling = true, SetLastError = true)]
    public static extern ushort GlobalDeleteAtom(ushort atom);
}
'@

function Test-MarkerInstall($File) {
    $expectedReboot = $env:VARIANT -eq 'marker-previous'
    $restartRequired = 3010
    $observedReboot = $false
    try {
        Test-Upgrade $File
    } catch {
        if (!$expectedReboot -or $_.Exception.Message -ne "Unexpected target installer exit $restartRequired") { throw }
        $observedReboot = $true
        Assert-Installed (Read-Product $File)
        Assert-NoPendingFiles
        if ($env:MSI_UI -eq 'quiet') { Assert-QuietInstall "$env:RUNNER_TEMP/target.log" }
    }
    $events = Get-Content -LiteralPath "$evidence/events.txt" -Raw
    $tail = ($events -split 'Action ended [\d:.]+: InstallFinalize\. Return value 1')
    if ($tail.Count -ne 2) { throw 'Missing successful InstallFinalize' }
    $ran = $tail[1] -match 'Action start [\d:.]+: Wix4CheckRebootRequired_(X64|A64)'
    $requested = $tail[1] -match 'Reboot required by deferred CustomAction\.'
    $skipped = $tail[1] -match 'Skipping action: Wix4CheckRebootRequired_(X64|A64)'
    Write-Result "WiX reboot check ran $ran, requested restart $requested, skipped $skipped"
    if ($ran -ne $expectedReboot -or $requested -ne $expectedReboot -or $observedReboot -ne $expectedReboot) {
        throw 'MSI return code or WiX restart request differs from the expected marker behavior'
    }
    if ($skipped -ne ($env:VARIANT -eq 'marker-fixed')) { throw 'Unexpected action skip' }
}

function Test-RebootMarker($File) {
    # WiX 4.0.5 wcawrap.cpp uses this global atom to communicate a deferred reboot request.
    $name = 'WcaDeferredActionRequiresReboot'
    if ([RebootMarker]::GlobalFindAtomW($name)) { throw 'Runner already has a WiX reboot marker' }
    $atom = [RebootMarker]::GlobalAddAtomW($name)
    if (!$atom) { throw [ComponentModel.Win32Exception]::new([Runtime.InteropServices.Marshal]::GetLastWin32Error()) }
    try {
        if ([RebootMarker]::GlobalFindAtomW($name) -ne $atom) { throw 'WiX reboot marker unavailable' }
        Write-Result 'Temporary WiX reboot marker present before installation with REBOOT=ReallySuppress /norestart'
        Test-MarkerInstall $File
        if ([RebootMarker]::GlobalFindAtomW($name) -ne $atom) { throw 'WiX reboot marker unexpectedly changed' }
    } finally {
        $null = [RebootMarker]::GlobalDeleteAtom($atom)
        if ([RebootMarker]::GlobalFindAtomW($name)) { throw 'WiX reboot marker still present after cleanup' }
        Write-Result 'Temporary WiX reboot marker removed'
    }
    Write-Result 'PASS observed expected installation result with a pre-existing WiX reboot marker'
}
