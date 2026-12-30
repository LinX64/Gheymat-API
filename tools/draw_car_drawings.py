import math, sys
from PIL import Image, ImageDraw, ImageFilter

S = 4
W, H = 640 * S, 480 * S
PPM = 114

CARS = {
 "sedan": dict(L=4.62, r=.325, axles=(.98, 3.70), floor=.24,
  body="M .14 .33 C .03 .38 0 .52 .03 .70 C .05 .86 .03 .97 .12 1.02 C .32 1.08 .52 1.09 .74 1.10 C 1.06 1.28 1.38 1.46 2.02 1.47 C 2.62 1.47 2.82 1.43 2.98 1.36 C 3.20 1.24 3.38 1.13 3.56 1.03 C 3.98 .98 4.34 .91 4.50 .81 C 4.60 .73 4.63 .60 4.61 .46 C 4.60 .32 4.52 .25 4.38 .24 L .42 .24 C .28 .25 .20 .29 .14 .33",
  glass="M 1.06 1.09 C 1.34 1.27 1.60 1.395 2.10 1.40 C 2.60 1.395 2.80 1.37 2.93 1.31 C 3.10 1.22 3.25 1.13 3.38 1.05 C 2.60 1.05 1.80 1.07 1.06 1.09",
  pillars=[(2.30, 2.34)], quarter=1.50, doors=[1.38, 2.34, 3.36], tail=(.035, .80, .34, .98), head=(4.20, .70, 4.57, .83), belt=1.05, clad=0),
 "hatchback": dict(L=4.08, r=.315, axles=(.74, 3.24), floor=.23,
  body="M .14 .32 C .04 .36 .02 .50 .03 .66 C .03 .86 .05 1.00 .12 1.08 C .22 1.22 .30 1.34 .40 1.40 C .62 1.49 1.20 1.51 1.75 1.50 C 2.15 1.49 2.32 1.45 2.48 1.38 C 2.70 1.26 2.90 1.13 3.06 1.03 C 3.48 .98 3.80 .90 3.95 .80 C 4.06 .72 4.09 .58 4.07 .44 C 4.06 .31 3.98 .24 3.84 .23 L .40 .23 C .28 .24 .20 .28 .14 .32",
  glass="M .46 1.09 C .50 1.22 .56 1.33 .68 1.38 C .95 1.44 1.40 1.435 1.75 1.43 C 2.10 1.42 2.28 1.39 2.43 1.32 C 2.60 1.23 2.76 1.13 2.89 1.045 C 2.10 1.05 1.20 1.06 .46 1.09",
  pillars=[(1.66, 1.75)], quarter=.93, doors=[.90, 1.73, 2.86], tail=(.035, .86, .22, 1.10), head=(3.66, .69, 4.02, .82), belt=1.04, clad=0),
 "suv": dict(L=4.52, r=.365, axles=(.92, 3.60), floor=.28,
  body="M .14 .40 C .04 .46 .02 .60 .03 .78 C .03 1.00 .05 1.15 .10 1.25 C .18 1.45 .24 1.58 .36 1.63 C .70 1.71 1.50 1.73 2.20 1.71 C 2.52 1.70 2.68 1.66 2.82 1.58 C 3.02 1.45 3.20 1.32 3.36 1.21 C 3.82 1.16 4.20 1.10 4.36 1.00 C 4.48 .91 4.52 .74 4.51 .56 C 4.50 .40 4.44 .30 4.30 .28 L .40 .28 C .26 .30 .20 .36 .14 .40",
  glass="M .46 1.25 C .50 1.40 .54 1.54 .68 1.575 C 1.10 1.645 1.70 1.65 2.20 1.635 C 2.50 1.625 2.64 1.59 2.76 1.52 C 2.92 1.42 3.06 1.32 3.18 1.23 C 2.30 1.22 1.20 1.23 .46 1.25",
  pillars=[(1.12, 1.19), (2.08, 2.17)], quarter=None, doors=[1.20, 2.15, 3.16], tail=(.035, 1.02, .24, 1.28), head=(4.04, .90, 4.47, 1.02), belt=1.20, clad=.16),
 "pickup": dict(L=5.02, r=.37, axles=(1.02, 4.08), floor=.33,
  body="M .08 .46 C .02 .50 .02 .55 .02 .62 L .02 1.10 C .02 1.14 .05 1.15 .10 1.15 L 2.42 1.15 C 2.46 1.15 2.48 1.17 2.49 1.22 L 2.56 1.62 C 2.58 1.73 2.66 1.77 2.80 1.77 C 3.05 1.79 3.30 1.78 3.46 1.74 C 3.58 1.71 3.64 1.66 3.72 1.58 L 4.10 1.22 C 4.50 1.18 4.80 1.13 4.90 1.05 C 5.00 .97 5.02 .80 5.01 .62 C 5.00 .46 4.95 .36 4.80 .34 L .22 .34 C .16 .36 .12 .42 .08 .46",
  glass="M 2.68 1.25 L 2.73 1.60 C 2.74 1.68 2.80 1.70 2.90 1.70 C 3.10 1.71 3.32 1.70 3.43 1.675 C 3.52 1.655 3.57 1.62 3.63 1.56 L 3.95 1.245 Z",
  pillars=[], quarter=None, doors=[2.63, 3.93], tail=(.025, .84, .14, 1.10), head=(4.56, .92, 4.97, 1.04), belt=1.20, clad=.14),
 "van": dict(L=4.90, r=.345, axles=(1.02, 3.95), floor=.29,
  body="M .10 .40 C .03 .45 .02 .55 .02 .70 L .03 1.60 C .04 1.86 .14 1.97 .40 1.99 C 1.40 2.03 2.70 2.03 3.35 1.97 C 3.62 1.94 3.76 1.86 3.90 1.70 L 4.40 1.20 C 4.64 1.13 4.80 1.05 4.86 .92 C 4.91 .80 4.91 .64 4.89 .50 C 4.87 .38 4.80 .30 4.66 .29 L .32 .29 C .22 .31 .16 .36 .10 .40",
  glass="M .26 1.27 L .27 1.68 C .28 1.80 .34 1.84 .46 1.845 C 1.50 1.87 2.70 1.87 3.30 1.83 C 3.52 1.815 3.64 1.75 3.76 1.62 L 4.16 1.21 C 3.00 1.23 1.40 1.25 .26 1.27",
  pillars=[(1.38, 1.47), (2.86, 2.95)], quarter=None, doors=[1.55, 2.90, 4.02], tail=(.025, .96, .13, 1.34), head=(4.46, .93, 4.84, 1.07), belt=1.19, clad=.12),
}


