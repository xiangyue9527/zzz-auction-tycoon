# -*- coding: utf-8 -*-
"""绝区零「拍卖大亨」默认模式 MVP 自动化脚本。

安全原则：仅识别并点击匹配/准备/继续/结算下一步；任何竞价阶段均不点击。
默认全屏坐标基于说明书截图估算；首次使用建议先看 install-log.txt 与日志确认识别正常。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import logging
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

# Windows DPI awareness: keep screenshot and mouse coordinates in the same pixel space.
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import cv2
import keyboard
import mss
import numpy as np
import pyautogui
import tkinter as tk
from PIL import ImageGrab
from tkinter import ttk, messagebox
from rapidocr_onnxruntime import RapidOCR

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
LOG_PATH = APP_DIR / "auction_mvp.log"

DEFAULT_CONFIG: dict[str, Any] = {
    # 游戏画面在主显示器中的区域：[左, 上, 宽, 高]，均为屏幕百分比。
    # 默认假设游戏以 16:9 全屏运行。窗口化时请按 README 修改。
    "game_region": [0.0, 0.0, 1.0, 1.0],
    # 只有这些游戏进程处于前台时才读取画面/执行计划动作。
    "game_process_names": ["ZenlessZoneZero.exe"],
    # 以下坐标均相对于 game_region，格式为 [x百分比, y百分比]。
    "points": {
        "home_match": [0.902, 0.953],
        "match_ready": [0.589, 0.733],
        "phase_continue": [0.858, 0.923],
        "settlement_next": [0.502, 0.820],
        # 房间/网络异常弹窗的"确定"按钮（真机 new_bug_1207.png：OCR 中心 0.511, 0.583）
        "dialog_confirm": [0.511, 0.583],
        # 竞拍成功后的「研究站仓库」遴选界面（真机 new_bug_1208.png：
        # OCR 读到「前往仓库」cx=0.431 cy=0.770、「下一步」cx=0.590 cy=0.769）。
        # 注意它与结算界面的 settlement_next(0.502,0.820) 不是同一个位置。
        "stockroom_next": [0.591, 0.769],
        "venue_dazhong": [0.256, 0.551],
        "venue_xingui": [0.499, 0.551],
        "venue_fuhua": [0.744, 0.551],
        # 最终拍卖出价三个调节按钮与确认按钮。坐标来自图片/c43c2f...png 的 OCR，
        # 同分辨率 (2560x1440) 可直接使用。注意：0.688,0.925 的低位出价按钮永不点击。
        "final_minus_small": [0.662, 0.727],
        "final_plus_small": [0.772, 0.728],
        "final_plus_large": [0.883, 0.729],
        "final_confirm": [0.858, 0.925]
    },
    # 样例图目录（仅供 tools/ 里的离线校验使用；普通用户不需要图片）。
    # 可写绝对路径指向单独下载的"图片资源库"，例如 "D:/zzz-素材/图片"。
    "sample_images_dir": "图片",
    "ocr_min_confidence": 0.38,
    "poll_interval_seconds": 1.0,
    "match_confirm_timeout_seconds": 90,
    "unknown_state_timeout_seconds": 18,
    # 结算界面"返回初始界面"的第二次"下一步"点击判定。
    # 主判定为语义化的文本就绪（settlement_ready_to_return），像素稳定性仅作辅助信号：
    # 阈值提到 4.0、仅需连续 2 次；即便不达标也不中止，继续等文本条件。
    "settlement_stable_samples": 2,
    "settlement_stable_diff_threshold": 4.0,
    "settlement_max_wait_seconds": 60,
    "click_delay_seconds": 0.25,
    # 点击时长：SetCursorPos 物理移光标后按住左键的真实保持秒数。
    # 实测 pyautogui.click 的按下/松开间隔为 0ms，游戏 UI 完全不响应；
    # 必须按下后保持约 0.12 秒再松开游戏才能收下这次点击（见 README 实测依据）。
    "click_hold_seconds": 0.12,
    # 每次点击后把光标移回的中性位置（相对 game_region）。该处无可点按钮，
    # 避免鼠标悬停造成的高亮/tooltip 干扰下一次截图识别。
    "neutral_cursor": [0.5, 0.06],
    "debug_save_screenshots": True,
    # 运行轮次数。0 = 无限运行；任意一轮失败即停止整个序列（不会无限重试）。
    "run_count": 1,
    # 外部原因失败（匹配未完成/匹配失败/匹配超时，即 4 人房间解散/超时）的自动重试：
    #   match_retry_limit        同一轮最多连续重试次数（重试成功后清零；超过即停止整个序列）。
    #   max_total_round_attempts 本次运行的"失败尝试次数"上限（只数失败，不数成功轮次），防止死循环。
    #   game_not_started_timeout_seconds  点击"准备"后若在该秒数内稳定识别回初始界面，立即判
    #                              匹配未完成走重试，不必等满旧的 30 秒（正常对局点准备后很快
    #                              会出现"未知界面→个人线索购买"，不会误伤）。
    "game_not_started_timeout_seconds": 8,
    "match_retry_limit": 6,
    "max_total_round_attempts": 20,
    # 默认模式下仅在"富豪场"出价一次。绝不用"最低出价"按钮，
    # 只用三个调节按钮 + 当前值 + 确认出价。目标价按 base + k*step_small 就近取整。
    "bid": {
        "enabled": True,
        "venue": "fuhua",
        # 默认出价目标（各场次自己的默认价见 venues.*.default_target，这里为富豪场默认）
        "target": 3100000,
    },
    "venues": {
        "dazhong": {
            "label": "大众场",
            # base_price 为 None 表示"未硬编码"，运行期用进入最终拍卖时的起拍价（我的出价初值）学习
            "base_price": None,
            "step_small": 20000,
            "step_large": 100000,
            "entry_fee": 0,
            "default_target": 150000,
        },
        "xingui": {
            "label": "新贵场",
            "base_price": None,
            "step_small": 250000,
            "step_large": 1000000,
            "entry_fee": 50000,
            "default_target": 1250000,
        },
        "fuhua": {
            "label": "富豪场",
            "base_price": 600000,
            "step_small": 500000,
            "step_large": 2000000,
            "entry_fee": 100000,
            "default_target": 3100000,
        },
    },
    # 出价调节点击总次数上限（每次调节前复读"我的出价"，超限即中止出价），默认 6。
    "bid_max_adjust_clicks": 6,
    # 看门狗：单轮硬超时；同一非 HOME 状态连续停留超时；心跳日志间隔；连续截图/OCR 失败次数上限。
    "round_timeout_seconds": 720,
    "stall_timeout_seconds": 180,
    "heartbeat_interval_seconds": 30,
    "max_ocr_fail_streak": 3
}

# Avoid pyautogui's implicit fail-safe being triggered by a deliberate cursor move
# to the top-left corner while the automation thread is running. F8 remains the
# explicit emergency stop.
pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0.08

logging.basicConfig(
    filename=str(LOG_PATH),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    encoding="utf-8"
)


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        CONFIG_PATH.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")
        return json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        user_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        cfg.update({k: v for k, v in user_cfg.items() if k not in ("points",)})
        if isinstance(user_cfg.get("points"), dict):
            cfg["points"].update(user_cfg["points"])
        return cfg
    except Exception as exc:
        logging.exception("读取 config.json 失败，使用默认配置：%s", exc)
        return json.loads(json.dumps(DEFAULT_CONFIG))


CONFIG = load_config()


def _normalize_process_name(value: str) -> str:
    return str(value or "").replace("\\", "/").rsplit("/", 1)[-1].strip().lower().removesuffix(".exe")


def foreground_process_name() -> str | None:
    """Return the executable name owning the foreground window, or None if inaccessible."""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return None
        handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            path = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(path))
            if not kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                return None
            return path.value.replace("\\", "/").rsplit("/", 1)[-1]
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        logging.exception("读取前台进程失败")
        return None


# 提权相关常量（复用于 is_process_elevated）
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20  # TokenInformationClass::TokenElevation


def is_process_elevated() -> bool:
    """当前进程是否以管理员（提权）令牌运行。

    游戏进程是提权进程（TokenIsElevated=True）；当脚本进程非提权运行时，Windows
    UIPI 会静默丢弃注入给提权进程的输入（甚至 SetCursorPos 都失效），导致点击
    看起来"没反应"。因此真实点击前必须先确认本进程已提权。

    注意：除非显式声明 ctypes 签名，64 位句柄/指针会被 c_int 截断成 32 位，
    GetCurrentProcess 返回的伪句柄 (HANDLE)-1 会被截断导致 OpenProcessToken 拿错
    句柄而静默失败（历史假阴性根因）。必须对每个涉及句柄的调用显式声明签名。
    """
    try:
        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD)]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        h_proc = kernel32.GetCurrentProcess()  # 伪句柄，无需 CloseHandle
        h_token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(h_proc, _TOKEN_QUERY, ctypes.byref(h_token)):
            return False
        try:
            elev = wintypes.DWORD(0)
            size = wintypes.DWORD(ctypes.sizeof(wintypes.DWORD))
            if not advapi32.GetTokenInformation(h_token, _TOKEN_ELEVATION,
                                                ctypes.byref(elev), size, ctypes.byref(size)):
                return False
            return bool(elev.value)
        finally:
            kernel32.CloseHandle(h_token)
    except Exception:
        logging.exception("读取进程提权状态失败")
        return False


@dataclass(frozen=True)
class OCRLine:
    text: str
    score: float
    cx: float
    cy: float


@dataclass
class FrameResult:
    image: np.ndarray
    lines: list[OCRLine]
    state: str
    text_summary: str


STATE_LABELS = {
    "HOME": "初始界面",
    "MATCH_CONFIRM": "匹配确认",
    "PERSONAL_CLUE": "个人线索购买",
    "PUBLIC_CLUE": "公共线索",
    "CLUE_AUCTION": "线索拍卖（等待）",
    "RUSH_AUCTION": "抢拍阶段（等待）",
    "FINAL_AUCTION": "最终拍卖（不出价）",
    "SETTLEMENT": "结算",
    "UNKNOWN": "未知界面"
}

STATE_LABELS["WAIT_GAME"] = "等待游戏前台"
STATE_LABELS["ROOM_ERROR"] = "房间异常弹窗（需点确定）"
STATE_LABELS["BID_REJECTED"] = "出价被拒弹窗（需点确定）"
STATE_LABELS["STOCKROOM"] = "研究站仓库遴选（需点下一步）"


def compact_text(text: str) -> str:
    return "".join(str(text).replace(" ", "").replace("\n", "").lower().split())


def has_any(texts: Iterable[str], keywords: Iterable[str]) -> bool:
    joined = "|".join(compact_text(x) for x in texts)
    return any(compact_text(k) in joined for k in keywords)


# ---------------------------------------------------------------------------
# 纯函数：出价计算 / 余额解析 / 结算二次确认。可直接离线单测（tools 里的脚本）。
# ---------------------------------------------------------------------------

# 出价调整按钮的命名空间。生产点击时映射到 config points 的具体点位。
BID_BUTTONS = ("minus_small", "plus_small", "plus_large", "confirm")
BID_POINT_NAMES = {
    "minus_small": "final_minus_small",
    "plus_small": "final_plus_small",
    "plus_large": "final_plus_large",
    "confirm": "final_confirm",
}

# 场次卡片区域（HOME 初始帧）：大众/新贵/富豪 三卡 x 区间，y 0.267-0.817（归一化）。
# 选中卡有亮黄绿描边，用于判定当前选中的场次。
VENUE_CARDS = {
    "dazhong": (0.157, 0.361),
    "xingui": (0.392, 0.597),
    "fuhua": (0.630, 0.848),
}
VENUE_KEY_TO_LABEL = {"dazhong": "大众场", "xingui": "新贵场", "fuhua": "富豪场"}


def parse_balance(raw: str) -> int | None:
    """HOME 右上角货币行解析：去非数字字符后 int()（OCR 常在最高位读成噪声 0）。

    例：'7,979,319' -> 7979319；'07979319' -> 7979319（前面的 0 是噪声）；
    'abc' / '12'（位数不足）-> None。位数需在 6-9 之间才可信。
    """
    if not raw:
        return None
    digits = "".join(ch for ch in str(raw) if ch.isdigit())
    if not digits:
        return None
    try:
        value = int(digits)
    except ValueError:
        return None
    if not (6 <= len(str(abs(value))) <= 9):
        return None
    return value


def extract_balance_from_lines(lines: list["OCRLine"]) -> tuple[int | None, str]:
    """从 OCR 行中找 HOME 右上角（cy<0.12 且 cx>0.78）的数字行作为余额。"""
    candidates = [line for line in lines if line.cy < 0.12 and line.cx > 0.78]
    best: int | None = None
    best_raw = ""
    for line in candidates:
        value = parse_balance(line.text)
        if value is not None:
            if best is None or abs(value) > abs(best):
                best, best_raw = value, line.text
    return best, best_raw


def snap_target(target: int, base: int, step_small: int) -> int:
    """把目标价就近取整到可行集 base + k*step_small（k 为整数，且不低于保底 base）。"""
    k = round((int(target) - int(base)) / max(1, int(step_small)))
    if k < 0:
        k = 0
    return int(base) + k * int(step_small)


def plan_bid_clicks(cur: int, target: int, base: int,
                    step_small: int, step_large: int) -> tuple[int, list[str]]:
    """计算从当前价 cur 出到目标价（就近取整后的 target_eff）需要点击的按钮序列。

    返回 (target_eff, clicks)。clicks 只含三个调节按钮：minus_small/plus_small/plus_large，
    不含 confirm（confirm 由调用方在流程最后单独点一次）。永不产生"最低出价"。
    delta>0：先 +200w (delta//step_large) 次，余数再 +50w；delta<0：-50w；delta==0 不点。
    """
    target_eff = snap_target(target, base, step_small)
    delta = target_eff - int(cur)
    clicks: list[str] = []
    if delta > 0:
        large_times = delta // int(step_large)
        if large_times > 0:
            clicks.extend(["plus_large"] * large_times)
        remainder = delta % int(step_large)
        small_times = remainder // int(step_small)
        if small_times > 0:
            clicks.extend(["plus_small"] * small_times)
    elif delta < 0:
        clicks.extend(["minus_small"] * ((-delta) // int(step_small)))
    return target_eff, clicks


# ---------------------------------------------------------------------------
# 纯函数：场次门禁 / 误换场判定 / 出价调节决策。可供 tools/test_venue_guard.py 离线断言。
# ---------------------------------------------------------------------------

# 场次 key -> 对应 HOME 场次卡片点击点的 config points 名称（用于误换场自动恢复）。
VENUE_POINT_NAME = {
    "dazhong": "venue_dazhong",
    "xingui": "venue_xingui",
    "fuhua": "venue_fuhua",
}

# 出价调节的放弃/失败原因常量（供运行时与单测共用）。
REASON_NO_BID = "无法读取我的出价，放弃本轮出价"
REASON_OVER_CAP = "超限放弃"


def venue_allows_bid(round_venue_key: str | None, config_bid_venue: str | None) -> bool:
    """场次门禁：仅当本轮实际识别到的选中场次 == 配置出价场次、且两者都非空时允许出价。

    读不到本轮场次（round_venue_key is None）同样判不允许——绝不猜测场次。
    """
    if not round_venue_key or not config_bid_venue:
        return False
    return round_venue_key == config_bid_venue


def venue_gate_reason(round_venue_key: str | None, config_bid_venue: str | None) -> str:
    """场次门禁未通过时的日志/界面文案；门禁通过返回空串。"""
    if not round_venue_key:
        return "本轮场次识别失败（未识别到选中场次），跳过出价"
    if round_venue_key != config_bid_venue:
        actual = VENUE_KEY_TO_LABEL.get(round_venue_key, str(round_venue_key))
        target = VENUE_KEY_TO_LABEL.get(config_bid_venue or "", str(config_bid_venue or ""))
        return f"本轮场次 {actual} ≠ 出价场次 {target}，跳过出价"
    return ""


def needs_venue_recovery(round_venue_key: str | None, current_venue_key: str | None) -> bool:
    """结算返回 HOME 后，当前选中场次是否需要恢复回本轮开始时记录的场次。

    仅当本轮记录过场次（round_venue_key 非空）且当前选中与之不符时才需要恢复；
    本轮未记录场次时无法恢复，返回 False。
    """
    if not round_venue_key:
        return False
    return current_venue_key != round_venue_key


# run_count = 0 表示"无限运行"：归一化成一个大数，避免出现"有限上限"的假象。
INFINITE_ROUNDS = 3350336


def effective_round_target(raw_run_count) -> int:
    """把 GUI/config 的 run_count 归一化：0 → INFINITE_ROUNDS，其余收敛到 1~100。"""
    try:
        value = int(raw_run_count)
    except (TypeError, ValueError):
        return 1
    if value == 0:
        return INFINITE_ROUNDS
    return max(1, min(100, value))


def should_stop_for_attempts(attempt_used: int, limit: int) -> bool:
    """总失败尝试是否达到上限（只统计失败尝试，不把成功的轮次算进去）。

    真机/评审教训：旧实现用 `rounds_done + attempt_used >= limit`，把正常完成的轮次也
    计入上限，导致"无限运行"跑满 20 局就停。现在只限制失败重试次数，防止死循环。
    """
    return int(limit) > 0 and int(attempt_used) >= int(limit)


def bid_skip_reason(target: int, base: int, cur: int) -> str | None:
    """目标价低于起拍价/当前价时返回"不提交"原因（None 表示允许出价）。

    真机教训：有人抢拍会把起拍价抬到 460w/510w，此时固定的目标价（如 310w）根本无法成交；
    按策略"不追价"——一个按钮都不点、不提交，只记录原因。
    """
    floor = max(int(base or 0), int(cur or 0))
    if int(target) < floor:
        return f"未提交：目标 {target} 低于当前起拍价/当前价 {floor}（按策略不追价）"
    return None


def bid_plan(cur: int | None, target: int, base: int,
             step_small: int, step_large: int,
             max_adjust_clicks: int) -> tuple[int | None, list[str], str]:
    """计算一次出价调节的点击计划，返回 (target_eff, clicks, reason)。

    - cur 读不到（None）        -> (None, [], REASON_NO_BID)（标记放弃，不点任何按钮）；
    - 单次所需调节点击数 > max_adjust_clicks -> (target_eff, clicks, REASON_OVER_CAP)（超限放弃）；
    - 计划为空（已达标）       -> (target_eff, [], "")；
    - 其余                      -> (target_eff, clicks, "")。
    clicks 由 plan_bid_clicks 生成（只含 minus_small/plus_small/plus_large，不含 confirm）。
    """
    if cur is None:
        return None, [], REASON_NO_BID
    target_eff, clicks = plan_bid_clicks(cur, target, base, step_small, step_large)
    if len(clicks) > int(max_adjust_clicks):
        return target_eff, clicks, REASON_OVER_CAP
    return target_eff, clicks, ""


def parse_signed_amount(text: str) -> int | None:
    """解析带可选正负号的金额字符串，如 '-100,000' / '+5,764,000' / '600000'。

    返回整数值（含符号）；不是金额则返回 None。
    """
    if not text:
        return None
    s = str(text).strip()
    if s.startswith(("+", "-")):
        sign = s[0]
        body = s[1:]
    else:
        sign, body = "", s
    digits = "".join(ch for ch in body if ch.isdigit())
    if not digits:
        return None
    value = int(digits)
    if sign == "-":
        value = -value
    if sign == "+":
        value = +value
    return value


# 可重试失败的失败原因关键字：4 人房间解散/匹配超时等属外部原因，自动重试；
# 其余（结算/阶段/提权/OCR 等需人工或环境干预）一律立即停止。
RETRYABLE_FAILURES = ("匹配未完成", "匹配失败", "匹配超时")


def classify_round_failure(reason: str) -> str:
    """把单轮失败原因分类为外部原因("retry")或脚本/人工原因("stop")。

    外部原因：匹配未完成（准备后房间解散 / 未进入对局）、匹配失败（回到初始界面）、
    匹配超时——这些由 4 人房间解散或超时造成，等待回到初始界面后可自动重试。
    其余原因（结算待人工确认、结算推进失败、阶段未推进、需要管理员权限、
    连续 OCR 失败等）需人或环境干预，必须停止整个序列。
    """
    return "retry" if any(k in (reason or "") for k in RETRYABLE_FAILURES) else "stop"


def should_keep_retrying(retries_used: int, limit: int) -> bool:
    """在已用掉 retries_used 次重试后，是否还应继续重试同一轮。

    limit <= 0 表示不限制重试次数（不推荐）；否则重试次数用尽（retries_used >= limit）
    即返回 False，触发整段停止。
    """
    return limit <= 0 or retries_used < limit


def _next_step_footer(lines: "list[OCRLine]") -> bool:
    """结算界面底部（cy>=0.75）是否有"下一步"按钮文本。

    容忍 RapidOCR 把按钮识别成近似文本：去空格/破折号分隔符后包含"下一步"即可
    （如 '下一步' / '下—步' / '下 一 步' 都算命中）。
    """
    sep = " \t\n\r—‐-–_"
    for line in lines:
        if line.cy < 0.75:
            continue
        joined = "".join(ch for ch in line.text if ch not in sep)
        if "下一步" in joined:
            return True
    return False


def settlement_ready_to_return(lines: "list[OCRLine]") -> tuple[bool, str]:
    """结算界面是否已就绪、可安全点击第二次"下一步"返回初始界面（语义化判定）。

    取代此前"纯像素稳定性"判定（结算界面有持续动画导致像素差异恒达不到阈值）。
    三者须同时满足：
      (1) 底部（cy>=0.75）出现"下一步"按钮（OCR 近似文本经去空格后包含即可）；
      (2) 存在主位标签"获拍者收益"/"获拍者花费"（cy 0.40~0.60），且其下方
          （同列、略低）有可解析为整数的金额；
      (3) 至少 2 个 `1P`~`4P` 徽章行（cy 0.60~0.75 一带）。
    返回 (就绪与否, 原因)。用于真实机第二次点击判定，也可离线单测。
    """
    import re

    if not lines:
        return False, "无 OCR 行"

    # (1) 底部下一步
    if not _next_step_footer(lines):
        return False, "底部未见'下一步'按钮"

    # (2) 主位物价标签 + 下方可解析金额
    label = next(
        (line for line in lines
         if ("获拍者收益" in compact_text(line.text) or "获拍者花费" in compact_text(line.text))
         and 0.40 <= line.cy <= 0.60),
        None,
    )
    if label is None:
        return False, "未见主位标签'获拍者收益/获拍者花费'"
    amount_ok = any(
        line is not label
        and label.cy < line.cy <= label.cy + 0.12
        and abs(line.cx - label.cx) <= 0.12
        and parse_signed_amount(line.text) is not None
        for line in lines
    )
    if not amount_ok:
        return False, "主位标签下方金额无法解析为整数"

    # (3) 至少 2 个 1P~4P 徽章
    badge = [line for line in lines if re.fullmatch(r"[1-4]p", compact_text(line.text))
             and 0.60 <= line.cy <= 0.75]
    if len(badge) < 2:
        return False, f"徽章行不足 2 个（现有 {len(badge)}）"

    return True, "下一步可见且主位金额与徽章齐全，可返回初始界面"


def parse_first_place_price(lines: "list[OCRLine]") -> tuple[int | None, str]:
    """从最终拍卖 HUD 解析 `1st` 档位金额（形如 `1st | 600,000`）。

    找左侧的 1st 标签，取其同一 y 行、紧邻右侧的第一个可解析整数金额作为当前最高价。
    找不到返回 (None, 原文)。只读解析，绝不触发任何出价动作。
    """
    import re

    first_lines = [l for l in lines if re.match(r"1st", compact_text(l.text))]
    if not first_lines:
        return None, ""
    fl = min(first_lines, key=lambda l: l.cx)  # 取最左侧的 1st 标签
    best = None
    best_raw = ""
    best_dist = float("inf")
    for l in lines:
        if l is fl:
            continue
        if abs(l.cy - fl.cy) > 0.035 or l.cx <= fl.cx:
            continue
        digits = "".join(ch for ch in l.text if ch.isdigit())
        if not digits:
            continue
        try:
            value = int(digits)
        except ValueError:
            continue
        dist = l.cx - fl.cx
        if dist < best_dist:
            best_dist = dist
            best = value
            best_raw = l.text
    return best, best_raw


def parse_my_bid_value(text: str) -> int | None:
    """从一行文本里解析"我的出价：600,000"的金额。不是该行返回 None。"""
    import re
    joined = compact_text(text)
    m = re.search(r"我的出价\s*[:：]?\s*([\d,]+)", joined)
    if not m:
        return None
    digits = m.group(1).replace(",", "")
    try:
        return int(digits)
    except ValueError:
        return None


def validate_bid_amount(value: int | None) -> int | None:
    """出价金额合理性校验：必须是 10,000 的整数倍且 ≥ 100,000，否则视为不可信读数。

    真机教训：OCR 会把「5,100,000」切成碎片只读到「5」，若直接采信会导致误判当前价极低
    而连续加价（实测被抬高到 810w/910w）。所有读数都必须先过这道校验。
    """
    if value is None:
        return None
    if value < 100000 or value > 100000000:
        return None
    if value % 10000 != 0:
        return None
    return value


def parse_bid_count(lines: "list[OCRLine]") -> int | None:
    """解析"可出价次数：4"里的剩余次数（真实提交一次会 5→4，是提交成功的硬证据）。"""
    import re
    for line in lines:
        joined = compact_text(line.text)
        if "可出价次数" not in joined:
            continue
        m = re.search(r"可出价次数\s*[:：]?\s*(\d+)", joined)
        if m:
            return int(m.group(1))
    return None


# 提交按钮（final_confirm 槽位）的两种文案：可提交 / 价格不足需加价。
CONFIRM_SLOT_OK = "确认出价"
CONFIRM_SLOT_RAISE = "提高"


def parse_confirm_slot_label(lines: "list[OCRLine]") -> str:
    """解析提交槽位（cx≈0.86, cy≈0.92）的按钮文案。

    真机实证：价格足以提交时该位置是「确认出价」；价格不足（不高于当前最高价）时
    变成「请提高出价」。用它作为"能否提交"的游戏侧权威判据，比读金额更可靠。
    返回原文（找不到返回空串）。注意要排除左侧的「最低出价」按钮。
    """
    best = ""
    best_dist = 1e9
    for line in lines:
        if line.cx < 0.72 or line.cy < 0.85:
            continue
        text = compact_text(line.text)
        if "出价" not in text:
            continue
        dist = abs(line.cx - 0.86)
        if dist < best_dist:
            best_dist = dist
            best = line.text
    return best


def detect_venue_from_confirm(lines: "list[OCRLine]") -> str | None:
    """从"匹配成功"弹窗（MATCH_CONFIRM）里的场次文字判定本轮真实场次。

    真机教训：HOME 界面的"选中卡描边"判定会抖动（结算返回点击可能误选相邻卡片），
    导致轮次间场次漂移。而匹配确认弹窗里会明确写出场次名（如"新贵场"），是权威依据。
    """
    label_to_key = {label: key for key, label in VENUE_KEY_TO_LABEL.items()}
    for line in lines:
        text = compact_text(line.text)
        for label, key in label_to_key.items():
            if label and label in text:
                return key
    return None


def find_dialog_confirm(lines: "list[OCRLine]") -> tuple[float, float] | None:
    """在弹窗里定位「确定」按钮的文字中心（归一化坐标）。找不到返回 None。

    弹窗的确定按钮位置会随弹窗类型/分辨率变化（实测房间异常 cy=0.583、出价被拒 cy=0.582），
    因此优先用 OCR 找到的「确定」文字中心来点，而不是写死坐标。
    """
    best = None
    for line in lines:
        if "确定" not in compact_text(line.text):
            continue
        if not (0.33 <= line.cx <= 0.67 and 0.35 <= line.cy <= 0.70):
            continue
        score = abs(line.cx - 0.5) + abs(line.cy - 0.55)
        if best is None or score < best[0]:
            best = (score, line.cx, line.cy)
    if best is None:
        return None
    return best[1], best[2]


def detect_selected_venue(image: np.ndarray) -> str | None:
    """在 HOME 帧用"选中卡描边"识别当前选中的场次。

    在三卡区域统计亮黄绿描边像素（R>150,G>170,B<120），最多者为选中。
    一个都没有（卡帧不对 / 识别不出）返回 None。
    """
    if image is None:
        return None
    h, w = image.shape[:2]
    best_key: str | None = None
    best_count = 0
    for key, (x0, x1) in VENUE_CARDS.items():
        px0 = max(0, int(x0 * w))
        px1 = min(w - 1, int(x1 * w))
        py0 = max(0, int(0.267 * h))
        py1 = min(h - 1, int(0.817 * h))
        if px1 <= px0 or py1 <= py0:
            continue
        region = image[py0:py1, px0:px1].astype(np.int32)
        B = region[:, :, 0]
        G = region[:, :, 1]
        R = region[:, :, 2]
        mask = (R > 150) & (G > 170) & (B < 120)
        count = int(mask.sum())
        if count > best_count:
            best_count, best_key = count, key
    if best_key is not None and best_count > 0:
        return best_key
    return None


def analyze_settlement_profit(lines: list["OCRLine"], image: np.ndarray) -> dict:
    """结算二次确认：定位自己列（头像带红底白色人影徽标）并解析其收益。

    识别依据（需求方确认）：徽标的**相对位置不固定**，不能靠"红圈固定方位"或
    "缺哪个 P"来判自己——自己也会带 P 编号（样例图自己是 1P）。稳定特征是图标
    本身：**红底圆盘 + 内部白色人形剪影**。因此对每一列 OCR 徽章 (cx, cy) 定义
    **放大的搜索框**（cx±0.05，cy 从 badge_cy-0.16 到 badge_cy-0.005），在框内取
    "红底圆盘"掩码做连通域，对面积≥30 的斑块检查其外接矩形内白色/近白像素占比
    （>0.05，证明红盘里有白色人影图案），列得分 = 通过斑块的 面积×白色占比 最大值。

    也解析主位"获拍者收益"。返回 dict：
      {
        'columns': [{'label','cx','cy','red_px','blobs','max_blob_area',
                     'white_ratio','score','amount','amount_text'}],
        'own_found': bool, 'own_label': str|None, 'own_profit': int|None,
        'main_found': bool, 'main_profit': int|None, 'main_text': str|None,
        'settlement_profit': int|None    # 若定位不到自己则退用 main_profit
      }
    """
    import re

    result: dict = {
        "columns": [],
        "own_found": False,
        "own_label": None,
        "own_profit": None,
        "main_found": False,
        "main_profit": None,
        "main_text": None,
        "settlement_profit": None,
    }

    h = w = 0
    if image is not None:
        h, w = image.shape[:2]

    # 1) 找徽章行：优先用 OCR 的 ^[1-4]P$ 行（按 cy 聚类，取列数最多的行）。
    #    每列用其徽章的 (cx, badge_cy) 定义列位置。
    badge_lines = [line for line in lines if re.fullmatch(r"[1-4]p", compact_text(line.text))]
    row_cy = None
    if badge_lines:
        groups: dict[float, list] = {}
        for line in badge_lines:
            groups.setdefault(round(line.cy, 3), []).append(line)
        row = max(groups.values(), key=len)
        row_cy = row[0].cy
    else:
        row_cy = 0.69  # 无 OCR 徽章行时的兜底：徽标大致在该 y 附近

    # 2) 候选列：OCR 徽章行按 cx 排序去重（同一徽章行内的各列）。
    columns: list[dict] = []
    if badge_lines:
        for line in sorted(badge_lines, key=lambda x: x.cx):
            if abs(line.cy - row_cy) <= 0.02 and not any(
                    abs(line.cx - c["cx"]) < 0.02 for c in columns):
                columns.append({"cx": line.cx, "label": str(line.text).strip()})
    if not columns:
        return result
    for idx, col in enumerate(columns, start=1):
        if not col["label"]:
            col["label"] = f"{idx}P"

    # 3) 对每一列在放大搜索框内做红底圆盘连通域 + 白色人形占比打分。
    #    搜索框：cx±0.05、cy 从 badge_cy-0.16 到 badge_cy-0.005（不假设徽标固定方位）。
    for col in columns:
        col["cy"] = row_cy
        red_px = 0
        blob_count = 0
        max_area = 0
        best_white_ratio = 0.0
        best_score = 0.0
        if w > 0:
            x0 = max(0, int((col["cx"] - 0.05) * w))
            x1 = min(w - 1, int((col["cx"] + 0.05) * w))
            y0 = max(0, int((row_cy - 0.16) * h))
            y1 = min(h - 1, int((row_cy - 0.005) * h))
            if x1 > x0 and y1 > y0:
                region = image[y0:y1, x0:x1]
                B = region[:, :, 0].astype(np.int32)
                G = region[:, :, 1].astype(np.int32)
                R = region[:, :, 2].astype(np.int32)
                red_mask = (R > 140) & (G < 90) & (B < 90)
                red_px = int(red_mask.sum())
                # 红底圆盘连通域（8 邻接），只保留面积 ≥ 30 的斑块。
                nlabels, labels, stats, _centroids = cv2.connectedComponentsWithStats(
                    red_mask.astype(np.uint8), connectivity=8)
                for lbl in range(1, nlabels):
                    area = int(stats[lbl, cv2.CC_STAT_AREA])
                    if area < 30:
                        continue
                    blob_count += 1
                    if area > max_area:
                        max_area = area
                    lft = int(stats[lbl, cv2.CC_STAT_LEFT])
                    top = int(stats[lbl, cv2.CC_STAT_TOP])
                    bwidth = int(stats[lbl, cv2.CC_STAT_WIDTH])
                    bheight = int(stats[lbl, cv2.CC_STAT_HEIGHT])
                    sub = region[top:top + bheight, lft:lft + bwidth]
                    sB = sub[:, :, 0].astype(np.int32)
                    sG = sub[:, :, 1].astype(np.int32)
                    sR = sub[:, :, 2].astype(np.int32)
                    white = (sR > 200) & (sG > 200) & (sB > 200)
                    white_ratio = float(white.sum()) / max(1, int(sub.shape[0] * sub.shape[1]))
                    # 白色/近白像素占比 > 0.05 证明红盘里有白色人形剪影图案。
                    if white_ratio > 0.05:
                        score = area * white_ratio
                        if score > best_score:
                            best_score = score
                            best_white_ratio = white_ratio
        col["red_px"] = red_px
        col["blobs"] = blob_count
        col["max_blob_area"] = max_area
        col["white_ratio"] = best_white_ratio
        col["score"] = best_score

        # 徽章口令下方金额。
        amount = None
        amount_text = ""
        for line in lines:
            if abs(line.cx - col["cx"]) > 0.04:
                continue
            if row_cy + 0.015 <= line.cy <= row_cy + 0.06:
                parsed = parse_signed_amount(line.text)
                if parsed is not None:
                    amount = parsed
                    amount_text = line.text
                    break
        col["amount"] = amount
        col["amount_text"] = amount_text
        result["columns"].append(col)

    # 4) 自己的徽标：列得分最高且 >= 次高列 2 倍、且绝对得分 >= 30；
    #    否则判"无法定位自己"，不做二次确认（不瞎判）。
    scores = [c["score"] for c in result["columns"]]
    if len(scores) >= 2:
        sorted_scores = sorted(scores, reverse=True)
        if sorted_scores[0] >= 30 and sorted_scores[0] >= 2 * sorted_scores[1]:
            own_col = max(result["columns"], key=lambda c: c["score"])
            result["own_found"] = True
            result["own_label"] = own_col["label"]
            result["own_profit"] = own_col["amount"]
            result["settlement_profit"] = own_col["amount"]
    elif len(scores) == 1 and scores[0] >= 30:
        own_col = result["columns"][0]
        result["own_found"] = True
        result["own_label"] = own_col["label"]
        result["own_profit"] = own_col["amount"]
        result["settlement_profit"] = own_col["amount"]

    # 5) 解析主位"获拍者收益"（自己是获拍者、位于左上主位时的兜底口径）。
    label_line = next(
        (line for line in lines if "获拍者收益" in compact_text(line.text) and 0.40 <= line.cy <= 0.60),
        None,
    )
    if label_line is not None:
        label_cy = label_line.cy
        main_amount = None
        main_text = ""
        for line in lines:
            if abs(line.cx - label_line.cx) > 0.10:
                continue
            if 0.02 <= line.cy - label_cy <= 0.07:
                parsed = parse_signed_amount(line.text)
                if parsed is not None:
                    main_amount = parsed
                    main_text = line.text
                    break
        result["main_found"] = main_amount is not None
        result["main_profit"] = main_amount
        result["main_text"] = main_text

    if not result["own_found"] and result["main_found"]:
        result["settlement_profit"] = result["main_profit"]
    return result


class ScreenOCR:
    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.engine = RapidOCR()
        self.sct = mss.mss()
        self.monitor = self.sct.monitors[1]  # primary monitor
        self._region_px = self._calc_region()

    def _calc_region(self) -> tuple[int, int, int, int]:
        rx, ry, rw, rh = self.config.get("game_region", [0, 0, 1, 1])
        m = self.monitor
        left = int(m["left"] + m["width"] * float(rx))
        top = int(m["top"] + m["height"] * float(ry))
        width = int(m["width"] * float(rw))
        height = int(m["height"] * float(rh))
        width = max(1, min(width, int(m["left"] + m["width"] - left)))
        height = max(1, min(height, int(m["top"] + m["height"] - top)))
        return left, top, width, height

    @property
    def region_px(self) -> tuple[int, int, int, int]:
        return self._region_px

    def capture(self) -> np.ndarray:
        left, top, width, height = self._region_px
        failures = []
        try:
            shot = ImageGrab.grab(bbox=(left, top, left + width, top + height))
            image = cv2.cvtColor(np.asarray(shot.convert("RGB")), cv2.COLOR_RGB2BGR)
            if int(image.max()) > 2:
                return image
            failures.append("PIL 截图为全黑")
        except Exception as exc:
            failures.append(f"PIL 截图失败：{exc}")

        try:
            shot = np.asarray(self.sct.grab({"left": left, "top": top, "width": width, "height": height}))
            image = cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)
            if int(image.max()) > 2:
                return image
            failures.append("MSS 截图为全黑")
        except Exception as exc:
            failures.append(f"MSS 截图失败：{exc}")
        raise RuntimeError("；".join(failures))

    def recognize(self, image: np.ndarray) -> list[OCRLine]:
        result, _ = self.engine(image)
        lines: list[OCRLine] = []
        if not result:
            return lines
        h, w = image.shape[:2]
        min_conf = float(self.config.get("ocr_min_confidence", 0.38))
        for item in result:
            try:
                box, text, score = item
                score = float(score)
                if score < min_conf:
                    continue
                pts = np.asarray(box, dtype=float)
                cx = float(np.mean(pts[:, 0]) / max(1, w))
                cy = float(np.mean(pts[:, 1]) / max(1, h))
                cleaned = str(text).strip()
                if cleaned:
                    lines.append(OCRLine(cleaned, score, cx, cy))
            except Exception:
                continue
        return lines

    def make_frame(self) -> FrameResult:
        image = self.capture()
        lines = self.recognize(image)
        state = classify_state(lines)
        summary = " | ".join(x.text for x in lines[:16])
        return FrameResult(image, lines, state, summary)

    def click_relative(self, point_name: str) -> tuple[int, int]:
        points = self.config.get("points", DEFAULT_CONFIG["points"])
        px, py = points[point_name]
        left, top, width, height = self._region_px
        x = int(left + width * float(px))
        y = int(top + height * float(py))
        # 为什么不能用 pyautogui.click：它的按下与松开间隔约 0ms，实测游戏 UI
        # 完全不响应（匹配/准备/继续/结算按钮都点不动）。
        # 实测可用方式：SetCursorPos 物理移动光标 → mouseDown → 保持约 0.12 秒 →
        # mouseUp（见 README「已实现策略」的实测依据）。因此生产代码走这条路径。
        # 注意 user32.SetCursorPos 的参数必须显式声明为两个 c_int，
        # 否则默认 c_int 截断会导致移动失败。
        try:
            user32 = ctypes.windll.user32
            user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
            user32.SetCursorPos.restype = wintypes.BOOL
            if not user32.SetCursorPos(int(x), int(y)):
                logging.warning("SetCursorPos (%d,%d) 返回 False（可能受 UIPI 拦截）", x, y)
        except Exception:
            logging.exception("SetCursorPos (%d,%d) 失败", x, y)
        time.sleep(0.05)
        hold = max(0.05, float(self.config.get("click_hold_seconds", 0.12)))
        pyautogui.mouseDown()
        time.sleep(hold)
        pyautogui.mouseUp()
        return x, y

    def click_at_ratio(self, cx: float, cy: float) -> tuple[int, int]:
        """按相对 game_region 的归一化坐标点击（用于 OCR 定位到的弹窗按钮）。

        与 click_relative 相同的注入方式：SetCursorPos → mouseDown → 保持 → mouseUp。
        """
        left, top, width, height = self._region_px
        x = int(left + width * float(cx))
        y = int(top + height * float(cy))
        try:
            user32 = ctypes.windll.user32
            user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
            user32.SetCursorPos.restype = wintypes.BOOL
            user32.SetCursorPos(int(x), int(y))
        except Exception:
            logging.exception("SetCursorPos (%d,%d) 失败", x, y)
        time.sleep(0.05)
        hold = max(0.05, float(self.config.get("click_hold_seconds", 0.12)))
        pyautogui.mouseDown()
        time.sleep(hold)
        pyautogui.mouseUp()
        self.park_cursor()
        return x, y

    def park_cursor(self) -> tuple[int, int]:
        """把光标移回中性位置（不点击），避免悬停高亮/tooltip 干扰后续截图与 OCR。

        位置取 config 的 `neutral_cursor`（相对 game_region，默认顶部中间），该处没有任何
        可点按钮，鼠标停在那里不会改变界面状态。
        """
        pts = self.config.get("neutral_cursor", DEFAULT_CONFIG["neutral_cursor"])
        left, top, width, height = self._region_px
        x = int(left + width * float(pts[0]))
        y = int(top + height * float(pts[1]))
        try:
            user32 = ctypes.windll.user32
            user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
            user32.SetCursorPos.restype = wintypes.BOOL
            user32.SetCursorPos(int(x), int(y))
        except Exception:
            logging.exception("光标归位 (%d,%d) 失败", x, y)
        return x, y


def classify_state(lines: list[OCRLine]) -> str:
    """Use OCR text plus approximate UI zones; do not infer from a single vague word."""
    if not lines:
        return "UNKNOWN"

    conf_lines = [x for x in lines if x.score >= float(CONFIG.get("ocr_min_confidence", 0.38))]
    top_texts = [x.text for x in conf_lines if x.cy <= 0.24]
    bottom_texts = [x.text for x in conf_lines if x.cy >= 0.68]
    all_texts = [x.text for x in conf_lines]
    all_joined = compact_text("".join(all_texts))
    top_joined = compact_text("".join(top_texts))
    bottom_joined = compact_text("".join(bottom_texts))

    # 弹窗类（半透明遮罩，背后的界面文字仍可见，必须优先判定）。
    # 真机 2026-12-07 观测到三种：
    #   1) "房间出现问题，双端不一致" + 确定
    #   2) "出价过低，请按最新价格重新出价" + 确定
    #   3) 网络问题相关提示 + 确定
    if "确定" in all_joined:
        if "出价过低" in all_joined or "请按最新价格" in all_joined:
            return "BID_REJECTED"
        room_error_markers = ("房间出现问题", "双端不一致", "房间异常",
                              "连接异常", "网络异常", "网络问题", "网络连接", "连接失败")
        if any(marker in all_joined for marker in room_error_markers):
            return "ROOM_ERROR"

    # 竞拍成功后的「研究站仓库」遴选界面（真机 2026-12-08 new_bug_1208.png 观测）：
    # 提示"非研究站所需物品已转化为竞拍硬币"，底部是「前往仓库 / 下一步」两个按钮。
    # 只需点「下一步」继续；必须排在结算判定之前，因为该界面同样含"下一步"字样。
    if any(k in all_joined for k in ("前往仓库", "研究站仓库", "研究站所需")):
        return "STOCKROOM"

    # Result overlay: require both a result marker and a next-step label.
    # RapidOCR may garble stylized Chinese in the result card, but the yellow
    # DEBRIEF tab is a reliable localized visual marker in 16:9 game captures.
    result_markers = ("bidlost", "bidwon", "竞拍结算", "拍卖结算", "最终结果")
    has_result_marker = any(marker in all_joined for marker in result_markers)
    has_next_step = "下一步" in all_joined or "下一步" in bottom_joined
    has_debrief_tab = any(
        "debrief" in compact_text(line.text) and 0.68 <= line.cx <= 0.86 and 0.20 <= line.cy <= 0.46
        for line in conf_lines
    )
    if (has_result_marker and has_next_step) or (has_debrief_tab and has_next_step):
        return "SETTLEMENT"

    # Phase name must be found in the top band, reducing accidental body-text matches.
    if any(k in top_joined for k in ("出价阶段", "最终拍卖")):
        return "FINAL_AUCTION"
    if any(k in top_joined for k in ("抢拍阶段", "提前竞拍")):
        return "RUSH_AUCTION"
    if "线索拍卖" in top_joined:
        return "CLUE_AUCTION"
    if "公共线索" in top_joined:
        return "PUBLIC_CLUE"
    if any(k in top_joined for k in ("线索购买", "个人线索")):
        return "PERSONAL_CLUE"

    # Match confirmation overlay contains both action labels near its lower area.
    if ("匹配成功" in all_joined and ("准备" in all_joined or "拒绝" in all_joined)) or (
        "准备" in bottom_joined and "拒绝" in bottom_joined
    ):
        return "MATCH_CONFIRM"

    # Home requires the match button in the lower-right area and a scene label.
    match_button = any("匹配" in compact_text(x.text) and x.cx >= 0.65 and x.cy >= 0.72 for x in conf_lines)
    scene_names = sum(1 for scene in ("大众场", "新贵场", "富豪场") if scene in all_joined)
    if match_button and (scene_names >= 1 or "拍卖大亨" in all_joined):
        return "HOME"

    return "UNKNOWN"


class AutomationWorker(threading.Thread):
    def __init__(self, app: "AuctionApp", dry_run: bool):
        super().__init__(daemon=True)
        self.app = app
        self.dry_run = dry_run
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.ocr: ScreenOCR | None = None
        self.started_at = time.time()
        self.match_started_at: float | None = None
        self.game_confirmed = False
        self.game_phase_seen = False
        self.match_ready_at: float | None = None
        self.last_phase_action: str | None = None
        self.phase_action_started_at: float | None = None
        self.unknown_since: float | None = None
        self.room_error_count = 0
        self.settlement_stage = 0  # 0=not skipped; 1=skip clicked, waiting ready; 2=return clicked
        self.settlement_started_at: float | None = None
        self.settlement_ready_at: float | None = None  # 文本就绪首次满足的采样时刻
        self.settlement_return_clicked_at: float | None = None
        self.previous_settlement_crop: np.ndarray | None = None
        self.stable_samples = 0
        self.home_after_settlement = False
        self.last_state = "UNKNOWN"
        self.previous_state = "UNKNOWN"

        # 轮次循环
        self.round_target = effective_round_target(CONFIG.get("run_count", 1))
        self.rounds_done = 0
        # 失败重试计数：retry_used 是当前轮的连续重试次数（本轮成功后清零）；
        # attempt_used 是本次运行累计的"失败尝试"次数（含已重试的，全局累计，用于总上限防死循环）。
        self.retry_used = 0
        self.attempt_used = 0
        self.round_total_profit = 0
        self.round_started_at: float = time.time()
        self.round_venue_label = ""
        # 每轮开始时识别到的选中场次 key（用于出价门禁 / 误换场恢复）。None=未识别到。
        self.round_venue_key: str | None = None

        # 每轮收益状态（进入匹配前/结算回到 HOME 后）
        self.start_balance: int | None = None
        self.end_balance: int | None = None
        self.round_profit: int | None = None
        self.round_profit_raw: str = ""
        self.settlement_profit: int | None = None
        self.settlement_own_found: bool = False
        self.settlement_main_text: str = ""
        self.settlement_mismatch: bool = False
        self.bid_target_eff: int | None = None
        self.bid_result: str = "未出价"
        self.venue_detected: str | None = None
        self.round_entry_fee: int | None = None

        # 出价流程（每轮最多一次，仅在 FINAL_AUCTION，仅富豪场）
        self.bid_done = False

        # 看门狗
        self.round_stall_state: str | None = None
        self.round_stall_since: float | None = None
        self.settlement_return_deadline: float | None = None
        self.last_heartbeat_at: float = time.time()
        self.ocr_fail_streak = 0

        # 每轮结束标记
        self.round_finished_reason: str | None = None  # None=正常完成；字符串=失败原因

    def request_stop(self):
        self.stop_event.set()

    def set_paused(self, paused: bool):
        if paused:
            self.pause_event.set()
        else:
            self.unknown_since = None
            self.pause_event.clear()

    def _reset_round_state(self):
        """每轮开始前重置单轮相关状态。"""
        self.match_started_at = None
        self.game_confirmed = False
        self.game_phase_seen = False
        self.match_ready_at = None
        self.last_phase_action = None
        self.phase_action_started_at = None
        self.unknown_since = None
        self.settlement_stage = 0
        self.settlement_started_at = None
        self.settlement_ready_at = None
        self.settlement_return_clicked_at = None
        self.previous_settlement_crop = None
        self.stable_samples = 0
        self.home_after_settlement = False
        self.start_balance = None
        self.end_balance = None
        self.round_profit = None
        self.round_profit_raw = ""
        self.settlement_profit = None
        self.settlement_own_found = False
        self.settlement_main_text = ""
        self.settlement_mismatch = False
        self.bid_target_eff = None
        self.bid_result = "未出价"
        self.venue_detected = None
        self.round_venue_key = None
        self.round_entry_fee = None
        self.bid_done = False
        self.round_stall_state = None
        self.round_stall_since = None
        self.settlement_return_deadline = None
        self.round_finished_reason = None
        self.round_started_at = time.time()

    def _ui(self, **data: Any):
        self.app.events.put(data)

    def _sleep_interruptible(self, seconds: float):
        end = time.time() + seconds
        while time.time() < end and not self.stop_event.is_set():
            if self.pause_event.is_set():
                time.sleep(0.15)
                end += 0.15
            else:
                time.sleep(0.05)

    def _click(self, name: str, description: str):
        if self.dry_run:
            self._ui(status=f"仅识别模式：应执行 {description}（未点击）", detail=f"计划动作：{description}")
            logging.info("DRY RUN: %s", description)
            return
        assert self.ocr is not None
        x, y = self.ocr.click_relative(name)
        logging.info("点击 %s at (%d,%d)", description, x, y)
        self._ui(status=f"已执行：{description}", detail=f"点击屏幕坐标 ({x}, {y})")
        # 点完立刻把光标移回中性位置：避免鼠标悬停在按钮上产生高亮/tooltip，
        # 干扰下一次截图 OCR（用户指出：悬停会影响二次判定）。
        self.ocr.park_cursor()
        self._sleep_interruptible(float(CONFIG.get("click_delay_seconds", 0.25)))

    def _click_dialog_confirm(self, frame, label: str) -> bool:
        """点弹窗的「确定」：优先用 OCR 定位到的按钮中心，找不到退回配置坐标。"""
        if self.dry_run:
            return False
        pos = find_dialog_confirm(frame.lines)
        if pos is not None:
            x, y = self.ocr.click_at_ratio(pos[0], pos[1])
            logging.info("点击 %s 的「确定」(OCR 定位) at (%d,%d)", label, x, y)
            self._ui(status=f"已点击：{label} 的「确定」(OCR 定位)", detail=f"点击屏幕坐标 ({x}, {y})")
            self._sleep_interruptible(float(CONFIG.get("click_delay_seconds", 0.25)))
            return True
        self._click("dialog_confirm", f"{label}：确定")
        return True

    # 只有"需要人看"的硬故障才存调试图。匹配被解散/进对局超时/阶段未推进这类常规失败
    # 不再存——否则一次长跑会攒出上百张 3MB 的 png（实测 66 张 = 195MB）。
    DEBUG_SAVE_REASONS = frozenset({
        "unknown", "stall_timeout", "round_timeout", "venue_recover_failed",
        "settlement_unstable", "settlement_return_timeout", "room_error_repeated",
        "ocr_fail",
    })
    DEBUG_KEEP_LATEST = 6

    def _save_debug(self, image: np.ndarray, reason: str):
        if not CONFIG.get("debug_save_screenshots", True):
            return
        if reason not in self.DEBUG_SAVE_REASONS:
            logging.info("跳过调试截图（常规失败，不落盘）：%s", reason)
            return
        if image is None:
            return
        try:
            stamp = time.strftime("%Y%m%d_%H%M%S")
            path = APP_DIR / f"debug_{stamp}_{reason}.png"
            # cv2.imwrite fails silently on paths containing non-ASCII (e.g. Chinese)
            # characters, so encode to bytes first and write them out directly.
            ok, buf = cv2.imencode(".png", image)
            if not ok:
                logging.warning("保存调试截图失败：imencode 返回 False（%s）", reason)
                return
            buf.tofile(str(path))
            logging.info("保存调试截图：%s", path.name)
            self._prune_debug_files()
        except Exception:
            logging.exception("保存调试截图失败")

    def _prune_debug_files(self):
        """只保留最近 DEBUG_KEEP_LATEST 张调试图，避免长期运行堆满磁盘。"""
        try:
            files = sorted(APP_DIR.glob("debug_*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in files[self.DEBUG_KEEP_LATEST:]:
                try:
                    old.unlink()
                    logging.info("清理旧调试截图：%s", old.name)
                except Exception:
                    pass
        except Exception:
            logging.exception("清理调试截图失败")

    # ------------------------------------------------------------------
    # 收益统计 CSV
    # ------------------------------------------------------------------
    @staticmethod
    def _csv_path() -> Path:
        return APP_DIR / "收益统计.csv"

    def _ensure_csv_header(self):
        path = self._csv_path()
        try:
            if not path.exists():
                path.write_text(
                    "时间,轮次,场次,入场费,开始余额,结束余额,本轮收益,结算二次确认,出价目标,出价结果,备注\n",
                    encoding="utf-8-sig",
                )
        except Exception:
            logging.exception("写入收益统计表头失败")

    def _append_csv_round(self, remark: str = "", round_no: int | None = None):
        try:
            self._ensure_csv_header()
            row = [
                time.strftime("%Y-%m-%d %H:%M:%S"),
                # 轮次列：当前正在跑/刚跑完的这一轮 = rounds_done + 1
                # （正常完成轮在 _finalize_round 里先自增并显式传 round_no；
                #  中止/打断/失败轮不自增，这里默认补 +1，避免首轮写 0）。
                str(round_no if round_no is not None else (self.rounds_done + 1)),
                self.round_venue_label or "",
                "" if self.round_entry_fee is None else str(self.round_entry_fee),
                "" if self.start_balance is None else str(self.start_balance),
                "" if self.end_balance is None else str(self.end_balance),
                "" if self.round_profit is None else (str(self.round_profit) + self._profit_mark()),
                "" if self.settlement_profit is None else str(self.settlement_profit),
                "" if self.bid_target_eff is None else str(self.bid_target_eff),
                self.bid_result,
                (remark + ("；口径不一致" if self.settlement_mismatch else "")).strip("；"),
            ]
            import csv
            path = self._csv_path()
            try:
                with path.open("a", encoding="utf-8-sig", newline="") as fh:
                    csv.writer(fh).writerow(row)
            except PermissionError:
                # 常见原因：用户正在用 Excel/WPS 打开该 CSV（Windows 独占写锁）。
                # 兜底改写到带时间戳的备用文件，保证收益数据不丢。
                fallback = path.with_name(
                    f"{path.stem}_备用_{time.strftime('%Y%m%d_%H%M%S')}{path.suffix}")
                logging.warning("收益统计.csv 被占用（可能被 Excel/WPS 打开），改写到 %s", fallback.name)
                self._ui(detail=f"收益统计.csv 被占用，本行已写入 {fallback.name}")
                with fallback.open("a", encoding="utf-8-sig", newline="") as fh:
                    csv.writer(fh).writerow(row)
        except Exception:
            logging.exception("追加收益统计行失败")

    def _profit_mark(self) -> str:
        if self.round_profit_raw and isinstance(self.round_profit_raw, str) and not self.round_profit_raw.isdigit():
            return " (OCR原文:%s)" % self.round_profit_raw
        return ""

    # ------------------------------------------------------------------
    # 余额读取 / 结算二次确认
    # ------------------------------------------------------------------
    def _read_balance(self, lines) -> tuple[int | None, str]:
        value, raw = extract_balance_from_lines(lines)
        if value is None:
            return None, raw
        prev = self.start_balance if self.end_balance is None else self.end_balance
        if prev is not None:
            allowed = max(2_000_000, abs(prev) * 0.05)
            if abs(value - prev) > allowed:
                # OCR 不可信：保留原文，标记本轮收益为"未知(OCR不可信)"，不算账。
                # _profit_mark()/_round_profit_display() 会用该标记把原文写进 CSV/GUI 备注。
                self.round_profit_raw = "未知(OCR不可信):" + raw
                logging.warning("余额与上一读数差异过大（原 %s 新 %s 原文 %s），标记 OCR 不可信",
                                prev, value, raw)
                return value, raw
        return value, raw

    def _refresh_start_balance(self, lines):
        value, raw = self._read_balance(lines)
        if value is not None:
            self.start_balance = value
            self._ui(balance=str(value))
            logging.info("记录本轮开始余额：%s (OCR原文:%s)", value, raw)

    def _finalize_round_profit(self):
        """结算回到 HOME 后：记录 end_balance 并计算本轮收益。"""
        if self.start_balance is not None and self.end_balance is not None:
            self.round_profit = self.end_balance - self.start_balance
        else:
            self.round_profit = None
            self.round_profit_raw = "未知（收不齐余额）"

    def _run_settlement_second_confirm(self, lines, image):
        """结算界面第二次进入后调用：定位自己列读取结算二次确认收益。"""
        analysis = analyze_settlement_profit(lines, image)
        self.settlement_own_found = bool(analysis["own_found"])
        self.settlement_profit = analysis["settlement_profit"]
        self.settlement_main_text = analysis["main_text"] or ""
        if analysis["own_found"]:
            logging.info(
                "结算二次确认：自己列 %s 收益 %s（红底徽标列；三列红底像素 %s）",
                analysis["own_label"], analysis["own_profit"],
                [c["red_px"] for c in analysis["columns"]],
            )
            if self.round_profit is not None and analysis["own_profit"] is not None \
                    and analysis["own_profit"] != self.round_profit:
                self.settlement_mismatch = True
                logging.warning("结算二次确认与主口径不一致：主口径 %s vs 二次确认 %s",
                                self.round_profit, analysis["own_profit"])
        else:
            logging.info(
                "结算二次确认：未定位到自己列，改用主位获拍者收益 %s（原文 %s）",
                analysis["main_profit"], analysis["main_text"],
            )

    # ------------------------------------------------------------------
    # 富豪场出价流程（每轮最多一次，仅在 FINAL_AUCTION）
    # ------------------------------------------------------------------
    def _current_bid_value(self, lines) -> tuple[int | None, str]:
        """OCR 读"我的出价：600,000"行的当前值。读不到返回 (None, 原文)。"""
        for line in lines:
            value = parse_my_bid_value(line.text)
            if value is not None:
                return value, line.text
        return None, ""

    def _read_my_bid_once(self, image, lines) -> int | None:
        """一次双通道读数：整帧 OCR 行解析 + 「我的出价」固定位置裁剪放大 OCR。

        固定窗（cx 0.66~0.90、cy 0.625~0.670）优先，因为它是该字段的固定落点、放大后更准；
        两路都拿到但不一致时记警告并采用固定窗值；只有一路可用就用那一路。
        """
        v_line, _raw = self._current_bid_value(lines)
        v_line = validate_bid_amount(v_line)
        v_box = None
        if image is not None:
            try:
                v_box = self._fixed_box_read_bid(image)
            except Exception:
                logging.exception("固定窗读取我的出价失败")
                v_box = None
        if v_box is not None and v_line is not None:
            if v_box != v_line:
                logging.warning("我的出价读数不一致：整帧=%d 固定窗=%d，采用固定窗值", v_line, v_box)
            return v_box
        if v_box is not None:
            return v_box
        return v_line

    def _read_my_bid(self, image, lines, attempts: int = 4) -> int | None:
        """稳健读取"我的出价"当前值：重试 + **连续两次读数一致**才采纳。

        真机教训一：整帧 OCR 会读不到这行小字 → 双通道（整帧 + 固定窗裁剪放大）。
        真机教训二：点完按钮后立刻取帧会读到点击前的旧值，导致多点一次 +50w 甚至顶到上限
        → 因此要求**连续两次读数相同**才算稳定值（不稳定就再等再读）。
        仍读不到返回 None（调用方据此放弃本轮出价，绝不盲点）。
        """
        cur_image = image
        cur_lines = lines
        last_value = None
        for attempt in range(1, max(1, attempts) + 1):
            if self.stop_event.is_set():
                return None
            value = self._read_my_bid_once(cur_image, cur_lines)
            if value is not None:
                if last_value is not None and value == last_value:
                    return value
                last_value = value
                logging.info("我的出价读数=%d（第 %d 次，待下一次确认是否稳定）", value, attempt)
            else:
                logging.warning("最终拍卖 我的出价第 %d/%d 次读取失败", attempt, attempts)
            if attempt < attempts:
                self._sleep_interruptible(0.5)
                try:
                    f = self.ocr.make_frame()
                    cur_lines, cur_image = f.lines, f.image
                except Exception:
                    pass
        if last_value is not None:
            logging.warning("我的出价读数未取得两次一致，采用最后一次读数 %d", last_value)
        return last_value

    def _fixed_box_read_bid(self, image) -> int | None:
        """"我的出价"固定位置二次判定：裁剪该字段、放大后 OCR，并把碎片按顺序拼回。

        真机教训：放大后 OCR 常把「我的出价：5,100,000」切成「我的出价：5」+「100,000」
        这类碎片，只解析第一片会得到 5（→ 误判当前价极低 → 疯狂加价到 810w/910w）。
        因此这里把该区域内所有识别文本**按 x 顺序拼接**后再解析，并做合理性校验
        （必须是 10,000 的整数倍且 ≥ 100,000），不合理的读数一律丢弃。
        """
        if image is None:
            return None
        h, w = image.shape[:2]
        x0, x1 = int(w * 0.62), int(w * 0.94)
        y0, y1 = int(h * 0.618), int(h * 0.678)
        crop = image[max(0, y0):min(h, y1), max(0, x0):min(w, x1)]
        if crop.size == 0:
            return None
        big = cv2.resize(crop, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)
        result, _ = self.ocr.engine(big)
        if not result:
            return None
        parts = []
        for item in result:
            try:
                box, text, score = item
            except Exception:
                continue
            if float(score) < 0.3:
                continue
            xs = [float(p[0]) for p in np.asarray(box, dtype=float)]
            parts.append((min(xs) if xs else 0.0, str(text)))
        if not parts:
            return None
        parts.sort(key=lambda kv: kv[0])
        joined = "".join(text for _x, text in parts)
        return validate_bid_amount(parse_my_bid_value(joined))

    def _crop_read_bid_value(self, image) -> int | None:
        """把"我的出价"区域裁出来放大 2.5 倍再 OCR，专治小字漏识。

        区域取 cx 0.58~0.94、cy 0.60~0.71（真机 OCR：「我的出价：3,100,000」位于
        cx≈0.772、cy≈0.646）。
        """
        if image is None:
            return None
        h, w = image.shape[:2]
        x0, x1 = int(w * 0.58), int(w * 0.94)
        y0, y1 = int(h * 0.60), int(h * 0.71)
        crop = image[max(0, y0):min(h, y1), max(0, x0):min(w, x1)]
        if crop.size == 0:
            return None
        big = cv2.resize(crop, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
        result, _ = self.ocr.engine(big)
        if not result:
            return None
        for item in result:
            try:
                _box, text, _score = item
            except Exception:
                continue
            value = parse_my_bid_value(str(text))
            if value is not None:
                return value
        return None

    def _current_venue_key(self) -> str:
        """读 config bid.venue，并校验该场次是否存在；返回 venue key 或空串。"""
        bid_cfg = CONFIG.get("bid", {}) or {}
        key = str(bid_cfg.get("venue", ""))
        if key and key in (CONFIG.get("venues", {}) or {}):
            return key
        return ""

    def _final_auction_line_texts(self, lines):
        for line in lines:
            if line.cy >= 0.68 and line.cy <= 0.80 and "可出价次数" in compact_text(line.text):
                return line.text
        return ""

    def _bid_report(self, lines, post: bool) -> str:
        """记录出价后"我的出价/最高价/可出价次数"原文，作为成交与否判断依据。"""
        cur, cur_raw = self._current_bid_value(lines)
        parts = []
        if cur is not None:
            parts.append(f"我的出价={cur}")
        if cur_raw:
            parts.append(f"原文[{cur_raw}]")
        counts = self._final_auction_line_texts(lines)
        if counts:
            parts.append(f"可出价次数[{counts}]")
        joined = "；".join(parts)
        tag = "出价后复读" if post else "出价前"
        self._ui(detail=f"{tag}：{joined or '未识别到出价相关行'}")
        logging.info("最终拍卖 %s：%s", tag, joined or "未识别到出价相关行")
        return joined

    def _try_bid(self, frame):
        """在 FINAL_AUCTION 阶段尝试一次富豪场出价。返回 True 表示已完成本轮出价判断。

        场次门禁（B）：以本轮开始时识别到的选中场次（round_venue_key）为准，仅当其等于
        配置出价场次、且都能识别到时才允许出价；否则完全跳过出价（不点任何加减价/确认）。

        收敛与上限（D）：每次调节点击前都用最新一帧重新读"我的出价"——
          - 读不到 -> 立即中止出价，不点任何按钮；
          - pending == target_eff -> 进入确认；
          - pending > target_eff -> 用 minus_small 回调（次数按差值/step_small）；
          - pending < target_eff -> 按 plan_bid_clicks 的分解继续加。
        调节点击总次数上限 bid_max_adjust_clicks（默认 6），超限即中止出价；确认前再复检
        pending == target_eff，否则不确认。
        """
        bid_cfg = CONFIG.get("bid", {}) or {}
        if not bid_cfg.get("enabled", False):
            self.bid_done = True
            return True
        venue_key = self._current_venue_key()
        if not venue_key:
            self.bid_done = True
            self.bid_result = "未出价（未配置有效的出价场次 bid.venue）"
            return True

        # ---- B. 场次门禁：以本轮实际识别到的选中场次为准，绝不猜测 ----
        if not venue_allows_bid(self.round_venue_key, venue_key):
            gate_msg = venue_gate_reason(self.round_venue_key, venue_key)
            self.bid_done = True
            self.bid_result = gate_msg
            logging.info("场次门禁未通过：%s", gate_msg)
            self._ui(status=gate_msg, state="最终拍卖（跳过出价）",
                     detail=f"配置出价场次：{VENUE_KEY_TO_LABEL.get(venue_key, venue_key)}")
            return True

        # ---- 按配置场次取档位/门票/默认价（三个场次档位不同，必须分开）----
        venues = CONFIG.get("venues", {}) or {}
        venue = venues.get(venue_key) or {}
        try:
            step_small = int(venue["step_small"])
            step_large = int(venue["step_large"])
        except (KeyError, TypeError, ValueError):
            self.bid_done = True
            self.bid_result = f"未出价（场次 {venue_key} 未配置加价档位）"
            logging.warning(self.bid_result)
            self._ui(status=self.bid_result, state="最终拍卖（跳过出价）")
            return True
        target = int(bid_cfg.get("target") or venue.get("default_target") or 0)
        max_adjust_clicks = int(CONFIG.get("bid_max_adjust_clicks", 6))

        # 先读"我的出价"（= 进入最终拍卖时的起拍价）；读不到则放弃本轮出价（不点任何按钮）。
        cur = self._read_my_bid(frame.image, frame.lines)
        if cur is None:
            self.bid_done = True
            self.bid_result = REASON_NO_BID
            logging.warning(REASON_NO_BID)
            self._ui(status=REASON_NO_BID, state="最终拍卖（跳过出价）")
            return True

        # 保底价：场次配置里硬编码了就用作可行集锚点；没硬编码（None）就用实测起拍价学习。
        hard_base = venue.get("base_price")
        base = int(hard_base) if hard_base else int(cur)
        if not hard_base:
            logging.info("场次 %s 未硬编码保底价，用实测起拍价 %d 作为可行集锚点", venue_key, base)
        logging.info("场次 %s：起拍价=%d 当前出价=%d 档位(小/大)=%d/%d 目标=%d",
                     venue_key, base, cur, step_small, step_large, target)

        # 目标价低于起拍价/当前价：按策略不追价、一个按钮都不点、不提交。
        skip_reason = bid_skip_reason(target, base, cur)
        if skip_reason:
            self.bid_done = True
            self.bid_result = skip_reason
            logging.info("场次 %s 出价：%s", venue_key, skip_reason)
            self._ui(status=skip_reason, state="最终拍卖（未提交）")
            return True

        target_eff, _plan0, _reason0 = bid_plan(cur, target, base, step_small, step_large,
                                                max_adjust_clicks)
        self.bid_target_eff = target_eff
        if target_eff is not None and target_eff != target:
            self._ui(detail=f"目标价 %d 不在可行集，已就近取整为 %d" % (target, target_eff))
            logging.info("目标价 %d 不在可行集，就近取整为 %d", target, target_eff)

        total_clicks = 0
        # latest_lines 追踪最新一次 OCR 的"我的出价"，每次调节决策都基于最新帧。
        latest_lines = frame.lines
        latest_state = frame.state

        def _abort(msg: str) -> bool:
            self.bid_done = True
            self.bid_result = msg
            logging.warning("出价中止：%s；目标 %s", msg, target_eff)
            self._ui(status=msg, state="最终拍卖（跳过出价）")
            return True

        # ---- D. 收敛循环：读 -> 算 -> 点 -> 等 UI 刷新 -> 再读 ----
        latest_frame = frame
        while True:
            if self.stop_event.is_set():
                return _abort("出价流程被终止")
            cur_now = self._read_my_bid(latest_frame.image, latest_frame.lines)
            if cur_now is None:
                return _abort(REASON_NO_BID)
            logging.info("最终拍卖 我的出价读数=%s（目标 %s，已点调节 %d 次）",
                         cur_now, target_eff, total_clicks)
            if total_clicks == 0 and cur_now > target_eff:
                # 起拍价已被「抢拍」抬高（实测 460w/510w），目标价低于起拍价：
                # 按策略不追价——一个按钮都不点，直接放弃本轮出价。
                self.bid_done = True
                self.bid_result = (f"未提交：当前起拍价 {cur_now} 高于目标 {target_eff}"
                                   f"（疑似有人抢拍抬高保底，按策略不追价）")
                logging.info("富豪场出价：%s", self.bid_result)
                self._ui(status=self.bid_result, state="最终拍卖（未提交）")
                return True
            if cur_now == target_eff:
                break
            if cur_now > target_eff:
                # 调节后反而高于目标（读数异常/别人抬高）：立即中止，不点确认、不再回调，
                # 避免越加越高（实测曾被抬到 810w/910w）。
                return _abort(f"出价中止：当前出价 {cur_now} 已高于目标 {target_eff}，不再继续调节")
            remaining = max_adjust_clicks - total_clicks
            if remaining <= 0:
                return _abort("出价调节超限（超过 %d 次上限），放弃本轮出价" % max_adjust_clicks)
            _teff, click_plan, reason = bid_plan(cur_now, target, base, step_small, step_large,
                                                 remaining)
            if reason == REASON_OVER_CAP:
                return _abort("出价调节超限（超过 %d 次上限），放弃本轮出价" % max_adjust_clicks)
            if not click_plan:
                break
            for btn in click_plan:
                if self.stop_event.is_set():
                    return _abort("出价流程被终止")
                if latest_frame.state != "FINAL_AUCTION":
                    return _abort("出价中止（阶段已不是最终拍卖）")
                self._click(BID_POINT_NAMES[btn], f"出价调节：{btn}")
                total_clicks += 1
            # 等 UI 刷新后再抓帧：旧实现点完立刻抓帧，常读到点击前的旧值（真机教训）。
            self._sleep_interruptible(1.2)
            new_frame = self.ocr.make_frame()
            if new_frame.state != "FINAL_AUCTION":
                return _abort("出价后界面已离开最终拍卖")
            latest_frame = new_frame

        # ---- 提交校验：只用"刚读到目标价"的那一帧，立刻点确认（不再额外抓帧/复读）----
        # 真机教训：旧实现在这里又抓一帧 + 稳定读一次"我的出价"（各 1~3 秒），
        # 从"看到 310 万"到"点确认"常被拖到 5~8 秒，期间要么被别人加价、要么阶段结束，
        # 表现就是"明明点够了 310 万却没出价"。现在改为同帧判定后立刻点击。
        slot_label = parse_confirm_slot_label(latest_frame.lines)
        count_before = parse_bid_count(latest_frame.lines)
        logging.info("提交校验（同帧）：我的出价=%s 目标=%s 按钮=%r 可出价次数=%s",
                     cur_now, target_eff, slot_label, count_before)
        self._ui(detail=(f"提交校验（同帧）：我的出价 {cur_now} / 目标 {target_eff} / "
                         f"按钮 {slot_label or '未识别'} / 可出价次数 {count_before}"))

        if CONFIRM_SLOT_RAISE in compact_text(slot_label):
            # 游戏侧权威判据：价格不足，按钮变成「请提高出价」→ 按策略不追价、不提交。
            self.bid_done = True
            self.bid_result = (f"未提交：目标 {target_eff} 低于当前最高价"
                               f"（按钮为『{slot_label}』，按策略不追价）")
            logging.info("出价：%s", self.bid_result)
            self._ui(status=self.bid_result, state="最终拍卖（未提交）")
            return True

        # ---- 点一次确认出价，并用"可出价次数减少"验证是否真的提交（硬证据）----
        if self.stop_event.is_set():
            return _abort("出价流程被终止")
        self._bid_report(latest_frame.lines, post=False)
        self._click("final_confirm", "确认出价")
        self.bid_done = True
        submitted = False
        count_after = None
        last_frame = latest_frame
        for _ in range(6):
            self._sleep_interruptible(0.8)
            try:
                last_frame = self.ocr.make_frame()
            except Exception:
                continue
            count_after = parse_bid_count(last_frame.lines)
            label_after = parse_confirm_slot_label(last_frame.lines)
            price_after, _ = parse_first_place_price(last_frame.lines)
            logging.info("提交后校验：可出价次数 %s→%s 按钮=%r 最高价=%s",
                         count_before, count_after, label_after, price_after)
            if count_before is not None and count_after is not None and count_after < count_before:
                submitted = True
                self._bid_report(last_frame.lines, post=True)
                break
        if submitted:
            self.bid_result = (f"出价已提交 target={target_eff}"
                               f"（可出价次数 {count_before}→{count_after}）")
        else:
            self.bid_result = (f"出价未确认提交（可出价次数 {count_before}→{count_after}）"
                               f"，目标 {target_eff}")
        logging.info("富豪场出价结果：%s", self.bid_result)
        self._ui(status=self.bid_result, state="最终拍卖（已出价）")
        return True

    # ------------------------------------------------------------------
    # 看门狗
    # ------------------------------------------------------------------
    def _watchdog_round_timeout(self, image, now) -> bool:
        timeout = float(CONFIG.get("round_timeout_seconds", 720))
        if now - self.round_started_at > timeout:
            self._save_debug(image, "round_timeout")
            self.round_finished_reason = "单轮硬超时（%.0f 秒）" % timeout
            logging.error("单轮硬超时 %.0f 秒", timeout)
            return True
        return False

    def _watchdog_stall(self, image, state, now) -> bool:
        timeout = float(CONFIG.get("stall_timeout_seconds", 180))
        if state != "HOME":
            if self.round_stall_state != state:
                self.round_stall_state = state
                self.round_stall_since = now
            elif now - self.round_stall_since > timeout:
                self._save_debug(image, "stall_timeout")
                self.round_finished_reason = f"同一状态 {STATE_LABELS.get(state, state)} 连续停留 %.0f 秒" % timeout
                logging.error("状态 %s 连续停留 %.0f 秒，判定卡死", state, timeout)
                return True
        else:
            self.round_stall_state = None
            self.round_stall_since = None
        return False

    def _heartbeat(self, state, now):
        interval = float(CONFIG.get("heartbeat_interval_seconds", 30))
        if now - self.last_heartbeat_at >= interval:
            self.last_heartbeat_at = now
            # 心跳只在单轮进行中触发，当前正在跑的这一轮 = rounds_done + 1。
            progress = f"轮次 {self.rounds_done + 1}/{'∞' if self.round_target >= INFINITE_ROUNDS else self.round_target}"
            profit = "" if self.round_profit is None else f"，本轮收益 {self.round_profit:+}"
            msg = f"心跳 {progress}，状态 {STATE_LABELS.get(state, state)}，本轮已运行 {int(now - self.round_started_at)} 秒{profit}"
            logging.info(msg)
            self._ui(heartbeat=msg)

    def _settlement_crop(self, image: np.ndarray) -> np.ndarray:
        h, w = image.shape[:2]
        # Central result card, excluding most of the animated/dimmed background.
        crop = image[int(h * 0.16):int(h * 0.86), int(w * 0.20):int(w * 0.82)]
        return cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (320, 240))

    def _settlement_stable(self, image: np.ndarray) -> bool:
        """辅助信号：结算画面像素稳定性。仅用于日志参考，不参与"能否点击"的门控。

        判定主开关已改为语义化的文本就绪（settlement_ready_to_return）；结算界面有
        持续动画，像素差异往复振荡，阈值再低也恒定达不到，故此处不再作为中止依据。
        """
        crop = self._settlement_crop(image)
        if self.previous_settlement_crop is not None:
            diff = float(cv2.absdiff(crop, self.previous_settlement_crop).mean())
            threshold = float(CONFIG.get("settlement_stable_diff_threshold", 4.0))
            if diff <= threshold:
                self.stable_samples += 1
            else:
                self.stable_samples = 0
            self._ui(detail=f"结算画面稳定性检测（辅助）：差异 {diff:.2f}，稳定计数 {self.stable_samples}")
        self.previous_settlement_crop = crop
        return self.stable_samples >= int(CONFIG.get("settlement_stable_samples", 2))

    def _settlement_return_click(self, frame):
        """安全地执行第二次"下一步"点击（返回初始界面）。

        前置安全红线（修根因）：在真正点击 settlement_next 坐标前，必须**重新抓一帧**
        并 OCR（判定所依据的 frame 是采样循环早期取的帧，OCR+判定耗时约 0.5~1 秒，
        期间游戏可能已自行返回初始界面；若拿那帧去点，坐标会压在初始界面"新贵场"
        卡片上导致误换场次）。复检要求：`classify_state(_fresh) == SETTLEMENT` **且**
        该新帧 OCR 底部仍含"下一步"；不满足就**不点**，回到等待（下次采样再说）。

        点击后再立即抓一帧：若已回到 HOME，用 `detect_selected_venue` 校验当前选中
        场次是否仍等于本轮开始时记录的场次；不一致说明被误点换场，触发自动恢复（C）。
        """
        # 前置复检：真正点击前重新抓一帧，确保仍是结算界面且底部含"下一步"。
        try:
            fresh = self.ocr.make_frame()
        except Exception:
            logging.warning("结算返回点击前复检截图失败，放弃本次点击，等待下次采样")
            self._ui(status="结算返回点击前复检截图失败，放弃本次点击，等待下次采样", state="结算")
            return False
        if fresh.state != "SETTLEMENT" or not _next_step_footer(fresh.lines):
            logging.warning("结算返回点击前复检未通过：state=%s 且无'下一步'，放弃本次点击", fresh.state)
            self._ui(status="结算返回点击前复检未通过（已非结算界面或无'下一步'），等待下次采样", state="结算")
            return False

        self._run_settlement_second_confirm(fresh.lines, fresh.image)
        self._click("settlement_next", "结算：返回初始界面")
        self.settlement_stage = 2
        self.settlement_return_clicked_at = time.time()
        self.settlement_return_deadline = self.settlement_return_clicked_at + 60

        # 点击后立即再抓一帧：若已回到 HOME，校验选中场次是否被误换。
        try:
            post = self.ocr.make_frame()
        except Exception:
            post = None
        if post is not None and post.state == "HOME" \
                and needs_venue_recovery(self.round_venue_key, detect_selected_venue(post.image)):
            self._recover_venue(post.image, detect_selected_venue(post.image))
        return True

    def _recover_venue(self, image, wrong_venue_key):
        """结算返回后选中场次被误切换时，点回本轮开始时记录的场次并复检。

        用 VENUE_POINT_NAME 里对应场次的坐标点击原场次，再抓帧复检；连续 2 次恢复
        失败即停止整段（round_finished_reason='场次恢复失败'，属于 stop 类），并保存
        调试截图。返回是否恢复成功。
        """
        if not self.round_venue_key:
            return False
        point_name = VENUE_POINT_NAME.get(self.round_venue_key)
        if point_name is None:
            logging.error("无 %s 场次的恢复点击点，无法恢复场次", self.round_venue_key)
            return False
        target_label = VENUE_KEY_TO_LABEL.get(self.round_venue_key, self.round_venue_key)
        wrong_label = VENUE_KEY_TO_LABEL.get(wrong_venue_key, str(wrong_venue_key or "未知"))
        last_image = image
        for attempt in range(1, 3):
            if self.stop_event.is_set():
                return False
            self._click(point_name, f"恢复场次→{target_label}")
            try:
                f = self.ocr.make_frame()
            except Exception:
                logging.exception("恢复场次复检截图失败")
                self._sleep_interruptible(float(CONFIG.get("poll_interval_seconds", 1.0)))
                last_image = image
                continue
            last_image = f.image
            if f.state == "HOME" and detect_selected_venue(f.image) == self.round_venue_key:
                logging.info("场次被误切换为 <%s>，已恢复为 <%s>", wrong_label, target_label)
                self._ui(status=f"场次被误切换为 <{wrong_label}>，已恢复为 <{target_label}>", state="HOME")
                return True
            self._sleep_interruptible(float(CONFIG.get("poll_interval_seconds", 1.0)))
        # 连续 2 次恢复失败：停止整段（stop 类），保存 debug 截图。
        self._save_debug(last_image, "venue_recover_failed")
        self.round_finished_reason = "场次恢复失败"
        logging.error("连续 2 次恢复场次失败（目标 %s），停止整段", target_label)
        self._ui(status=f"连续 2 次恢复场次 <{target_label}> 失败，停止整段", state="已中止")
        return False

    def run(self):
        try:
            self._ui(status="正在初始化 OCR 引擎…", state="准备启动")
            self.ocr = ScreenOCR(CONFIG)
            left, top, width, height = self.ocr.region_px
            self._ui(status="识别引擎已就绪，等待初始界面", state="等待初始界面", detail=f"游戏识别区域：{width}×{height}")
            logging.info("工作线程启动，dry_run=%s, region=%s", self.dry_run, self.ocr.region_px)
        except Exception as exc:
            logging.exception("OCR 初始化失败")
            self._ui(status=f"初始化失败：{exc}", state="错误")
            self.app.worker_finished(False)
            return

        # 根因级提权守卫：游戏进程是提权进程，非提权脚本的注入输入会被 Windows
        # UIPI 静默丢弃（连 SetCursorPos 都无效），表现为"点击没反应"。
        if not is_process_elevated():
            if self.dry_run:
                # 仅识别模式不需要投递输入，可以继续运行。
                msg = "仅识别模式（提权非必需）：识别不需要点击，继续运行"
                self._ui(detail=msg)
                logging.warning("未以管理员身份运行，但处于仅识别模式，继续：%s", msg)
            else:
                # 真实点击必须提权，否则点了游戏也不响应。明确报错并暂停，不进主循环。
                err = "未以管理员身份运行：Windows UIPI 会拦截所有点击（游戏进程已提权）"
                logging.error(err)
                self._ui(status=err, state="需要管理员权限", paused=True)
                self.pause_event.set()
                self.app.worker_finished(False)
                return

        poll = max(0.4, float(CONFIG.get("poll_interval_seconds", 1.0)))
        retry_limit = int(CONFIG.get("match_retry_limit", 3))
        total_attempt_limit = int(CONFIG.get("max_total_round_attempts", 20))
        home_wait_seconds = 60

        # 轮次循环：每轮完整走 匹配→准备→四回合线索/拍卖→最终拍卖→结算→回初始界面。
        # 外部原因失败（匹配未完成/失败/超时，即 4 人房间解散/超时）自动重试同一轮；
        # 其余失败（结算/阶段/提权/OCR 等需人工干预）立即停止整个序列，不无限重试。
        while not self.stop_event.is_set():
            if self.pause_event.is_set():
                self._ui(status="已暂停（F7 继续，F8 终止）", state=STATE_LABELS.get(self.last_state, self.last_state), paused=True)
                self._sleep_interruptible(0.25)
                continue
            if self.round_target > 0 and self.rounds_done >= self.round_target:
                self._ui(status=f"已跑满 {self.round_target} 轮，停止", state="全部轮次完成", done=True)
                break
            if should_stop_for_attempts(self.attempt_used, total_attempt_limit):
                msg = (f"失败尝试达到上限 {total_attempt_limit} 次"
                       f"（已完成 {self.rounds_done} 轮），停止整个序列")
                self._ui(status=msg, state="已中止", detail="防止无限循环")
                logging.warning("匹配重试 → %s", msg)
                if self.round_finished_reason:
                    self._append_csv_round(remark=self.round_finished_reason)
                break
            self._reset_round_state()
            self._ui(
                status=f"开始第 {self.rounds_done + 1}/{'∞' if self.round_target >= INFINITE_ROUNDS else self.round_target} 轮"
                       + (f"（第 {self.retry_used + 1} 次尝试）" if self.retry_used > 0 else ""),
                detail="等待初始界面后开始匹配",
                round_progress=self._round_progress_text(),
            )
            logging.info("===== 开始第 %s 轮（尝试 %s） =====", self.rounds_done + 1, self.retry_used + 1)
            self._round_loop(poll)
            if self.stop_event.is_set():
                # F8 中途打断且当前轮尚未 finalize：为被打断的这一局留一条"用户终止"记录。
                self._finalize_round(interrupted=True)
                break

            if not self.round_finished_reason:
                # 本轮正常完成：进入下一轮，重试计数清零。
                self.retry_used = 0
                self._finalize_round()
                continue

            # 本轮失败：先分类，再决定重试或停止。
            self.attempt_used += 1
            fail_class = classify_round_failure(self.round_finished_reason)
            if fail_class == "retry" and should_keep_retrying(self.retry_used, retry_limit):
                self.retry_used += 1
                logging.info(
                    "匹配未成功（%s），等待回到初始界面后重试第 %d 次（上限 %d）；已完成 %d 轮，累计尝试 %d",
                    self.round_finished_reason, self.retry_used, retry_limit,
                    self.rounds_done, self.attempt_used,
                )
                self._ui(
                    status=f"匹配未成功（{self.round_finished_reason}），等待回到初始界面后重试第 {self.retry_used} 次",
                    state="匹配重试", detail=f"上限 {retry_limit} 次；本局不递增完成轮数",
                )
                if not self._wait_back_home(poll, home_wait_seconds):
                    # 等待回首页失败（超时/F8）：仍按真实原因记录，不再重试。
                    self._finalize_round()
                    break
                continue  # 重置单轮状态后，重新开始同一轮号（rounds_done 不递增）。

            # 不可重试 / 重试超限：终局失败，按真实原因记录并停止。
            if fail_class == "retry":
                logging.info(
                    "匹配未成功（%s），已重试 %d 次达到上限 %d，停止整个序列",
                    self.round_finished_reason, self.retry_used, retry_limit,
                )
                self._ui(
                    status=f"匹配未成功（{self.round_finished_reason}），已重试 {self.retry_used} 次达到上限 {retry_limit}，停止",
                    state="已中止",
                )
            self._finalize_round()
            break

        # 汇总输出。每轮数据已在 _finalize_round 中落盘（含 F8 打断的"用户终止"行），
        # 这里不再追加空汇总行，避免产生"只有备注、没有轮次数据"的噪声行。
        self._ui(
            round_progress=self._round_progress_text(),
            round_profit=self._round_profit_display(),
            total_profit=self._total_profit_display(),
            settlement=self._settlement_display(),
        )
        stop_reason = "用户终止（F8）" if self.stop_event.is_set() else None
        reason = self.round_finished_reason or stop_reason
        logging.info("轮次汇总：完成 %s 轮，累计收益 %s", self.rounds_done, self._total_profit_display())
        self._ui(status=("全部轮次处理结束" if not reason else f"已中止：{reason}"),
                 state=("已完成" if not reason else "已中止"))
        self.app.worker_finished(True)

    def _round_progress_text(self) -> str:
        """GUI 轮次进度文案：当前在跑/将跑的这一轮 = rounds_done + 1。

        上限收敛到 round_target，避免全部跑完后 transient 到 target+1（如 3/3 回显为 4/3）。
        """
        total = "∞" if self.round_target >= INFINITE_ROUNDS else self.round_target
        cur = self.rounds_done + 1
        if self.round_target > 0 and cur > self.round_target:
            cur = self.round_target
        return f"{cur}/{total}"

    def _round_profit_display(self):
        if self.round_profit is None:
            return "未知" + (f"（OCR原文:{self.round_profit_raw}）" if self.round_profit_raw else "")
        return f"{self.round_profit:+}"

    def _total_profit_display(self):
        if self.round_total_profit is None:
            return "未知"
        return f"{self.round_total_profit:+}"

    def _settlement_display(self):
        if self.settlement_profit is None:
            return "未识别" + ("（主口径不使用开销标志）" if False else "")
        mark = "（口径不一致）" if self.settlement_mismatch else ""
        return f"{self.settlement_profit:+}{mark}"

    def _finalize_round(self, interrupted: bool = False):
        """处理一轮结束：结算收益、写 CSV、汇总累计；返回 True 表示可继续下一轮。

        interrupted=True 表示 F8 中途打断、当前轮未正常完成：不递增完成轮数、不累计
        收益，仅以"用户终止"备注为被打断这一局写一条记录（round_no = 当前轮次号），
        避免信息丢失，也不产生空行。

        失败轮（round_finished_reason 非空）备注写真实原因（如"匹配未完成"），
        绝不误写成"用户终止"——"用户终止"仅用于 F8 打断。
        """
        if interrupted:
            self._append_csv_round(remark="用户终止", round_no=self.rounds_done + 1)
            self._ui(
                round_progress=self._round_progress_text(),
                round_profit=self._round_profit_display(),
                total_profit=self._total_profit_display(),
                settlement=self._settlement_display(),
            )
            logging.info("F8 终止：已为被打断的第 %d 轮写入'用户终止'记录", self.rounds_done + 1)
            return False
        if not self.round_finished_reason:
            # 正常完成一轮
            self.rounds_done += 1
            if self.round_profit is not None:
                self.round_total_profit += self.round_profit
        else:
            # 本轮失败：仍按"中止轮"记录，但不计入完成轮数，不继续。
            pass
        self._ui(
            round_progress=self._round_progress_text(),
            round_profit=self._round_profit_display(),
            total_profit=self._total_profit_display(),
            settlement=self._settlement_display(),
        )
        # CSV 轮次列：正常完成轮 = 自增后的 rounds_done（该轮号）；
        # 失败中止轮不自增，_append_csv_round 默认补 +1 记为该轮。
        # （统一口径：记录的总是"刚跑完/尝试的那一轮"，首轮即 1。）
        if not self.round_finished_reason:
            self._append_csv_round(remark="", round_no=self.rounds_done)
        else:
            self._append_csv_round(remark=self.round_finished_reason)
        logging.info(
            "轮次小结：完成 %d 轮，本轮收益 %s，累计收益 %d",
            self.rounds_done, self._round_profit_display(), self.round_total_profit,
        )
        if self.round_finished_reason:
            return False
        return True

    def _wait_back_home(self, poll: float, max_seconds: int = 60) -> bool:
        """外部原因失败后：等待游戏回到初始界面（HOME）以便重试同一轮。

        最多等 max_seconds 秒；期间若已识别到 HOME 立即返回 True。若期间 F8 被打断
        或超时未回到 HOME，返回 False（调用方不再重试，按终局记录）。
        """
        deadline = time.time() + max(1, int(max_seconds))
        while not self.stop_event.is_set():
            if time.time() >= deadline:
                self._ui(status=f"等待回到初始界面超过 {int(max_seconds)} 秒，停止重试", state="已中止")
                logging.warning("等待回到初始界面超过 %d 秒，停止重试", int(max_seconds))
                return False
            try:
                frame = self.ocr.make_frame()
                if frame.state == "HOME":
                    return True
            except Exception:
                logging.exception("重试等待回首页时截图/OCR 失败，继续等待")
            self._sleep_interruptible(poll)
        return False

    def _round_loop(self, poll: float):
        """单轮主循环：匹配→准备→四回合→最终拍卖→结算→回到初始界面。"""
        while not self.stop_event.is_set() and not self.round_finished_reason:
            if self.pause_event.is_set():
                self._ui(status="已暂停（F7 继续，F8 终止）", state=STATE_LABELS.get(self.last_state, self.last_state), paused=True)
                self._sleep_interruptible(0.25)
                continue

            allowed_processes = {
                _normalize_process_name(name)
                for name in CONFIG.get("game_process_names", DEFAULT_CONFIG["game_process_names"])
                if _normalize_process_name(name)
            }
            foreground = foreground_process_name()
            if not foreground or _normalize_process_name(foreground) not in allowed_processes:
                active = foreground or "不可读取"
                self.last_state = "WAIT_GAME"
                self._ui(
                    state=STATE_LABELS["WAIT_GAME"],
                    status=f"等待游戏窗口置于前台（当前前台进程：{active}）；未截图、未点击",
                    detail=f"允许的游戏进程：{', '.join(sorted(allowed_processes)) or '未配置'}",
                )
                self._sleep_interruptible(poll)
                continue

            try:
                frame = self.ocr.make_frame()
                self.ocr_fail_streak = 0
            except Exception as exc:
                self.ocr_fail_streak += 1
                logging.exception("截图/OCR 失败（连续第 %d 次）", self.ocr_fail_streak)
                if self.ocr_fail_streak >= int(CONFIG.get("max_ocr_fail_streak", 3)):
                    self._save_debug(None, "ocr_fail")
                    self.round_finished_reason = "连续截图/OCR 失败 ≥ %d 次，已停止" % int(CONFIG.get("max_ocr_fail_streak", 3))
                    logging.error("连续 %d 次截图/OCR 失败，停止本轮及整个序列", self.ocr_fail_streak)
                self._ui(status=f"OCR 运行失败：{exc}；等待重试（连续失败将停止）", state="错误", paused=False)
                self._sleep_interruptible(poll)
                continue

            # Honor F7/F8 even if a hotkey is pressed while OCR is processing.
            if self.stop_event.is_set():
                return
            if self.pause_event.is_set():
                continue

            now = time.time()
            self.last_state = frame.state
            self._ui(
                state=STATE_LABELS.get(frame.state, frame.state),
                ocr=frame.text_summary[:420],
                status=f"识别到：{STATE_LABELS.get(frame.state, frame.state)}",
                paused=False,
            )

            # 看门狗：单轮硬超时 / 同一非 HOME 状态停留超时。
            if self._watchdog_round_timeout(frame.image, now):
                return
            if self._watchdog_stall(frame.image, frame.state, now):
                return
            self._heartbeat(frame.state, now)

            previous_state = self.previous_state
            self.previous_state = frame.state

            # 房间/网络异常弹窗：主动提示并点"确定"关闭，避免被当成未知界面无限暂停-恢复。
            if frame.state == "ROOM_ERROR":
                if self.dry_run:
                    self._ui(status="仅识别模式：检测到房间异常弹窗「房间出现问题，双端不一致」（实际运行时会点确定）",
                             state=STATE_LABELS["ROOM_ERROR"],
                             detail="识别到：房间出现问题/双端不一致 + 确定")
                    self._sleep_interruptible(poll)
                    continue
                self.room_error_count += 1
                logging.warning("检测到房间异常弹窗（第 %d 次）：房间出现问题/双端不一致", self.room_error_count)
                self._ui(status=f"检测到房间异常弹窗（第 {self.room_error_count} 次），正在点「确定」关闭",
                         state=STATE_LABELS["ROOM_ERROR"],
                         detail="OCR：房间出现问题，双端不一致 + 确定")
                if self.room_error_count >= int(CONFIG.get("room_error_max_retries", 4)):
                    self._save_debug(frame.image, "room_error_repeated")
                    self._ui(status=f"房间异常弹窗连续出现 {self.room_error_count} 次，已暂停：请人工检查房间/网络状态后按 F7 继续",
                             state=STATE_LABELS["ROOM_ERROR"], paused=True)
                    logging.error("房间异常重复 %d 次，自动暂停待人工处理", self.room_error_count)
                    self.pause_event.set()
                    self._sleep_interruptible(poll)
                    continue
                self._click_dialog_confirm(frame, "房间异常弹窗")
                self._sleep_interruptible(1.2)
                continue

            # 出价被拒弹窗（"出价过低，请按最新价格重新出价"）：点确定，本轮不再重试。
            if frame.state == "BID_REJECTED":
                logging.warning("检测到出价被拒弹窗（出价过低），点确定关闭；按策略本轮不重试")
                self._ui(status="检测到出价被拒弹窗（出价过低），点「确定」关闭；本轮不重试",
                         state=STATE_LABELS["BID_REJECTED"],
                         detail="OCR：出价过低，请按最新价格重新出价 + 确定")
                if not self.dry_run:
                    self._click_dialog_confirm(frame, "出价被拒弹窗")
                if self.bid_done:
                    self.bid_result = "出价被拒（价格过低），按策略不再重试"
                self._sleep_interruptible(1.2)
                continue

            if frame.state == "UNKNOWN":
                if self.unknown_since is None:
                    self.unknown_since = now
                if now - self.unknown_since >= float(CONFIG.get("unknown_state_timeout_seconds", 18)):
                    self._save_debug(frame.image, "unknown")
                    self._ui(status="连续无法识别界面，已自动暂停；请检查游戏窗口/坐标/截图", state="未知界面", paused=True)
                    self.pause_event.set()
                self._sleep_interruptible(poll)
                continue
            else:
                self.unknown_since = None
                self.room_error_count = 0

            if self.match_started_at is None and not self.game_confirmed:
                # 每轮初始：等到返回 HOME（场次选择界面）才启动一轮。
                if frame.state == "HOME":
                    # 记录每轮开始余额（主口径起点）。
                    self._refresh_start_balance(frame.lines)
                    # 记录当前选中场次（供 CSV/日志、出价门禁与误换场恢复使用）；
                    # 不据此强制点击切换场次。
                    self.venue_detected = detect_selected_venue(frame.image)
                    self.round_venue_key = self.venue_detected
                    self.round_venue_label = VENUE_KEY_TO_LABEL.get(self.venue_detected, "") if self.venue_detected else ""
                    _venues = CONFIG.get("venues", {}) or {}
                    _ven = _venues.get(self.venue_detected) if self.venue_detected else None
                    self.round_entry_fee = _ven.get("entry_fee") if isinstance(_ven, dict) else None
                    if not self.venue_detected:
                        logging.warning("初始界面未能识别到选中场次（描边判定失败）")
                    else:
                        logging.info("记录本轮选中场次：%s（%s）",
                                     self.round_venue_label, self.venue_detected)
                    # 每轮开始前把选中场次校正回配置的出价场次。
                    # 真机教训：结算界面"返回初始界面"的点击（1285,1180）会压在相邻场次卡片上，
                    # 把选中场次切到新贵场，导致后续轮次门禁直接跳过出价。这里做一次显式校正。
                    if not self.dry_run and (CONFIG.get("bid", {}) or {}).get("enabled"):
                        want_key = self._current_venue_key()
                        want_point = VENUE_POINT_NAME.get(want_key)
                        if want_key and want_point and self.venue_detected != want_key:
                            want_label = VENUE_KEY_TO_LABEL.get(want_key, want_key)
                            old_key = self.venue_detected
                            logging.info("本轮场次=%s 与出价场次=%s 不符，先校正场次",
                                         self.venue_detected, want_key)
                            fixed = False
                            for _try in (1, 2):
                                self._click(want_point, f"校正场次→{want_label}")
                                try:
                                    f2 = self.ocr.make_frame()
                                except Exception:
                                    logging.exception("场次校正复检截图失败")
                                    continue
                                got = detect_selected_venue(f2.image)
                                if got == want_key:
                                    self.venue_detected = got
                                    self.round_venue_key = got
                                    self.round_venue_label = want_label
                                    _v = (CONFIG.get("venues", {}) or {}).get(got)
                                    self.round_entry_fee = _v.get("entry_fee") if isinstance(_v, dict) else None
                                    logging.info("场次已校正为 %s（原 %s）", want_label,
                                                 VENUE_KEY_TO_LABEL.get(old_key, old_key))
                                    fixed = True
                                    break
                            if not fixed:
                                logging.warning("场次校正失败（目标 %s），本轮出价会被场次门禁跳过", want_label)
                    if self.dry_run:
                        self._ui(status="仅识别模式：应点击右下角匹配按钮（沿用当前场次和角色）", state="HOME")
                        self._sleep_interruptible(poll)
                        continue
                    self.match_started_at = now
                    self._click("home_match", "开始匹配（沿用已选场次/角色）")
                    self._ui(status="已点击匹配，等待匹配成功确认", state="等待匹配确认")
                else:
                    self._ui(status="请先让游戏停留到场次选择初始界面，再启动脚本；当前不执行点击", state=STATE_LABELS.get(frame.state, frame.state))
                self._sleep_interruptible(poll)
                continue

            if self.dry_run:
                suggestions = {
                    "HOME": "应点击右下角匹配按钮（沿用当前场次和角色）",
                    "MATCH_CONFIRM": "应点击匹配确认弹窗中的准备按钮",
                    "PERSONAL_CLUE": "应点击继续；不购买个人线索",
                    "PUBLIC_CLUE": "应点击继续",
                    "CLUE_AUCTION": "不点击，等待线索拍卖及查阅时间结束",
                    "RUSH_AUCTION": "不点击，等待抢拍阶段结束",
                    "FINAL_AUCTION": "不点击，不进行任何出价",
                    "SETTLEMENT": "应点击下一步跳过揭示，再等文本就绪（下一步+主位金额+徽章）后返回初始界面",
                    "STOCKROOM": "应点击下一步（物品放入研究站仓库）",
                }
                self._ui(status=f"仅识别模式：{suggestions.get(frame.state, '暂不执行任何操作')}", state=STATE_LABELS.get(frame.state, frame.state))
                self._sleep_interruptible(poll)
                continue

            # 匹配确认阶段：沿用原有语义（90 秒匹配超时 / 回到 HOME 视为匹配失败）。
            if not self.game_confirmed:
                if frame.state == "MATCH_CONFIRM":
                    # 以弹窗里的场次文字为准（权威），覆盖 HOME 描边判定的结果。
                    confirm_venue = detect_venue_from_confirm(frame.lines)
                    if confirm_venue and confirm_venue != self.round_venue_key:
                        logging.info("匹配确认弹窗场次=%s，覆盖 HOME 描边判定=%s",
                                     confirm_venue, self.round_venue_key)
                        self.round_venue_key = confirm_venue
                        self.round_venue_label = VENUE_KEY_TO_LABEL.get(confirm_venue, "")
                        _v = (CONFIG.get("venues", {}) or {}).get(confirm_venue)
                        self.round_entry_fee = _v.get("entry_fee") if isinstance(_v, dict) else None
                    self._click("match_ready", "匹配确认：准备")
                    self.game_confirmed = True
                    self.match_ready_at = now
                    self._ui(status="已准备，等待进入对局", state="等待对局开始")
                elif frame.state == "HOME" and self.match_started_at is not None and now - self.match_started_at > 8:
                    if previous_state != "HOME":
                        self.match_started_at = now
                    elif now - self.match_started_at > 8:
                        self._save_debug(frame.image, "match_failed")
                        self._ui(status="匹配界面已返回初始界面；视为匹配失败", state="匹配失败")
                        self.round_finished_reason = "匹配失败（回到初始界面）"
                elif self.match_started_at and now - self.match_started_at > float(CONFIG.get("match_confirm_timeout_seconds", 90)):
                    self._save_debug(frame.image, "match_timeout")
                    self._ui(status="等待匹配确认超时", state="匹配超时")
                    self.round_finished_reason = "匹配超时（%.0f 秒）" % float(CONFIG.get("match_confirm_timeout_seconds", 90))
                self._sleep_interruptible(poll)
                continue

            # 对局阶段（含拍卖/出价/结算）。FINAL_AUCTION 时按功能 2 尝试一次富豪场出价。
            game_phases = ("PERSONAL_CLUE", "PUBLIC_CLUE", "CLUE_AUCTION", "RUSH_AUCTION", "FINAL_AUCTION", "SETTLEMENT")
            if frame.state in game_phases:
                self.game_phase_seen = True

            if frame.state in ("PERSONAL_CLUE", "PUBLIC_CLUE"):
                if self.last_phase_action != frame.state:
                    label = "个人线索阶段：继续（不购买线索）" if frame.state == "PERSONAL_CLUE" else "公共线索阶段：继续"
                    self._click("phase_continue", label)
                    self.last_phase_action = frame.state
                    self.phase_action_started_at = now
                elif self.phase_action_started_at and now - self.phase_action_started_at > 45:
                    self._save_debug(frame.image, "phase_stuck")
                    self.round_finished_reason = "点击继续后阶段超过 45 秒未变化"
                    self._ui(status="点击继续后阶段超过 45 秒未变化，已中止本局", state="阶段未推进")
                self._sleep_interruptible(poll)
                continue

            if frame.state in ("CLUE_AUCTION", "RUSH_AUCTION"):
                self.last_phase_action = None
                self.phase_action_started_at = None
                self._ui(status=f"{STATE_LABELS[frame.state]}：不点击，等待游戏自动推进", state=STATE_LABELS[frame.state])
                self._sleep_interruptible(poll)
                continue

            if frame.state == "FINAL_AUCTION":
                self.last_phase_action = None
                self.phase_action_started_at = None
                if not self.bid_done:
                    self._try_bid(frame)
                else:
                    self._ui(status="最终拍卖：已出价一次，不再重复，等待结算", state="最终拍卖（已出价）")
                self._sleep_interruptible(poll)
                continue

            if frame.state == "STOCKROOM":
                # 竞拍成功之后的遴选界面：点一次「下一步」即可继续。
                # 用 last_phase_action 去重，避免每秒重复点击把后续界面点穿。
                if self.last_phase_action != frame.state:
                    self._click("stockroom_next", "研究站仓库：下一步（物品放入仓库）")
                    self.last_phase_action = frame.state
                    self.phase_action_started_at = now
                elif self.phase_action_started_at and now - self.phase_action_started_at > 30:
                    self._save_debug(frame.image, "stockroom_stuck")
                    self.round_finished_reason = "研究站仓库界面点击下一步后超过 30 秒未变化"
                    self._ui(status="研究站仓库界面点击下一步后超过 30 秒未变化，已中止本局",
                             state="研究站仓库未推进")
                self._sleep_interruptible(poll)
                continue

            if frame.state == "SETTLEMENT":
                self.last_phase_action = None
                self.phase_action_started_at = None
                if self.settlement_started_at is None:
                    self.settlement_started_at = now
                    self._ui(status="检测到结算界面：先点击一次下一步，尝试跳过物品揭示动画", state="结算：跳过揭示")
                    self._click("settlement_next", "结算：跳过揭示动画/进入完整结果")
                    self.settlement_stage = 1
                    self.previous_settlement_crop = None
                    self.stable_samples = 0
                elif self.settlement_stage == 1:
                    # 判定主开关：语义化文本就绪（下一步可见 + 主位金额 + 徽章）。
                    ready, reason = settlement_ready_to_return(frame.lines)
                    # 辅助信号：像素稳定性（仅日志参考，不参与门控，不达标也不中止）。
                    self._settlement_stable(frame.image)
                    self._ui(detail=f"结算就绪判定：{'已就绪' if ready else '待就绪'}（{reason}）")
                    if ready:
                        # 条件首次满足时记一拍，要求再等一次采样（约1个poll）仍满足才点，
                        # 避免动画中间帧的瞬时误判。
                        if self.settlement_ready_at is None:
                            self.settlement_ready_at = now
                            self._ui(status="结算内容已就绪：双采样确认后点击下一步返回初始界面", state="结算：待双采样确认")
                        elif now - self.settlement_ready_at >= poll and self.settlement_stage == 1:
                            self._ui(status="结算内容已就绪且再次确认：点击下一步返回初始界面", state="结算：二次确认")
                            # 安全前提：仅当当前帧仍是结算界面且 OCR 含"下一步"才允许点。
                            self._settlement_return_click(frame)
                    else:
                        # 文本条件不满足：清掉就绪标记，继续等。
                        self.settlement_ready_at = None
                    # 超时兜底：文本条件满足就点；不满足才记为"结算待人工确认"并中止。
                    if now - self.settlement_started_at > float(CONFIG.get("settlement_max_wait_seconds", 60)):
                        ready_now, reason_now = settlement_ready_to_return(frame.lines)
                        if ready_now and self.settlement_stage == 1:
                            self._ui(status="结算就绪超时但文本条件已满足：按就绪返回初始界面", state="结算：二次确认")
                            self._settlement_return_click(frame)
                        elif self.settlement_stage == 1:
                            self._save_debug(frame.image, "settlement_unstable")
                            self.round_finished_reason = "结算待人工确认（%d 秒内未满足文本就绪）" % int(
                                CONFIG.get("settlement_max_wait_seconds", 60))
                            self._ui(status="结算界面 %d 秒内未满足文本就绪，已中止本局；请手动处理" % int(
                                CONFIG.get("settlement_max_wait_seconds", 60)), state="结算待人工确认")
                elif self.settlement_stage == 2:
                    # 结算第二次点击后 60 秒未回到 HOME -> 中止（保留原有语义并放宽到 60 秒）。
                    if self.settlement_return_deadline and now > self.settlement_return_deadline:
                        self._save_debug(frame.image, "settlement_return_timeout")
                        self.round_finished_reason = "结算返回初始界面超时（60 秒）"
                        self._ui(status="点击下一步后 60 秒仍未返回初始界面，已中止本局", state="结算推进失败")
                self._sleep_interruptible(poll)
                continue

            if frame.state == "HOME" and self.game_confirmed:
                if not self.game_phase_seen:
                    gns_timeout = float(CONFIG.get("game_not_started_timeout_seconds", 8))
                    if self.match_ready_at and now - self.match_ready_at > gns_timeout:
                        self._save_debug(frame.image, "game_not_started")
                        self.round_finished_reason = "匹配未完成（点击准备后%.0f秒未检测到对局阶段）" % gns_timeout
                        self._ui(status="点击准备后未检测到对局阶段，已中止本局", state="匹配未完成")
                    else:
                        self._ui(status="已点击准备，等待对局界面出现", state="等待对局开始")
                    self._sleep_interruptible(poll)
                    continue
                if previous_state == "SETTLEMENT" or self.settlement_stage == 2:
                    # C: 结算返回后校验选中场次是否被误换（如返回点击误压到场次卡片）。
                    # 若被误换则触发自动恢复；恢复失败会置 round_finished_reason，外层结束本轮。
                    if self.round_venue_key and needs_venue_recovery(
                            self.round_venue_key, detect_selected_venue(frame.image)):
                        self._recover_venue(frame.image, detect_selected_venue(frame.image))
                        if self.round_finished_reason:
                            # 场次恢复失败：按 stop 类中止本轮，交给外层 _finalize_round 记录。
                            self._sleep_interruptible(poll)
                            return
                        # 恢复成功后重新抓一帧，读取结束余额与最终场次。
                        try:
                            frame = self.ocr.make_frame()
                        except Exception:
                            logging.exception("场次恢复后复读余额截图失败")
                    # 本轮结束：记录结束余额并计算本轮收益。
                    self._refresh_end_balance(frame.lines)
                    self._finalize_round_profit()
                    self._ui(
                        status="本局结束并返回初始界面",
                        state="本轮完成",
                        round_profit=self._round_profit_display(),
                        total_profit=self._total_profit_display(),
                        settlement=self._settlement_display(),
                    )
                    logging.info("一轮完成：结束余额=%s，本轮收益=%s，二次确认=%s",
                                 self.end_balance, self.round_profit, self.settlement_profit)
                    return
                self._ui(status="对局中暂时识别到初始界面，继续观察", state="等待对局推进")

            self._sleep_interruptible(poll)

    def _refresh_end_balance(self, lines):
        value, raw = extract_balance_from_lines(lines)
        if value is None:
            logging.warning("结算后回到初始界面，但未识别到余额；原文 %r", raw)
            self.end_balance = None
            return
        self.end_balance = value
        logging.info("记录本轮结束余额：%s (OCR原文:%s)", value, raw)
        self._ui(balance=str(value))


class AuctionApp:
    MODES = ["默认模式（已实现）", "自定义模式（预留）"]

    def __init__(self):
        self.root = tk.Tk()
        self.root.title("拍卖大亨 · 游戏脚本 MVP")
        self.root.geometry("640x900")
        self.root.minsize(480, 520)
        self.root.attributes("-topmost", False)
        self.root.protocol("WM_DELETE_WINDOW", self.close_app)
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        self.worker: AutomationWorker | None = None
        self.running = False
        self.paused = False
        self.hotkeys: list[Any] = []

        self.mode_var = tk.StringVar(value=self.MODES[0])
        self.VENUE_CHOICES = ["大众场", "新贵场", "富豪场"]
        self.VENUE_LABEL_TO_KEY = {"大众场": "dazhong", "新贵场": "xingui", "富豪场": "fuhua"}
        _cfg_bid = CONFIG.get("bid", {}) or {}
        _cfg_venue_key = str(_cfg_bid.get("venue") or "fuhua")
        _cfg_venue_label = VENUE_KEY_TO_LABEL.get(_cfg_venue_key, "富豪场")
        self.venue_var = tk.StringVar(value=_cfg_venue_label)
        self.run_count_var = tk.StringVar(value="1")
        # 出价目标默认值：取 config 的 bid.target；没配则用当前场次的建议价
        _bid_cfg0 = CONFIG.get("bid", {}) or {}
        _v0 = (CONFIG.get("venues", {}) or {}).get(str(_bid_cfg0.get("venue") or ""), {}) or {}
        _t0 = _bid_cfg0.get("target") or _v0.get("default_target") or 600000
        self.bid_target_var = tk.StringVar(value=str(int(_t0)))
        self.status_var = tk.StringVar(value="等待启动")
        self.state_var = tk.StringVar(value="尚未运行")
        self.detail_var = tk.StringVar(value="")
        self.ocr_var = tk.StringVar(value="（等待 OCR 结果）")
        self.pause_button_var = tk.StringVar(value="暂停（F7）")
        self.round_progress_var = tk.StringVar(value="0/-")
        self.round_profit_var = tk.StringVar(value="-")
        self.total_profit_var = tk.StringVar(value="-")
        self.settlement_var = tk.StringVar(value="-")
        self.balance_var = tk.StringVar(value="-")

        self._build_ui()
        self._register_hotkeys()
        self.root.after(150, self._poll_events)

    def _build_ui(self):
        pad = {"padx": 12, "pady": 5}
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)

        ttk.Label(main, text="拍卖大亨 · 自动流程 MVP", font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w")
        ttk.Label(main, text="策略：不购买线索、只推进必要阶段；默认模式可在配置场次出价一次", foreground="#555555").pack(anchor="w", pady=(2, 10))
        ttk.Label(
            main,
            text="真实运行时需以管理员身份启动（启动脚本.bat 已自提权）；否则 Windows UIPI 会拦截所有点击",
            foreground="#a04000", wraplength=612, justify="left"
        ).pack(anchor="w", padx=12, pady=(0, 8))

        mode_row = ttk.Frame(main)
        mode_row.pack(fill="x", **pad)
        ttk.Label(mode_row, text="运行模式").pack(side="left")
        self.mode_box = ttk.Combobox(mode_row, textvariable=self.mode_var, values=self.MODES, state="readonly", width=24)
        self.mode_box.pack(side="right")

        run_row = ttk.Frame(main)
        run_row.pack(fill="x", padx=12, pady=2)
        ttk.Label(run_row, text="运行轮次").pack(side="left")
        self.run_count_entry = ttk.Entry(run_row, textvariable=self.run_count_var, width=10, justify="right")
        self.run_count_entry.pack(side="left", padx=6)
        ttk.Label(run_row, text="（0-100 整数，0=无限运行）", foreground="#666666").pack(side="left")
        self.run_count_entry.bind("<KeyRelease>", self._digit_only_entry)

        venue_row = ttk.Frame(main)
        venue_row.pack(fill="x", padx=12, pady=2)
        ttk.Label(venue_row, text="出价场次").pack(side="left")
        self.venue_box = ttk.Combobox(venue_row, textvariable=self.venue_var,
                                     values=self.VENUE_CHOICES, state="readonly", width=18)
        self.venue_box.pack(side="left", padx=6)
        self.venue_box.bind("<<ComboboxSelected>>", self._on_venue_changed)
        ttk.Label(venue_row, text="（切换自动填建议价）", foreground="#666666").pack(side="left")

        bid_row = ttk.Frame(main)
        bid_row.pack(fill="x", padx=12, pady=2)
        ttk.Label(bid_row, text="出价目标").pack(side="left")
        self.bid_target_entry = ttk.Entry(bid_row, textvariable=self.bid_target_var, width=10, justify="right")
        self.bid_target_entry.pack(side="left", padx=6)
        ttk.Label(bid_row, text="（金额整数）", foreground="#666666").pack(side="left")
        self.bid_target_entry.bind("<KeyRelease>", self._digit_only_entry)
        ttk.Label(
            main,
            text="仅在所选场次出价（大众 +2w/+10w、新贵 +25w/+100w、富豪 +50w/+200w），"
                 "目标价就近取整，不使用最低出价。推荐富豪场（余额≥410万）；新贵场不建议入场；"
                 "钱少先跑大众场攒钱；角色推荐雷米埃尔",
            foreground="#888888", wraplength=596, justify="left"
        ).pack(anchor="w", padx=12, pady=(0, 4))


        btn_row = ttk.Frame(main)
        btn_row.pack(fill="x", padx=12, pady=5)
        self.start_button = ttk.Button(btn_row, text="启动默认模式", command=self.start_worker)
        self.start_button.pack(side="left", fill="x", expand=True, padx=(0, 5))
        self.pause_button = ttk.Button(btn_row, textvariable=self.pause_button_var, command=self.toggle_pause, state="disabled")
        self.pause_button.pack(side="left", padx=5)
        self.stop_button = ttk.Button(btn_row, text="终止（F8）", command=self.stop_worker, state="disabled")
        self.stop_button.pack(side="left", padx=(5, 0))

        ttk.Separator(main).pack(fill="x", padx=12, pady=8)
        self._status_row(main, "当前状态", self.state_var)
        self._status_row(main, "运行信息", self.status_var)
        self._status_row(main, "补充信息", self.detail_var)

        stats = ttk.LabelFrame(main, text="收益统计", padding=(8, 4, 8, 6))
        stats.pack(fill="x", padx=12, pady=(4, 6))
        self._status_row(stats, "余额", self.balance_var)
        self._status_row(stats, "轮次进度", self.round_progress_var)
        self._status_row(stats, "本轮收益", self.round_profit_var)
        self._status_row(stats, "累计收益", self.total_profit_var)
        self._status_row(stats, "结算二次确认", self.settlement_var)

        ttk.Label(main, text="最近 OCR 文本", font=("Microsoft YaHei UI", 9, "bold")).pack(anchor="w", padx=12, pady=(4, 2))
        # 固定 4 行高度的容器：ttk.Label 不支持 height，用一个不传播尺寸的 Frame 兜住，
        # 避免 OCR 文本过长把底部快捷提示挤出窗口。
        ocr_box = ttk.Frame(main, height=56)
        ocr_box.pack(fill="x", padx=12)
        ocr_box.pack_propagate(False)
        ocr_label = ttk.Label(ocr_box, textvariable=self.ocr_var, wraplength=600,
                              justify="left", foreground="#555555", anchor="nw")
        ocr_label.pack(fill="both", expand=True)

        ttk.Separator(main).pack(fill="x", padx=12, pady=8)
        ttk.Label(main, text="F7 暂停/继续    F8 终止脚本    ·    任意一轮失败即停止整个序列", foreground="#666666").pack(anchor="center")
        ttk.Label(main, text="自定义模式目前仅预留入口，尚未实现策略。", foreground="#888888").pack(anchor="center", pady=(3, 0))

    def _on_venue_changed(self, _event=None):
        """切换出价场次时，自动把出价目标填成该场次的推荐默认价。"""
        key = self.VENUE_LABEL_TO_KEY.get(self.venue_var.get(), "")
        venue = (CONFIG.get("venues", {}) or {}).get(key) or {}
        default_target = venue.get("default_target")
        if default_target:
            self.bid_target_var.set(str(int(default_target)))

    @staticmethod
    def _digit_only_entry(event):
        """输入框层过滤：只接受数字字符。"""
        widget = event.widget
        value = widget.get()
        # 只接受 ASCII 0-9：str.isdigit() 会放行 '²'/'１' 等字符，其中 '²' 会让 int() 抛错。
        filtered = "".join(ch for ch in value if ch in "0123456789")
        if filtered != value:
            widget.delete(0, "end")
            widget.insert(0, filtered)

    @staticmethod
    def _status_row(parent: ttk.Frame, label: str, variable: tk.StringVar):
        """一行"标签 | 值"。用 grid 固定标签列宽、值列自适应换行，避免挤在一起看不清。"""
        row = ttk.Frame(parent)
        row.pack(fill="x", padx=12, pady=2)
        row.columnconfigure(0, minsize=96, weight=0)
        row.columnconfigure(1, weight=1)
        ttk.Label(row, text=label, width=10, anchor="nw").grid(row=0, column=0, sticky="nw")
        ttk.Label(row, textvariable=variable, wraplength=520, justify="left").grid(
            row=0, column=1, sticky="nwe")

    def _register_hotkeys(self):
        try:
            self.hotkeys.append(keyboard.add_hotkey("F7", lambda: self.events.put({"command": "toggle_pause"}), suppress=False))
            self.hotkeys.append(keyboard.add_hotkey("F8", lambda: self.events.put({"command": "stop"}), suppress=False))
        except Exception as exc:
            logging.exception("注册全局热键失败")
            self.status_var.set(f"全局热键注册失败：{exc}（请尝试管理员运行）")

    def start_worker(self):
        if self.running:
            return
        if self.mode_var.get() != self.MODES[0]:
            messagebox.showinfo("模式尚未实现", "自定义模式已预留入口，目前仅实现默认模式。")
            return
        if self.worker is not None and self.worker.is_alive():
            return

        # 启动时校验运行轮次：0-100 整数，非法则不启动。
        raw_run_count = self.run_count_var.get().strip()
        if not raw_run_count or any(ch not in "0123456789" for ch in raw_run_count):
            messagebox.showerror("输入不合法", "运行轮次必须为 0-100 的整数（0 表示无限运行）。")
            return
        run_count = int(raw_run_count)
        if not (0 <= run_count <= 100):
            messagebox.showerror("输入不合法", f"运行轮次必须在 0-100 之间，收到 {run_count}。")
            return

        # 启动时校验富豪场出价：正整数整数。
        raw_bid_target = self.bid_target_var.get().strip()
        if not raw_bid_target or any(ch not in "0123456789" for ch in raw_bid_target) \
                or int(raw_bid_target) <= 0:
            messagebox.showerror("输入不合法", "富豪场出价必须为大于 0 的整数金额。")
            return
        bid_target = int(raw_bid_target)

        # 把用户在 GUI 填写的轮次 / 出价场次 / 出价目标应用到运行配置。
        venue_key = self.VENUE_LABEL_TO_KEY.get(self.venue_var.get(), "")
        if not venue_key:
            messagebox.showerror("输入不合法", "请选择出价场次（大众场/新贵场/富豪场）。")
            return
        CONFIG["run_count"] = run_count
        CONFIG["bid"] = dict(CONFIG.get("bid", {}))
        CONFIG["bid"]["venue"] = venue_key
        CONFIG["bid"]["target"] = bid_target

        self.running = True
        self.paused = False
        self.mode_box.configure(state="disabled")
        self.start_button.configure(state="disabled")
        self.pause_button.configure(state="normal")
        self.stop_button.configure(state="normal")
        self.pause_button_var.set("暂停（F7）")
        self.state_var.set("正在初始化")
        self.status_var.set(f"当前模式：{self.mode_var.get()}；轮次 {run_count}；出价场次 {self.venue_var.get()}；出价目标 {bid_target}")
        dry_run = False  # 「仅识别模式」已移除：界面启动一律真实运行
        self.worker = AutomationWorker(self, dry_run)
        self.worker.start()

    def toggle_pause(self):
        if not self.running or self.worker is None:
            return
        self.paused = not self.paused
        self.worker.set_paused(self.paused)
        self.pause_button_var.set("继续（F7）" if self.paused else "暂停（F7）")
        self.status_var.set("已暂停" if self.paused else "继续运行")

    def stop_worker(self):
        if self.worker is not None:
            self.worker.request_stop()
        self.running = False
        self.paused = False
        self.status_var.set("正在终止脚本…")
        self.state_var.set("终止中")
        self.root.after(350, self.close_app)

    def worker_finished(self, completed: bool):
        self.events.put({"worker_finished": bool(completed)})

    def _worker_finished_ui(self, completed: bool):
        self.running = False
        self.paused = False
        self.mode_box.configure(state="readonly")
        self.start_button.configure(state="normal")
        self.pause_button.configure(state="disabled")
        self.stop_button.configure(state="disabled")
        self.pause_button_var.set("暂停（F7）")
        if completed and self.state_var.get() not in ("已完成", "已中止", "全部轮次完成"):
            self.state_var.set("已结束")

    def _poll_events(self):
        try:
            while True:
                item = self.events.get_nowait()
                if item.get("command") == "toggle_pause":
                    self.toggle_pause()
                    continue
                if item.get("command") == "stop":
                    self.stop_worker()
                    continue
                if "worker_finished" in item:
                    self._worker_finished_ui(bool(item["worker_finished"]))
                    continue
                if "status" in item:
                    self.status_var.set(str(item["status"]))
                if "state" in item:
                    self.state_var.set(str(item["state"]))
                if "detail" in item:
                    self.detail_var.set(str(item["detail"]))
                if "ocr" in item:
                    self.ocr_var.set(str(item["ocr"]) or "（未识别到文字）")
                if "round_progress" in item:
                    self.round_progress_var.set(str(item["round_progress"]))
                if "round_profit" in item:
                    self.round_profit_var.set(str(item["round_profit"]))
                if "total_profit" in item:
                    self.total_profit_var.set(str(item["total_profit"]))
                if "settlement" in item:
                    self.settlement_var.set(str(item["settlement"]))
                if "balance" in item:
                    self.balance_var.set(str(item["balance"]))
                if "heartbeat" in item and not self.running:
                    self.status_var.set(str(item["heartbeat"]))
                if "paused" in item and self.running:
                    self.paused = bool(item["paused"])
                    self.pause_button_var.set("继续（F7）" if self.paused else "暂停（F7）")
        except queue.Empty:
            pass
        if self.root.winfo_exists():
            self.root.after(150, self._poll_events)

    def close_app(self):
        if self.worker is not None:
            self.worker.request_stop()
        for handle in self.hotkeys:
            try:
                keyboard.remove_hotkey(handle)
            except Exception:
                pass
        try:
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self):
        self.root.mainloop()


def main():
    app = AuctionApp()
    app.run()


if __name__ == "__main__":
    main()
