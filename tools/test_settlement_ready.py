# -*- coding: utf-8 -*-
"""离线段位测试：结算界面"返回初始界面"的文本就绪判定（settlement_ready_to_return）。

用 `tools/mvp_test.log` 里真机跑出来的两帧 OCR 文本做断言（坐标按帧内语义分区标注
cy：底部“下一步”cy>=0.75；主位标签 cy 0.40~0.60；金额在标签正下方；1P~4P 徽章 cy 0.60~0.75）。

关键防线：**初始界面帧（含 竞技场/匹配/大众场，无“下一步”）必须判 False** ——
否则会在已回到初始界面时误点 (1285,1180)，压到“新贵场”卡片导致误选场次。

用例：
  (a) 就绪帧（下一步+获拍者收益+金额+1P/2P/3P）        -> True
  (b) 初始界面帧（竞技场/匹配/大众场，无下一步）        -> False（关键防线）
  (c) 只有“下一步”但缺“获拍者收益”                    -> False

全部通过打印 PASS，退出码 0；任一失败以非零退出码结束。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from auction_mvp import (  # noqa: E402
    OCRLine,
    settlement_ready_to_return,
)

failures = 0


def check(name: str, cond: bool, detail: str = ""):
    global failures
    if cond:
        print(f"PASS {name}{(' ' + detail) if detail else ''}")
    else:
        failures += 1
        print(f"FAIL {name}{(' ' + detail) if detail else ''}")


def ln(text: str, cx: float, cy: float) -> OCRLine:
    """构造一个 OCRLine，score 给高置信阈值以上的固定值（本测试不看 score）。"""
    return OCRLine(text, 0.90, cx, cy)


# ----------------------------------------------------------------------
# 用例 (a)：结算就绪帧。文本取自 mvp_test.log 09:17:25 [09:17] 结算 原始 OCR 行：
#   BID IOST | DEBRIEF | 第七章。 | 获拍者 | 盲盒价值 | 获拍者花费 | 1,416,956 |
#   5,012,000 | 获拍者收益 | -3,595,044 | 1P | 2P | 3P | 下一步 | 点击空白处继续 | UID:11036080
# 按语义分区标注坐标：下一步 底部(cy=.82)；获拍者花费/收益 主位(cy .47/.53)；
# 金额紧随标签正下方；1P/2P/3P 徽章 cy=.68。
# ----------------------------------------------------------------------
READY_FRAME = [
    ln("BID IOST", 0.50, 0.30),
    ln("DEBRIEF", 0.62, 0.25),
    ln("第七章。", 0.50, 0.15),
    ln("获拍者", 0.30, 0.42),
    ln("盲盒价值", 0.46, 0.42),
    ln("获拍者花费", 0.30, 0.47),
    ln("1,416,956", 0.48, 0.50),
    ln("5,012,000", 0.61, 0.50),
    ln("获拍者收益", 0.30, 0.53),
    ln("-3,595,044", 0.31, 0.56),
    ln("1P", 0.22, 0.68),
    ln("2P", 0.42, 0.68),
    ln("3P", 0.62, 0.68),
    ln("下一步", 0.50, 0.82),
    ln("点击空白处继续", 0.50, 0.86),
    ln("UID:11036080", 0.50, 0.97),
]

# ----------------------------------------------------------------------
# 用例 (b)：初始界面帧。文本取自 mvp_test.log 09:14:51 [状态=初始界面] 原始 OCR 行
# （截断于“新贵场”；这里补上能使分类为 HOME 的“匹配”/“竞技场”按钮文本，且不含“下一步”）。
#  拍卖大亨 | 竞拍限购 | 07757544 | ? | 得拍率 | 累计净收益 | 最佳单局收益排行 |
#  22.4% | 57544 | 4170650 | 前2.91% | AUETION | AULTION | AUETION |
#  大众场 | 新贵场 | 竞技场 | 匹配
# ----------------------------------------------------------------------
HOME_FRAME = [
    ln("拍卖大亨", 0.15, 0.12),
    ln("竞拍限购", 0.30, 0.12),
    ln("07757544", 0.85, 0.08),
    ln("?", 0.60, 0.20),
    ln("得拍率", 0.20, 0.30),
    ln("累计净收益", 0.36, 0.30),
    ln("最佳单局收益排行", 0.56, 0.30),
    ln("22.4%", 0.22, 0.35),
    ln("57544", 0.36, 0.35),
    ln("4170650", 0.56, 0.35),
    ln("前2.91%", 0.72, 0.35),
    ln("AUETION", 0.20, 0.55),
    ln("AULTION", 0.45, 0.55),
    ln("AUETION", 0.70, 0.55),
    ln("竞技场", 0.50, 0.50),
    ln("大众场", 0.20, 0.62),
    ln("新贵场", 0.42, 0.62),
    ln("富豪场", 0.64, 0.62),
    ln("匹配", 0.90, 0.95),
]

# ----------------------------------------------------------------------
# 用例 (c)：只有“下一步”但没有主位“获拍者收益/获拍者花费”标签。
# ----------------------------------------------------------------------
NEXT_ONLY_FRAME = [
    ln("下一步", 0.50, 0.82),
    ln("1P", 0.40, 0.68),
    ln("2P", 0.60, 0.68),
]


def main() -> int:
    global failures

    print("=== 用例 (a)：结算就绪帧（含下一步+获拍者收益+金额+1P/2P/3P） ===")
    ready, reason = settlement_ready_to_return(READY_FRAME)
    print(f"  settlement_ready_to_return -> {ready}, reason={reason!r}")
    check("(a) 就绪帧判为 True", ready is True, f"(reason={reason!r})")
    check("(a) 就绪原因含'下一步可见'", "下一步" in reason)

    print("\n=== 用例 (b)：初始界面帧（竞技场/匹配/大众场，无下一步）[关键防线] ===")
    ready_b, reason_b = settlement_ready_to_return(HOME_FRAME)
    print(f"  settlement_ready_to_return -> {ready_b}, reason={reason_b!r}")
    check("(b) 初始界面帧判为 False [关键防线]", ready_b is False, f"(reason={reason_b!r})")
    check("(b) 拒绝原因为'底部未见下一步'", "底部未见" in reason_b)

    print("\n=== 用例 (c)：只有下一步、缺获拍者收益 ===")
    ready_c, reason_c = settlement_ready_to_return(NEXT_ONLY_FRAME)
    print(f"  settlement_ready_to_return -> {ready_c}, reason={reason_c!r}")
    check("(c) 缺主位标签判为 False", ready_c is False, f"(reason={reason_c!r})")
    check("(c) 拒绝原因为'未见主位标签'", "未见主位标签" in reason_c)

    if failures:
        print(f"\nFAIL 总数：{failures}")
        return 1
    print("\n全部结算就绪判定用例通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())