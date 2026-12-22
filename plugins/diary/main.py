"""她自己写日记：每天 22 点后写一篇，存在 diary/YYYY-MM-DD.md。

- 素材：当天心情 / B站 做过的事 / 聊过的话（从 chat_archive 取样）
- 语气：读人格 + 她自己以前写的日记，按她的口吻写，不是总结报告
- 她能用工具 write_diary / read_diary，也能被 /日记 /写日记 触发
- 每天注入「昨天写的日记」到 system_prompt，让经历能接上
"""

from __future__ import annotations

try:
    import sys as _sys_gate
    _sys_gate.path.insert(0, str(__import__("pathlib").Path(r"D:\QQrobot") / "tools"))
    from runtime_gate import is_active as _gate_active
except Exception:  # 没有开关文件时按「允许」处理，避免误伤
    def _gate_active():
        return True

import asyncio
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(r"D:\QQrobot\tools")))
try:
    from textnorm import fix_punct as _tn_fix  # noqa: E402
except Exception:
    _tn_fix = None

from astrbot.api import logger, star


try:  # 易变注入挂到用户消息后，让 system_prompt 保持稳定（缓存友好）
    from astrbot.core.agent.message import TextPart as _TextPart
except Exception:  # pragma: no cover
    _TextPart = None


def _extra(req, text: str) -> None:
    """注意：extra_user_content_parts 会被写进会话历史，越攒越贵，
    所以这里仍然写 system_prompt（只在当次生效，不进历史）。"""
    req.system_prompt += text
from astrbot.api.event import AstrMessageEvent, filter

ROOT = Path(r"D:\QQrobot")
DIARY = ROOT / "diary"
ARCHIVE = ROOT / "chat_archive"
ACTIVITY = ROOT / "bili_activity.jsonl"
MOOD = ROOT / "mood.json"
PERSONA = ROOT / "persona" / "whale-girl.md"
DM_CFG = ROOT / "proactive_dm.json"
PUSH_CFG = ROOT / "bili_push.json"
TRIGGER = ROOT / "diary_trigger.json"
RESULT = ROOT / "diary_trigger_result.json"

MAX_CHARS = 560
WRITE_HOUR = 22          # 22 点后才写当天的
SAMPLE_MSGS = 8


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _owner_qq() -> str:
    for p in (DM_CFG, PUSH_CFG):
        cfg = _load_json(p, {})
        qq = str((cfg or {}).get("target_qq") or "").strip()
        if qq:
            return qq
    return ""


def _persona() -> str:
    try:
        text = PERSONA.read_text(encoding="utf-8")
        lines = [l for l in text.splitlines() if not l.startswith(("#", ">"))]
        return "\n".join(lines).strip()
    except Exception:
        return "你是鲸鱼娘，一只住在主人电脑里的鲸鱼女儿。"


def _sample(items: list[tuple], n: int) -> list[tuple]:
    """全天均匀取样，保留首尾，避免只看最后几句。"""
    if len(items) <= n:
        return items
    step = len(items) / n
    picked = [items[min(int(i * step), len(items) - 1)] for i in range(n)]
    picked[-1] = items[-1]
    return picked


def _day_events(day: str) -> str:
    """素材：私聊是主体，B站 和群聊只当背景。"""
    parts = [f"【日期】{day}"]

    mood = _load_json(MOOD, {})
    if str(mood.get("date")) == day:
        parts.append(f"【今天的心情】{mood.get('mood')}：{mood.get('note')}")

    private: list[tuple[str, str, str]] = []
    group: list[tuple[str, str, str]] = []
    if ARCHIVE.exists():
        for d in ARCHIVE.iterdir():
            if not d.is_dir():
                continue
            f = d / f"{day}.jsonl"
            if not f.is_file():
                continue
            bucket = private if "FriendMessage" in d.name else group
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                who = "你" if r.get("role") == "bot" else "他"
                text = str(r.get("text") or "").replace("\n", " ").strip()
                # 跳过 B站 归档行（"[B站评论] …" / "[B站] …"），那不是聊天
                if text and not text.startswith("[B站"):
                    bucket.append((str(r.get("t"))[11:16], who, text[:34]))
    private.sort(key=lambda x: x[0])
    group.sort(key=lambda x: x[0])

    # 主体：私聊，全天取样
    if private:
        picked = _sample(private, 16)
        parts.append("【今天和主人的对话（按时间，主体素材）】\n"
                     + "\n".join(f"{tm} {w}：{x}" for tm, w, x in picked))
    else:
        parts.append("【今天和主人的对话】没有记录")

    # 背景：她在群里说的话（最多两句）
    her_group = [x for x in group if x[1] == "你"][-2:]
    if her_group:
        parts.append("【背景：你在群里说过的话】\n"
                     + "\n".join(f"{tm}：{x}" for tm, _, x in her_group))

    # 背景：B站（最多两条，只给标题和一句话）
    acts = []
    if ACTIVITY.exists():
        for line in ACTIVITY.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                a = json.loads(line)
            except Exception:
                continue
            if str(a.get("t"))[:10] != day:
                continue
            if a.get("kind") == "comment":
                acts.append(f"《{str(a.get('title'))[:18]}》")
        if acts:
            parts.append("【背景：今天刷B站评论过的视频】\n" + "、".join(acts[-2:]))

    return "\n\n".join(parts)


