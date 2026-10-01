// Build tool (run by infra\tools\New-OrbitSetupExe.ps1, never shipped): draws the Orbit mark (the dashboard's
// logo: a rounded square with a planet and its orbit ring) and writes Windows .ico files with 32-bit images.
//   IconMaker.exe <out-dir>   ->  orbit.ico (blue, connected) and orbit-off.ico (grey, not connected)
using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;
using System.Runtime.InteropServices;

namespace Orbit.Build
{
    public static class IconMaker
    {
        static readonly int[] Sizes = { 16, 20, 24, 32, 40, 48, 64 };

        public static int Main(string[] args)
        {
            if (args.Length != 1) { Console.Error.WriteLine("usage: IconMaker.exe <out-dir>"); return 2; }
            Directory.CreateDirectory(args[0]);
            Write(Path.Combine(args[0], "orbit.ico"), Color.FromArgb(0x25, 0x63, 0xEB));
            Write(Path.Combine(args[0], "orbit-off.ico"), Color.FromArgb(0x7C, 0x8B, 0xA0));
            return 0;
        }

        static Bitmap Draw(int size, Color fill)
        {
            var bmp = new Bitmap(size, size, PixelFormat.Format32bppArgb);
            using (Graphics g = Graphics.FromImage(bmp))
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.PixelOffsetMode = PixelOffsetMode.HighQuality;
                g.Clear(Color.Transparent);
                float k = size / 32f;
                // Tiny sizes: a slightly bigger planet and a thicker ring stay readable near the clock.
                float ring = size <= 20 ? 2.4f : 1.8f;
                float planet = size <= 20 ? 5.8f : 5f;
                using (var path = new GraphicsPath())
                {
                    float rad = 7 * k * 2;
                    float w = size - 0.01f;
                    path.AddArc(0, 0, rad, rad, 180, 90);
                    path.AddArc(w - rad, 0, rad, rad, 270, 90);
                    path.AddArc(w - rad, w - rad, rad, rad, 0, 90);
                    path.AddArc(0, w - rad, rad, rad, 90, 90);
                    path.CloseFigure();
                    using (var b = new SolidBrush(fill)) g.FillPath(b, path);
                }
                float c = 16 * k;
                using (var white = new SolidBrush(Color.White)) g.FillEllipse(white, c - planet * k, c - planet * k, 2 * planet * k, 2 * planet * k);
                g.TranslateTransform(c, c);
                g.RotateTransform(-30);
                using (var p = new Pen(Color.White, ring * k)) g.DrawEllipse(p, -11 * k, -5.5f * k, 22 * k, 11 * k);
            }
            return bmp;
        }

        // ICO with BITMAPINFOHEADER images (32 bpp BGRA, bottom-up, plus the 1 bpp AND mask), which every
        // Windows version and System.Drawing.Icon read.
        static void Write(string path, Color fill)
        {
            var images = new byte[Sizes.Length][];
            for (int i = 0; i < Sizes.Length; i++)
            {
                int s = Sizes[i];
                using (Bitmap bmp = Draw(s, fill))
                {
                    var data = bmp.LockBits(new Rectangle(0, 0, s, s), ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
                    var px = new byte[s * s * 4];
                    for (int y = 0; y < s; y++) Marshal.Copy(data.Scan0 + y * data.Stride, px, y * s * 4, s * 4);
                    bmp.UnlockBits(data);
                    int maskStride = ((s + 31) / 32) * 4;
                    using (var ms = new MemoryStream())
                    using (var w = new BinaryWriter(ms))
                    {
                        w.Write(40); w.Write(s); w.Write(s * 2); w.Write((short)1); w.Write((short)32);
                        w.Write(0); w.Write(s * s * 4 + maskStride * s); w.Write(0); w.Write(0); w.Write(0); w.Write(0);
                        for (int y = s - 1; y >= 0; y--) w.Write(px, y * s * 4, s * 4);
                        for (int y = s - 1; y >= 0; y--)
                        {
                            var row = new byte[maskStride];
                            for (int x = 0; x < s; x++) if (px[(y * s + x) * 4 + 3] == 0) row[x / 8] |= (byte)(0x80 >> (x % 8));
                            w.Write(row);
                        }
                        w.Flush();
                        images[i] = ms.ToArray();
                    }
                }
            }
            using (var fs = new FileStream(path, FileMode.Create))
            using (var w = new BinaryWriter(fs))
            {
                w.Write((short)0); w.Write((short)1); w.Write((short)Sizes.Length);
                int offset = 6 + 16 * Sizes.Length;
                for (int i = 0; i < Sizes.Length; i++)
                {
                    int s = Sizes[i];
                    w.Write((byte)(s >= 256 ? 0 : s)); w.Write((byte)(s >= 256 ? 0 : s));
                    w.Write((byte)0); w.Write((byte)0);
                    w.Write((short)1); w.Write((short)32);
                    w.Write(images[i].Length); w.Write(offset);
                    offset += images[i].Length;
                }
                foreach (byte[] img in images) w.Write(img);
            }
        }
    }
}
