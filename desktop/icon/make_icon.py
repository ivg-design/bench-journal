"""Bench Journal app icon (1024 px macOS squircle): a lens magnifying a waveform.

The trace runs across the tile; inside the lens it is drawn larger (magnified), with a faint scope
graticule behind it. Dark slate tile, amber trace (the app's one accent), cool glass highlights.
Rendered at 4x and downsampled. Usage: make_icon.py OUT.png
"""
import math
import sys

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

S = 4096                      # supersampled canvas
OUT = 1024
C = S / 2


def squircle_mask(size, inset, n=5.0):
    """macOS-like superellipse |x|^n + |y|^n <= 1, inside an inset square (Apple grid: 824/1024 body)."""
    y, x = np.mgrid[0:size, 0:size].astype(np.float32)
    r = size / 2 - inset
    u, v = np.abs((x - size / 2) / r), np.abs((y - size / 2) / r)
    m = (u ** n + v ** n) <= 1.0
    return Image.fromarray((m * 255).astype(np.uint8))


def lin_gradient(size, top, bottom):
    t = np.linspace(0, 1, size, dtype=np.float32)[:, None, None]
    a, b = np.array(top, np.float32), np.array(bottom, np.float32)
    arr = (a + (b - a) * t) * np.ones((1, size, 1), np.float32)
    return Image.fromarray(arr.clip(0, 255).astype(np.uint8), "RGB")


def radial(size, cx, cy, r, inner, outer, power=1.6):
    y, x = np.mgrid[0:size, 0:size].astype(np.float32)
    d = np.clip(np.hypot(x - cx, y - cy) / r, 0, 1) ** power
    a, b = np.array(inner, np.float32), np.array(outer, np.float32)
    arr = a + (b - a) * d[..., None]
    return Image.fromarray(arr.clip(0, 255).astype(np.uint8), "RGBA" if len(inner) == 4 else "RGB")


def wave_points(x0, x1, y0, amp, cycles, phase, n=160, env=None):
    pts = []
    for k in range(n + 1):
        t = k / n
        x = x0 + (x1 - x0) * t
        a = amp * (env(x) if env else 1)
        pts.append((x, y0 - a * math.sin(2 * math.pi * cycles * t + phase)))
    return pts


def glow_line(base, pts, color, width, glow, glow_alpha=0.55):
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    rr = width * 1.6
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        n = max(1, int(math.hypot(bx - ax, by - ay) / (rr * 0.5)))
        for j in range(n):
            x, y = ax + (bx - ax) * j / n, ay + (by - ay) * j / n
            d.ellipse([x - rr, y - rr, x + rr, y + rr], fill=color + (255,))
    layer = layer.filter(ImageFilter.GaussianBlur(glow))
    a = layer.getchannel("A").point(lambda v: int(v * glow_alpha))
    layer.putalpha(a)
    base.alpha_composite(layer)
    d2 = ImageDraw.Draw(base)
    r = width / 2
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        n = max(1, int(math.hypot(bx - ax, by - ay) / (r * 0.35)))
        for j in range(n):
            x, y = ax + (bx - ax) * j / n, ay + (by - ay) * j / n
            d2.ellipse([x - r, y - r, x + r, y + r], fill=color + (255,))


