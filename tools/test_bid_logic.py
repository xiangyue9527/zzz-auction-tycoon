# -*- coding: utf-8 -*-
"""离线段位测试：出价计算的纯函数 + 收益余额解析。

针对 `auction_mvp.py` 中的纯函数做离线断言，不触碰真实游戏、不注入任何输入。

覆盖：
  - snap_target：目标价就近取整到可行集 base + k*step_small，且不得低于保底。
  - plan_bid_clicks：从当前价到目标价的点击序列（只含三个调节按钮 + confirm，
    永不产生"最低出价"动作）。
  - parse_balance：HOME 右上角货币行解析（去非数字 / 位数字数校验）。

全部通过打印 PASS，退出码 0；任一失败打印 FAIL 并以非零退出码结束。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 导入生产纯函数（import 时不初始化 RapidOCR，纯函数无副作用）
from auction_mvp import (  # noqa: E402
    BID_BUTTONS,
    parse_balance,
    plan_bid_clicks,
    snap_target,
)

# 富豪场真实档位（与 config.json venues.fuhua 保持一致）
BASE = 600000
STEP_SMALL = 500000
STEP_LARGE = 2000000

failures = 0


def check(name: str, cond: bool, detail: str = ""):
    global failures
    if cond:
        print(f"PASS {name}{(' ' + detail) if detail else ''}")
    else:
        failures += 1
        print(f"FAIL {name}{(' ' + detail) if detail else ''}")


# ---- snap_target ----
# 说明：为了让"最近取整/保底兜底"四个文档用例在单一步长下字面自洽，
# 这里用 step_small=50000 演示通用取整算术；富豪场真实档位（step_small=500000）
# 另有专门用例验证（见下）。
for t, exp in [(600000, 600000), (620000, 600000), (650000, 650000), (0, 600000)]:
    got = snap_target(t, 600000, 50000)
    check(f"snap_target({t}, base=600000, step_small=50000) == {exp}", got == exp, f"(got {got})")

# 富豪场真实档位：600000 + k*500000 可行集
check("snap_target(600000, 600000, 500000) == 600000",
      snap_target(600000, 600000, 500000) == 600000)
check("snap_target(1100000, 600000, 500000) == 1100000（可行集内原样）",
      snap_target(1100000, 600000, 500000) == 1100000)
check("snap_target(0, 600000, 500000) == 600000（不低于保底）",
      snap_target(0, 600000, 500000) == 600000)


# ---- plan_bid_clicks：用户原话用例 ----
# 起始 600000、目标 3100000 -> delta=2500000 -> +200w×1 再 +50w×1（共 2 次），最终 3100000
target_eff, clicks = plan_bid_clicks(600000, 3100000, BASE, STEP_SMALL, STEP_LARGE)
check("用户用例：目标=3100000 最终值==3100000", target_eff == 3100000, f"(got {target_eff})")
check("用户用例：点击序列 == [plus_large, plus_small]",
      clicks == ["plus_large", "plus_small"], f"(got {clicks})")
check("用户用例：总点击次数 == 2", len(clicks) == 2, f"(got {len(clicks)})")

# 目标 600000 且当前 600000 -> 零点击
target_eff, clicks = plan_bid_clicks(600000, 600000, BASE, STEP_SMALL, STEP_LARGE)
check("零点击用例：目标=当前=600000 最终值==600000", target_eff == 600000, f"(got {target_eff})")
check("零点击用例：点击序列为空", clicks == [], f"(got {clicks})")

# 当前 1100000、目标 600000 -> 点 -50w×10
# 说明：点击次数 = |delta| // step_small。不同场次的 step_small 不同（富豪场为
# 500000），本例为演示"降价次数 = 距离 / 步长"，用 step_small=50000，
# |600000-1100000|=500000，500000//50000 == 10。
target_eff, clicks = plan_bid_clicks(1100000, 600000, BASE, 50000, STEP_LARGE)
check("降价用例：目标=600000 最终值==600000", target_eff == 600000, f"(got {target_eff})")
check("降价用例：点击序列 == [minus_small]*10",
      clicks == ["minus_small"] * 10, f"(got {clicks})")
check("降价用例：点击次数 == 10（=|delta|//step_small）", len(clicks) == 10, f"(got {len(clicks)})")


# ---- 任意输入都不得产生"最低出价"动作：点击集合 in {minus_small, plus_small, plus_large, confirm} ----
allowed = set(BID_BUTTONS)
probe_inputs = [
    (0, 2900000, BASE, STEP_SMALL, STEP_LARGE),
    (600000, 3100000, BASE, STEP_SMALL, STEP_LARGE),
    (2600000, 600000, BASE, STEP_SMALL, STEP_LARGE),
    (1100000, 2600000, BASE, STEP_SMALL, STEP_LARGE),
    (600000, 605000, BASE, STEP_SMALL, STEP_LARGE),  # 就近取整后可能是 600000
    (0, 0, BASE, STEP_SMALL, STEP_LARGE),
]
for args in probe_inputs:
    _, probe_clicks = plan_bid_clicks(*args)
    clickset = set(probe_clicks)
    if clickset <= allowed:
        check("禁入动作：click_set in {minus/plus/confirm}",
              True, f"cur={args[0]} target={args[1]} -> {probe_clicks}")
    else:
        failures += 1
        print(f"FAIL 禁入动作：cur={args[0]} target={args[1]} -> {probe_clicks} 含非法按钮")


# ---- parse_balance：HOME 右上角货币行解析 ----
# OCR 会把 7,979,319 读成 07979319，前面的 0 是噪声，int() 直接归一。
check("parse_balance('07979319') == 7979319", parse_balance("07979319") == 7979319)
check("parse_balance('7,979,319') == 7979319", parse_balance("7,979,319") == 7979319)
# 非数字 / 位数不足（<6 位）应拒绝。
check("parse_balance('abc') is None", parse_balance("abc") is None)
check("parse_balance('12') is None（位数不足）", parse_balance("12") is None)
check("parse_balance('') is None", parse_balance("") is None)
check("parse_balance('1,234,567') == 1234567（6 位可信）", parse_balance("1,234,567") == 1234567)


if failures:
    print(f"0 通过；{failures} 项失败")
    raise SystemExit(1)
print("全部出价逻辑 + 余额解析用例通过")
raise SystemExit(0)