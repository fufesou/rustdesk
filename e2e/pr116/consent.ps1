param(
    [Parameter(Mandatory)]
    [ValidateSet('Start', 'Wait', 'ConfirmCancellation', 'Request')]
    [string] $Phase,
    [Parameter(Mandatory)]
    [string] $CaseRoot
)

$ErrorActionPreference = 'Stop'
$WaitSeconds = 40
$CancelledByUser = 1223
$status = Join-Path $CaseRoot 'consent-status.txt'
$errors = Join-Path $CaseRoot 'consent-errors.txt'

function Wait-ForConsent([string] $Description, [scriptblock] $Check) {
    $deadline = [DateTime]::UtcNow.AddSeconds($WaitSeconds)
    do {
        if (& $Check) { return }
        Start-Sleep -Milliseconds 500
    } while ([DateTime]::UtcNow -lt $deadline)
    $childError = Get-Content -LiteralPath $errors -Raw
    throw "Timed out waiting for $Description. $childError"
}

switch ($Phase) {
    'Start' {
        $policy = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
        if ($policy.EnableLUA -ne 1 -or $policy.PromptOnSecureDesktop -ne 1 -or $policy.ConsentPromptBehaviorUser -eq 0) {
            throw 'The Windows image does not prompt standard users on the secure desktop'
        }
        $password = ConvertTo-SecureString $env:RD_E2E_STANDARD_PASSWORD -AsPlainText -Force
        $credential = [pscredential]::new($env:RD_E2E_STANDARD_USER, $password)
        $arguments = "-NoProfile -File `"$PSCommandPath`" -Phase Request -CaseRoot `"$CaseRoot`""
        $output = Join-Path $CaseRoot 'consent-output.txt'
        Start-Process powershell.exe -ArgumentList $arguments -Credential $credential -LoadUserProfile `
            -WorkingDirectory $CaseRoot -WindowStyle Hidden -RedirectStandardOutput $output -RedirectStandardError $errors
    }
    'Wait' {
        $session = (Get-Process -Id $PID).SessionId
        Wait-ForConsent 'the Windows consent dialog' {
            Get-CimInstance Win32_Process -Filter "Name = 'consent.exe' AND SessionId = $session"
        }
        Write-Output 'Observed the Windows consent dialog in the test session.'
    }
    'ConfirmCancellation' {
        Wait-ForConsent 'the elevation request to return' { Test-Path -LiteralPath $status }
        $outcome = Get-Content -LiteralPath $status -Raw
        if ($outcome -ne 'canceled') {
            throw "The secure-desktop input did not cancel the elevation request. Outcome: $outcome"
        }
    }
    'Request' {
        $request = [Diagnostics.ProcessStartInfo]::new("$env:SystemRoot\System32\cmd.exe", '/d /c exit 0')
        $request.UseShellExecute = $true
        $request.Verb = 'runas'
        try {
            $elevated = [Diagnostics.Process]::Start($request)
            $elevated.WaitForExit()
            $elevated.Dispose()
            [IO.File]::WriteAllText($status, 'approved')
        } catch {
            $cause = $_.Exception.GetBaseException()
            if ($cause -isnot [ComponentModel.Win32Exception] -or $cause.NativeErrorCode -ne $CancelledByUser) {
                [IO.File]::WriteAllText($status, "request failed with $($cause.GetType().Name)")
                throw
            }
            [IO.File]::WriteAllText($status, 'canceled')
        }
    }
}
