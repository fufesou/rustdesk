$ErrorActionPreference = 'Stop'
$RemoteDesktopUsers = 'S-1-5-32-555'
$Administrators = 'S-1-5-32-544'
$SessionUser = 'RdE2eSession'
$RdpConnectionWaitSeconds = 45
$SessionFile = 'interactive-session.txt'

function Initialize-SecondSessionAccount {
    Write-Output '::notice title=Windows session setup::Creating the temporary logon account and task.'
    $password = 'Aa1!' + [Guid]::NewGuid().ToString('N')
    $securePassword = ConvertTo-SecureString $password -AsPlainText -Force
    $user = New-LocalUser -Name $SessionUser -Password $securePassword
    Add-LocalGroupMember -SID $RemoteDesktopUsers -Member $user
    $account = "$env:COMPUTERNAME\$($user.Name)"
    icacls.exe $CaseRoot /grant "*$($user.SID):(OI)(CI)M" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not grant the test account access to the session fixture' }

    $script = Join-Path $CaseRoot 'host.ps1'
    $arguments = "-NoProfile -File `"$script`" -Phase StartInSession -CaseRoot `"$CaseRoot`""
    $action = New-ScheduledTaskAction -Execute powershell.exe -Argument $arguments
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
    $principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive
    Register-ScheduledTask -TaskName $TaskName -Action $action -Principal $principal -Trigger $trigger | Out-Null

    cmdkey.exe "/generic:$CredentialTarget" "/user:$account" "/pass:$password" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not store the temporary Remote Desktop credential' }

    $env:RD_E2E_ADMIN_PASSWORD = 'Aa1!' + [Guid]::NewGuid().ToString('N')
    $adminPassword = ConvertTo-SecureString $env:RD_E2E_ADMIN_PASSWORD -AsPlainText -Force
    $admin = New-LocalUser -Name 'RdE2eSessionAdmin' -Password $adminPassword
    Add-LocalGroupMember -SID $Administrators -Member $admin
    $env:RD_E2E_ADMIN = "$env:COMPUTERNAME\$($admin.Name)"
}

function Get-RdpClientState([Diagnostics.Process] $Client) {
    Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
    $clientWindow = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::ProcessIdProperty, $Client.Id)
    $desktop = [Windows.Automation.AutomationElement]::RootElement
    $windows = $desktop.FindAll([Windows.Automation.TreeScope]::Children, $clientWindow)
    $indicators = 'enter your credentials|credentials did not work|console session|identity.+verified|error code:\s*0x[\da-f]+'
    foreach ($window in $windows) {
        $visible = $window.FindAll([Windows.Automation.TreeScope]::Descendants,
            [Windows.Automation.Condition]::TrueCondition)
        foreach ($element in $visible) {
            $label = $element.Current.Name
            if (-not $element.Current.IsPassword -and $label -match $indicators) {
                Write-Output $Matches[0]
            }
        }
    }
}

function Wait-ForSecondSession([Diagnostics.Process] $Client) {
    $result = Join-Path $CaseRoot $SessionFile
    $deadline = [DateTime]::UtcNow.AddSeconds($RdpConnectionWaitSeconds)
    do {
        if (Test-Path -LiteralPath $result) {
            $sessionId = [int](Get-Content -LiteralPath $result -Raw)
            if ($sessionId -le 0 -or $sessionId -eq (Get-Process -Id $PID).SessionId) {
                throw 'The Remote Desktop logon did not create a distinct interactive session'
            }
            return $sessionId
        }
        if ($Client.HasExited) { throw "The Remote Desktop client exited before logon (code $($Client.ExitCode))" }
        Start-Sleep -Milliseconds 500
    } while ([DateTime]::UtcNow -lt $deadline)
    $task = Get-ScheduledTaskInfo -TaskName $TaskName
    $clientState = (Get-RdpClientState $Client) -join ' '
    throw "The Remote Desktop logon task did not report a session. Task result $($task.LastTaskResult). $clientState"
}

function Invoke-SecondSessionTest {
    $name = $env:COMPUTERNAME
    $cert = Get-ChildItem -LiteralPath 'Cert:\LocalMachine\Remote Desktop' |
        Where-Object { $_.Subject -eq "CN=$name" -and $_.NotAfter -gt [DateTime]::Now } |
        Sort-Object NotBefore -Descending | Select-Object -First 1
    if (-not $cert) { throw 'The runner did not provide a Remote Desktop listener certificate for its local name' }
    $publicCertificate = [Security.Cryptography.X509Certificates.X509Certificate2]::new($cert.RawData)
    $store = [Security.Cryptography.X509Certificates.X509Store]::new('Root', 'LocalMachine')
    $store.Open('ReadWrite')
    $client = $null
    $secondarySession = $null
    $addedCertificate = -not ($store.Certificates.Thumbprint -contains $publicCertificate.Thumbprint)
    try {
        Write-Output '::notice title=Windows session setup::Trusting the local listener certificate for this run.'
        if ($addedCertificate) { $store.Add($publicCertificate) }
        Initialize-SecondSessionAccount
        $connection = Join-Path $CaseRoot 'loopback.rdp'
        @(
            "full address:s:$name"
            "username:s:$name\$SessionUser"
            'authentication level:i:1'
            'prompt for credentials:i:0'
            'enablecredsspsupport:i:1'
            'redirectclipboard:i:0'
            'redirectprinters:i:0'
            'screen mode id:i:1'
        ) | Set-Content -LiteralPath $connection -Encoding Unicode
        Write-Output '::notice title=Windows session setup::Starting the local Remote Desktop client.'
        $client = Start-Process mstsc.exe -ArgumentList "`"$connection`"" -WindowStyle Normal -PassThru
        $secondarySession = Wait-ForSecondSession $client
        Write-Output 'PASS: A temporary account logged on to a distinct interactive Windows session.'
        & (Join-Path $PSScriptRoot 'host.ps1') -Phase DriveSecondSession -CaseRoot $CaseRoot
    } finally {
        if ($null -ne $secondarySession) {
            logoff.exe $secondarySession
            if ($LASTEXITCODE -ne 0) { throw 'Could not close the temporary Windows session' }
        }
        if ($client -and -not $client.HasExited) { Stop-Process -Id $client.Id }
        cmdkey.exe "/delete:$CredentialTarget" | Out-Null
        if ($addedCertificate) { $store.Remove($publicCertificate) }
        $store.Dispose()
        $publicCertificate.Dispose()
    }
}

$CaseRoot = Join-Path $env:ProgramData "rustdesk-e2e-rdp-$env:GITHUB_RUN_ID-$env:GITHUB_RUN_ATTEMPT"
$env:RD_E2E_CASE_ROOT = $CaseRoot
New-Item -ItemType Directory -Path $CaseRoot | Out-Null
& (Join-Path $PSScriptRoot 'host.ps1') -Phase Stage -CaseRoot $CaseRoot
$TaskName = "RustDeskE2eSession-$env:GITHUB_RUN_ID-$env:GITHUB_RUN_ATTEMPT"
$CredentialTarget = "TERMSRV/$env:COMPUTERNAME"
Invoke-SecondSessionTest
