# -*- coding: utf-8 -*-
"""一键引导：检查环境 → （必要时）提权 → 建 venv → 装依赖（离线优先）→ 启动主程序。

设计参考成熟绝区零自动化项目的做法：
  1. 便携/离线优先：如果存在 wheelhouse\\ 目录，用 `pip install --no-index --find-links` 装，
     完全不联网；否则再走在线 pip（清华 → 阿里 → 官方，逐个回退）。
  2. 失败必留痕迹：所有输出同时写入 install-log.txt，绝不静默退出。
  3. 诊断信息先打印：路径是否含中文/空格、Python 版本、venv 是否存在、用哪个源。

用法（一般由 启动脚本.bat 调用）：
    python tools/bootstrap.py            # 正常启动
    python tools/bootstrap.py --check    # 只体检，不启动
"""
from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

# 中文 Windows 控制台默认 GBK。子进程输出里可能出现 GBK 表示不了的字符
# （我们用 errors="replace" 解码，会产生 U+FFFD），直接 print 会抛
# UnicodeEncodeError 把整个引导程序带崩。这里统一改成"编不出来的替换掉"。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")   # 保留原编码，只放宽错误处理
    except Exception:
        pass

APP_DIR = Path(__file__).resolve().parents[1]
LOG_PATH = APP_DIR / "install-log.txt"
VENV_DIR = APP_DIR / ".venv310"
VENV_PY = VENV_DIR / "Scripts" / "python.exe"
WHEELHOUSE = APP_DIR / "wheelhouse"
# 由 tools/get_python.ps1 下载的"项目私有"Python；零环境机器上就是它。
def _runtime_python() -> Path | None:
    """项目私有 Python：runtime\cpython-<ver>-<arch>-<os>-none\python.exe。
    不保存路径到文本文件——项目目录可能含中文，文本文件编码会毁掉它。"""
    for d in sorted((APP_DIR / "runtime").glob("cpython-*")):
        exe = d / "python.exe"
        if exe.exists():
            return exe
    return None


RUNTIME_PY = _runtime_python()
REQUIRED_MODULES = ("cv2", "numpy", "pyautogui", "keyboard", "mss", "PIL", "rapidocr_onnxruntime")

PIP_SOURCES = [
    ("清华源", ["-i", "https://pypi.tuna.tsinghua.edu.cn/simple"]),
    ("阿里源", ["-i", "http://mirrors.aliyun.com/pypi/simple", "--trusted-host", "mirrors.aliyun.com"]),
    ("官方源", []),
]


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except Exception:
        # 兜底：宁可少显示也不能让日志把程序打死
        try:
            print(line.encode("ascii", "replace").decode("ascii"), flush=True)
        except Exception:
            pass
    try:
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin() -> bool:
    """以管理员身份重启本脚本；返回 True 表示已成功发起（调用方应退出）。"""
    params = " ".join(f'"{a}"' for a in sys.argv[1:])
    log("需要管理员权限，正在申请（请在弹出的窗口点『是』）…")
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable, f'"{Path(__file__).resolve()}" {params}', str(APP_DIR), 1
        )
        return rc > 32
    except Exception as exc:  # noqa: BLE001
        log(f"申请管理员权限失败：{exc}")
        return False


def find_python() -> list[str] | None:
    """找一个 3.8~3.12 的 Python：先项目私有 runtime，再用系统 py 启动器。"""
    candidates: list[list[str]] = []
    if RUNTIME_PY is not None:
        candidates.append([str(RUNTIME_PY)])
    for ver in ("3.10", "3.11", "3.12", "3.9", "3.8"):
        candidates.append(["py", f"-{ver}"])
    candidates.append([sys.executable])
    candidates.append(["python"])
    for cmd in candidates:
        try:
            out = subprocess.run(cmd + ["-c", "import sys; print(sys.version_info[:2])"],
                                 capture_output=True, text=True, timeout=20)
        except Exception:
            continue
        if out.returncode != 0:
            continue
        ver = out.stdout.strip()
        if ver in ("(3, 8)", "(3, 9)", "(3, 10)", "(3, 11)", "(3, 12)"):
            return cmd
    return None


def venv_usable(py: Path) -> bool:
    """虚拟环境本身能不能跑。

    .venv310 里的 python.exe 与 pyvenv.cfg 都写死了创建时的绝对路径，
    所以整个文件夹被移动/改名、或项目私有 Python 被删掉之后，venv 就会失效。
    这种情况必须重建，而不是当成"依赖缺失"去硬装。
    """
    if not py.exists():
        return False
    try:
        return subprocess.run([str(py), "-c", "import sys"],
                              capture_output=True, timeout=60).returncode == 0
    except Exception:
        return False


def deps_ok(py: Path) -> bool:
    code = "import " + ", ".join(REQUIRED_MODULES)
    try:
        return subprocess.run([str(py), "-c", code], capture_output=True, timeout=120).returncode == 0
    except Exception:
        return False


