param(
    [Parameter(Mandatory)]
    [string] $CaseRoot,
    [Parameter(Mandatory)]
    [int] $Port
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Windows.Forms, System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class E2eCredentialInput {
    private const uint LeftDown = 0x0002;
    private const uint LeftUp = 0x0004;

    [DllImport("user32.dll")]
    private static extern void mouse_event(uint flags, uint x, uint y, uint data, IntPtr extraInfo);
    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);

    public static void Click() {
        mouse_event(LeftDown, 0, 0, 0, IntPtr.Zero);
        mouse_event(LeftUp, 0, 0, 0, IntPtr.Zero);
    }

    public static uint ForegroundProcess() {
        uint process;
        GetWindowThreadProcessId(GetForegroundWindow(), out process);
        return process;
    }
}
'@

$WaitSeconds = 30
$Executable = Join-Path $CaseRoot 'app\rustdesk.exe'
$WindowTree = [Windows.Automation.AutomationElement]::RootElement

function Get-StagedWindows {
    $staged = Get-CimInstance Win32_Process -Filter "Name = 'rustdesk.exe'" |
        Where-Object { $_.ExecutablePath -eq $Executable }
    foreach ($process in $staged) {
        $owner = [Windows.Automation.PropertyCondition]::new(
            [Windows.Automation.AutomationElement]::ProcessIdProperty, [int]$process.ProcessId)
        $WindowTree.FindAll([Windows.Automation.TreeScope]::Children, $owner)
    }
}

function Get-ControlInStagedWindow([Windows.Automation.Condition] $Condition) {
    foreach ($window in Get-StagedWindows) {
        $controls = $window.FindAll([Windows.Automation.TreeScope]::Descendants, $Condition)
        foreach ($control in $controls) {
            if (-not $control.Current.IsOffscreen -and $control.Current.IsEnabled) { return $control }
        }
    }
}

function Get-ControlDiagnostics {
    $windows = @(Get-StagedWindows)
    $knownLabels = '^(RustDesk|Connect|Remote Desktop|Connecting\.\.\.|Control Actions|Request Elevation|Password|Ready|Not ready)$'
    $known = foreach ($window in $windows) {
        $controls = $window.FindAll([Windows.Automation.TreeScope]::Descendants,
            [Windows.Automation.Condition]::TrueCondition)
        $controls | ForEach-Object { $_.Current.Name } | Where-Object { $_ -match $knownLabels }
    }
    "Top-level test windows: $($windows.Count). Known UI labels: $(($known | Sort-Object -Unique) -join ', ')."
}

function Wait-ForControl([string] $Description, [Windows.Automation.Condition] $Condition) {
    $deadline = [DateTime]::UtcNow.AddSeconds($WaitSeconds)
    do {
        $control = Get-ControlInStagedWindow $Condition
        if ($control) { return $control }
        Start-Sleep -Milliseconds 500
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "The RustDesk controller did not show $Description. $(Get-ControlDiagnostics)"
}

function Click-Control([Windows.Automation.AutomationElement] $Control) {
    $bounds = $Control.Current.BoundingRectangle
    if ($bounds.IsEmpty) { throw 'The RustDesk control has no clickable area' }
    $center = [Drawing.Point]::new([int]($bounds.Left + $bounds.Width / 2), [int]($bounds.Top + $bounds.Height / 2))
    [Windows.Forms.Cursor]::Position = $center
    [E2eCredentialInput]::Click()
}

function Click-NamedControl([string] $Name) {
    $condition = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $Name)
    Click-Control (Wait-ForControl $Name $condition)
}

function Enter-Credential([bool] $PasswordField, [string] $Text) {
    $edit = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::Edit)
    $kind = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::IsPasswordProperty, $PasswordField)
    $condition = [Windows.Automation.AndCondition]::new($edit, $kind)
    $field = Wait-ForControl 'the requested elevation credential field' $condition
    Click-Control $field
    $focused = [Windows.Automation.AutomationElement]::FocusedElement
    if ([E2eCredentialInput]::ForegroundProcess() -ne $field.Current.ProcessId -or
        $focused.Current.ProcessId -ne $field.Current.ProcessId -or $focused.Current.IsPassword -ne $PasswordField) {
        throw 'The intended RustDesk elevation field did not receive keyboard focus'
    }
    [Windows.Forms.SendKeys]::SendWait('^a')
    [Windows.Forms.SendKeys]::SendWait($Text)
}

$arguments = "--connect 127.0.0.1:$Port --password $env:RD_E2E_PASSWORD"
Start-Process -FilePath $Executable -ArgumentList $arguments -WorkingDirectory (Split-Path $Executable) -WindowStyle Normal
Click-NamedControl 'Control Actions'
Click-NamedControl 'Request Elevation'
Click-NamedControl 'Transmit the username and password of administrator'
Enter-Credential $false $env:RD_E2E_ADMIN
Enter-Credential $true $env:RD_E2E_ADMIN_PASSWORD
Click-NamedControl 'OK'
Write-Output 'Submitted the temporary credentials through the RustDesk elevation dialog.'
