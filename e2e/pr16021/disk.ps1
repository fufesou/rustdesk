function New-LowSpaceTarget {
    if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:SCENARIO -ne 'low') {
        throw 'Only create a new virtual disk on an isolated low-space runner'
    }
    $disk = Join-Path $env:RUNNER_TEMP 'pr16021.vhd'
    $instructions = Join-Path $env:RUNNER_TEMP 'pr16021-disk.txt'
    $capacityMiB = 32
    if ((Test-Path -LiteralPath $disk) -or (Test-Path -LiteralPath 'V:\')) { throw 'Test disk already exists' }
    # DiskPart stops on error. Partition only the new virtual disk and never select a physical disk.
    @(
        "create vdisk file=""$disk"" maximum=$capacityMiB type=expandable"
        "select vdisk file=""$disk"""
        'attach vdisk'
        'create partition primary'
        'format fs=ntfs quick label=PR16021'
        'assign letter=V'
    ) | Set-Content -LiteralPath $instructions -Encoding ascii
    diskpart.exe /s $instructions | Out-Host
    $drive = [IO.DriveInfo]::new('V')
    if ($drive.VolumeLabel -ne 'PR16021' -or $drive.TotalSize -gt $capacityMiB * 1MB) {
        throw 'Expected a small, dedicated test volume'
    }
    Write-Result "Isolated NTFS volume V has $($drive.AvailableFreeSpace) bytes free"
}

function Assert-SpaceRejection($Log, $ExitCode, $Mode) {
    $text = Get-Content -LiteralPath $Log -Raw
    $cancelled = 1602
    $fatalError = 1603
    if ($text -match 'Action start [\d:.]+: (InstallInitialize|RemoveExistingProducts|InstallFiles)\.') {
        throw 'Low space reached the install transaction'
    }
    if ($text -notmatch 'WIX_UPGRADE_DETECTED.*\{[A-F0-9-]+\}' -or $text -notmatch 'INSTALLFOLDER_INNER.*V:\\') {
        throw 'Expected a detected upgrade targeting the small V volume'
    }
    if ($Mode -eq 'quiet') {
        if ($ExitCode -ne $fatalError -or $text -notmatch 'Action ended [\d:.]+: InstallValidate\. Return value 3') {
            throw 'Silent upgrade did not fail during validation'
        }
        if ($text -notmatch 'OutOfDiskSpace.*1|(?:Note: 1: |Error )1601\b|not enough disk space') {
            throw 'No installer evidence for insufficient space'
        }
    } elseif ($ExitCode -notin $cancelled,$fatalError) {
        throw "Unexpected low-space wizard exit $ExitCode"
    }
    Write-Result 'Insufficient disk space prevented the upgrade before InstallInitialize'
}
