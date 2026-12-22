"""唱歌彩蛋：节选走语音、整首走文件。

素材库（voice_clips/index.json v2）：
  clips/  12 秒节选（默认发这个）
  full/   整首（只有明确说"整首/完整"时才发）

发送策略：
- 节选 → Record（SnowLuma 自动转 silk）
- 整首 → File（语音消息有时长上限，整首几 MB 发语音会失败）
- 顺序：等文字发完（after_message_sent）再发音频，避免"语音抢在文字前面"
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import datetime
from pathlib import Path
import subprocess
from uuid import uuid4

from .listening import ListeningMemory, QUESTIONS
from astrbot.core.star.filter.command import GreedyStr

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import File, Record
from astrbot.core.message.message_event_result import MessageChain

LIB = Path(r"D:\QQrobot\voice_clips")
INDEX = LIB / "index.json"
ARCHIVE = Path(r"D:\QQrobot\chat_archive")
PENDING_KEY = "pending_clip"
FULL_HINTS = ("整首", "完整", "全曲", "全长")


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        super().__init__(context)
        self._listening = ListeningMemory(LIB.parent / "data" / "co_listening.json")
        self._listen_busy: set[str] = set()

    # ---------------- 数据 ----------------
    def _index(self) -> dict:
        try:
            data = json.loads(INDEX.read_text(encoding="utf-8"))
            if "clips" not in data and isinstance(data.get("items"), list):
                data = {"clips": data["items"], "fulls": []}
            clips = [{**c, "path": str(LIB / c["file"])} for c in data.get("clips") or []
                     if (LIB / c.get("file", "")).is_file()]
            fulls = [{**c, "path": str(LIB / c["file"])} for c in data.get("fulls") or []
                     if (LIB / c.get("file", "")).is_file()]
            return {"clips": clips, "fulls": fulls}
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[clips] 索引读取失败：{exc}")
            return {"clips": [], "fulls": []}

    def _pick(self, want: str, full: bool) -> tuple[dict | None, str]:
        data = self._index()
        pool = data["fulls"] if full else data["clips"]
        if not pool:
            return None, "素材库是空的"
        want = (want or "").strip()
        for h in FULL_HINTS:
            if h in want:
                want = want.replace(h, "").strip()
        if want:
            pool = [c for c in pool if want in str(c.get("song"))]
            if not pool:
                names = "、".join(sorted({str(c.get("song")) for c in data["clips"]}))
                return None, f"没有「{want}」，有的歌是：{names}"
        return random.choice(pool), ""

    # ---------------- 发送 ----------------
    async def _send_audio(self, umo: str, info: dict) -> bool:
        path = Path(info.get("path", ""))
        if not path.is_file():
            return False
        is_full = info.get("type") == "full"
        try:
            if is_full:
                ok = await self.context.send_message(
                    umo, MessageChain([File(name=path.name, file=str(path))])
                )
            else:
                ok = await self.context.send_message(
                    umo, MessageChain([Record.fromFileSystem(str(path))])
                )
            if ok:
                self._archive(umo, info)
                return True
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[clips] 发送失败，改发文件：{exc}")
        try:
            ok = await self.context.send_message(
                umo, MessageChain([File(name=path.name, file=str(path))])
            )
            if ok:
                self._archive(umo, info)
            return bool(ok)
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[clips] 文件发送也失败：{exc}")
            return False

    def _archive(self, umo: str, info: dict) -> None:
        try:
            d = ARCHIVE / re.sub(r"[^\w\-]+", "_", umo).strip("_")[:80]
            d.mkdir(parents=True, exist_ok=True)
            kind = "整首" if info.get("type") == "full" else "一段"
            activity = info.get("activity") == "co_listening"
            description = (
                f"（一起听了一段曲库原音）《{info.get('song')}》"
                if activity else f"（唱了{kind}）《{info.get('song')}》"
            )
            rec = {
                "t": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                "role": "bot",
                "uid": "self",
                "name": "本鲸",
                "text": description,
            }
            with (d / f"{datetime.now():%Y-%m-%d}.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # ---------------- 钩子 ----------------
    @filter.after_message_sent()
    async def send_pending(self, event: AstrMessageEvent) -> None:
        info = event.get_extra(PENDING_KEY)
        if not info:
            return
        event.set_extra(PENDING_KEY, None)
        await asyncio.sleep(0.6)
        await self._send_audio(event.unified_msg_origin, info)

    async def _fallback(self, event: AstrMessageEvent, delay: int = 15) -> None:
        await asyncio.sleep(delay)
        info = event.get_extra(PENDING_KEY)
        if not info:
            return
        event.set_extra(PENDING_KEY, None)
        logger.info("[clips] after 钩子没触发，直接补发")
        await self._send_audio(event.unified_msg_origin, info)

    def _queue(self, event: AstrMessageEvent, info: dict) -> None:
        event.set_extra(PENDING_KEY, info)
        asyncio.create_task(self._fallback(event))

    def _listening_clip(self, want: str) -> tuple[dict | None, str]:
        info, error = self._pick(want, full=False)
        if info:
            return {**info, "activity": "co_listening", "source_label": "曲库原音"}, ""
        info, error = self._pick(want, full=True)
        if not info:
            return None, error
        # Reuse the library file, decode a short excerpt, and retain a unique name.
        ffmpeg = Path(r"C:\Users\venti\miniforge3\Library\bin\ffmpeg.exe")
        probe = ffmpeg.with_name("ffprobe.exe")
        duration = subprocess.run(
            [str(probe), "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", info["path"]],
            capture_output=True, text=True, timeout=15, check=True,
        )
        seconds = float(duration.stdout.strip())
        if seconds < 5:
            raise ValueError("这首素材太短")
        start = max(0, min(seconds * .25, seconds - 18))
        folder = LIB.parent / "voice_out" / "listening"
        folder.mkdir(parents=True, exist_ok=True)
        output = folder / f"{uuid4().hex}.mp3"
        process = subprocess.run(
            [str(ffmpeg), "-nostdin", "-v", "error", "-i", info["path"],
             "-ss", str(start), "-t", "18", "-c:a", "libmp3lame", "-b:a", "128k", str(output)],
            capture_output=True, timeout=30,
        )
        if process.returncode != 0 or not output.is_file() or output.stat().st_size < 1000:
            output.unlink(missing_ok=True)
            raise ValueError("这段音频没准备好")
        return {**info, "type": "clip", "path": str(output),
                "activity": "co_listening", "source_label": "曲库原音"}, ""

    @filter.command("一起听歌")
    async def listen_together(self, event: AstrMessageEvent, song: GreedyStr = ""):
        """一起听一段曲库音频，接着聊听感；/一起听歌 结束。"""
        if not event.is_private_chat():
            yield event.plain_result("一起听歌先在私聊里用，来私聊叫我。")
            return
        key = event.unified_msg_origin
        want = str(song or "").strip().strip("《》")
        if want in ("结束", "停", "停止", "不听了", "退出"):
            if key in self._listen_busy:
                yield event.plain_result("音频还在准备，等这段发完就可以结束。")
                return
            self._listening.stop(key)
            yield event.plain_result("好，这轮先听到这里。")
            return
        if key in self._listen_busy:
            yield event.plain_result("这段还在准备，等一下。")
            return
        self._listen_busy.add(key)
        try:
            info, error = await asyncio.to_thread(self._listening_clip, want)
            if not info:
                yield event.plain_result(error)
                return
            question = random.choice(QUESTIONS)
            yield event.plain_result(f"一起听《{info['song']}》这一段曲库原音。\n{question}")
            if await self._send_audio(key, info):
                self._listening.start(key, info, question)
                event.set_extra("feiyu_audio_scheduled", True)
            else:
                yield event.plain_result("这段没发出去，我们待会儿再试。")
        except Exception as exc:
            logger.warning(f"[listening] 一起听歌失败：{type(exc).__name__}")
            yield event.plain_result("这段暂时没准备好，换首试试。")
        finally:
            self._listen_busy.discard(key)

    @filter.on_llm_request()
    async def listening_context(self, event: AstrMessageEvent, req) -> None:
        if not event.is_private_chat() or event.get_extra("co_listening_injected"):
            return
        current = getattr(req, "system_prompt", "") or ""
        if "大肥鱼" not in current and "鲸鱼娘" not in current:
            return
        context = self._listening.context(event.unified_msg_origin, event.get_message_str() or "")
        if context:
            req.system_prompt = current + "\n\n" + context
            event.set_extra("co_listening_injected", True)

    # ---------------- 指令 / 工具 ----------------
    @filter.command("唱一段")
    async def sing(self, event: AstrMessageEvent, song: str = ""):
        """唱一段（默认节选；说「整首」才发完整）"""
        full = any(h in (song or "") for h in FULL_HINTS)
        info, err = self._pick(song, full=full)
        if info is None:
            yield event.plain_result(err)
            return
        self._queue(event, info)
        if full:
            yield event.plain_result(
                f"整首《{info.get('song')}》给你，{info.get('size_kb', 0)//1024} MB，慢慢听"
            )
        else:
            yield event.plain_result(f"喏 唱一段…《{info.get('song')}》")

    @filter.command("歌单")
    async def song_list(self, event: AstrMessageEvent):
        data = self._index()
        if not data["clips"]:
            yield event.plain_result("素材库是空的")
            return
        songs: dict[str, dict] = {}
        for c in data["clips"]:
            k = str(c.get("song"))
            songs.setdefault(k, {"clips": 0, "full": False})
            songs[k]["clips"] += 1
        for f in data["fulls"]:
            songs.setdefault(str(f.get("song")), {"clips": 0, "full": False})["full"] = True
        lines = [
            f"· {k}（{v['clips']} 段节选{'｜有整首' if v['full'] else ''}）"
            for k, v in songs.items()
        ]
        yield event.plain_result(
            "彩蛋曲库：\n" + "\n".join(lines) + "\n\n/唱一段 或 /唱一段 歌名；加「整首」发完整版"
        )

    @filter.llm_tool(name="sing_a_clip")
    async def sing_tool(self, event: AstrMessageEvent, song: str = "", full: bool = False):
        """播放素材库已有的原录音，不进行音色转换。只有用户要听素材、原声或录好的片段时使用；用户要求你唱歌、翻唱或唱新歌时应使用 cover_sing。默认放 12 秒节选，整首须 full=True。

        Args:
            song(string): 歌名关键词，留空随机
            full(boolean): 是否发整首，默认 False
        """
        info, err = self._pick(song, full=bool(full))
        if info is None:
            return err
        self._queue(event, info)
        kind = "整首" if info.get("type") == "full" else "一段"
        return f"准备播放曲库原录音{kind}《{info.get('song')}》，这次没有进行翻唱，不要称为刚唱的"
