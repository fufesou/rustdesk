if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REPOSITORY -ne 'fufesou/rustdesk' -or
    $env:GITHUB_REF -ne 'refs/heads/e2e/pr16021-msi-reboot' -or $env:PEER_SAME_USER -ne 'true' -or
    $env:VARIANT -notmatch '^(transfer|lock)-(before|fixed)$' -or $env:MSI_UI -ne 'wizard') {
    throw 'Requires a disposable interactive runner with local test peers'
}

function Start-SameUserUpgrade($Product, $Fixture) {
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Expected the runner administrator' }
    $settings = Set-PeerOptions $Fixture (Join-Path $env:APPDATA 'RustDesk/config')
    $launch = @{ PassThru = $true; WorkingDirectory = Split-Path $installedExe }
    $app = Start-Process -FilePath $installedExe -WindowStyle Normal @launch
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while ($app.MainWindowHandle -eq [IntPtr]::Zero) {
        if ($app.HasExited -or [DateTime]::UtcNow -ge $deadline) { throw 'The main window did not open' }
        Start-Sleep -Milliseconds 250
        $app.Refresh()
    }
    $trayId = Get-RustDeskTrayCallback 'Before wizard'
    if (!$trayId) { throw 'Missing test tray callback at startup' }
    Start-LocalPeer $Fixture $launch $settings
    Write-Result 'The interactive runner administrator launched both the installed client and the unassigned wizard'
    $log = Join-Path $env:RUNNER_TEMP 'peer-upgrade.log'
    $options = "/i ""$($Product.File)"" REBOOT=ReallySuppress /norestart /L*V! ""$log"""
    $process = Start-Process msiexec.exe -ArgumentList $options -WindowStyle Normal -PassThru
    return @{ Process = $process; Log = $log; TrayId = $trayId }
}

function Test-SameUserPolicy($Log) {
    $text = Get-Content -LiteralPath $Log -Raw
    $disabled = $text -match 'RESTART MANAGER: Disabled' -and $text -match "MSIRESTARTMANAGERCONTROL property\. Its value is 'Disable'"
    $early = $text -notmatch 'Action start [\d:.]+: (InstallInitialize|RemoveExistingProducts)\.'
    Write-Result "Same-user installer policy Disable $disabled, cancelled before initialization $early"
    return $disabled -and $early
}

# Cancel through the real progress dialog during the old five-second close action.
# No UAC response, extra MSI action or application window interaction.
function Invoke-ProgressCancel($Dialog, $Actions, $Log) {
    if ('Install' -notin $Actions) { return Invoke-WizardStep $Dialog $Actions }
    $controls = $Dialog.Children()
    $labels = ($controls | Where-Object ClassName -in 'Static','Button' | ForEach-Object Text) -join ' '
    $buttons = @($controls | Where-Object { $_.ClassName -eq 'Button' -and $_.Enabled })
    if ('Progress Cancel' -notin $Actions) {
        $cancel = @($buttons | Where-Object Text -eq 'Cancel')
        if ($cancel.Count -ne 1 -or 'Install' -in $buttons.Text) { return }
        if (!(Select-String -LiteralPath $Log -Pattern 'Action start [\d:.]+: Wix4CloseApplications_' -Quiet)) { return }
        $cancel[0].Press()
        Write-LiveStatus 'Requested cancellation during the WiX action'
        return 'Progress Cancel'
    }
    if ($labels -match 'sure you want to cancel' -and 'Confirm cancellation' -notin $Actions) {
        $yes = @($buttons | Where-Object Text -eq 'Yes')
        if ($yes.Count -ne 1) { throw 'Missing cancellation confirmation button' }
        $yes[0].Press()
        Write-LiveStatus 'Confirmed cancellation'
        return 'Confirm cancellation'
    }
    if ($labels -match 'interrupted|prematurely|ended in error' -and 'Finish' -in $buttons.Text) {
        ($buttons | Where-Object Text -eq 'Finish').Press()
        return 'Finish'
    }
    if ('Finish' -in $buttons.Text) { return Invoke-WizardStep $Dialog $Actions }
}

function Wait-PreviousWizard($Run) {
    $deadline = [DateTime]::UtcNow.AddSeconds(90)
    $actions = @()
    $interval = 200
    while (!$Run.Process.WaitForExit($interval)) {
        if ([DateTime]::UtcNow -ge $deadline) { throw 'Timed out awaiting progress cancellation' }
        $owners = @($Run.Process.Id) + @([Diagnostics.Process]::GetProcessesByName('msiexec') | ForEach-Object Id)
        foreach ($dialog in [InstallerWindow]::Find($owners)) {
            $action = Invoke-ProgressCancel $dialog $actions $Run.Log
            if (!$action) { continue }
            Write-Result "Wizard $action"
            $actions += $action
        }
    }
    Write-Result "Raw wizard msiexec exit $($Run.Process.ExitCode)"
    if ('Progress Cancel' -notin $actions) { throw 'Did not cancel during the previous WiX action' }
    $tray = [InstallerWindow]::TrayCallback($Run.TrayId) -ne [IntPtr]::Zero
    Write-Result "After progress cancellation the original tray process has its callback window $tray"
    return $Run.Process.ExitCode
}
