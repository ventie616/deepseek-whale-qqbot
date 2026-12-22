"""全局运行开关：控制台点了「启动」，那些会自己动的插件才跑。

默认关闭 —— 开机后除非手动启动，否则不主动发消息、不自动刷、不自动唱。

文件：D:\\QQrobot\\runtime_switch.json
  {"active": false, "since": "...", "by": "console"}
"""

from __future__ import annotations

import json
import pathlib
import time

ROOT = pathlib.Path(r"D:\QQrobot")
SWITCH = ROOT / "runtime_switch.json"


def _read() -> dict:
    try:
        return json.loads(SWITCH.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def is_active() -> bool:
    """是否允许自主行为。文件不存在也视为关闭（安全默认）。"""
    return bool(_read().get("active"))


def set_active(active: bool, by: str = "console") -> dict:
    data = {
        "active": bool(active),
        "since": time.strftime("%Y-%m-%d %H:%M:%S"),
        "by": by,
    }
    try:
        SWITCH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return data


def status() -> dict:
    d = _read()
    return {"active": bool(d.get("active")), "since": d.get("since"), "by": d.get("by")}
