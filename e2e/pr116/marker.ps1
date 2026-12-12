param([string] $CaseRoot)

$ErrorActionPreference = 'Stop'
$SciterLogon = $env:RD_E2E_SUITE -eq 'sciter-logon'
if ($SciterLogon) {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'The Sciter input marker must run as an elevated administrator'
    }
}

Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$form = [Windows.Forms.Form]::new()
$form.Text = 'RustDesk E2E desktop marker'
$form.WindowState = [Windows.Forms.FormWindowState]::Maximized
$form.FormBorderStyle = [Windows.Forms.FormBorderStyle]::None
$form.TopMost = $true
$form.KeyPreview = $true
$form.BackColor = [Drawing.Color]::Lime
$form.Add_Shown({
    param($sender, $event)
    $sender.Activate()
    $sender.Refresh()
    [IO.File]::WriteAllText((Join-Path $CaseRoot 'marker-ready'), 'ready')
})
if ($SciterLogon) {
    $form.Add_MouseClick({
        param($sender, $event)
        $sender.Tag = $true
    })
}
$form.Add_KeyDown({
    param($sender, $key)
    if ($key.KeyCode -eq [Windows.Forms.Keys]::F8 -and (-not $SciterLogon -or $sender.Tag)) {
        $sender.BackColor = [Drawing.Color]::Magenta
        $sender.Refresh()
        [IO.File]::WriteAllText((Join-Path $CaseRoot 'marker-changed'), 'F8')
    }
})
[Windows.Forms.Application]::Run($form)