def path(text):
    t, i, pts, cur = text.split(), 0, [], None
    def pair(j):
        return float(t[j]), float(t[j + 1])
    while i < len(t):
        op = t[i]
        if op == "Z":
            i += 1
            continue
        if op in "ML":
            cur = pair(i + 1)
            pts.append(cur)
            i += 3
        else:
            a, b, c = pair(i + 1), pair(i + 3), pair(i + 5)
            for k in range(1, 25):
                u = k / 24
                v = 1 - u
                pts.append(tuple(v**3*cur[n] + 3*v*v*u*a[n] + 3*v*u*u*b[n] + u**3*c[n] for n in (0, 1)))
            cur = c
            i += 7
    return pts


def gradient(stops):
    col = Image.new("RGB", (1, H))
    for y in range(H):
        f = y / S
        lo, hi = stops[0], stops[-1]
        for a, b in zip(stops, stops[1:]):
            if a[0] <= f <= b[0]:
                lo, hi = a, b
                break
        if f <= stops[0][0]:
            hi = lo = stops[0]
        if f >= stops[-1][0]:
            lo = hi = stops[-1]
        u = 0 if hi[0] == lo[0] else (f - lo[0]) / (hi[0] - lo[0])
        col.putpixel((0, y), tuple(round(lo[1][n] + (hi[1][n] - lo[1][n]) * u) for n in range(3)))
    return col.resize((W, H))


