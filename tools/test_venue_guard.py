"""场次门禁 / 误换场恢复判定 / 出价调节决策 的离线断言。

覆盖真机发现的两个缺陷：
  1. 结算返回点击误落到初始界面「新贵场」卡片 → 场次漂移，必须能识别并恢复；
  2. 非富豪场仍进入出价流程、且读不到「我的出价」时盲点加减价按钮 → 必须门禁 + 放弃。
"""
from __future__ import annotations

import pathlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from auction_mvp import (  # noqa: E402
    REASON_NO_BID,
    CONFIG,
    CONFIRM_SLOT_RAISE,
    REASON_OVER_CAP,
    ScreenOCR,
    compact_text,
    parse_bid_count,
    parse_confirm_slot_label,
    parse_first_place_price,
    parse_my_bid_value,
    validate_bid_amount,
    bid_plan,
    bid_skip_reason,
    needs_venue_recovery,
    plan_bid_clicks,
    venue_allows_bid,
    venue_gate_reason,
)

BASE = 600000
STEP_SMALL = 500000
STEP_LARGE = 2000000
TARGET = 3100000
MAX_CLICKS = 6

checks = 0
failures = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global checks, failures
    checks += 1
    if ok:
        print(f"PASS {name}{(' ' + detail) if detail else ''}")
    else:
        failures += 1
        print(f"FAIL {name}{(' ' + detail) if detail else ''}")


# ---- 场次门禁 ----
check("门禁：本轮新贵场、配置富豪场 -> 不允许出价",
      venue_allows_bid("xingui", "fuhua") is False)
check("门禁：本轮富豪场、配置富豪场 -> 允许出价",
      venue_allows_bid("fuhua", "fuhua") is True)
check("门禁：本轮场次识别失败(None) -> 不允许出价",
      venue_allows_bid(None, "fuhua") is False)
check("门禁：配置场次为空 -> 不允许出价",
      venue_allows_bid("fuhua", "") is False)
msg = venue_gate_reason("xingui", "fuhua")
check("门禁文案包含实际场次与目标场次", "新贵场" in msg and "富豪场" in msg, f"-> {msg!r}")
check("门禁通过时文案为空", venue_gate_reason("fuhua", "fuhua") == "")

# ---- 误换场恢复判定 ----
check("恢复：本轮富豪场、现在新贵场 -> 需要恢复",
      needs_venue_recovery("fuhua", "xingui") is True)
check("恢复：本轮富豪场、现在仍富豪场 -> 不需要恢复",
      needs_venue_recovery("fuhua", "fuhua") is False)
check("恢复：本轮未记录场次 -> 不尝试恢复（不猜）",
      needs_venue_recovery(None, "xingui") is False)

# ---- 出价调节决策 ----
t_eff, clicks, reason = bid_plan(None, TARGET, BASE, STEP_SMALL, STEP_LARGE, MAX_CLICKS)
check("调节：读不到我的出价 -> 空计划且标记放弃",
      t_eff is None and clicks == [] and reason == REASON_NO_BID, f"-> {reason!r}")

t_eff, clicks, reason = bid_plan(TARGET, TARGET, BASE, STEP_SMALL, STEP_LARGE, MAX_CLICKS)
check("调节：pending==target -> 空计划、无原因",
      t_eff == TARGET and clicks == [] and reason == "", f"-> {clicks}")

t_eff, clicks, reason = bid_plan(2600000, TARGET, BASE, STEP_SMALL, STEP_LARGE, MAX_CLICKS)
check("调节：pending=260w、target=310w -> 1 次 plus_small",
      t_eff == TARGET and clicks == ["plus_small"] and reason == "", f"-> {clicks}")

t_eff, clicks, reason = bid_plan(600000, TARGET, BASE, STEP_SMALL, STEP_LARGE, MAX_CLICKS)
check("调节：pending=60w、target=310w -> plus_large + plus_small（用户用例 310w）",
      t_eff == TARGET and clicks == ["plus_large", "plus_small"], f"-> {clicks}")

t_eff, clicks, reason = bid_plan(4600000, TARGET, BASE, STEP_SMALL, STEP_LARGE, MAX_CLICKS)
check("调节：pending=460w、target=310w -> 3 次 minus_small",
      t_eff == TARGET and clicks == ["minus_small"] * 3 and reason == "", f"-> {clicks}")

t_eff, clicks, reason = bid_plan(4600000, 600000, BASE, STEP_SMALL, STEP_LARGE, MAX_CLICKS)
check("调节：所需点击 8 次 > 上限 6 -> 超限放弃",
      reason == REASON_OVER_CAP, f"-> reason={reason!r}, clicks={len(clicks)}")

t_eff, clicks, reason = bid_plan(600000, 620000, BASE, STEP_SMALL, STEP_LARGE, MAX_CLICKS)
check("调节：target=62w 就近取整 60w -> pending 已达标、零点击",
      t_eff == BASE and clicks == [] and reason == "", f"-> target_eff={t_eff}, {clicks}")

