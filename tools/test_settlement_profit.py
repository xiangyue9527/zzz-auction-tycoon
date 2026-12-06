# -*- coding: utf-8 -*-
"""离线段位测试：结算二次确认（红底白色人影徽标识别自己列）。

用真实样例图 `图片/4802bb118308c2d4b96ad0a04498ca3b.png`（2560x1440 结算帧）
走生产 OCR + `analyze_settlement_profit` 逻辑，断言：

  (a) 识别到自己列 = 1P（带红底人影徽标那一列）；
  (b) 该列金额 = -100000；
  (c) 主位"获拍者收益"解析 = 5764000 且带正号。

打印三列红底像素数、各列金额、最终判定。

不触碰真实游戏、不注入任何输入。全部通过打印 PASS，退出码 0；任一失败以非零退出码结束。
"""
from __future__ import annotations

import pathlib
import sys
from pathlib import Path

import cv2
import numpy as np
from rapidocr_onnxruntime import RapidOCR

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from auction_mvp import (  # noqa: E402
    CONFIG,
    ScreenOCR,
    analyze_settlement_profit,
    parse_signed_amount,
)



failures = 0


def check(name: str, cond: bool, detail: str = ""):
    global failures
    if cond:
        print(f"PASS {name}{(' ' + detail) if detail else ''}")
    else:
        failures += 1
        print(f"FAIL {name}{(' ' + detail) if detail else ''}")


def main() -> int:
    global failures

    global IMG_PATH
    _raw = str(CONFIG.get("sample_images_dir") or "图片")
    _dir = pathlib.Path(_raw)
    if not _dir.is_absolute():
        _dir = ROOT / _dir
    IMG_PATH = _dir / "4802bb118308c2d4b96ad0a04498ca3b.png"
    if not IMG_PATH.exists():
        # 游戏截图版权归游戏方，不随开源仓库分发；本地放回样例图后可跑图片校验。
        print(f"SKIP 未找到样例图 {IMG_PATH}（游戏截图不随仓库分发），跳过结算二次确认图片校验。")
        return 0
    # 用生产 OCR 读样例图（与 replay_ocr_samples 相同的加载方式，兼容非 ASCII 路径）。
    image = cv2.imdecode(np.frombuffer(IMG_PATH.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        print("FAIL 无法解码样例图", IMG_PATH)
        return 1

    ocr = ScreenOCR.__new__(ScreenOCR)
    ocr.config = CONFIG
    ocr.engine = RapidOCR()
    lines = ocr.recognize(image)

    # 中间判据先行打印
    analysis = analyze_settlement_profit(lines, image)

    print("=== 三列识别判据（生产 OCR + 红盘连通域+白色人影占比）===")
    for col in analysis["columns"]:
        print(
            f"  列 {col['label']}: cx={col['cx']:.3f} cy={col['cy']:.3f} "
            f"斑块数={col['blobs']} 最大斑块面积={col['max_blob_area']} "
            f"白色人影占比={col['white_ratio']:.3f} 得分={col['score']:.1f} "
            f"红底像素={col['red_px']} 金额={col['amount']} 原文[{col['amount_text']}]"
        )
    print(f"  最终判定：own_found={analysis['own_found']} own_label={analysis['own_label']} "
          f"own_profit={analysis['own_profit']}")

    # (a) 识别到自己列 = 1P
    check("(a) 找到自己列", analysis["own_found"], f"(own_label={analysis['own_label']})")
    check("(a) 自己列 == 1P", analysis["own_label"] == "1P",
          f"(got {analysis['own_label']})")
    # 1P 的得分应为三列最高且明显高于次高（>=30 且 >=2x）。
    scores = [c["score"] for c in analysis["columns"]]
    if scores:
        s = sorted(scores, reverse=True)
        check("(a) 自己列得分最高（>=30 且 >=2×次高）",
              s[0] >= 30 and s[0] >= 2 * s[1], f"(max={s[0]:.1f}, second={s[1]:.1f})")
    check("(a) 判定自己列的列 == 1P",
          (not analysis["own_found"])
          or max(analysis["columns"], key=lambda c: c["score"])["label"] == "1P")

    # (b) 该列金额 = -100000
    check("(b) 自己列金额 == -100000", analysis["own_profit"] == -100000,
          f"(got {analysis['own_profit']})")

    # (c) 主位"获拍者收益"解析 = 5764000 且带正号
    check("(c) 解析到主位获拍者收益", analysis["main_found"], f"(text={analysis['main_text']})")
    check("(c) 主位收益 == 5764000", analysis["main_profit"] == 5764000,
          f"(got {analysis['main_profit']})")
    check("(c) 主位原文本带正号", analysis["main_text"] and analysis["main_text"].strip().startswith("+"),
          f"(text={analysis['main_text']!r})")

    # 兜底：settlement_profit 取自己列（主口径优先）
    check("settlement_profit == 自己列收益 == -100000",
          analysis["settlement_profit"] == -100000, f"(got {analysis['settlement_profit']})")

    # 顺带验证 parse_signed_amount 的带符号解析
    check("parse_signed_amount('-100,000') == -100000", parse_signed_amount("-100,000") == -100000)
    check("parse_signed_amount('+5,764,000') == 5764000", parse_signed_amount("+5,764,000") == 5764000)

    if failures:
        print(f"FAIL 总数：{failures}")
        return 1
    print("全部结算二次确认用例通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())