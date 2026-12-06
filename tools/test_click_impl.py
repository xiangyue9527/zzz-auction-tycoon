# -*- coding: utf-8 -*-
"""离线段位测试：验证 ScreenOCR.click_relative() 的新点击实现。

新实现应为 `SetCursorPos 物理移光标 -> 停顿 -> mouseDown -> 按住 hold -> mouseUp`。
本脚本用 monkeypatch/stub 把 user32.SetCursorPos 与 pyautogui.mouseDown/mouseUp
换成记录器，替换 time.sleep 记录停顿时长，然后调用真实的生产代码路径
`ScreenOCR.click_relative()`，断言：

  (a) 先调用 SetCursorPos，且参数等于期望的屏幕坐标；
  (b) 调用顺序是 SetCursorPos -> mouseDown -> mouseUp；
  (c) mouseDown 与 mouseUp 之间的等待（按住时长）>= 0.1 秒。

不触碰真实游戏、不注入任何输入。全部通过打印 PASS，退出码 0；任一失败打印 FAIL
并以非零退出码结束。
"""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import auction_mvp  # noqa: E402
import pyautogui  # noqa: E402


# ---- 记录器 ----
# events: 每个元素是 ("SetCursorPos", x, y) / ("mouseDown",) / ("mouseUp",) / ("sleep", duration)
events: list[tuple] = []


def fake_setcursorpos(x: int, y: int) -> bool:
    events.append(("SetCursorPos", int(x), int(y)))
    return True


def fake_mousedown(*args, **kwargs):
    events.append(("mouseDown",))


def fake_mouseup(*args, **kwargs):
    events.append(("mouseUp",))


def fake_sleep(seconds: float):
    events.append(("sleep", float(seconds)))


def run_sequence_check(name: str, region_px, point: list, click_hold: float) -> None:
    """对单个点跑一次 click_relative，并断言三条约束。"""
    global events
    events = []

    ocr = auction_mvp.ScreenOCR.__new__(auction_mvp.ScreenOCR)
    ocr.config = {"points": {"probe_pt": point}, "click_hold_seconds": click_hold}
    ocr._region_px = tuple(int(v) for v in region_px)

    left, top, width, height = ocr._region_px
    px, py = point
    exp_x = int(left + width * float(px))
    exp_y = int(top + height * float(py))

    # 打补丁：替换点击相关调用为记录器（只对本次调用生效，测完恢复）
    orig_scp = ctypes.windll.user32.SetCursorPos
    orig_down = pyautogui.mouseDown
    orig_up = pyautogui.mouseUp
    orig_sleep = auction_mvp.time.sleep
    try:
        ctypes.windll.user32.SetCursorPos = fake_setcursorpos
        pyautogui.mouseDown = fake_mousedown
        pyautogui.mouseUp = fake_mouseup
        auction_mvp.time.sleep = fake_sleep

        x, y = ocr.click_relative("probe_pt")
    finally:
        ctypes.windll.user32.SetCursorPos = orig_scp
        pyautogui.mouseDown = orig_down
        pyautogui.mouseUp = orig_up
        auction_mvp.time.sleep = orig_sleep

    assert (x, y) == (exp_x, exp_y), f"{name}: 返回坐标应等于期望 ({exp_x},{exp_y})，实际 ({x},{y})"

    # (a) 先调用 SetCursorPos，且参数为期望屏幕坐标
    calls = [e for e in events if e[0] == "SetCursorPos"]
    assert len(calls) == 1, f"{name}: SetCursorPos 应恰好调用 1 次，实际 {len(calls)} 次"
    assert calls[0][1] == exp_x and calls[0][2] == exp_y, (
        f"{name}: SetCursorPos 参数应为 ({exp_x},{exp_y})，实际 {calls[0][1:]}")
    first = events[0]
    assert first[0] == "SetCursorPos", f"{name}: 第一个事件应为 SetCursorPos，实际 {first}"

    # (b) 调用顺序 SetCursorPos -> mouseDown -> mouseUp
    kinds = [e[0] for e in events]
    down_idx = kinds.index("mouseDown")
    up_idx = kinds.index("mouseUp")
    assert down_idx < up_idx, f"{name}: mouseDown 应发生在 mouseUp 之前"

    # (c) mouseDown 与 mouseUp 之间的 shadow 按住时长 >= 0.1
    between = [e for e in events[down_idx + 1: up_idx] if e[0] == "sleep"]
    assert len(between) == 1, f"{name}: mouseDown/mouseUp 之间应恰好 1 次 sleep，实际 {len(between)}"
    hold = between[0][1]
    assert hold >= 0.1, f"{name}: 按住时长应 >= 0.1s，实际 {hold:.3f}s"

    seq = " -> ".join(f"{k}" + (f"({v[1]})" if k == "SetCursorPos" else
                                (f"({v[0]:.3f}s)" if k == "sleep" else ""))
                      for k, v in [(e[0], e[1:]) for e in events])
    print(f"PASS {name}: 事件序列 {seq}; 返回 ({x},{y})")


def main() -> int:
    failures = 0

    cases = [
        # (名称, 识别区域px(left,top,width,height), 点[px,py], click_hold_seconds)
        ("home_match", (0, 0, 2560, 1440), [0.902, 0.953], 0.12),
        ("settlement_next", (0, 0, 2560, 1440), [0.502, 0.820], 0.12),
        ("venue_dazhong", (0, 0, 2560, 1440), [0.256, 0.551], 0.12),
    ]
    for name, region, point, hold in cases:
        try:
            run_sequence_check(name, region, point, hold)
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"FAIL {name}: 异常 {exc!r}")

    if failures:
        print(f"{len(cases) - failures}/{len(cases)} cases passed")
        return 1
    print(f"{len(cases)}/{len(cases)} cases passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())