def main(out):
    inset = S * (100 / 1024)
    mask = squircle_mask(S, inset)
    # ---- tile: slate gradient + soft top glow + bottom warmth
    tile = lin_gradient(S, (30, 38, 49), (11, 14, 19)).convert("RGBA")
    tile.alpha_composite(radial(S, S * 0.28, S * 0.12, S * 0.75, (70, 96, 128, 70), (0, 0, 0, 0)))
    tile.alpha_composite(radial(S, S * 0.85, S * 1.02, S * 0.6, (150, 96, 30, 55), (0, 0, 0, 0)))
    # fine bench grid on the tile
    g = Image.new("RGBA", (S, S), (0, 0, 0, 0)); gd = ImageDraw.Draw(g)
    step = S / 16
    for k in range(1, 16):
        gd.line([(k * step, 0), (k * step, S)], fill=(150, 170, 195, 14), width=6)
        gd.line([(0, k * step), (S, k * step)], fill=(150, 170, 195, 14), width=6)
    tile.alpha_composite(g)

    # ---- lens geometry
    lx, ly, R = S * 0.565, S * 0.47, S * 0.255
    trace_y = S * 0.53
    amber, amber_hi = (236, 168, 62), (255, 214, 140)

    # outer trace (unmagnified), fading toward the tile edges, hidden under the lens
    x0, x1 = S * 0.16, S * 0.86
    outer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    glow_line(outer, wave_points(x0, x1, trace_y, S * 0.045, 3.0, 0.6), amber, S * 0.016, S * 0.012)
    fade = np.ones((S, S), np.float32)
    xs = np.arange(S, dtype=np.float32)
    edge = np.clip((xs - x0) / (S * 0.09), 0, 1) * np.clip((x1 - xs) / (S * 0.09), 0, 1)
    fade *= edge[None, :]
    yy, xx = np.mgrid[0:S, 0:S].astype(np.float32)
    fade *= (np.hypot(xx - lx, yy - ly) > R * 1.02)
    oa = np.array(outer.getchannel("A"), np.float32) * fade
    outer.putalpha(Image.fromarray(oa.astype(np.uint8)))
    tile.alpha_composite(outer)

    # ---- probe: a slim instrument probe entering from the bottom-left toward the trace
    pr = Image.new("RGBA", (S, S), (0, 0, 0, 0)); pd = ImageDraw.Draw(pr)
    tip = (S * 0.305, S * 0.585)
    ang = math.radians(-128)
    def along(d, off=0):
        return (tip[0] + math.cos(ang) * -d + math.sin(ang) * off, tip[1] + math.sin(ang) * -d - math.cos(ang) * off)
    body = [along(S * 0.07, -S * 0.022), along(S * 0.07, S * 0.022), along(S * 0.40, S * 0.03), along(S * 0.40, -S * 0.03)]
    pd.polygon(body, fill=(42, 49, 60, 255))
    pd.line([along(S * 0.07, -S * 0.022), along(S * 0.40, -S * 0.03)], fill=(96, 108, 124, 255), width=int(S * 0.006))
    pd.polygon([tip, along(S * 0.075, -S * 0.012), along(S * 0.075, S * 0.012)], fill=(210, 214, 220, 255))
    ring = [along(S * 0.13, -S * 0.026), along(S * 0.13, S * 0.026), along(S * 0.155, S * 0.027), along(S * 0.155, -S * 0.027)]
    pd.polygon(ring, fill=amber + (255,))
    shadow = pr.copy().filter(ImageFilter.GaussianBlur(S * 0.012))
    sa = shadow.getchannel("A").point(lambda v: int(v * 0.6)); shadow = Image.new("RGBA", (S, S), (0, 0, 0, 255)); shadow.putalpha(sa)
    tile.alpha_composite(ImageChops.offset(shadow, int(S * 0.012), int(S * 0.02)))
    tile.alpha_composite(pr)
    # contact glint at the tip
    tile.alpha_composite(radial(S, tip[0], tip[1], S * 0.05, (255, 225, 170, 150), (0, 0, 0, 0), 1.2))

    # ---- lens shadow, barrel ring, glass
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0)); ImageDraw.Draw(sh).ellipse([lx - R * 1.16, ly - R * 1.16 + S * 0.035, lx + R * 1.16, ly + R * 1.16 + S * 0.035], fill=(0, 0, 0, 170))
    tile.alpha_composite(sh.filter(ImageFilter.GaussianBlur(S * 0.03)))
    barrel = radial(S, lx - R * 0.5, ly - R * 0.6, R * 2.4, (196, 204, 214, 255), (58, 66, 78, 255), 1.0)
    bm = Image.new("L", (S, S), 0); ImageDraw.Draw(bm).ellipse([lx - R * 1.16, ly - R * 1.16, lx + R * 1.16, ly + R * 1.16], fill=255)
    tile.paste(barrel, (0, 0), bm)
    ImageDraw.Draw(tile).ellipse([lx - R * 1.055, ly - R * 1.055, lx + R * 1.055, ly + R * 1.055], fill=(18, 22, 28, 255))
    # glass: deep blue-black with a graticule and the magnified trace
    glass = radial(S, lx - R * 0.25, ly - R * 0.35, R * 1.3, (24, 44, 58, 255), (6, 10, 14, 255), 1.3)
    gm = Image.new("L", (S, S), 0); ImageDraw.Draw(gm).ellipse([lx - R, ly - R, lx + R, ly + R], fill=255)
    inner = Image.new("RGBA", (S, S), (0, 0, 0, 0)); inner.paste(glass, (0, 0))
    grat = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grat)
    div = R / 2.5
    for k in range(-3, 4):
        gd.line([(lx + k * div, ly - R), (lx + k * div, ly + R)], fill=(110, 170, 190, 22 if k else 44), width=int(S * 0.0035))
        gd.line([(lx - R, ly + k * div), (lx + R, ly + k * div)], fill=(110, 170, 190, 22 if k else 44), width=int(S * 0.0035))
    inner.alpha_composite(grat)
    # magnified trace: same wave, 2.2x larger about the lens centre
    mag = 2.2
    lam = (x1 - x0) / 3.0                       # outer wavelength
    span = R * 2.2
    big = wave_points(lx - span / 2, lx + span / 2, ly + (trace_y - ly) * mag, S * 0.045 * mag, span / (lam * mag), 0.6 + 2 * math.pi * ((lx - span / (2 * mag)) - x0) / lam)
    glow_line(inner, big, amber_hi, S * 0.02, S * 0.018, 0.7)
    tile.paste(inner, (0, 0), gm)
    # glass highlights: crescent top-left + small glint
    hl = Image.new("RGBA", (S, S), (0, 0, 0, 0)); hd = ImageDraw.Draw(hl)
    hd.ellipse([lx - R * 0.92, ly - R * 0.92, lx + R * 0.92, ly + R * 0.92], outline=(210, 235, 255, 70), width=int(S * 0.012))
    cres = Image.new("L", (S, S), 0); cd = ImageDraw.Draw(cres)
    cd.ellipse([lx - R * 0.9, ly - R * 0.9, lx + R * 0.9, ly + R * 0.9], fill=255)
    cd.ellipse([lx - R * 0.78, ly - R * 0.7, lx + R * 1.0, ly + R * 1.08], fill=0)
    hl.paste(Image.new("RGBA", (S, S), (220, 240, 255, 60)), (0, 0), cres)
    hd.ellipse([lx - R * 0.55, ly - R * 0.62, lx - R * 0.38, ly - R * 0.45], fill=(255, 255, 255, 120))
    hl = hl.filter(ImageFilter.GaussianBlur(S * 0.004))
    tile.alpha_composite(hl)
    # barrel knurl ticks
    kd = ImageDraw.Draw(tile)
    for k in range(48):
        a = 2 * math.pi * k / 48
        r0, r1 = R * 1.075, R * 1.15
        kd.line([(lx + r0 * math.cos(a), ly + r0 * math.sin(a)), (lx + r1 * math.cos(a), ly + r1 * math.sin(a))], fill=(40, 46, 56, 160), width=int(S * 0.004))

    # ---- tile edge: inner stroke + mask
    edge_l = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    em = squircle_mask(S, inset + S * 0.004)
    rim = ImageChops.subtract(mask, em)
    edge_l.paste(Image.new("RGBA", (S, S), (255, 255, 255, 46)), (0, 0), rim)
    tile.alpha_composite(edge_l)
    final = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    final.paste(tile, (0, 0), mask)
    # soft drop shadow under the tile (inside the 1024 canvas, as macOS icons do)
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    shadow.paste(Image.new("RGBA", (S, S), (0, 0, 0, 120)), (0, int(S * 0.012)), mask)
    shadow = shadow.filter(ImageFilter.GaussianBlur(S * 0.018))
    shadow.alpha_composite(final)
    shadow.resize((OUT, OUT), Image.LANCZOS).save(out)
    print(out)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "icon-1024.png")
