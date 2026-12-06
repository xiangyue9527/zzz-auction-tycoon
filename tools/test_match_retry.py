# -*- coding: utf-8 -*-
"""离线段位测试：单轮失败原因分类 + 重试上限判定。

覆盖 `auction_mvp.py` 的两个纯函数（不触碰真实游戏、不注入任何输入）：
  - classify_round_failure：外部原因（匹配未完成/匹配失败/匹配超时）返回 "retry"，
    其余需人工或环境干预的原因（结算待人工确认/结算推进失败/阶段未推进等）返回 "stop"。
  - should_keep_retrying：match_retry_limit=3 时第 4 次重试触发停止。

全部通过打印 PASS，退出码 0；任一失败打印 FAIL 并以非零退出码结束。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 导入生产纯函数（import 时不初始化 RapidOCR，纯函数无副作用）
from auction_mvp import (  # noqa: E402
    INFINITE_ROUNDS,
    effective_round_target,
    should_stop_for_attempts,
    classify_round_failure,
    should_keep_retrying,
)

failures = 0


def check(name: str, cond: bool, detail: str = ""):
    global failures
    if cond:
        print(f"PASS {name}{(' ' + detail) if detail else ''}")
    else:
        failures += 1
        print(f"FAIL {name}{(' ' + detail) if detail else ''}")


# ---- classify_round_failure：外部原因 retry ----
for reason in ["匹配未完成（点击准备后8秒未检测到对局阶段）",
               "匹配失败（回到初始界面）",
               "匹配超时（90 秒）"]:
    check(f"classify_round_failure({reason!r}) == 'retry'",
          classify_round_failure(reason) == "retry",
          f"(got {classify_round_failure(reason)!r})")

# ---- classify_round_failure：需人工/环境干预 stop ----
for reason in ["结算待人工确认（60 秒内未满足文本就绪）",
               "结算返回初始界面超时（60 秒）",
               "结算推进失败",
               "阶段未推进（点击继续后 45 秒未变化）",
               "点击继续后阶段超过 45 秒未变化",
               "连续截图/OCR 失败 ≥ 3 次，已停止"]:
    check(f"classify_round_failure({reason!r}) == 'stop'",
          classify_round_failure(reason) == "stop",
          f"(got {classify_round_failure(reason)!r})")

# 旧版失败文案（不包含 RETRYABLE_FAILURES 关键字）不误判为 retry；
# 新版已用规范文案"匹配未完成（…）"替换，因此旧文案永不出现且安全归 stop。
check("classify_round_failure('点击准备后 30 秒未检测到对局阶段（匹配可能未成功）') != 'retry'",
      classify_round_failure("点击准备后 30 秒未检测到对局阶段（匹配可能未成功）") != "retry")

# 空 / 未知原因防御：不崩溃，归 stop。
check("classify_round_failure('') == 'stop'",
      classify_round_failure("") == "stop", f"(got {classify_round_failure('')!r})")
check("classify_round_failure(None) == 'stop'",
      classify_round_failure(None) == "stop", f"(got {classify_round_failure(None)!r})")


# ---- should_keep_retrying：match_retry_limit=3 时第 4 次重试触发停止 ----
LIMIT = 3
# retries_used 从 0 开始：0、1、2 都还可继续（< limit），等于 3 时不可继续。
for used, expect in [(0, True), (1, True), (2, True), (3, False)]:
    check(f"should_keep_retrying({used}, limit={LIMIT}) == {expect}",
          should_keep_retrying(used, LIMIT) == expect,
          f"(got {should_keep_retrying(used, LIMIT)})")

# limit <= 0 表示不限制重试次数。
check("should_keep_retrying(99, limit=0) == True（不限制）",
      should_keep_retrying(99, 0) is True, f"(got {should_keep_retrying(99, 0)})")
check("should_keep_retrying(99, limit=-1) == True（不限制）",
      should_keep_retrying(99, -1) is True, f"(got {should_keep_retrying(99, -1)})")


# ---- run_count=0 表示无限运行（旧实现跑到 20 局会被总尝试上限误停）----
check("run_count=0 -> 视为无限（3350336）",
      effective_round_target(0) == INFINITE_ROUNDS and INFINITE_ROUNDS == 3350336,
      f"-> {effective_round_target(0)}")
check("run_count=1 -> 1", effective_round_target(1) == 1)
check("run_count=100 -> 100", effective_round_target(100) == 100)
check("run_count=200 -> 收敛到 100", effective_round_target(200) == 100)
check("run_count=-5 -> 1", effective_round_target(-5) == 1)
check("run_count='abc' -> 1", effective_round_target("abc") == 1)

# ---- 上限只数失败尝试，不数成功轮次 ----
check("失败 3 次 / 上限 20 -> 不停（即使已完成 100 轮）",
      should_stop_for_attempts(3, 20) is False)
check("失败 19 次 / 上限 20 -> 不停", should_stop_for_attempts(19, 20) is False)
check("失败 20 次 / 上限 20 -> 停", should_stop_for_attempts(20, 20) is True)
check("上限 0 表示不限 -> 永不停", should_stop_for_attempts(999, 0) is False)

print()
if failures:
    print(f"{failures} 项失败")
    raise SystemExit(1)
print("全部匹配重试 / 轮次上限 / 失败次数上限用例通过")
raise SystemExit(0)
