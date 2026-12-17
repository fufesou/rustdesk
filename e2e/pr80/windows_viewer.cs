using System;
using System.ComponentModel;
using System.Drawing;
using System.Runtime.InteropServices;

// Observe the cursor installed by the viewer, from a separate desktop process.
class WindowsViewer
{
    const uint Showing = 1;
    const uint Move = 1, LeftDown = 2, LeftUp = 4, Absolute = 0x8000;
    const int ScreenWidth = 0, ScreenHeight = 1;
    const int AxisRange = 65536;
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
    [DllImport("user32.dll")]
    static extern void mouse_event(uint flags, uint x, uint y, uint data, UIntPtr extra);
    [DllImport("user32.dll", SetLastError = true)]
    static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")]
    static extern uint GetDpiForSystem();
    [DllImport("user32.dll")]
    static extern int GetSystemMetrics(int index);

    static uint PixelCenter(string coordinate, int axis)
    {
        return (uint)((int.Parse(coordinate) + 0.5) * AxisRange / GetSystemMetrics(axis));
    }

    static void ReadCursor()
    {
        var cursor = new CursorInfo { Size = Marshal.SizeOf(typeof(CursorInfo)) };
        if (!GetCursorInfo(ref cursor)) throw new Win32Exception();
        if (cursor.Handle == IntPtr.Zero)
        {
            Console.WriteLine("hidden null {0} {1}", cursor.Position.X, cursor.Position.Y);
            return;
        }
        if ((cursor.Flags & Showing) == 0) Console.Write("hidden ");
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
                mouse_event(Move | Absolute, PixelCenter(args[1], ScreenWidth),
                    PixelCenter(args[2], ScreenHeight), 0, UIntPtr.Zero);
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
