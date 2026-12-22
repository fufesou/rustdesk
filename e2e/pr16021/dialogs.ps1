# Use Win32 controls on the runner's desktop. Never send keystrokes to the foreground window.
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public sealed class InstallerWindow {
    const uint GetText = 0x000D, GetCheck = 0x00F0, Click = 0x00F5, AbortIfHung = 2;
    const int CaptionLength = 1024;
    const uint MessageTimeoutMs = 500;
    delegate bool Visitor(IntPtr handle, IntPtr data);
    [DllImport("user32.dll")] static extern bool EnumWindows(Visitor callback, IntPtr data);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr parent, Visitor callback, IntPtr data);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr handle, out int process);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr handle);
    [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr handle);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern int GetClassName(IntPtr handle, StringBuilder name, int length);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern IntPtr SendMessageTimeout(IntPtr handle, uint message, int count, StringBuilder text,
                                             uint flags, uint timeout, out IntPtr result);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr handle, uint message, int w, int l);

    public readonly IntPtr Handle;
    public readonly string Text;
    public readonly bool Enabled;
    public readonly string ClassName;

    InstallerWindow(IntPtr handle) {
        Handle = handle;
        Enabled = IsWindowEnabled(handle);
        var buffer = new StringBuilder(CaptionLength);
        GetClassName(handle, buffer, CaptionLength);
        ClassName = buffer.ToString();
        buffer.Clear();
        IntPtr result;
        SendMessageTimeout(handle, GetText, CaptionLength, buffer, AbortIfHung, MessageTimeoutMs, out result);
        Text = buffer.ToString().Replace("&", "").Trim();
    }

    public static List<InstallerWindow> Find(int[] processes) {
        var dialogs = new List<InstallerWindow>();
        EnumWindows((handle, _) => {
            int owner;
            GetWindowThreadProcessId(handle, out owner);
            if (Array.IndexOf(processes, owner) >= 0 && IsWindowVisible(handle) && IsWindowEnabled(handle))
                dialogs.Add(new InstallerWindow(handle));
            return true;
        }, IntPtr.Zero);
        return dialogs;
    }

    public List<InstallerWindow> Children() {
        var children = new List<InstallerWindow>();
        EnumChildWindows(Handle, (child, _) => {
            if (IsWindowVisible(child)) children.Add(new InstallerWindow(child));
            return true;
        }, IntPtr.Zero);
        return children;
    }

    public bool Checked() {
        IntPtr result;
        if (SendMessageTimeout(Handle, GetCheck, 0, null, AbortIfHung, MessageTimeoutMs, out result) == IntPtr.Zero)
            throw new InvalidOperationException("Cannot inspect license checkbox");
        return result != IntPtr.Zero;
    }

    public void Press() {
        if (!Enabled || ClassName != "Button" || !PostMessage(Handle, Click, 0, 0))
            throw new InvalidOperationException("Cannot activate MSI button");
    }
}
'@

function Get-DialogKind($Text) {
    if ($Text -match 'automatically close|attempt to restart them|reboot the machine later') { return 'MsiRMFilesInUse' }
    if ($Text -match 'files in use|files that need to be updated|using files') { return 'FilesInUse' }
    if ($Text -match 'cannot be updated while|reboot will be required') { return 'RebootWarning' }
    if ($Text -match 'restart (the |your )?(system|computer|machine)|reboot') { return 'RestartPrompt' }
    if ($Text -match 'disk space|out of space|insufficient space') { return 'DiskSpace' }
    if ($Text -match 'prematurely|ended in error|error occurred|installation failed|installation package could not be opened') { return 'Failure' }
}

function Exit-DiskDialog($Kind, $Text, $Buttons) {
    $choices = switch ($Kind) {
        'DiskSpace' { 'OK','No','Cancel' }
        'Failure' { 'Finish' }
        default {
            if ($Text -match 'sure you want to cancel') { 'Yes' }
            elseif ($Text -match 'interrupted') { 'Finish' }
            else { 'Cancel' }
        }
    }
    $button = $Buttons | Where-Object Text -in $choices | Select-Object -First 1
    if ($button) {
        $button.Press()
        if ($Kind -eq 'DiskSpace') { return 'DiskSpace' }
        return $button.Text
    }
}

function Invoke-WizardStep($Dialog, $SawDisk) {
    $controls = $Dialog.Children()
    $labels = @($controls | Where-Object ClassName -in 'Static','Button' | ForEach-Object Text)
    $text = $labels -join ' '
    $kind = Get-DialogKind $text
    $buttons = @($controls | Where-Object { $_.ClassName -eq 'Button' -and $_.Enabled })
    if ($env:SCENARIO -eq 'low' -and ($kind -eq 'DiskSpace' -or ($SawDisk -and (!$kind -or $kind -eq 'Failure')))) {
        return Exit-DiskDialog $kind $text $buttons
    }
    if ($kind) { throw "Visible installer dialog $kind" }
    $license = $buttons | Where-Object Text -like 'I accept the terms*' | Select-Object -First 1
    if ($license -and !$license.Checked()) {
        $license.Press()
        return 'Accept license'
    }
    $next = @($buttons | Where-Object Text -in 'Next','Install','Update','Finish')
    if ($next.Count -eq 1) {
        $next[0].Press()
        return $next[0].Text
    }
    if ($next.Count -gt 1) { throw 'Ambiguous installer wizard controls' }
}

function Wait-Installer($Process, $Mode) {
    $deadline = [DateTime]::UtcNow.AddMinutes(3)
    $pollMilliseconds = 250
    $actions = @()
    $lastClass = ''
    while (!$Process.WaitForExit($pollMilliseconds)) {
        if ([DateTime]::UtcNow -ge $deadline) { throw "Timed out awaiting $Mode installer" }
        $owners = @($Process.Id) + @([Diagnostics.Process]::GetProcessesByName('msiexec') | ForEach-Object Id)
        foreach ($window in [InstallerWindow]::Find($owners)) {
            if ($window.ClassName -ne $lastClass) {
                $lastClass = $window.ClassName
                Write-Result "Visible MSI window class $lastClass"
            }
            if ($Mode -eq 'quiet') { throw 'Unexpected visible msiexec window in quiet mode' }
            $action = Invoke-WizardStep $window ('DiskSpace' -in $actions)
            if ($action) {
                Write-Result "Wizard $action"
                $actions += $action
            }
        }
    }
    $engine = if ($Process.StartInfo.FileName -eq 'pwsh.exe') { 'MsiInstallProduct' } else { 'msiexec' }
    Write-Result "Raw $Mode $engine exit $($Process.ExitCode)"
    if ($Mode -eq 'wizard' -and $env:SCENARIO -eq 'low' -and 'DiskSpace' -notin $actions) {
        throw 'The wizard did not report insufficient space'
    }
    if ($Mode -eq 'wizard' -and $Process.ExitCode -eq 0) {
        if ('Accept license' -notin $actions -or 'Install' -notin $actions -or 'Finish' -notin $actions) {
            throw 'Full interactive wizard was not exercised'
        }
    }
    return $Process.ExitCode
}
