"""她能看见主人在用什么：前台窗口一句话，权限由 desk_peek.json / 控制台控制。

只读：不记录键盘、不读剪贴板、不扫文件。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter

ROOT = Path(r"D:\QQrobot")
CFG = ROOT / "desk_peek.json"

sys.path.insert(0, str(ROOT / "tools"))
try:
    from desk_peek import active_window, can_look, describe
except Exception as exc:  # noqa: BLE001
    logger.info(f"[desk_peek] 工具加载失败：{exc}")
    active_window = None
    describe = None
    can_look = None


def _cfg() -> dict:
    try:
        return json.loads(CFG.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


class DeskPeek(star.Star):
    def __init__(self, context: star.Context) -> None:
        super().__init__(context)

    # ---------------- 给模型用 ----------------
    @filter.llm_tool(name="peek_desktop")
    async def peek_tool(self, event: AstrMessageEvent):
        """偷看一眼主人电脑上现在开着什么窗口（只读前台窗口标题，不看内容）。

        Returns:
            string: 一句话描述，例如「在写代码：main.py - Visual Studio Code」
        """
        try:
            ok, why = can_look()
            if not ok:
                return why
            line = describe()
            logger.info(f"[desk_peek] 看了一眼：{line}")
            return line
        except Exception as exc:  # noqa: BLE001
            return f"看不了：{exc}"

    # ---------------- 手动命令 ----------------
    @filter.command("在看什么", alias={"你看到啥了"})
    async def cmd_peek(self, event: AstrMessageEvent):
        ok, why = can_look()
        if not ok:
            yield event.plain_result(why)
            return
        yield event.plain_result(describe())

    @filter.command("允许看屏幕")
    async def cmd_allow(self, event: AstrMessageEvent):
        cfg = _cfg()
        cfg["enabled"] = True
        CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        yield event.plain_result("好，那我可以看你屏幕了。不想让我看就说「不许看」。")

    @filter.command("不许看屏幕")
    async def cmd_deny(self, event: AstrMessageEvent):
        cfg = _cfg()
        cfg["enabled"] = False
        CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        yield event.plain_result("行，我不看了。")
