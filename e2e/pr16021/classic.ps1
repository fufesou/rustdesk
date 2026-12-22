# Only drive a classic prompt on the disposable desktop. MSI never chooses this response.
function Get-DisplayedRustDeskMain {
    $owners = @(Get-CimInstance Win32_Process -Filter "Name='RustDesk.exe'" |
        Where-Object { $_.ExecutablePath -ieq $installedExe -and $_.CommandLine -notmatch '\s--' } |
        ForEach-Object ProcessId)
    if ($owners.Count -eq 0) { return }
    [InstallerWindow]::Find([int[]]$owners) | Where-Object {
        $_.ClassName -eq 'FLUTTER_RUNNER_WIN32_WINDOW' -and $_.Text -eq 'RustDesk'
    }
}

function Invoke-ClassicPrompt($Buttons, $Actions) {
    if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REPOSITORY -ne 'fufesou/rustdesk' -or
        $env:GITHUB_REF -ne 'refs/heads/e2e/pr16021-msi-reboot') { throw 'Requires an isolated MSI desktop' }
    if ('Install' -notin $Actions -or 'FilesInUse Retry' -in $Actions -or 'FilesInUse Exit' -in $Actions) {
        throw 'Unexpected or repeated classic file prompt'
    }
    if ($env:MSI_UI -ne 'wizard' -or $env:SCENARIO -notin 'active','client','same','managed') {
        throw 'FilesInUse outside an active upgrade'
    }
    $retry = @($Buttons | Where-Object Text -eq 'Retry')
    $exitButton = @($Buttons | Where-Object Text -eq 'Exit')
    if ($retry.Count -ne 1 -or $exitButton.Count -ne 1) { throw 'Expected the classic Retry and Exit choices' }
    $windows = @(Get-DisplayedRustDeskMain)
    if ($windows.Count -ne 1) { throw "Expected a visible installed main window at FilesInUse, found $($windows.Count)" }
    Write-Result 'Classic FilesInUse displayed with the installed RustDesk main window still visible'
    if ($env:VARIANT -in 'exit','exit-same' -or $env:VARIANT -match '^(transfer|lock)-(before|fixed)$') {
        $exitButton[0].Press()
        return 'FilesInUse Exit'
    }
    if ($env:VARIANT -notin 'candidate','canonical','after','standard','both-assigned','consent') {
        throw 'No response authorized for this classic file prompt'
    }
    $windows[0].CloseTestMain()
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    while (@(Get-DisplayedRustDeskMain).Count) {
        if ([DateTime]::UtcNow -ge $deadline) { throw 'Main window did not hide after user close' }
        Start-Sleep -Milliseconds 200
    }
    Write-Result 'Runner closed only the visible main window at the user prompt and selected Retry'
    $retry[0].Press()
    return 'FilesInUse Retry'
}

function Assert-NoRestartPrompt($Text) {
    if ($Text -match 'MsiRMFilesInUse\. Dialog created|(?:Info |Error |Note: 1: )(?:1610|1902|1903)\b') {
        throw 'Unexpected reboot prompt, Restart Manager dialog or delayed file operation'
    }
    if ($Text -notmatch 'FilesInUse\. Dialog created') { return }
    $result = Get-Content -LiteralPath "$evidence/results.md" -Raw
    if ($result -notmatch 'Wizard FilesInUse (Retry|Exit)') { throw 'Unobserved classic file prompt' }
}
