"""Draw savehop.ico (the same picture as packaging/appimage/savehop.svg) with the standard library only."""

import struct
import zlib
from pathlib import Path

BLUE = (0x2F, 0x5B, 0xD3)
RADIUS, STROKE = 56, 20
SEGMENTS = [  # polylines of the two arrows, in the 256x256 SVG space
    [(72, 104), (168, 104), (136, 72)],
    [(184, 152), (88, 152), (120, 184)],
]


def _dist_to_segment(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return ((px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2) ** 0.5


def _inside_rounded_square(x, y):
    cx = min(max(x, RADIUS), 256 - RADIUS)
    cy = min(max(y, RADIUS), 256 - RADIUS)
    return 0 <= x <= 256 and 0 <= y <= 256 and (x - cx) ** 2 + (y - cy) ** 2 <= RADIUS ** 2


def _on_arrow(x, y):
    for line in SEGMENTS:
        for (ax, ay), (bx, by) in zip(line, line[1:]):
            if _dist_to_segment(x, y, ax, ay, bx, by) <= STROKE / 2:
                return True
    return False


def render(size: int, samples: int = 4) -> bytes:
    """RGBA pixels, anti-aliased by supersampling."""
    rows = []
    scale = 256 / size
    for py in range(size):
        row = bytearray([0])  # PNG filter: none
        for px in range(size):
            bg = fg = 0
            for sy in range(samples):
                for sx in range(samples):
                    x = (px + (sx + 0.5) / samples) * scale
                    y = (py + (sy + 0.5) / samples) * scale
                    if _inside_rounded_square(x, y):
                        if _on_arrow(x, y):
                            fg += 1
                        else:
                            bg += 1
            n = samples * samples
            alpha = (bg + fg) / n
            if alpha == 0:
                row += bytes(4)
                continue
            white = fg / (bg + fg)
            color = [round(c + (255 - c) * white) for c in BLUE]
            row += bytes(color + [round(alpha * 255)])
        rows.append(bytes(row))
    return b"".join(rows)


def png(size: int) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(render(size), 9)) + chunk(b"IEND", b"")


def main() -> None:
    sizes = [16, 24, 32, 48, 64, 128, 256]
    images = [png(s) for s in sizes]
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for size, data in zip(sizes, images):
        out += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    target = Path(__file__).with_name("savehop.ico")
    target.write_bytes(out + b"".join(images))
    print(f"Wrote {target}")


if __name__ == "__main__":
    main()
