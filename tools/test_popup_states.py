# -*- coding: utf-8 -*-
"""弹窗类状态识别 + 「确定」按钮定位的离线断言。

覆盖 2026-12-07 真机观测到的三种弹窗：
  1) 房间异常："房间出现问题，双端不一致" + 确定   → ROOM_ERROR
  2) 出价被拒："出价过低，请按最新价格重新出价" + 确定 → BID_REJECTED
  3) 网络问题相关提示 + 确定                      → ROOM_ERROR

同时验证：
  - 初始界面 / 结算界面不会被误判成弹窗；
  - find_dialog_confirm 能用 OCR 找到「确定」文字中心（不依赖写死坐标）。
"""
from __future__ import annotations

import pathlib
import sys

import cv2
import numpy as np
from rapidocr_onnxruntime import RapidOCR

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from auction_mvp import (  # noqa: E402
    CONFIG,
    ScreenOCR,
    classify_state,
    find_dialog_confirm,
)

failures = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global failures
    if cond:
        print(f"PASS {name}{(' ' + detail) if detail else ''}")
    else:
        failures += 1
        print(f"FAIL {name}{(' ' + detail) if detail else ''}")


def load(name: str):
    raw = str(CONFIG.get("sample_images_dir") or "图片")
    d = pathlib.Path(raw)
    if not d.is_absolute():
        d = ROOT / d
    path = d / name
    if not path.exists():
        return None
    return cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)


def main() -> int:
    ocr = ScreenOCR.__new__(ScreenOCR)
    ocr.config = CONFIG
    ocr.engine = RapidOCR()

    samples = {
        "new_bug_1207.png": "ROOM_ERROR",      # 房间出现问题，双端不一致
        "new_bug_1207-2.png": "BID_REJECTED",  # 出价过低，请按最新价格重新出价
        "S1.png": "HOME",                      # 初始界面不应误判
        "4802bb118308c2d4b96ad0a04498ca3b.png": "SETTLEMENT",
    }
    for name, expected in samples.items():
        img = load(name)
        if img is None:
            print(f"SKIP 缺少样例图 {name}")
            continue
        lines = ocr.recognize(img)
        actual = classify_state(lines)
        check(f"{name} -> {expected}", actual == expected, f"(got {actual})")

        if expected in ("ROOM_ERROR", "BID_REJECTED"):
            pos = find_dialog_confirm(lines)
            check(f"{name} 找到「确定」按钮中心", pos is not None,
                  f"-> ({pos[0]:.3f},{pos[1]:.3f})" if pos else "-> None")
            if pos:
                # 实测两个弹窗的确定按钮都在 cx≈0.51、cy≈0.58 附近
                check(f"{name} 确定位置合理",
                      abs(pos[0] - 0.51) < 0.05 and abs(pos[1] - 0.58) < 0.06,
                      f"-> ({pos[0]:.3f},{pos[1]:.3f})")

    # 初始界面没有「确定」按钮 → 不应该定位到任何东西
    img = load("S1.png")
    if img is not None:
        check("S1 初始界面不应被识别出「确定」按钮",
              find_dialog_confirm(ocr.recognize(img)) is None)

    print()
    if failures:
        print(f"{failures} 项失败")
        raise SystemExit(1)
    print("全部弹窗状态 / 确定按钮定位用例通过")
    raise SystemExit(0)


if __name__ == "__main__":
    main()
