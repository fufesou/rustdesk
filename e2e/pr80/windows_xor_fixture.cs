using System;
using System.ComponentModel;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;

internal static class XorFixture
{
    private const int CursorSide = 32;
    private const int BitsPerByte = 8;
    private const int MarkerRadius = 25;
    private const int PointerClearance = 16;
    private static readonly Point Hotspot = new Point(17, 9);
    private static readonly Point Target = new Point(140, 110);
    private static readonly Color MarkerColor = Color.FromArgb(29, 216, 229);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern IntPtr CreateCursor(IntPtr instance, int hotX, int hotY,
                                              int width, int height, byte[] andMask, byte[] xorMask);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool DestroyCursor(IntPtr cursor);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool SetProcessDPIAware();

    [DllImport("user32.dll", SetLastError = true)]
    private static extern IntPtr LoadCursorW(IntPtr instance, IntPtr name);

    private static void CycleSystemCursors(Form window, string directory)
    {
        const int arrow = 32512, text = 32513, hand = 32649, resize = 32644;
        int[] resources = { arrow, text, hand, resize, arrow };
        int next = 0;
        window.MouseUp += (sender, args) => {
            if (args.Button != MouseButtons.Left || next == resources.Length)
                return;
            var handle = LoadCursorW(IntPtr.Zero, new IntPtr(resources[next++]));
            if (handle == IntPtr.Zero)
                throw new Win32Exception(Marshal.GetLastWin32Error());
            var cursor = new Cursor(handle);
            File.AppendAllText(Path.Combine(directory, "system.txt"),
                string.Format("{0},{1},{2},{3}\n", cursor.Size.Width, cursor.Size.Height,
                              cursor.HotSpot.X, cursor.HotSpot.Y));
            window.Cursor = cursor;
        };
    }

    private static IntPtr MakeCursor()
    {
        const int stride = CursorSide / BitsPerByte;
        var andMask = new byte[CursorSide * stride];
        var xorMask = new byte[andMask.Length];
        for (int index = 0; index < andMask.Length; ++index)
            andMask[index] = byte.MaxValue;
        foreach (Point point in new[] { new Point(1, 2), Hotspot, new Point(28, 21) })
            xorMask[point.Y * stride + point.X / BitsPerByte] |= (byte)(0x80 >> (point.X % BitsPerByte));
        var cursor = CreateCursor(IntPtr.Zero, Hotspot.X, Hotspot.Y, CursorSide, CursorSide, andMask, xorMask);
        if (cursor == IntPtr.Zero)
            throw new Win32Exception(Marshal.GetLastWin32Error());
        return cursor;
    }

    private static void RecordClick(string path, string name, Point point)
    {
        File.AppendAllText(path, string.Format("{0},{1},{2}\n", name, point.X, point.Y));
    }

    private static void ShowFixture(string directory, Cursor cursor)
    {
        using (var window = new Form())
        using (var brush = new SolidBrush(MarkerColor))
        {
            window.Text = "PR 80 XOR click target";
            window.StartPosition = FormStartPosition.Manual;
            window.Location = new Point(32, 64);
            window.ClientSize = new Size(320, 250);
            window.BackColor = Color.FromArgb(42, 48, 62);
            window.TopMost = true;
            window.Cursor = cursor;
            window.Paint += (sender, args) => args.Graphics.FillRectangle(brush,
                Target.X - MarkerRadius, Target.Y - MarkerRadius, 2 * MarkerRadius + 1, 2 * MarkerRadius + 1);
            string clicks = Path.Combine(directory, "clicks.txt");
            window.MouseDown += (sender, args) => {
                if (args.Button == MouseButtons.Left)
                    RecordClick(clicks, "press", window.PointToScreen(args.Location));
            };
            window.MouseUp += (sender, args) => {
                if (args.Button == MouseButtons.Left)
                    RecordClick(clicks, "release", window.PointToScreen(args.Location));
            };
            if (Environment.GetEnvironmentVariable("PR80_WINDOWS_SCENARIO") == "system")
                CycleSystemCursors(window, directory);
            window.Shown += (sender, args) => {
                Cursor.Position = window.PointToScreen(new Point(-PointerClearance, 0));
                window.Update();
                Point target = window.PointToScreen(Target);
                string pending = Path.Combine(directory, "target.tmp");
                File.WriteAllText(pending, string.Format("{0},{1}", target.X, target.Y));
                File.Move(pending, Path.Combine(directory, "target.txt"));
            };
            Application.Run(window);
        }
    }

    [STAThread]
    private static void Main(string[] args)
    {
        if (!SetProcessDPIAware())
            throw new Win32Exception(Marshal.GetLastWin32Error());
        IntPtr handle = MakeCursor();
        try
        {
            using (var cursor = new Cursor(handle))
                ShowFixture(args[0], cursor);
        }
        finally
        {
            if (!DestroyCursor(handle))
                throw new Win32Exception(Marshal.GetLastWin32Error());
        }
    }
}