def _recent_entries(n: int = 2) -> list[str]:
    if not DIARY.exists():
        return []
    files = sorted(DIARY.glob("*.md"))
    out = []
    for f in files[-n:]:
        try:
            t = f.read_text(encoding="utf-8").strip()
            if t:
                out.append(t[:300])
        except Exception:
            continue
    return out


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        super().__init__(context)
        self._stop = False
        self._task: asyncio.Task | None = None

    # ---------------- 读写 ----------------
    @staticmethod
    def _path(day: str) -> Path:
        return DIARY / f"{day}.md"

    def _read(self, day: str) -> str:
        p = self._path(day)
        try:
            return p.read_text(encoding="utf-8").strip() if p.is_file() else ""
        except Exception:
            return ""

    def _save(self, day: str, text: str) -> None:
        DIARY.mkdir(parents=True, exist_ok=True)
        self._path(day).write_text(text.strip() + "\n", encoding="utf-8")

    @staticmethod
    def _clean(text: str) -> str:
        s = str(text or "").strip()
        s = re.sub(r"^(日记|【.*?】|第[一二三]行)[：:]\s*", "", s)
        s = re.sub(r"^\s*[-*·]\s*", "", s, flags=re.M)
        if _tn_fix is not None:
            s = _tn_fix(s, split_long_lines=False, end_punct=False)
        return s[:MAX_CHARS].strip()

    # ---------------- 生成 ----------------
    def _umo(self) -> str | None:
        qq = _owner_qq()
        if not qq:
            return None
        try:
            for platform in self.context.platform_manager.platform_insts:
                if platform.meta().name == "aiocqhttp":
                    return f"{platform.meta().id}:FriendMessage:{qq}"
        except Exception:
            return None
        return None

    async def _compose(self, day: str, nudge: str = "") -> str:
        provider = await self.context.get_using_provider_async(self._umo())
        if provider is None:
            raise RuntimeError("无可用 provider")

        style = _recent_entries(2)
        system = _persona() + """

【今天你要写自己的日记，重点不是流水账】
- 主体是今天和主人之间发生的事：他说了什么、你怎么回的、当时什么反应
- 必须写清两件事：
  1) 行为逻辑：你为什么那样说/那样做（别只复述过程）
  2) 情感变化：今天心情怎么走的——早上怎样、中间什么时候被触动或别扭、晚上怎样
- B站 和群聊只是背景，用得上就带一句，用不上就不提
- 4~6 句，120~220 字，第一人称，口语
- 不要标题、不要列点、不要"今天真是充实的一天"这种总结腔
- 当天没有聊天或浏览记录就少写，只写有依据的状态；不从旧日记补造今天的经历或连续天数
- 只输出日记正文，不要解释"""

        if style:
            system += "\n\n【以往日记，只参考语气，不把其中的事件、天数和情绪续写成今天的事实】\n" + "\n---\n".join(style)

        prompt = _day_events(day) + "\n\n用你的话写今天的日记。"
        if nudge:
            prompt += "\n" + nudge
        resp = await provider.text_chat(prompt=prompt, system_prompt=system)
        return self._clean((resp.completion_text or "").strip())

    async def _write_day(self, day: str, force: bool = False) -> tuple[bool, str]:
        if not force and self._read(day):
            return False, "今天已经写过了"
        try:
            text = await self._compose(day)
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[diary] 生成失败：{exc}")
            return False, f"生成失败：{exc}"
        if text and len(text) < 80:
            # 太短就再要一次，明确要求多写点
            try:
                retry = await self._compose(day, nudge="上一版太短了：这次写满 4~6 句，重点写清你的行为逻辑和心情变化。")
                if len(retry) > len(text):
                    text = retry
            except Exception:
                pass
        if not text:
            logger.info("[diary] 生成是空的，跳过")
            return False, "写不出来"
        self._save(day, text)
        logger.info(f"[diary] 写好 {day}（{len(text)} 字）")
        return True, text

    # ---------------- 循环 ----------------
    async def _watch_trigger(self) -> None:
        """控制台点「重写」时，写 diary_trigger.json 通知这里干活。"""
        while not self._stop:
            try:
                if TRIGGER.is_file():
                    payload = _load_json(TRIGGER, {})
                    TRIGGER.unlink(missing_ok=True)
                    day = datetime.now().strftime("%Y-%m-%d")
                    ok, text = await self._write_day(day, force=True)
                    RESULT.write_text(
                        json.dumps(
                            {"ok": ok, "day": day, "text": text if ok else "",
                             "at": datetime.now().strftime("%H:%M:%S")},
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                    logger.info(f"[diary] 控制台触发重写：{'成功' if ok else text}")
            except Exception as exc:  # noqa: BLE001
                logger.info(f"[diary] 触发器异常：{exc}")
            await asyncio.sleep(5)

    async def _loop(self) -> None:
        await asyncio.sleep(120)
        while not self._stop:
            if not _gate_active():
                await asyncio.sleep(60)
                continue
            try:
                now = datetime.now()
                if now.hour >= WRITE_HOUR:
                    day = now.strftime("%Y-%m-%d")
                    if not self._read(day):
                        await self._write_day(day)
            except Exception as exc:  # noqa: BLE001
                logger.info(f"[diary] 循环异常：{exc}")
            await asyncio.sleep(600)

    async def initialize(self) -> None:
        DIARY.mkdir(parents=True, exist_ok=True)
        self._task = asyncio.create_task(self._loop())
        self._watcher = asyncio.create_task(self._watch_trigger())

    async def terminate(self) -> None:
        self._stop = True
        for task in (getattr(self, "_task", None), getattr(self, "_watcher", None)):
            if task:
                task.cancel()

    # ---------------- 注入 ----------------
    @filter.on_llm_request()
    async def inject_diary(self, event: AstrMessageEvent, req) -> None:
        message = event.get_message_str() or ""
        if not re.search(
            r"日记|昨天|前天|这些天|这几天|还记得|那几天|"
            r"(?:最近|今天|之前|上次).{0,8}(?:刷|看|干|做|发|聊|过得)", message
        ):
            return
        today = date.today()
        y = (today - timedelta(days=1)).strftime("%Y-%m-%d")
        y_text = self._read(y)
        t_text = self._read(today.strftime("%Y-%m-%d"))
        chunks = []
        if y_text:
            chunks.append(f"【你昨天写的日记】\n{y_text[:300]}")
        if t_text:
            chunks.append(f"【你今天写的日记】\n{t_text[:300]}")
        if not chunks:
            return
        _extra(req, (
            "\n\n" + "\n\n".join(chunks)
            + "\n（日记是过去写下的感受和自述，不是已核验的事件清单。"
            "只用与当前问题相关的部分；事实、日期和发送结果以对应记录为准。"
            "过去的失落不代表当前情绪，不据此责问对方，也不照搬旧句子。）"
        ))

    # ---------------- 指令 ----------------
    @filter.command("日记")
    async def show_diary(self, event: AstrMessageEvent, when: str = ""):
        """看日记：/日记 今天，/日记 昨天，/日记 2026-10-24"""
        w = (when or "").strip() or "今天"
        today = date.today()
        if w in ("今天", "today", ""):
            day = today.strftime("%Y-%m-%d")
        elif w in ("昨天", "yesterday"):
            day = (today - timedelta(days=1)).strftime("%Y-%m-%d")
        elif re.match(r"^\d{4}-\d{1,2}-\d{1,2}$", w):
            day = w
        else:
            yield event.plain_result("看不懂日期，用 今天 / 昨天 / 2026-10-24")
            return
        text = self._read(day)
        if not text:
            yield event.plain_result(f"{day} 还没写")
            return
        yield event.plain_result(f"{day}\n{text}")

    @filter.command("写日记")
    async def write_diary_cmd(self, event: AstrMessageEvent):
        """立刻写今天的日记（已有会重写）"""
        day = date.today().strftime("%Y-%m-%d")
        ok, text = await self._write_day(day, force=True)
        if ok:
            yield event.plain_result(f"写好了（{len(text)} 字）：\n{text}")
        else:
            yield event.plain_result(f"没写成：{text}")

    # ---------------- 工具 ----------------
    @filter.llm_tool(name="write_diary")
    async def write_diary_tool(self, event: AstrMessageEvent, content: str = ""):
        """把今天的事写成日记存下来（她自己的日记本）。

        Args:
            content(string): 日记正文，2~5 句，第一人称
        """
        text = self._clean(content)
        if not text:
            return "内容为空，没写"
        day = date.today().strftime("%Y-%m-%d")
        old = self._read(day)
        merged = (old + "\n" + text).strip() if old else text
        self._save(day, merged[:MAX_CHARS * 2])
        return f"记下今天的日记了（{len(text)} 字）"

    @filter.llm_tool(name="read_diary")
    async def read_diary_tool(self, event: AstrMessageEvent, when: str = "昨天"):
        """读自己以前写的日记。

        Args:
            when(string): 今天 / 昨天 / 2026-10-24
        """
        today = date.today()
        w = (when or "昨天").strip()
        if w in ("今天", "today"):
            day = today.strftime("%Y-%m-%d")
        elif w in ("昨天", "yesterday"):
            day = (today - timedelta(days=1)).strftime("%Y-%m-%d")
        elif re.match(r"^\d{4}-\d{1,2}-\d{1,2}$", w):
            day = w
        else:
            day = (today - timedelta(days=1)).strftime("%Y-%m-%d")
        text = self._read(day)
        return f"{day}：{text}" if text else f"{day} 没有日记"
