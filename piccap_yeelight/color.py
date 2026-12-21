"""Turn a small RGB frame into one light colour + brightness."""
from typing import Tuple

RGB = Tuple[int, int, int]


def screen_color(data: bytes, w: int, h: int, x0: float = 0.0, x1: float = 1.0) -> Tuple[RGB, int]:
    """Dominant colour (full saturation) and average luma 0-255 of a region.

    x0/x1 select a horizontal slice of the screen (0..1), so a bulb on the left
    of the TV can follow the left part of the picture. Black bars and very dark
    pixels do not pull the colour toward grey; saturated pixels weigh more.
    """
    xa = max(0, min(w - 1, int(x0 * w)))
    xb = max(xa + 1, min(w, int(round(x1 * w))))
    r = g = b = wsum = 0.0
    luma_sum = count = 0
    for y in range(0, h, 2):
        row = y * w * 3
        for x in range(xa, xb, 2):
            i = row + x * 3
            pr, pg, pb = data[i], data[i + 1], data[i + 2]
            mx, mn = max(pr, pg, pb), min(pr, pg, pb)
            luma_sum += (pr * 299 + pg * 587 + pb * 114) // 1000
            count += 1
            if mx < 20:
                continue
            wt = 1.0 + 3.0 * (mx - mn) / mx
            r += pr * wt
            g += pg * wt
            b += pb * wt
            wsum += wt
    luma = luma_sum // max(1, count)
    if wsum == 0:
        return (0, 0, 0), luma
    c = (r / wsum, g / wsum, b / wsum)
    m = max(c) or 1.0
    return tuple(int(min(255, v * 255.0 / m)) for v in c), luma


def luma_to_brightness(luma: float, dark_luma: int = 12, min_bright: int = 1) -> int:
    """Map picture luma to bulb brightness 1-100 (dark scenes -> dimmest)."""
    if luma < dark_luma:
        return min_bright
    return int(min(100, 15 + luma * 85 / 200))
