#!/usr/bin/env python3
"""纯标准库生成 app/tray 图标：圆角方形靛紫渐变 + 白色放大镜。
用法：python3 make_icons.py [输出目录]（默认脚本旁的 ../assets）"""
import math
import struct
import sys
import zlib
from pathlib import Path

INDIGO = (99, 102, 241)    # #6366f1
VIOLET = (168, 85, 247)    # #a855f7


def write_png(path: Path, w: int, h: int, pixel):
    """pixel(x, y) -> (r, g, b, a)，0..255。8 位 RGBA，无损。"""
    raw = bytearray()
    for y in range(h):
        raw.append(0)  # filter: none
        for x in range(w):
            raw += bytes(pixel(x, y))
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack('>I', len(data)) + tag + data
                + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff))
    ihdr = struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)
    out = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr)
           + chunk(b'IDAT', zlib.compress(bytes(raw), 9))
           + chunk(b'IEND', b''))
    path.write_bytes(out)


def make_pixel(size: int):
    px = 1.0 / size
    aa = 1.6 * px  # 抗锯齿过渡宽度（像素）

    def cover(d: float) -> float:
        # d<0 在内，返回 0..1 覆盖率
        return min(1.0, max(0.0, 0.5 - d / (2 * aa) + 0.5))

    def pixel(x: int, y: int):
        p = ((x + 0.5) * px, (y + 0.5) * px)
        # 圆角矩形 SDF
        half, rad = 0.5 - 0.06, 0.215
        qx = abs(p[0] - 0.5) - half + rad
        qy = abs(p[1] - 0.5) - half + rad
        d_rect = (math.hypot(max(qx, 0), max(qy, 0))
                  + min(max(qx, qy), 0) - rad)
        c_rect = cover(d_rect)
        if c_rect <= 0:
            return (0, 0, 0, 0)
        # 斜向渐变
        t = min(1.0, max(0.0, p[0] * 0.75 + p[1] * 0.45))
        base = tuple(INDIGO[i] + (VIOLET[i] - INDIGO[i]) * t for i in range(3))
        # 放大镜：圆环 + 手柄（45° 指向右下）
        cx, cy, r = 0.435, 0.415, 0.185
        ring_w = 0.058
        d_ring = abs(math.hypot(p[0] - cx, p[1] - cy) - r) - ring_w / 2
        c_ring = cover(d_ring)
        dx, dy = 1 / math.sqrt(2), 1 / math.sqrt(2)
        x0, y0 = cx + (r - ring_w * 0.2) * dx, cy + (r - ring_w * 0.2) * dy
        x1, y1 = cx + (r + 0.16) * dx, cy + (r + 0.16) * dy
        vx, vy = p[0] - x0, p[1] - y0
        wx, wy = x1 - x0, y1 - y0
        h = min(1.0, max(0.0, (vx * wx + vy * wy) / (wx * wx + wy * wy)))
        d_handle = math.hypot(vx - h * wx, vy - h * wy) - ring_w / 2
        c_handle = cover(d_handle)
        c_white = min(1.0, c_ring + c_handle)
        # 渐变底 + 白几何形叠加
        out = tuple(base[i] * (1 - c_white) + 250 * c_white for i in range(3))
        return (int(out[0]), int(out[1]), int(out[2]), int(255 * c_rect))

    return pixel


def main():
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else (
        Path(__file__).resolve().parent.parent / 'assets')
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, size in (('icon.png', 512), ('trayIcon.png', 36),
                       ('trayIcon@2x.png', 72), ('icon@2x.png', 1024)):
        write_png(out_dir / name, size, size, make_pixel(size))
        print(f'  {name} ({size}px)')
    print(f'图标已生成到 {out_dir}')


if __name__ == '__main__':
    main()
