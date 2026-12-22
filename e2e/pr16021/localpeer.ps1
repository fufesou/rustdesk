if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REPOSITORY -ne 'fufesou/rustdesk' -or
    $env:GITHUB_REF -ne 'refs/heads/e2e/pr16021-msi-reboot' -or $env:VARIANT -notmatch '^(transfer|lock)-(before|fixed)$') {
    throw 'Requires a disposable local peer test'
}

Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Threading.Tasks;

public static class LocalSession {
    public const int HostPort = 21118, FilePort = 21119;
    const int SessionInfoEx = 25, Locked = 0, Unlocked = 1;
    const int BlockSize = 32768, DelayMilliseconds = 20;

    // WTSINFOEXW contains an 8-byte-aligned level 1 union on both runner architectures.
    [StructLayout(LayoutKind.Explicit)]
    struct SessionHeader {
        [FieldOffset(0)] public int Level;
        [FieldOffset(8)] public int Session;
        [FieldOffset(16)] public int Flags;
    }

    [DllImport("wtsapi32.dll", SetLastError = true)]
    static extern bool WTSQuerySessionInformationW(IntPtr server, int session, int kind,
        out IntPtr buffer, out int bytes);
    [DllImport("wtsapi32.dll")] static extern void WTSFreeMemory(IntPtr memory);

    public static bool IsLocked() {
        int current = Process.GetCurrentProcess().SessionId;
        if (!WTSQuerySessionInformationW(IntPtr.Zero, current, SessionInfoEx, out var data, out var bytes))
            throw new Win32Exception();
        try {
            if (!Environment.Is64BitProcess || bytes < Marshal.SizeOf<SessionHeader>())
                throw new InvalidOperationException("Unexpected WTS response");
            var info = Marshal.PtrToStructure<SessionHeader>(data);
            if (info.Level != 1 || info.Session != current || (info.Flags != Locked && info.Flags != Unlocked))
                throw new InvalidOperationException("Unknown WTS session state");
            return info.Flags == Locked;
        } finally {
            WTSFreeMemory(data);
        }
    }

    // Keep a real upload in progress through validation. Both ends are fixed to IPv4 loopback.
    // The one-shot pipe transports bytes unchanged and records no content.
    public static async Task PaceUpload() {
        using var listener = new TcpListener(IPAddress.Loopback, FilePort);
        listener.Start(1);
        using var sender = await listener.AcceptTcpClientAsync().ConfigureAwait(false);
        listener.Stop();
        using var receiver = new TcpClient();
        await receiver.ConnectAsync(IPAddress.Loopback, HostPort).ConfigureAwait(false);
        var upload = CopySlowly(sender.GetStream(), receiver.GetStream());
        var replies = receiver.GetStream().CopyToAsync(sender.GetStream());
        var finished = await Task.WhenAny(upload, replies).ConfigureAwait(false);
        await finished.ConfigureAwait(false);
    }

    static async Task CopySlowly(Stream input, Stream output) {
        var block = new byte[BlockSize];
        int count;
        while ((count = await input.ReadAsync(block, 0, block.Length).ConfigureAwait(false)) > 0) {
            await output.WriteAsync(block, 0, count).ConfigureAwait(false);
            await Task.Delay(DelayMilliseconds).ConfigureAwait(false);
        }
    }
}
'@
