"""Replay the instruction-PDF screenshot samples through the production OCR classifier."""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
from rapidocr_onnxruntime import RapidOCR

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from auction_mvp import CONFIG, ScreenOCR, classify_state  # noqa: E402

def _sample_dir():
    """样例图目录：优先 config.json 的 sample_images_dir（可指向外部资源库），否则用 图片/。"""
    from pathlib import Path
    raw = str(CONFIG.get("sample_images_dir") or "图片")
    p = Path(raw)
    return p if p.is_absolute() else (ROOT / p)



EXPECTED = {
    "S1.png": "HOME",
    "S2.png": "MATCH_CONFIRM",
    "S3.png": "PERSONAL_CLUE",
    "S4.png": "PUBLIC_CLUE",
    "cf2b80b85c7b35b74d58833c5909d85b.png": "CLUE_AUCTION",
    "583deb896f1adc5f9c585b86db1392bd.png": "PERSONAL_CLUE",
    "db46d19646cee0104f0262f58932cfc7.png": "PERSONAL_CLUE",
    "77bca3734ba1f39896fc69b60c45ce27.png": "RUSH_AUCTION",
    "a86c9b7b7cadf2e1f135b2181dc7dc2b.png": "UNKNOWN",  # transition overlay
    "c43c2f19c0fc27d1118140c81f0a1f56.png": "FINAL_AUCTION",
    "4802bb118308c2d4b96ad0a04498ca3b.png": "SETTLEMENT",
    # 2026-12-07 真机新增：房间/网络异常弹窗（房间出现问题，双端不一致 + 确定）
    "new_bug_1207.png": "ROOM_ERROR",
    "new_bug_1207-2.png": "BID_REJECTED",
    # 2026-12-08 真机新增：竞拍成功后的「研究站仓库」遴选界面（前往仓库 / 下一步）
    "new_bug_1208.png": "STOCKROOM",
}

# UI labels in the supplied 2560x1440 frames are used as button-center targets.
# A 0.02 relative tolerance allows minor visual and OCR box-centering variation.
ACTION_TARGETS = {
    "S1.png": ("匹配", "home_match"),
    "S2.png": ("准备", "match_ready"),
    "S3.png": ("继续", "phase_continue"),
    "S4.png": ("继续", "phase_continue"),
    "4802bb118308c2d4b96ad0a04498ca3b.png": ("下一步", "settlement_next"),
}


def main() -> int:
    sample_dir = _sample_dir()
    missing = [name for name in EXPECTED if not (sample_dir / name).exists()]
    if len(missing) == len(EXPECTED):
        print(f"SKIP 未找到样例图目录 {sample_dir}（游戏截图不随仓库分发），跳过离线回归。")
        return 0
    if missing:
        print(f"WARN 缺少 {len(missing)} 张样例图：{missing[:3]}...（仅校验存在的样例）")
    ocr = ScreenOCR.__new__(ScreenOCR)
    ocr.config = CONFIG
    ocr.engine = RapidOCR()
    failures = []

    for filename, expected in EXPECTED.items():
        path = _sample_dir() / filename
        if not path.exists():
            continue
        image = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            failures.append((filename, expected, "IMAGE_ERROR"))
            print(f"FAIL {filename}: could not decode image")
            continue
        lines = ocr.recognize(image)
        actual = classify_state(lines)
        result = "PASS" if actual == expected else "FAIL"
        print(f"{result} {filename}: expected={expected} actual={actual}")
        if actual != expected:
            failures.append((filename, expected, actual))

        if filename in ACTION_TARGETS:
            label, point_name = ACTION_TARGETS[filename]
            matching_lines = [line for line in lines if label in line.text]
            configured_x, configured_y = CONFIG["points"][point_name]
            if not matching_lines:
                failures.append((filename, f"button text {label!r}", "not detected"))
                print(f"FAIL {filename}: button text {label!r} not detected")
                continue
            # 优先取"整行就是按钮文字"的那条（例如 S2 里另有"全员准备后将进入"也含"准备"），
            # 其次取文本最短的一条，最后才用置信度兜底——否则遮罩打码导致的置信度微变会让
            # 断言取到标题行而不是按钮行。
            exact = [x for x in matching_lines if x.text.strip() == label]
            if exact:
                line = max(exact, key=lambda item: item.score)
            else:
                line = min(matching_lines, key=lambda item: (len(item.text.strip()), -item.score))
            offset = max(abs(configured_x - line.cx), abs(configured_y - line.cy))
            point_result = "PASS" if offset <= 0.02 else "FAIL"
            print(
                f"{point_result} {filename} {point_name}: "
                f"configured=({configured_x:.3f},{configured_y:.3f}) "
                f"label_center=({line.cx:.3f},{line.cy:.3f})"
            )
            if offset > 0.02:
                failures.append((filename, point_name, f"label offset {offset:.3f}"))

    print(f"{len(EXPECTED) - len(failures)}/{len(EXPECTED)} sample classifications matched")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
