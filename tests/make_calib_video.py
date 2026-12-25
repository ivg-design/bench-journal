"""TEST ONLY: a synthetic microscope frame for the calibration e2e (Chrome plays it as its fake camera).

Everything is drawn at a known 30 px/mm, no rotation:
  - a 9x6 inner-corner checkerboard, 1.0 mm squares, top-left;
  - a ruler with 1.0 mm ticks (3 px wide, long tick every 5) along y ~ 480;
  - a dark bar exactly 10.00 mm long (x = 700.3 .. 1000.3 px) for the two-point / check flows.
Writes a 1280x720 4:2:0 YUV4MPEG2 file (+ the same frame as PNG) and prints the geometry as JSON.
usage: make_calib_video.py OUT.y4m
"""
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "server"))
import test_calib as tc  # noqa: E402  (renderers)

W, H, S = 1280, 720, 30.0        # px per mm
CK0 = np.array([100.0, 100.0])   # px of the checker's world (0, 0) inner corner
BAR = (700.3, 1000.3, 150.0, 250.0)
RULER_Y = (440.0, 520.0)
RULER_X0, RULER_N = 340.15, 21


def value(p):
    x, y = p[:, 0], p[:, 1]
    v = np.full(len(p), 210.0)
    wx, wy = (x - CK0[0]) / S, (y - CK0[1]) / S
    ix, iy = np.floor(wx), np.floor(wy)
    inside = (ix >= -1) & (ix <= 8) & (iy >= -1) & (iy <= 5)
    v = np.where(inside & (((ix + iy) % 2) == 0), 35.0, v)
    v = np.where((x >= BAR[0]) & (x <= BAR[1]) & (y >= BAR[2]) & (y <= BAR[3]), 35.0, v)
    k = np.round((x - RULER_X0) / S)
    near = np.abs(x - RULER_X0 - k * S) < 1.5
    top = np.where(k % 5 == 0, RULER_Y[0] - 25, RULER_Y[0])
    tick = near & (k >= 0) & (k < RULER_N) & (y >= top) & (y <= RULER_Y[1])
    return np.where(tick, 35.0, v)


def main(out):
    img = tc._supersample(W, H, 3, value)
    img = tc._finish(img, blur=0.9, noise=2.0)
    y = np.clip(16 + img.astype(np.float64) * 219 / 255, 16, 235).astype(np.uint8)   # limited-range luma
    uv = np.full((H // 2, W // 2), 128, np.uint8)
    with open(out, "wb") as f:
        f.write(f"YUV4MPEG2 W{W} H{H} F10:1 Ip A1:1 C420jpeg\n".encode())
        for _ in range(2):
            f.write(b"FRAME\n" + y.tobytes() + uv.tobytes() + uv.tobytes())
    import cv2
    cv2.imwrite(os.path.splitext(out)[0] + ".png", img)
    print(json.dumps({"w": W, "h": H, "px_per_mm": S, "checker": {"cols": 9, "rows": 6, "pitch_mm": 1.0},
                      "bar_px": [[BAR[0], (BAR[2] + BAR[3]) / 2], [BAR[1], (BAR[2] + BAR[3]) / 2]], "bar_mm": 10.0,
                      "ruler_px": [[RULER_X0 - 15, RULER_Y[0] + 30], [RULER_X0 + (RULER_N - 1) * S + 15, RULER_Y[0] + 30]],
                      "ruler_pitch_mm": 1.0}))


if __name__ == "__main__":
    main(sys.argv[1])
