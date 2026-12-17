using System;
using System.ComponentModel;
using System.Drawing;
using System.Runtime.InteropServices;

// Observe the cursor installed by the viewer, from a separate desktop process.
class WindowsViewer
{
    const uint Showing = 1;
    const uint LeftDown = 2, LeftUp = 4;
    const int ScreenWidth = 0;
    const int BaseDpi = 96;
    static readonly IntPtr PerMonitorV2 = new IntPtr(-4);

    [StructLayout(LayoutKind.Sequential)]
    struct CursorInfo
    {
        public int Size;
        public uint Flags;
        public IntPtr Handle;
        public Point Position;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct IconInfo
    {
        public int IsIcon;
        public uint X, Y;
        public IntPtr Mask, Color;
    }

    [DllImport("user32.dll", SetLastError = true)]
    static extern bool GetCursorInfo(ref CursorInfo info);
    [DllImport("user32.dll", SetLastError = true)]
    static extern bool GetIconInfo(IntPtr handle, out IconInfo icon);
    [DllImport("gdi32.dll")]
    static extern bool DeleteObject(IntPtr bitmap);
    [DllImport("user32.dll", SetLastError = true)]
    static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")]
    static extern void mouse_event(uint flags, uint x, uint y, uint data, UIntPtr extra);
    [DllImport("user32.dll", SetLastError = true)]
    static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")]
    static extern uint GetDpiForSystem();
    [DllImport("user32.dll")]
    static extern int GetSystemMetrics(int index);

    static void ReadCursor()
    {
        var cursor = new CursorInfo { Size = Marshal.SizeOf(typeof(CursorInfo)) };
        if (!GetCursorInfo(ref cursor)) throw new Win32Exception();
        if ((cursor.Flags & Showing) == 0)
        {
            Console.WriteLine("hidden {0} {1}", cursor.Position.X, cursor.Position.Y);
            return;
        }
        IconInfo icon;
        if (!GetIconInfo(cursor.Handle, out icon)) throw new Win32Exception();
        try
        {
            if (icon.Color == IntPtr.Zero)
            {
                Console.WriteLine("monochrome {0} {1}", cursor.Position.X, cursor.Position.Y);
                return;
            }
            using (var image = Image.FromHbitmap(icon.Color))
            {
                var color = image.GetPixel(image.Width / 2, image.Height / 2);
                Console.WriteLine("{0} {1} {2} {3} {4} {5} {6}", image.Width, image.Height,
                    icon.X, icon.Y, color.R, color.G, color.B);
            }
        }
        finally
        {
            if (icon.Color != IntPtr.Zero) DeleteObject(icon.Color);
            DeleteObject(icon.Mask);
        }
    }

    static void Main(string[] args)
    {
        if (!SetProcessDpiAwarenessContext(PerMonitorV2)) throw new Win32Exception();
        switch (args[0])
        {
            case "display":
                Console.WriteLine("{0} {1}", GetSystemMetrics(ScreenWidth), GetDpiForSystem() / (double)BaseDpi);
                break;
            case "cursor":
                ReadCursor();
                break;
            case "move":
                if (!SetCursorPos(int.Parse(args[1]), int.Parse(args[2]))) throw new Win32Exception();
                break;
            case "click":
                mouse_event(LeftDown, 0, 0, 0, UIntPtr.Zero);
                mouse_event(LeftUp, 0, 0, 0, UIntPtr.Zero);
                break;
            default:
                throw new ArgumentException("Unknown desktop operation");
        }
    }
}
