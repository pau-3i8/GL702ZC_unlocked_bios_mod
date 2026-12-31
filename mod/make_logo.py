#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Turns any picture or animation (GIF, JPEG, PNG, even a video) into a GIF AMITSE's decoder can show, using ffmpeg
and logo/settings.py.

Usage: python3 -I make_logo.py IN OUT.gif

The output has one global palette, full-size frames at (0,0), no interlace and no transparency. Transparency is
forbidden: AMITSE keeps the transparent index in a dword that the tab unlock overruns (unlock_menus.py).
Transparent input pixels become black. A still picture becomes a one-frame GIF.
ffmpeg does the conversion; this script only adds the checks AMITSE needs.
"""
import glob
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logo"))
import settings as S  # noqa: E402

PALETTE_PIXELS = 4_000_000


def check_gif(g):
    """Asserts the layout AMITSE is known to handle and returns (width, height, frames)."""
    assert g[:6] in (b"GIF87a", b"GIF89a"), "not a GIF"
    w, h, flags = int.from_bytes(g[6:8], "little"), int.from_bytes(g[8:10], "little"), g[10]
    assert flags & 0x80, "no global palette"
    p, frames = 13 + 3 * (2 << (flags & 7)), 0
    while True:
        b = g[p]
        if b == 0x3B:
            break
        if b == 0x21:
            if g[p + 1] == 0xF9:
                assert not g[p + 3] & 1, f"frame {frames}: transparency flag set"
            p += 2
        elif b == 0x2C:
            x, y, fw, fh = (int.from_bytes(g[p + k:p + k + 2], "little") for k in (1, 3, 5, 7))
            assert (x, y, fw, fh) == (0, 0, w, h), f"frame {frames} is a sub-rectangle {(x, y, fw, fh)}"
            assert not g[p + 9] & 0xC0, f"frame {frames}: local palette or interlace"
            p += 11  # descriptor and LZW minimum code size
            frames += 1
        else:
            raise AssertionError(f"unexpected block {b:#x} at {p:#x}")
        while g[p]:  # data sub-blocks
            p += g[p] + 1
        p += 1
    return w, h, frames


def drop_local_palettes(g):
    """ffmpeg 6.1 gives frame 0 a local copy of the start of the global palette; removes such copies."""
    g = bytearray(g)
    glob = bytes(g[13:13 + 3 * (2 << (g[10] & 7))])
    p = 13 + len(glob)
    while g[p] != 0x3B:
        if g[p] == 0x2C:
            f = g[p + 9]
            if f & 0x80:
                n = 3 * (2 << (f & 7))
                # Entries past the distinct colours are padding (sorted last, never indexed): compare the real ones.
                d = 3 * len({glob[i:i + 3] for i in range(0, len(glob), 3)})
                assert bytes(g[p + 10:p + 10 + min(n, d)]) == glob[:min(n, d)], "local palette differs from the global one"
                del g[p + 10:p + 10 + n]
                g[p + 9] = f & ~0x87
            p += 11
        else:
            p += 2
        while g[p]:
            p += g[p] + 1
        p += 1
    return bytes(g)


def palette(frames, colors):
    """One palette for all frames, from Pillow's max-coverage quantizer refined by k-means.

    ffmpeg's palettegen averages colour boxes, and at 16 colours it can drop white and grey from a colourful picture
    (white turned cyan in a test); this one keeps them, with about a quarter of the colour error on that picture."""
    try:
        from PIL import Image
    except ImportError:
        sys.exit("a custom logo needs Pillow: your distribution's python3-pil, or pip install pillow in a virtual "
                 "environment (python3 -I ignores pip install --user)")
    # At most about 4 million pixels go into the quantizer (evenly spaced frames), so long or big inputs stay fast.
    w, h = Image.open(frames[0]).size
    step = max(1, -(-len(frames) * w * h // PALETTE_PIXELS))
    imgs = [Image.open(f).convert("RGB") for f in frames[::step]]
    if w * h > PALETTE_PIXELS:
        for im in imgs:
            im.thumbnail((2000, PALETTE_PIXELS // 2000))
    sheet = Image.new("RGB", (imgs[0].width, imgs[0].height * len(imgs)))
    for i, im in enumerate(imgs):
        sheet.paste(im, (0, i * im.height))
    # The Quantize and Dither enums came with Pillow 9.1; older ones (Ubuntu 22.04's 9.0) only have the constants.
    q = sheet.quantize(colors=colors, method=getattr(Image, "Quantize", Image).MAXCOVERAGE, kmeans=3,
                       dither=getattr(Image, "Dither", Image).NONE)
    pal = q.getpalette()[:3 * colors]
    cells = sorted({tuple(pal[i:i + 3]) for i in range(0, len(pal), 3)})
    img = Image.new("RGB", (16, 16))
    # paletteuse wants a 16x16 picture and sorts it; padding with the highest colour keeps the real ones first, as
    # palettegen does, so ffmpeg's local copy for frame 0 equals the start of the global palette.
    img.putdata(cells + [cells[-1]] * (256 - len(cells)))
    return img


def make(src, out):
    bw, bh = S.BOX
    still = os.path.splitext(src)[1].lower() in (".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff")
    # fps= drops a lone picture (it has no next timestamp), so a still picture skips it.
    chain = ("" if still else f"fps={S.FPS},") + f"scale={bw}:{bh}:force_original_aspect_ratio=decrease:flags=lanczos,"
    chain += "format=rgba,premultiply=inplace=1,format=rgb24"  # transparent pixels to black
    with tempfile.TemporaryDirectory() as tmp:
        if S.TEXT:
            # Through a file, so quotes, colons and % in the text need no filter escaping.
            open(f"{tmp}/text.txt", "w").write(S.TEXT)
            chain += (f",pad={bw}:ih+{2 * S.TEXT_SIZE}:(ow-iw)/2:0:black,drawtext=fontfile='{S.FONT}'"
                      f":textfile='{tmp}/text.txt':expansion=none:fontsize={S.TEXT_SIZE}:fontcolor={S.TEXT_COLOR}"
                      f":x=(w-tw)/2:y=h-{S.TEXT_SIZE * 3 // 2}")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vf", chain, f"{tmp}/f%05d.png"], check=True)
        frames = sorted(glob.glob(f"{tmp}/f*.png"))
        if not frames and not still:  # a one-frame GIF is a lone picture too: again without fps=
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vf", chain.split(",", 1)[1], "-frames:v", "1",
                            f"{tmp}/f%05d.png"], check=True)
            frames = sorted(glob.glob(f"{tmp}/f*.png"))
        assert frames, "ffmpeg gave no frames"
        palette(frames, S.COLORS).save(f"{tmp}/palette.png")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", str(S.FPS), "-i", f"{tmp}/f%05d.png",
                        "-i", f"{tmp}/palette.png", "-filter_complex", f"[0][1]paletteuse=dither={S.DITHER}:new=0",
                        "-gifflags", "-offsetting-transdiff", "-loop", "0", out], check=True)
    g = drop_local_palettes(open(out, "rb").read())
    open(out, "wb").write(g)
    return check_gif(g)

if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    w, h, n = make(*sys.argv[1:])
    print(f"{sys.argv[2]}: {w}x{h}, {n} frames, {os.path.getsize(sys.argv[2])} bytes")