def draw(name):
    c = CARS[name]
    L, r, floor = c["L"], c["r"], c["floor"]
    top = max(y for _, y in path(c["body"]))
    x0 = (640 - L * PPM) / 2
    ground = 240 + top * PPM / 2 + 6

    def X(x): return (x0 + x * PPM) * S
    def Y(y): return (ground - y * PPM) * S
    def P(pts): return [(X(x), Y(y)) for x, y in pts]
    def y_of(y): return ground - y * PPM

    img = gradient([(0, (212, 214, 218)), (ground - 30, (200, 202, 207)), (ground + 2, (184, 186, 192)), (480, (198, 200, 205))])

    def new():
        m = Image.new("L", (W, H), 0)
        return m, ImageDraw.Draw(m)

    def paint(mask, fill, alpha=1.0, clip=None):
        if alpha < 1:
            mask = mask.point(lambda v: int(v * alpha))
        if clip is not None:
            mask = Image.composite(mask, Image.new("L", (W, H), 0), clip)
        src = fill if isinstance(fill, Image.Image) else Image.new("RGB", (W, H), fill)
        img.paste(src, (0, 0), mask)

    def poly(pts, fill, alpha=1.0, clip=None):
        m, d = new()
        d.polygon(P(pts), fill=255)
        paint(m, fill, alpha, clip)

    def line(pts, fill, width, alpha=1.0, clip=None):
        m, d = new()
        d.line(P(pts), fill=255, width=max(1, round(width * S)), joint="curve")
        paint(m, fill, alpha, clip)

    def disc(cx, cy, rad, fill, alpha=1.0, clip=None):
        m, d = new()
        d.ellipse([X(cx - rad), Y(cy + rad), X(cx + rad), Y(cy - rad)], fill=255)
        paint(m, fill, alpha, clip)

    def box(x1, y1, x2, y2, rad, fill, alpha=1.0, clip=None):
        m, d = new()
        d.rounded_rectangle([X(x1), Y(y2), X(x2), Y(y1)], radius=rad * PPM * S, fill=255)
        paint(m, fill, alpha, clip)

    for spread, drop, blur, alpha in ((.10, .09, 12, .30), (-.15, .045, 4, .40)):
        m, d = new()
        d.ellipse([X(-spread), Y(drop), X(L + spread), Y(-drop)], fill=int(255 * alpha))
        paint(m.filter(ImageFilter.GaussianBlur(blur * S)), (50, 52, 58))

    for ax in c["axles"]:
        box(ax - r * .62, r * .45, ax + r * .62, r * 2.0, .12, (30, 31, 35))

    body = path(c["body"])
    mask, d = new()
    d.polygon(P(body), fill=255)
    arch = r + .055
    shell, sd = new()
    sd.polygon(P(body), fill=255)
    for ax in c["axles"]:
        disc(ax, r, arch, (24, 25, 29), clip=shell)
    for ax in c["axles"]:
        d.ellipse([X(ax - arch), Y(r + arch), X(ax + arch), Y(r - arch)], fill=0)
        d.rectangle([X(ax - arch), Y(r), X(ax + arch), Y(0)], fill=0)
    belt = c["belt"]
    paint(mask, gradient([
        (y_of(top), (190, 195, 204)), (y_of(belt + .06), (156, 162, 173)), (y_of(belt - .03), (182, 188, 199)),
        (y_of(belt - .17), (134, 140, 151)), (y_of(floor + .42), (112, 117, 128)), (y_of(floor + .24), (132, 137, 147)),
        (y_of(floor), (74, 78, 87))]))

    for ax in c["axles"]:
        m, d = new()
        a = arch + .045
        d.arc([X(ax - a), Y(r + a), X(ax + a), Y(r - a)], 180, 360, fill=255, width=round((5.5 if c["clad"] else 1.6) * S))
        paint(m, (52, 55, 62) if c["clad"] else (205, 210, 219), 1 if c["clad"] else .55, mask)

    sill = floor + max(c["clad"], .085)
    poly([(c["axles"][0] + arch, floor), (c["axles"][1] - arch, floor), (c["axles"][1] - arch, sill), (c["axles"][0] + arch, sill)], (50, 53, 60), clip=mask)
    if c["clad"]:
        poly([(-.1, floor), (c["axles"][0] - arch, floor), (c["axles"][0] - arch, sill + .06), (-.1, sill + .06)], (56, 59, 66), clip=mask)
        poly([(c["axles"][1] + arch, floor), (L + .1, floor), (L + .1, sill + .06), (c["axles"][1] + arch, sill + .06)], (56, 59, 66), clip=mask)
    line([(c["axles"][0] + arch + .08, sill + .025), (c["axles"][1] - arch - .08, sill + .025)], (190, 194, 203), 1.4, .7, mask)

    m, d = new()
    d.line(P([(.05, belt - .09), (c["axles"][0], belt - .10), (c["axles"][1], belt - .17), (L - .1, belt - .34)]), fill=255, width=4 * S, joint="curve")
    paint(m.filter(ImageFilter.GaussianBlur(2.2 * S)), (222, 227, 236), .55, mask)
    m, d = new()
    d.line(P([(c["axles"][0] + arch, floor + .30), (c["axles"][1] - arch, floor + .27)]), fill=255, width=7 * S)
    paint(m.filter(ImageFilter.GaussianBlur(3 * S)), (70, 74, 84), .5, mask)

    for i, x in enumerate(c["doors"]):
        lean = .09 if i == len(c["doors"]) - 1 else .0
        pts = [(x, belt - .01), (x + lean * .6, belt - .28), (x + lean * .3, sill + .03)]
        if i == 0:
            a = c["axles"][0]
            if x - a < arch + .12:
                dx = min(arch + .07, c["doors"][1] - a - .25)
                pts = [(x, belt - .01)] + [(a + dx * math.cos(t), r + dx * math.sin(t)) for t in [math.asin(min(.96, (belt - .30 - r) / dx)) * (1 - k / 8) for k in range(9)]]
                if pts[1][0] > x:
                    pts = [(x, belt - .01)] + [p for p in pts[1:] if p[0] >= x]
        line(pts, (58, 62, 70), 1.3, .9, mask)
        line([(px + .014, py) for px, py in pts], (205, 210, 220), .8, .5, mask)

    for x in c["doors"][1:]:
        hx = x - (.33 if x != c["doors"][-1] else .90)
        box(hx, belt - .17, hx + .19, belt - .115, .025, (64, 68, 76))
        box(hx + .01, belt - .135, hx + .18, belt - .115, .012, (208, 213, 222))

    glass = path(c["glass"])
    gmask, d = new()
    d.polygon(P(glass), fill=255)
    gy = [y for _, y in glass]
    paint(gmask, gradient([(y_of(max(gy)), (40, 49, 62)), (y_of((max(gy) + min(gy)) / 2), (72, 85, 102)), (y_of(min(gy)), (118, 133, 151))]))
    gx = [x for x, _ in glass]
    span = max(gx) - min(gx)
    for f, wide, a in ((.22, .20, .16), (.33, .06, .12), (.66, .26, .14)):
        x = min(gx) + span * f
        poly([(x, min(gy)), (x + wide, min(gy)), (x + wide + .34, max(gy)), (x + .34, max(gy))], (226, 236, 248), a, gmask)
    for x1, x2 in c["pillars"]:
        poly([(x1, min(gy) - .02), (x2, min(gy) - .02), (x2, max(gy) + .02), (x1, max(gy) + .02)], (26, 29, 35), clip=gmask)
    if c["quarter"]:
        q = c["quarter"]
        line([(q, min(gy) - .02), (q + .03, max(gy))], (26, 29, 35), 2.6, 1, gmask)
    line(glass + [glass[0]], (36, 40, 47), 2.4)
    line([p for p in glass if p[1] > min(gy) + .06], (214, 219, 228), 1.0, .85)

    mx = c["doors"][-1] - .11
    my = belt + .02
    poly([(mx - .02, my - .02), (mx + .07, my - .02), (mx + .06, my + .06), (mx, my + .06)], (40, 43, 50))
    m, d = new()
    d.polygon(P(path(f"M {mx-.13} {my+.04} C {mx-.14} {my+.15} {mx-.02} {my+.17} {mx+.08} {my+.14} C {mx+.11} {my+.10} {mx+.10} {my+.05} {mx+.06} {my+.02} C {mx-.01} {my+.01} {mx-.09} {my+.02} {mx-.13} {my+.04}")), fill=255)
    paint(m, gradient([(y_of(my + .16), (188, 193, 202)), (y_of(my + .02), (104, 109, 120))]))

    x1, y1, x2, y2 = c["head"]
    mid = (x1 + x2) / 2
    lamp = path(f"M {x1} {y2-.025} C {mid} {y2+.01} {x2-.08} {y2-.02} {x2+.05} {y2-.09} L {x2+.05} {y1} C {mid+.05} {y1+.01} {x1+.12} {y1+.05} {x1} {y2-.025}")
    poly(lamp, (232, 238, 246), clip=mask)
    line([(mid - .02, y1 + .045), (x2 + .05, y1 + .025)], (128, 144, 166), 2.6, 1, mask)
    line(lamp + [lamp[0]], (52, 57, 66), 1.2, 1, mask)

    x1, y1, x2, y2 = c["tail"]
    lamp = path(f"M {x1-.08} {y2} L {x2} {y2-.02} C {x2+.02} {(y1+y2)/2} {x2-.04} {y1+.03} {x2-.09} {y1} L {x1-.08} {y1} Z")
    poly(lamp, (164, 46, 44), clip=mask)
    line([(x1, y2 - .04), (x2 - .03, y2 - .055)], (232, 118, 100), 2.0, .9, mask)
    line(lamp + [lamp[0]], (70, 30, 34), 1.1, 1, mask)

    fx = c["axles"][1] + arch + .12
    if fx < L - .14:
        poly([(fx, floor + .10), (L + .1, floor + .10), (L + .1, floor + .26), (fx + .09, floor + .26)], (38, 41, 48), clip=mask)
    line([(L - .30, floor + .34), (L + .1, floor + .34)], (64, 68, 77), 1.2, .8, mask)
    line([(-.1, floor + .34), (c["axles"][0] - arch - .09, floor + .34)], (64, 68, 77), 1.2, .8, mask)
    box(c["axles"][1] + arch - .02, floor + .40, c["axles"][1] + arch + .08, floor + .435, .015, (236, 166, 62), clip=mask)

    if name == "pickup":
        line([(.04, 1.125), (2.44, 1.125)], (46, 50, 58), 4.0)
        line([(.08, 1.14), (2.40, 1.14)], (170, 175, 185), 1.0, .8)
        line([(.16, .60), (.16, 1.09)], (58, 62, 70), 1.3, .9, mask)
        line([(2.50, sill + .02), (2.50, 1.14)], (50, 54, 62), 2.0, 1, mask)
    if name == "van":
        line([(1.62, 1.10), (2.86, 1.085)], (66, 70, 79), 2.2, .9, mask)
    line(body + [body[0]], (62, 66, 75), 1.2, .75, mask)

    for ax in c["axles"]:
        disc(ax, r, r, (27, 28, 32))
        disc(ax, r, r * .93, (44, 46, 52))
        disc(ax, r, r * .80, (31, 32, 36))
        rim = r * .68
        disc(ax, r, rim, (214, 218, 225))
        disc(ax, r, rim * .88, (72, 76, 85))
        disc(ax, r, rim * .56, (96, 100, 110))
        for k in range(5):
            a = math.radians(90 + 72 * k)
            def at(dist, off):
                return (ax + dist * math.cos(a) - off * math.sin(a), r + dist * math.sin(a) + off * math.cos(a))
            poly([at(0, .045), at(rim * .93, .040), at(rim * .93, -.040), at(0, -.045)], (196, 201, 210))
            line([at(rim * .24, 0), at(rim * .90, 0)], (120, 125, 136), 1.3)
        disc(ax, r, rim * .27, (188, 193, 202))
        disc(ax, r, rim * .11, (62, 66, 74))
        m, d = new()
        d.arc([X(ax - r * .93), Y(r + r * .93), X(ax + r * .93), Y(r - r * .93)], 215, 320, fill=255, width=2 * S)
        paint(m, (110, 113, 122), .8)

    return img.resize((640, 480), Image.LANCZOS)


for name in sys.argv[2:] or CARS:
    draw(name).save(f"{sys.argv[1]}/{name}.jpg", "JPEG", quality=90, optimize=True, subsampling=0)
