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
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr handle, out Bounds rect);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr handle, IntPtr dc, uint flags);
    [DllImport("user32.dll")] static extern bool GetClientRect(IntPtr handle, out Bounds rect);
    [DllImport("user32.dll")] static extern IntPtr GetDC(IntPtr handle);
    [DllImport("user32.dll")] static extern int ReleaseDC(IntPtr handle, IntPtr dc);
    [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr handle, IntPtr order,
        int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll")] static extern bool RedrawWindow(IntPtr handle, IntPtr rect, IntPtr region, uint flags);
    [DllImport("gdi32.dll")] static extern bool BitBlt(IntPtr target, int x, int y, int width, int height,
        IntPtr source, int sourceX, int sourceY, uint operation);

    [StructLayout(LayoutKind.Sequential)]
    public struct Bounds { public int Left, Top, Right, Bottom; }

    public Bounds GetBounds(bool clientOnly) {
        Bounds rect;
        bool measured = clientOnly ? GetClientRect(Handle, out rect) : GetWindowRect(Handle, out rect);
        if (!measured) throw new InvalidOperationException("Cannot measure MSI window");
        return rect;
    }

    // PrintWindow repaints WiX's background bitmap over the transparent finish text.
    // Only the client area excludes invisible borders showing other windows.
    public void CopyFinishPage(IntPtr target) {
        const uint NoSize = 1, NoMove = 2, NoActivate = 0x10, SourceCopy = 0x00CC0020;
        const uint Invalidate = 1, AllChildren = 0x80, UpdateNow = 0x100;
        var topmost = new IntPtr(-1);
        if (Handle == IntPtr.Zero || ClassName != "MsiDialogCloseClass" || !IsWindowVisible(Handle))
            throw new InvalidOperationException("Expected a visible MSI wizard");
        if (!SetWindowPos(Handle, topmost, 0, 0, 0, 0, NoSize | NoMove | NoActivate))
            throw new InvalidOperationException("Cannot raise the wizard");
        if (!RedrawWindow(Handle, IntPtr.Zero, IntPtr.Zero, Invalidate | AllChildren | UpdateNow))
            throw new InvalidOperationException("Cannot repaint the wizard");
        // The dialog belongs to another process. Let the title's transparent label finish painting.
        const int PaintIntervalMs = 250;
        System.Threading.Thread.Sleep(PaintIntervalMs);
        var rect = GetBounds(true);
        var source = GetDC(Handle);
        if (source == IntPtr.Zero) throw new InvalidOperationException("Cannot read the wizard window");
        try {
            if (!BitBlt(target, 0, 0, rect.Right - rect.Left, rect.Bottom - rect.Top, source, 0, 0, SourceCopy))
                throw new InvalidOperationException("Cannot capture the finish page");
        } finally {
            ReleaseDC(Handle, source);
        }
    }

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

    // The tray receives clicks on a hidden top-level window. Find() filters it out.
    public static IntPtr TrayCallback(int processId) {
        var result = IntPtr.Zero;
        var name = new StringBuilder(256);
        bool ok = EnumWindows((handle, _) => {
            int owner;
            GetWindowThreadProcessId(handle, out owner);
            if (owner == processId && GetClassName(handle, name, name.Capacity) > 0 &&
                name.ToString() == "tray_icon_app")
                result = handle;
            return true;
        }, IntPtr.Zero);
        if (!ok) throw new InvalidOperationException("Could not enumerate desktop windows");
        return result;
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

    public void CloseTestMain() {
        const uint Close = 0x0010;
        if (ClassName != "FLUTTER_RUNNER_WIN32_WINDOW" || Text != "RustDesk" || !IsWindowVisible(Handle))
            throw new InvalidOperationException("Expected the visible test main window");
        if (!PostMessage(Handle, Close, 0, 0))
            throw new InvalidOperationException("Cannot simulate a user closing the main window");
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

function Save-WizardImage($Dialog, $Kind, $Buttons) {
    $step = switch ($env:CAPTURE_MSI) {
        'before' { if ($Kind -eq 'RebootWarning') { 'warning' } }
        'after'  {
            if ($Kind -eq 'FilesInUse') { 'classic' }
            if (!$Kind -and 'Finish' -in $Buttons.Text) { 'finish' }
        }
        'space'  { if ($Kind -eq 'DiskSpace') { 'disk' } }
    }
    if (!$step) { return }
    $rect = $Dialog.GetBounds($step -eq 'finish')
    $width = $rect.Right - $rect.Left
    $height = $rect.Bottom - $rect.Top
    $bitmap = [Drawing.Bitmap]::new($width, $height, [Drawing.Imaging.PixelFormat]::Format24bppRgb)
    try {
        $graphics = [Drawing.Graphics]::FromImage($bitmap)
        $dc = $graphics.GetHdc()
        try {
            # Print only this installer window. The desktop may contain a running RustDesk client.
            $fullWindow = 0
            if ($step -eq 'finish') {
                $Dialog.CopyFinishPage($dc)
            } elseif (![InstallerWindow]::PrintWindow($Dialog.Handle, $dc, $fullWindow)) {
                throw 'Failed to render the MSI dialog'
            }
        } finally {
            $graphics.ReleaseHdc($dc)
            $graphics.Dispose()
        }
        $bitmap.Save("$evidence/$step.png", [Drawing.Imaging.ImageFormat]::Png)
        Write-Result "Captured the MSI $step dialog ($width x $height)"
    } finally {
        $bitmap.Dispose()
    }
}

function Test-WizardEvidence($Package) {
    if ($env:CAPTURE_MSI -eq 'before') {
        try {
            Test-Upgrade $Package
            throw 'Expected the original reboot warning on master'
        } catch {
            if ($_.Exception.Message -ne 'Visible installer dialog RebootWarning') { throw }
            $trace = Get-Content -LiteralPath "$evidence/events.txt" -Raw
            $validation = ($trace -split 'Action start [\d:.]+: InstallValidate\.')[-1]
            if ($validation -notmatch 'Note: 1: 1610\b') {
                throw 'Reboot warning did not have a matching MSI 1610 event'
            }
            Write-Result 'Confirmed the original warning and MSI message 1610'
        }
    } else {
        Test-Upgrade $Package
    }
    $image = @{ before = 'warning'; after = 'finish'; space = 'disk' }[$env:CAPTURE_MSI]
    if ($image -eq 'finish' -and !(Test-Path "$evidence/classic.png")) { throw 'Missing classic prompt before Retry' }
    if (!(Test-Path -LiteralPath "$evidence/$image.png" -PathType Leaf)) {
        throw "Missing $image screenshot"
    }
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

function Invoke-WizardStep($Dialog, $Actions) {
    $controls = $Dialog.Children()
    $labels = @($controls | Where-Object ClassName -in 'Static','Button' | ForEach-Object Text)
    $text = $labels -join ' '
    $kind = Get-DialogKind $text
    $buttons = @($controls | Where-Object { $_.ClassName -eq 'Button' -and $_.Enabled })
    if ($env:CAPTURE_MSI) { Save-WizardImage $Dialog $kind $buttons }
    if ($kind -eq 'FilesInUse') { return Invoke-ClassicPrompt $buttons $Actions }
    if ('FilesInUse Exit' -in $Actions -and $kind -eq 'Failure' -and 'Finish' -in $buttons.Text) {
        ($buttons | Where-Object Text -eq 'Finish').Press()
        return 'Finish after Exit'
    }
    if ($env:SCENARIO -eq 'low' -and ($kind -eq 'DiskSpace' -or ('DiskSpace' -in $Actions -and (!$kind -or $kind -eq 'Failure')))) {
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

function Wait-Installer($Process, $Mode, $Engine) {
    $deadline = [DateTime]::UtcNow.AddMinutes(3)
    $pollMilliseconds = 250
    $actions = @()
    $lastClass = ''
    $observeConsent = $env:SCENARIO -eq 'managed' -and $Mode -eq 'wizard'
    while (!$Process.WaitForExit($pollMilliseconds)) {
        if ([DateTime]::UtcNow -ge $deadline) { throw "Timed out awaiting $Mode installer" }
        if ($observeConsent -and [Diagnostics.Process]::GetProcessesByName('consent').Count) {
            Write-Result 'Windows started consent.exe during the upgrade. No response was supplied.'
            if ($env:VARIANT -in 'transfer-before','lock-before') { Write-LiveStatus 'At the credential prompt' }
            $observeConsent = $false
        }
        $owners = @($Process.Id) + @([Diagnostics.Process]::GetProcessesByName('msiexec') | ForEach-Object Id)
        foreach ($window in [InstallerWindow]::Find($owners)) {
            if ($window.ClassName -ne $lastClass) {
                $lastClass = $window.ClassName
                Write-Result "Visible MSI window class $lastClass"
            }
            if ($Mode -eq 'quiet') { throw 'Unexpected visible msiexec window in quiet mode' }
            $action = Invoke-WizardStep $window $actions
            if ($action) {
                Write-Result "Wizard $action"
                $actions += $action
            }
        }
    }
    Write-Result "Raw $Mode $Engine exit $($Process.ExitCode)"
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