# ---- 只允许三个调节按钮，绝不出现最低出价 ----
allowed = {"minus_small", "plus_small", "plus_large"}
produced = set()
for cur in (0, 600000, 1100000, 2600000, 3100000, 4600000, 6100000):
    for tgt in (600000, 1100000, 3100000, 4600000):
        _, plan_clicks = plan_bid_clicks(cur, tgt, BASE, STEP_SMALL, STEP_LARGE)
        produced |= set(plan_clicks)
check("调节动作集合不越界（不含最低出价/竞价/购买/抢拍）",
      produced <= allowed, f"-> {sorted(produced)}")

print()
if failures:
    print(f"{checks - failures}/{checks} 用例通过，{failures} 个失败")
    raise SystemExit(1)
print(f"全部 {checks} 个场次门禁/恢复/调节决策用例通过")


# ---- 三场次档位（大众 +2w/+10w、新贵 +25w/+100w、富豪 +50w/+200w）----
# 大众场（base 5w 假设，步长 2w/10w）：目标 15w = 5w + 5*2w
t_eff, clicks, reason = bid_plan(50000, 150000, 50000, 20000, 100000, MAX_CLICKS)
check("大众场：5w 起、目标 15w -> 一次 +10w 直达", t_eff == 150000 and clicks == ["plus_large"], f"-> {t_eff} {clicks}")
# 新贵场（base 5w 假设，步长 25w/100w）：3.5w 目标就近取整到 5w
t_eff, clicks, reason = bid_plan(50000, 350000, 50000, 250000, 1000000, MAX_CLICKS)
check("新贵场：目标 35w -> 就近取整 30w（5w+1*25w）", t_eff == 300000, f"-> {t_eff}")
t_eff, clicks, reason = bid_plan(50000, 1050000, 50000, 250000, 1000000, MAX_CLICKS)
check("新贵场：5w 起、目标 105w -> 一次 +100w 直达", t_eff == 1050000 and clicks == ["plus_large"], f"-> {t_eff} {clicks}")

# ---- 目标价低于起拍价/当前价 -> 不提交（不追价）----
check("不追价：目标 310w < 起拍价 460w（抢拍抬高）-> 有跳过原因",
      bid_skip_reason(3100000, 4600000, 4600000) is not None)
check("不追价：目标 310w == 起拍价 60w、当前 310w -> 允许出价",
      bid_skip_reason(3100000, 600000, 3100000) is None)
check("不追价：目标 15w < 当前价 60w -> 有跳过原因",
      bid_skip_reason(150000, 50000, 600000) is not None)
check("不追价：目标 15w >= 起拍价 5w、当前 5w -> 允许出价",
      bid_skip_reason(150000, 50000, 50000) is None)

# ---- 真机截图 13_28.png 的读数/次数/按钮解析（生产 OCR 实测）----
# 该图为"价格不足"状态：我的出价 3,100,000、可出价次数 4、提交槽位显示「请提高出价」、
# 当前最高价 5,600,000。用户指出：提交成功后次数会 5→4，价格不足时按钮变为「请提高出价」。
# ---- 读数合理性校验（真机教训：OCR 把 5,100,000 切成「5」导致疯狂加价）----
check("校验：碎片读数 5 -> 不可信（None）", validate_bid_amount(5) is None)
check("校验：6 -> 不可信（None）", validate_bid_amount(6) is None)
check("校验：5100000 -> 可信", validate_bid_amount(5100000) == 5100000)
check("校验：3100000 -> 可信", validate_bid_amount(3100000) == 3100000)
check("校验：非万位整数（3150001）-> 不可信", validate_bid_amount(3150001) is None)
check("校验：60w 保底 -> 可信", validate_bid_amount(600000) == 600000)

_raw_dir = str(CONFIG.get("sample_images_dir") or "图片")
_sdir = pathlib.Path(_raw_dir)
img_path = (_sdir if _sdir.is_absolute() else ROOT / _sdir) / "13_28.png"
if img_path.exists():
    from rapidocr_onnxruntime import RapidOCR  # noqa: E402

    frame_img = cv2.imdecode(np.frombuffer(img_path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    probe = ScreenOCR.__new__(ScreenOCR)
    probe.config = CONFIG
    probe.engine = RapidOCR()
    probe_lines = probe.recognize(frame_img)

    bid_line = next((l for l in probe_lines if "我的出价" in l.text), None)
    check("真机图：我的出价解析 == 3100000",
          bid_line is not None and parse_my_bid_value(bid_line.text) == 3100000,
          f"-> {parse_my_bid_value(bid_line.text) if bid_line else None}")
    check("真机图：可出价次数解析 == 4", parse_bid_count(probe_lines) == 4,
          f"-> {parse_bid_count(probe_lines)}")
    slot = parse_confirm_slot_label(probe_lines)
    check("真机图：提交槽位识别为「请提高出价」（价格不足）",
          CONFIRM_SLOT_RAISE in compact_text(slot), f"-> {slot!r}")
    price, _raw = parse_first_place_price(probe_lines)
    check("真机图：当前最高价(1st) == 5600000", price == 5600000, f"-> {price}")
else:
    print(f"SKIP 未找到真机截图 {img_path}")

print()
if failures:
    print(f"{checks - failures}/{checks} 用例通过，{failures} 个失败")
    raise SystemExit(1)
print(f"全部 {checks} 个场次门禁/恢复/调节/读数用例通过")
