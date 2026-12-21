"""Writes dashboard.ico: a dark tile with four arcs in four accent colours.
Pure standard library (no Pillow): builds a 64x64 32-bit ICO by hand."""
import math
import struct
from pathlib import Path

S = 64
BG = (24, 22, 34)
ARCS = [  # (start deg, end deg, colour) around the centre, like a swirl
    (200, 290, (229, 72, 77)),    # coral, top-left
    (300, 390, (160, 124, 240)),  # purple, top-right
    (20, 110, (69, 201, 216)),    # teal, bottom-right
    (120, 190, (245, 189, 60)),   # gold, bottom-left
]

px = []
for y in range(S):
    row = []
    for x in range(S):
        # rounded tile
        cx, cy = x + .5, y + .5
        r_corner = 14
        dx = max(r_corner - cx, 0, cx - (S - r_corner))
        dy = max(r_corner - cy, 0, cy - (S - r_corner))
        inside = dx * dx + dy * dy <= r_corner * r_corner
        if not inside:
            row.append((0, 0, 0, 0))
            continue
        col = BG
        vx, vy = cx - S / 2, cy - S / 2
        d = math.hypot(vx, vy)
        ang = (math.degrees(math.atan2(vy, vx)) + 360) % 360
        if 17 <= d <= 25:
            for a0, a1, c in ARCS:
                a = ang if ang >= a0 or a1 <= 360 else ang + 360
                if a0 <= a <= a1 or a0 <= ang + 360 <= a1:
                    col = c
                    break
        if d <= 9:
            col = (243, 243, 245)  # white centre dot
        row.append((*col, 255))
    px.append(row)

xor = b"".join(struct.pack("BBBB", b, g, r, a) for row in reversed(px) for (r, g, b, a) in row)
and_mask = b"\x00" * (((S + 31) // 32) * 4 * S)
bih = struct.pack("<IiiHHIIiiII", 40, S, S * 2, 1, 32, 0, len(xor) + len(and_mask), 0, 0, 0, 0)
img = bih + xor + and_mask
ico = struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", S, S, 0, 0, 1, 32, len(img), 22) + img
out = Path(__file__).with_name("dashboard.ico")
out.write_bytes(ico)
print(out, len(ico))