def run(cmd: list[str], what: str) -> bool:
    log(f"执行：{' '.join(cmd)}")
    try:
        proc = subprocess.run(cmd, cwd=str(APP_DIR), capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        log(f"{what} 失败：{exc}")
        return False
    tail = (proc.stdout or "").strip().splitlines()[-8:] + (proc.stderr or "").strip().splitlines()[-8:]
    for line in tail:
        log("  " + line)
    if proc.returncode != 0:
        log(f"{what} 失败（退出码 {proc.returncode}）")
        return False
    return True


def install_deps(py: Path) -> bool:
    run([str(py), "-m", "pip", "install", "-U", "pip", "--disable-pip-version-check"], "升级 pip")
    if WHEELHOUSE.is_dir() and any(WHEELHOUSE.iterdir()):
        log(f"发现离线依赖目录 {WHEELHOUSE.name}\\，尝试离线安装（不联网）…")
        if run([str(py), "-m", "pip", "install", "--no-index",
                "--find-links", str(WHEELHOUSE), "-r", "requirements.txt"], "离线安装依赖"):
            return True
        log("离线安装未成功，改为在线安装…")
    for name, extra in PIP_SOURCES:
        log(f"使用{name}安装依赖…")
        if run([str(py), "-m", "pip", "install", "-r", "requirements.txt",
                "--disable-pip-version-check"] + extra, f"{name}安装依赖"):
            return True
    return False


def diagnose() -> None:
    log("=" * 60)
    log("环境体检")
    log(f"  目录            : {APP_DIR}")
    bad = [c for c in str(APP_DIR) if ord(c) > 127]
    if bad:
        log("  [警告] 路径含中文/非 ASCII 字符，某些情况下会影响依赖安装；建议换到纯英文目录")
    if " " in str(APP_DIR):
        log("  [警告] 路径含空格，个别库可能出问题")
    log(f"  是否管理员      : {is_admin()}")
    log(f"  Python(引导用)  : {sys.executable} ({sys.version.split()[0]})")
    log(f"  项目私有Python  : {RUNTIME_PY if RUNTIME_PY else '未安装'}")
    log(f"  虚拟环境存在    : {VENV_PY.exists()}")
    log(f"  离线依赖目录    : {WHEELHOUSE.is_dir()}")
    log("=" * 60)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="只体检，不启动主程序")
    parser.add_argument("--elevated", action="store_true", help="内部使用：已提权")
    args = parser.parse_args()

    log("")
    log("=" * 60)
    log(f"拍卖大亨 自动脚本 引导程序   {time.strftime('%Y-%m-%d %H:%M:%S')}")
    diagnose()

    if not is_admin():
        if args.check:
            # 体检不需要管理员权限：用户排查环境问题时不该被 UAC 拦住。
            log("[提示] --check 体检模式不提权，仅打印诊断信息。")
        elif relaunch_as_admin():
            log("已发起提权，本窗口可以关闭。")
            time.sleep(1.5)
            return 0
        else:
            log("[错误] 没有管理员权限，脚本无法点击游戏（Windows UIPI 会拦截）。")
            log("       请右键『启动脚本.bat』→ 以管理员身份运行。")
            return 2

    # 建/用 venv（先检查已有的能不能跑，避免移动过文件夹后一路报错）
    if VENV_DIR.exists() and not venv_usable(VENV_PY):
        log("虚拟环境已损坏（常见原因：整个文件夹被移动或改名、或 runtime\ 被删）。")
        log("正在重建 .venv310 …")
        try:
            import shutil
            shutil.rmtree(VENV_DIR, ignore_errors=True)
        except Exception as exc:  # noqa: BLE001
            log(f"[警告] 删除旧虚拟环境失败：{exc}")
        if VENV_DIR.exists():
            # rmtree(ignore_errors=True) 会静默跳过被占用的文件，
            # 最常见原因是脚本自己还在跑（.venv310\Scripts\pythonw.exe 被锁）。
            log("[错误] 旧的 .venv310 删不掉，通常是脚本实例还在运行。")
            log("       请关闭所有本程序的窗口/后台进程后重试。")
            return 6

    if not VENV_PY.exists():
        py = find_python()
        if not py:
            log("[错误] 没有找到可用的 Python（需要 3.8~3.12）。")
            log("       启动脚本.bat 本应自动下载 runtime\python，但它没成功。")
            log("       可手动执行：powershell -ExecutionPolicy Bypass -File tools\get_python.ps1")
            log("       或安装 Python 3.10：https://www.python.org/downloads/")
            log("       （安装时勾选『Add python.exe to PATH』，然后重新双击启动脚本）")
            return 3
        log(f"使用 {py} 创建虚拟环境 .venv310 …")
        if not run(py + ["-m", "venv", str(VENV_DIR)], "创建虚拟环境"):
            if WHEELHOUSE.is_dir():
                log("[提示] 若已有离线环境包（.venv310.zip），可解压到本目录后直接重试。")
            return 4

    if not deps_ok(VENV_PY):
        log("依赖不完整，开始安装（首次约 200MB，请耐心等待）…")
        if not install_deps(VENV_PY):
            log("[错误] 依赖安装失败。")
            log("       ① 检查网络/代理；② 或下载项目提供的离线依赖包 wheelhouse\\ 放到本目录；")
            log("       ③ 也可以手动执行：.venv310\\Scripts\\pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple")
            return 5
    else:
        log("依赖已就绪，跳过安装。")

    if args.check:
        log("体检完成（--check 模式，不启动主程序）。")
        return 0

    log("启动主程序 auction_mvp.py …")
    return subprocess.call([str(VENV_PY), "auction_mvp.py"], cwd=str(APP_DIR))


if __name__ == "__main__":
    try:
        code = main()
    except Exception:
        import traceback
        log("未捕获异常：")
        for line in traceback.format_exc().splitlines():
            log("  " + line)
        code = 1
    log(f"引导程序结束，退出码 {code}")
    sys.exit(code)
