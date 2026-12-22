"""看主人电脑在干什么：前台窗口 + 进程名，可选截图。

只读，不记录键盘、不读剪贴板、不扫文件。
隐私过滤：标题命中敏感词时只返回「不方便细看的窗口」。
"""

from __future__ import annotations

import ctypes
import os
import re
import time
from ctypes import wintypes
from pathlib import Path

import psutil

ROOT = Path(r"D:\QQrobot")
SHOT_DIR = ROOT / "her_room" / "desk"
CFG = ROOT / "desk_peek.json"

_user32 = ctypes.windll.user32

SENSITIVE = re.compile(
    r"(密码|password|私钥|密钥|token|身份证|银行卡|支付宝|微信支付|支付|验证码|"
    r"银行|转账|汇款|医疗|诊断|病历|登录|login|sign\s*in)",
    re.I,
)

FRIENDLY = {
    "msedge": "用 Edge 看网页",
    "chrome": "用 Chrome 看网页",
    "firefox": "用 Firefox 看网页",
    "code": "在写代码",
    "devenv": "在写代码",
    "pycharm": "在写代码",
    "idea": "在写代码",
    "winword": "在写文档",
    "excel": "在做表格",
    "powerpnt": "在做演示",
    "notepad": "在记事本里写东西",
    "acrobat": "在看 PDF",
    "acrord32": "在看 PDF",
    "explorer": "在翻文件夹",
    "steam": "在 Steam 里",
    "qq": "在 QQ 上",
    "wechat": "在微信上",
    "weixin": "在微信上",
    "discord": "在 Discord 上",
    "spotify": "在听歌",
    "vlc": "在看视频",
    "potplayer": "在看视频",
    "windowsterminal": "在终端里敲命令",
    "cmd": "在终端里敲命令",
    "powershell": "在终端里敲命令",
    "wsl": "在终端里敲命令",
    "deepe": "在用 DeepSeek Harness",
    "obsidian": "在记笔记",
    "notion": "在记笔记",
}

GAME_HINTS = ("steamapps", "ゲーム", "game", "riot", "mihoyo", "bilibili")


def _cfg() -> dict:
    import json

    try:
        return json.loads(CFG.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def active_window() -> dict:
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return {"ok": False, "error": "没有前台窗口"}
    n = _user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    _user32.GetWindowTextW(hwnd, buf, n + 1)
    title = buf.value.strip()

    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    proc_name, exe = "", ""
    try:
        p = psutil.Process(pid.value)
        proc_name = (p.name() or "").lower()
        exe = p.exe() or ""
    except Exception:
        pass
    return {"ok": True, "title": title, "process": proc_name, "exe": exe, "pid": pid.value}


def describe(snapshot: dict | None = None) -> str:
    """把窗口变成一句人话；敏感标题会被挡住。"""
    d = snapshot or active_window()
    if not d.get("ok"):
        return "现在看不到（可能锁屏或者没前台窗口）"

    title = d.get("title") or ""
    proc = (d.get("process") or "").replace(".exe", "").lower()
    exe = (d.get("exe") or "").lower()

    if not title and not proc:
        return "现在屏幕上是空的"

    if SENSITIVE.search(title):
        return "一个我不方便细看的窗口（涉及隐私）"

    friendly = FRIENDLY.get(proc)
    if not friendly:
        for k, v in FRIENDLY.items():
            if k in proc:
                friendly = v
                break

    if not friendly:
        if any(h in exe for h in GAME_HINTS) or "steam" in exe:
            friendly = "在打游戏"
        elif proc:
            friendly = f"在用 {proc}"
        else:
            friendly = "在做点什么"

    # 标题里去掉「- 个人 - Microsoft Edge」这类尾巴
    short = re.split(r"\s+[-–—]\s+", title)[0].strip() if title else ""
    if len(short) > 40:
        short = short[:40] + "…"
    return f"{friendly}" + (f"：{short}" if short else "")


def can_look() -> tuple[bool, str]:
    cfg = _cfg()
    if not cfg.get("enabled", False):
        return False, "主人还没允许我看屏幕"
    return True, ""


_last_shot = 0.0


def screenshot() -> str:
    """截当前屏幕，返回路径。频率受 screenshot_cooldown 限制。"""
    global _last_shot
    cfg = _cfg()
    if not cfg.get("enabled", False):
        return ""
    if not cfg.get("screenshots", False):
        return ""
    cd = int(cfg.get("screenshot_cooldown", 120))
    if time.time() - _last_shot < cd:
        return ""
    try:
        from PIL import ImageGrab

        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        p = SHOT_DIR / f"desk_{time.strftime('%Y%m%d_%H%M%S')}.png"
        ImageGrab.grab().save(p)
        _last_shot = time.time()
        # 只留最近 20 张
        shots = sorted(SHOT_DIR.glob("*.png"))
        for old in shots[:-20]:
            try:
                old.unlink()
            except OSError:
                pass
        return str(p)
    except Exception:
        return ""


if __name__ == "__main__":
    print("窗口:", active_window())
    print("人话:", describe())
    print("允许看:", can_look())
