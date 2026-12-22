# Run as an MSI client that is itself reading the previous executable. The handle
# permits replacement, so the installer can complete without scheduling a reboot.
$ErrorActionPreference = 'Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REPOSITORY -ne 'fufesou/rustdesk' -or
    $env:GITHUB_REF -ne 'refs/heads/e2e/pr16021-msi-reboot' -or $env:SCENARIO -ne 'client') {
    throw 'Requires the isolated MSI client runner'
}
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class InstallerClient {
    const int FullUI = 5, Verbose = 1 << 12, FlushEachLine = 2;
    [DllImport("msi.dll")] static extern int MsiSetInternalUI(int level, IntPtr window);
    [DllImport("msi.dll", CharSet = CharSet.Unicode)]
    static extern int MsiEnableLog(int mode, string file, int attributes);
    [DllImport("msi.dll", CharSet = CharSet.Unicode)]
    static extern int MsiInstallProduct(string package, string properties);

    public static int Install(string package, string log) {
        if (MsiSetInternalUI(FullUI, IntPtr.Zero) == 0)
            throw new InvalidOperationException("Cannot request the full wizard");
        int result = MsiEnableLog(Verbose, log, FlushEachLine);
        if (result != 0) throw new InvalidOperationException("Cannot enable MSI log, status " + result);
        return MsiInstallProduct(package, "REBOOT=ReallySuppress");
    }
}
'@

$exe = Join-Path $env:ProgramFiles 'RustDesk\RustDesk.exe'
$file = [IO.File]::Open($exe, 'Open', 'Read', 'ReadWrite, Delete')
try {
    if ($file.ReadByte() -lt 0) { throw 'Empty installed executable' }
    $status = [InstallerClient]::Install("$env:RUNNER_TEMP\test.msi", "$env:RUNNER_TEMP\target.log")
} finally {
    $file.Dispose()
}
exit $status
