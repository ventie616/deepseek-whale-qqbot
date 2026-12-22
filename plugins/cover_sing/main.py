"""她会唱歌：曲库直接唱；曲库没有的，去酷狗搜一首，下下来换成她的声音。

- /翻唱            随机一首（曲库）
- /翻唱 3          第 3 首
- /翻唱 稻香       曲库没有就去酷狗找
- 自己唱：每天活跃时段随机一次
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import subprocess
import time
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import astrbot.api.message_components as Comp
import httpx
from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.core.star.filter.command import GreedyStr


try:
    import sys as _sys_gate
    _sys_gate.path.insert(0, str(__import__("pathlib").Path(r"D:\QQrobot") / "tools"))
    from runtime_gate import is_active as _gate_active
except Exception:  # 没有开关文件时按「允许」处理，避免误伤
    def _gate_active():
        return True


from cover_pipeline import allowed_source, audio_info, error_reason, render_cover

ROOT = Path(r"D:\QQrobot")
CLIPS = ROOT / "voice_clips"
OUT = ROOT / "voice_out"
COVERS = ROOT / "covers"   # 翻唱成品单独放
CFG = ROOT / "cover_sing.json"
LOG = ROOT / "cover_sing.jsonl"
STATE = ROOT / "cover_state.json"
COOKIE_FILE = ROOT / "secrets" / "kugou_cookie.txt"
BILI_COOKIES = ROOT / "secrets" / "bili_cookies.txt"
PY = r"D:\QQrobot\venv\Scripts\python.exe"
FFMPEG = r"C:\Users\venti\miniforge3\Library\bin\ffmpeg.EXE"
WSL_DISTRO = "Ubuntu-22.04"
WSL_PY = "/root/.local/share/feiyu-voice/cuda/rvc/venv/bin/python"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120 Safari/537.36",
      "Referer": "https://www.kugou.com/"}
# B站 必须用 bilibili 的 Referer，否则 playurl 直接 403
BILI_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120 Safari/537.36",
           "Referer": "https://www.bilibili.com/"}

DEFAULT = {
    "enabled": True,
    "auto_daily": 1,
    "active_hours": [11, 23],
    "notify_qq": 3328480063,
    "online_search": True,
    "bili_require_hires": True,
    "max_duration": 420,
    "bili_allow_188k": False,
}


def _cfg() -> dict:
    out = dict(DEFAULT)
    try:
        out.update(json.loads(CFG.read_text(encoding="utf-8")))
    except Exception:
        pass
    return out


def _state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _songs() -> list[dict]:
    try:
        idx = json.loads((CLIPS / "index.json").read_text(encoding="utf-8"))
        return [f for f in idx.get("fulls", []) if (CLIPS / f["file"]).exists()]
    except Exception:
        return []


def _clean_query(raw: str) -> str:
    q = str(raw or "").strip()
    q = re.sub(r"^[\s/\\:：,，。]+", "", q)
    for ch in "《》「」“”\"'":
        q = q.replace(ch, "")
    return q.strip(" 　.。,，")


def _norm(s: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]", "", str(s or "")).lower()


def _cookie() -> str:
    try:
        return COOKIE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        mid = hashlib.md5(str(random.random()).encode()).hexdigest()
        dfid = "".join(random.choice("0123456789abcdef") for _ in range(10))
        return f"kg_mid={mid}; kg_dfid={dfid}"


def _get(url: str, timeout: float = 30) -> bytes:
    req = urllib.request.Request(url, headers={**UA, "Cookie": _cookie()})
    return urllib.request.urlopen(req, timeout=timeout).read()





def _download_bili_audio(client: httpx.Client, url: str, path: Path) -> None:
    """Read playback ranges and reject incomplete or inconsistent files."""
    limit = 64 * 1024 * 1024
    chunk_size = 1024 * 1024
    offset = 0
    total_size = None
    deadline = time.monotonic() + 90
    with path.open("wb") as stream:
        while True:
            if time.monotonic() >= deadline:
                raise RuntimeError("B站音源下载超时")
            headers = {**BILI_UA, "Range": f"bytes={offset}-{offset + chunk_size - 1}"}
            with client.stream("GET", url, headers=headers) as result:
                result.raise_for_status()
                expected = None
                if result.status_code == 206:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", result.headers.get("Content-Range", ""))
                    if not match:
                        raise RuntimeError("B站音轨响应缺少完整的分段信息")
                    start, end, declared_size = map(int, match.groups())
                    if (start != offset or end < start or end >= declared_size
                            or end >= offset + chunk_size or declared_size > limit
                            or (total_size is not None and total_size != declared_size)):
                        raise RuntimeError("B站音轨分段范围不一致")
                    total_size = declared_size
                    expected = end - start + 1
                elif result.status_code != 200 or offset:
                    raise RuntimeError("B站音轨续传响应不一致")
                received = 0
                for chunk in result.iter_bytes():
                    received += len(chunk)
                    if offset + received > limit or (expected is not None and received > expected):
                        raise RuntimeError("B站音轨响应超出预期大小")
                    if time.monotonic() >= deadline:
                        raise RuntimeError("B站音源下载超时")
                    stream.write(chunk)
                if not received or (expected is not None and received != expected):
                    raise RuntimeError("B站音轨响应不完整")
                offset += received
            if total_size is None or offset == total_size:
                return


class CoverSing(star.Star):
    def __init__(self, context: star.Context) -> None:
        super().__init__(context)
        self._busy = False
        self._retry_after = 0.0
        self._auto_task = None

    # ---------------- 酷狗 ----------------
    def _kugou_search(self, name: str) -> list[dict]:
        q = urllib.parse.quote(name)
        url = ("https://songsearch.kugou.com/song_search_v2?"
               f"keyword={q}&page=1&pagesize=10&platform=WebFilter&tag=em&filter=2&iscorrection=1")
        try:
            d = json.loads(_get(url))
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[cover] 酷狗搜索失败：{exc}")
            return []
        rows = ((d.get("data") or {}).get("lists") or [])
        out = []
        for r in rows:
            dur = int(r.get("Duration") or 0)
            if dur < 45 or dur > int(_cfg().get("max_duration", 420)):
                continue
            out.append({
                "hash": r.get("FileHash") or "",
                "song": re.sub(r"<[^>]+>", "", str(r.get("SongName") or "")),
                "singer": re.sub(r"<[^>]+>", "", str(r.get("SingerName") or "")),
                "duration": dur,
                "album_id": r.get("AlbumID") or "",
                "hq_hash": r.get("HQFileHash") or "",
                "sq_hash": r.get("SQFileHash") or "",
            })
        nk = _norm(name)
        out.sort(key=lambda x: 0 if nk and nk in _norm(x["song"]) else 1)
        return out

    def _kg_cookie_parts(self) -> dict:
        parts = {}
        for seg in _cookie().split(";"):
            if "=" in seg:
                k, v = seg.strip().split("=", 1)
                parts[k.strip()] = v.strip()
        return parts

    def _kg_is_vip(self) -> bool:
        """secrets/kugou_cookie.txt 里有 KugooID + t（扫码登录后）才算登录了。"""
        if not COOKIE_FILE.exists():
            return False
        parts = self._kg_cookie_parts()
        return bool(parts.get("KugooID") and parts.get("t"))

    KG_SIGN_KEY = "NVPh5oo715z5DIWAeQlhMDsWXXQV4hwt"

    def _kg_play_url(self, hash_: str, album_id: str = "") -> dict:
        """酷狗网页播放器同款签名接口 songinfo：会员可拿 128 / 320 / 无损 flac。"""
        parts = self._kg_cookie_parts()
        mid = parts.get("mid") or parts.get("kg_mid") or hashlib.md5(str(random.random()).encode()).hexdigest()
        dfid = parts.get("dfid") or parts.get("kg_dfid") or "".join(
            random.choice("0123456789abcdef") for _ in range(10))
        params = {
            "srcappid": "2919",
            "clientver": "20000",
            "clienttime": str(int(time.time() * 1000)),
            "mid": mid,
            "uuid": mid,
            "dfid": dfid,
            "appid": "1014",
            "platid": "4",
            "hash": hash_,
            "album_id": str(album_id or ""),
            "token": parts.get("t", ""),
            "userid": parts.get("KugooID", ""),
        }
        concat = "".join(f"{k}={params[k]}" for k in sorted(params))
        params["signature"] = hashlib.md5(
            (self.KG_SIGN_KEY + concat + self.KG_SIGN_KEY).encode()).hexdigest()
        url = "https://wwwapi.kugou.com/play/songinfo?" + urllib.parse.urlencode(params)
        try:
            data = json.loads(_get(url))
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[cover] 酷狗 songinfo 失败：{exc}")
            return {}
        payload = data.get("data") if isinstance(data.get("data"), dict) else {}
        play = payload.get("play_url") or ""
        if not play:
            return {}
        bitrate = int(payload.get("bitrate") or 0)
        ext = "flac" if bitrate >= 700 else ("mp3" if bitrate else "mp3")
        return {"url": play, "bitrate": bitrate, "ext": ext,
                "size": int(payload.get("filesize") or 0)}

    def _kugou_fetch(self, cand: dict, name: str) -> dict:
        # 有会员：SQ（无损）→ HQ（320k）→ 128k；没会员只有 128k 一档
        attempts = []
        if self._kg_is_vip():
            if cand.get("sq_hash"):
                attempts.append(("sq", cand["sq_hash"], "flac"))
            if cand.get("hq_hash"):
                attempts.append(("hq", cand["hq_hash"], "mp3"))
        attempts.append(("128", cand["hash"], "mp3"))

        got, used = {}, None
        for tag, hash_, ext_hint in attempts:
            try:
                found = self._kg_play_url(hash_, cand.get("album_id", ""))
            except Exception as exc:  # noqa: BLE001
                logger.info(f"[cover] 酷狗 {tag} 取地址失败：{exc}")
                continue
            if found.get("url"):
                got, used = found, (tag, hash_, ext_hint)
                break

        if not got:
            raise RuntimeError("酷狗这个版本没有可用音源（会员音源也没拿到）")

        tag, hash_, ext_hint = used
        ext = (got.get("ext") or ext_hint or "mp3").lower()
        if ext not in ("mp3", "flac", "m4a", "ogg", "wav"):
            ext = ext_hint
        stem = f"kg_{cand['hash'][:12]}"
        dest = CLIPS / "full" / f"{stem}.{ext}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".cover-source-", dir=dest.parent) as folder:
            temporary = Path(folder) / f"source.{ext}"
            temporary.write_bytes(_get(got["url"], timeout=120))
            info = audio_info(temporary)
            if info["duration"] > int(_cfg().get("max_duration", 420)):
                raise RuntimeError("音源超过时长上限")
            temporary.replace(dest)
        item = {"id": f"full_{stem}", "type": "full", "file": f"full/{stem}.{ext}",
                "song": name, "bvid": "", "title": f"{cand['song']} - {cand['singer']}",
                "up": cand.get("singer", ""), "duration": round(info["duration"], 2),
                "source": f"kugou-{tag}", "bitrate": got.get("bitrate") or 0}
        self._register_source(item)
        return item

    def _register_source(self, item: dict) -> None:
        path = CLIPS / "index.json"
        index = json.loads(path.read_text(encoding="utf-8"))
        fulls = index.setdefault("fulls", [])
        previous = next((i for i, row in enumerate(fulls) if row.get("file") == item["file"]), None)
        if previous is None:
            fulls.append(item)
        else:
            fulls[previous] = item
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False, suffix=".tmp") as stream:
            temporary = Path(stream.name)
            json.dump(index, stream, ensure_ascii=False, indent=2)
        try:
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


    # ---------------- B站（只要杜比 / Hi-Res 高品质音频） ----------------
    BAD_TITLE = ("现场", "live", "伴奏", "纯音乐",
                 "dj", "片段", "合集", "翻唱", "cover", "remix", "反应", "reaction")


    def _bili_json(self, url: str, timeout: float = 25):
        """带重试的 B站 JSON 请求（403/412 时退避重试）。"""
        import time as _time

        last = None
        for attempt in range(3):
            try:
                raw = urllib.request.urlopen(
                    urllib.request.Request(url, headers={**BILI_UA, "Cookie": self._bili_cookie()}),
                    timeout=timeout).read()
                return json.loads(raw)
            except Exception as exc:  # noqa: BLE001
                last = exc
                _time.sleep(1.2 * (attempt + 1))
        raise last  # type: ignore[misc]

    def _bili_view(self, aid_or_bvid: str) -> dict:
        url = ("https://api.bilibili.com/x/web-interface/view?" +
               (f"bvid={aid_or_bvid}" if str(aid_or_bvid).startswith("BV")
                else f"aid={aid_or_bvid}"))
        return (self._bili_json(url, timeout=20) or {}).get("data") or {}

    def _bili_cookie(self) -> str:
        try:
            acc = json.loads((ROOT / "bili_account.json").read_text(encoding="utf-8"))
            return (f"SESSDATA={acc.get('sessdata','')}; bili_jct={acc.get('bili_jct','')}; "
                    f"DedeUserID={acc.get('dedeuserid','')}")
        except Exception:
            return ""

    def _bili_audio_streams(self, bvid: str, cid: int) -> dict:
        url = (f"https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}"
               "&fnval=4048&fourk=1")
        payload = self._bili_json(url, timeout=25) or {}
        if payload.get("code", 0) != 0:
            raise RuntimeError(f"B站音源查询失败（{payload.get('code')}）")
        dash = (payload.get("data") or {}).get("dash") or {}
        def entries(value):
            if isinstance(value, dict):
                return [value]
            return [item for item in value or [] if isinstance(item, dict)]
        def urls(item):
            values = [item.get("baseUrl") or item.get("base_url")]
            values += item.get("backupUrl") or item.get("backup_url") or []
            return [value for value in values if isinstance(value, str) and value.startswith(("https://", "http://"))]
        hires = entries((dash.get("flac") or {}).get("audio"))
        dolby = entries((dash.get("dolby") or {}).get("audio"))
        normal = sorted(entries(dash.get("audio")), key=lambda item: int(item.get("id") or 0), reverse=True)
        hi_urls = [u for item in hires for u in urls(item)]
        dolby_urls = [u for item in dolby for u in urls(item)]
        normal_urls = urls(normal[0]) if normal else []
        require = bool(_cfg().get("bili_require_hires", True))
        allow_normal = not require or bool(_cfg().get("bili_allow_188k", False))
        candidates = hi_urls or dolby_urls or (normal_urls if allow_normal else [])
        return {"hires_url": hi_urls[0] if hi_urls else None,
                "dolby_url": dolby_urls[0] if dolby_urls else None,
                "normal_url": normal_urls[0] if normal_urls else None,
                "normal_id": normal[0].get("id") if normal else None,
                "urls": list(dict.fromkeys(candidates))}

    def _bili_search(self, name: str) -> list[dict]:
        """B站搜歌，只留杜比 / Hi-Res 的（非大会员会返回空并说明）。"""
        cfg = _cfg()
        require = bool(cfg.get("bili_require_hires", True))
        allow_188 = bool(cfg.get("bili_allow_188k", False))
        queries = [f"{name} Hi-Res", f"{name} 无损", name]
        seen, cands = set(), []
        for q in queries:
            try:
                r = subprocess.run(
                    [PY, "-m", "yt_dlp", f"bilisearch6:{q}", "--flat-playlist",
                     "--cookies", str(BILI_COOKIES), "--print", "%(id)s", "--no-warnings"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
                )
                ids = [x.strip() for x in (r.stdout or "").splitlines() if x.strip()]
            except Exception as exc:  # noqa: BLE001
                logger.info(f"[cover] B站搜索失败：{exc}")
                continue
            for item in ids:
                if item in seen:
                    continue
                seen.add(item)
                time.sleep(0.25)
                try:
                    v = self._bili_view(item)
                    title = str(v.get("title") or "")
                    page = (v.get("pages") or [{}])[0]
                    dur = int(page.get("duration") or v.get("duration") or 0)
                    bvid = v.get("bvid")
                    if not bvid or dur < 45 or dur > int(cfg.get("max_duration", 420)):
                        continue
                    low = title.lower()
                    if not allowed_source(title, name) or any(b in low for b in self.BAD_TITLE):
                        continue
                    if _norm(name) not in _norm(title):
                        continue
                    cid = page.get("cid")
                    st = self._bili_audio_streams(bvid, cid)
                    has_hi = bool(st["hires_url"] or st["dolby_url"])
                    if require and not has_hi and not allow_188:
                        continue
                    cands.append({"bvid": bvid, "title": title, "duration": dur,
                                  "hires": st["hires_url"], "dolby": st["dolby_url"],
                                  "normal": st["normal_url"], "normal_id": st["normal_id"], "urls": st["urls"]})
                except Exception:
                    continue
            if cands:
                break
        cands.sort(key=lambda x: 0 if (x["hires"] or x["dolby"]) else 1)
        return cands

    def _bili_fetch(self, cand: dict, name: str) -> dict:
        """尝试主备 CDN，解码为无损中间文件后再登记。"""
        urls = cand.get("urls") or [cand.get("hires") or cand.get("dolby") or cand.get("normal")]
        urls = list(dict.fromkeys(u for u in urls if u))
        if not urls:
            raise RuntimeError("这个视频没有可用音频流")
        OUT.mkdir(parents=True, exist_ok=True)
        stem = f"bili_{cand['bvid']}"
        dest = CLIPS / "full" / f"{stem}.flac"
        dest.parent.mkdir(parents=True, exist_ok=True)
        last = None
        with tempfile.TemporaryDirectory(prefix=".cover-source-", dir=dest.parent) as directory:
            raw, decoded = Path(directory) / "input.src", Path(directory) / "decoded.flac"
            for url in urls:
                try:
                    with httpx.Client(timeout=20, follow_redirects=True) as client:
                        _download_bili_audio(client, url, raw)
                    proc = subprocess.run([FFMPEG, "-nostdin", "-y", "-v", "error", "-i", str(raw),
                                           "-c:a", "flac", str(decoded)], capture_output=True, timeout=600)
                    if proc.returncode:
                        raise RuntimeError("B站音源无法解码")
                    info = audio_info(decoded)
                    expected_duration = float(cand.get("duration") or 0)
                    if expected_duration and abs(info["duration"] - expected_duration) > 4:
                        raise RuntimeError("B站音源时长与页面不符")
                    if info["duration"] > int(_cfg().get("max_duration", 420)):
                        raise RuntimeError("音源超过时长上限")
                    decoded.replace(dest)
                    break
                except Exception as exc:
                    last = exc
            else:
                raise RuntimeError("B站主备音源都不可用：" + error_reason(last))
        kind = "hires" if cand.get("hires") else ("dolby" if cand.get("dolby") else "normal")
        item = {"id": f"full_{stem}", "type": "full", "file": f"full/{stem}.flac",
                "song": name, "bvid": cand["bvid"], "title": cand["title"], "up": "",
                "duration": round(info["duration"], 2), "source": f"bilibili-{kind}"}
        self._register_source(item)
        return item

    # ---------------- 选歌 ----------------
    def _pick(self, key: str = "") -> dict | None:
        songs = _songs()
        key = _clean_query(key)
        def accepted(song):
            return allowed_source(str(song.get("title") or song.get("song") or ""), key)
        if not key:
            pool = [song for song in songs if accepted(song)]
            return random.choice(pool) if pool else None
        if key.isdigit():
            i = int(key)
            return songs[i - 1] if 1 <= i <= len(songs) and accepted(songs[i - 1]) else None
        normalized = _norm(key)
        for song in songs:
            if accepted(song) and normalized and normalized in (_norm(song.get("song")), _norm(song.get("title"))):
                return song
        for song in songs:
            if accepted(song) and normalized and (normalized in _norm(song.get("song")) or normalized in _norm(song.get("title"))):
                return song
        return None

    async def _resolve_song(self, key: str) -> dict | None:
        song = self._pick(key)
        if song is not None or not key or key.isdigit() or not _cfg().get("online_search", True):
            return song
        sources = [(self._kugou_search, self._kugou_fetch, "酷狗"),
                   (self._bili_search, self._bili_fetch, "B站")]
        if not self._kg_is_vip():
            sources.reverse()
        for search, fetch, label in sources:
            try:
                candidates = await asyncio.to_thread(search, key)
            except Exception as exc:
                logger.info(f"[cover] {label}搜索不可用：{error_reason(exc)}")
                continue
            for candidate in candidates[:3]:
                title = str(candidate.get("song") or candidate.get("title") or "")
                if not allowed_source(title, key):
                    continue
                # Reject unrelated Kugou results rather than taking the first hit.
                if label == "酷狗" and _norm(key) not in _norm(title):
                    continue
                try:
                    return await asyncio.to_thread(fetch, candidate, key)
                except Exception as exc:
                    logger.info(f"[cover] {label}候选不可用：{error_reason(exc)}")
        return None

    def _menu(self) -> str:
        return "、".join(f"{i+1}.{s.get('song', '?')}" for i, s in enumerate(_songs()))

    # ---------------- 生成 ----------------
    def _run(self, mp3: Path) -> Path:
        return render_cover(mp3, OUT, COVERS)

    def _log(self, rec: dict) -> None:
        try:
            with LOG.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"t": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), **rec},
                                    ensure_ascii=False) + "\n")
        except OSError:
            pass

    # ---------------- 自动唱 ----------------
    def _due(self) -> bool:
        if time.monotonic() < self._retry_after:
            return False
        cfg = _cfg()
        if not cfg.get("enabled", True) or int(cfg.get("auto_daily", 1)) <= 0:
            return False
        now = datetime.now()
        lo, hi = cfg.get("active_hours", [11, 23])
        if not (float(lo) <= now.hour + now.minute / 60 <= float(hi)):
            return False
        st = _state()
        today = now.strftime("%Y-%m-%d")
        if st.get("date") == today and int(st.get("count", 0)) >= int(cfg.get("auto_daily", 1)):
            return False
        random.seed(f"{today}-sing")
        target = random.uniform(float(lo), float(hi))
        random.seed()
        return (now.hour + now.minute / 60) >= target

    def _qq_connected(self) -> bool:
        """QQ 适配器是否真的连上了（反向 WS 客户端在线才算）。"""
        try:
            plats = list(self.context.platform_manager.platform_insts or [])
        except Exception:
            return True
        found = False
        for platform in plats:
            try:
                meta = platform.meta()
            except Exception:
                continue
            if meta.name != "aiocqhttp":
                continue
            found = True
            bot = getattr(platform, "bot", None)
            if bot is None:
                continue
            if hasattr(bot, "_wsr_api_clients"):
                if getattr(bot, "_wsr_api_clients", None) or getattr(bot, "_wsr_event_clients", None):
                    return True
            else:
                return True
        return not found

    async def _auto(self) -> None:
        if self._busy or not self._due():
            return
        self._busy = True
        try:
            target = int(_cfg().get("notify_qq") or 0)
            if target and not self._qq_connected():
                logger.info("[cover] QQ 还没连上，这轮先不唱，等它连上")
                return
            song = self._pick()
            if not song:
                return
            mp3 = await asyncio.to_thread(self._run, CLIPS / song["file"])
            if target:
                origin = None
                for platform in self.context.platform_manager.platform_insts:
                    meta = platform.meta()
                    if meta.name == "aiocqhttp":
                        origin = f"{meta.id}:FriendMessage:{target}"
                        break
                if not origin:
                    raise RuntimeError("QQ适配器未连接，成品已保留")
                sent = False
                last_exc = None
                for attempt in range(4):
                    try:
                        sent = await self.context.send_message(origin, MessageChain([
                            Comp.Plain(f"刚唱好《{song.get('song', '')}》，给你听"),
                            Comp.Record.fromFileSystem(str(mp3)),
                        ]))
                        if sent:
                            break
                    except Exception as exc:  # noqa: BLE001
                        last_exc = exc
                    await asyncio.sleep(10)
                if not sent:
                    detail = error_reason(last_exc) if last_exc else "无响应"
                    raise RuntimeError(f"QQ没有确认发送成功，成品已保留（{detail}）")
            st = _state()
            today = datetime.now().strftime("%Y-%m-%d")
            if st.get("date") != today:
                st = {"date": today, "count": 0}
            st["count"] = int(st.get("count", 0)) + 1
            STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
            self._log({"auto": True, "song": song.get("song"), "ok": True})
        except Exception as exc:  # noqa: BLE001
            self._retry_after = time.monotonic() + 15 * 60
            logger.info(f"[cover] 自动唱失败，15分钟后再试：{error_reason(exc)}")
            self._log({"auto": True, "error": str(exc)[:200]})
        finally:
            self._busy = False

    async def initialize(self) -> None:
        # Retire the old untracked scheduler once, when upgrading this plugin.
        old_tasks = []
        for task in asyncio.all_tasks():
            code = getattr(task.get_coro(), "cr_code", None)
            if code and code.co_filename == __file__ and code.co_qualname == "CoverSing.on_loaded.<locals>.loop":
                task.cancel()
                old_tasks.append(task)
        if old_tasks:
            await asyncio.gather(*old_tasks, return_exceptions=True)
        self._auto_task = asyncio.create_task(self._auto_loop(), name="cover_sing.auto")
        logger.info(f"[cover] 调度已启动，回收旧任务 {len(old_tasks)} 个")

    async def terminate(self) -> None:
        if self._auto_task:
            self._auto_task.cancel()
            await asyncio.gather(self._auto_task, return_exceptions=True)

    async def _auto_loop(self) -> None:
        while True:
            await asyncio.sleep(90)
            if not _gate_active():
                continue
            try:
                await self._auto()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.info(f"[cover] tick失败：{error_reason(exc)}")

    # ---------------- 入口 ----------------
    @filter.regex('^[/\\\\]?\\s*(?:翻唱\\s*[:：]?\\s*(?P<q>.+)|唱(?:\\s*[:：《「]\\s*|\\s+)(?P<song>.+))$')
    async def cmd_cover_loose(self, event: AstrMessageEvent):
        match = re.search('^[/\\\\]?\\s*(?:翻唱\\s*[:：]?\\s*(?P<q>.+)|唱(?:\\s*[:：《「]\\s*|\\s+)(?P<song>.+))$', event.get_message_str().strip())
        async for result in self._sing(event, (match.group("q") or match.group("song")) if match else ""):
            yield result
        event.stop_event()

    @filter.command("翻唱", alias={"唱一首", "唱个歌"})
    async def cmd_cover(self, event: AstrMessageEvent, which: GreedyStr = ""):
        async for r in self._sing(event, str(which or "")):
            yield r

    async def _sing(self, event: AstrMessageEvent, raw: str):
        if self._busy:
            yield event.plain_result("正在处理上一首，等我完成")
            return
        self._busy = True
        try:
            key = _clean_query(raw)
            if key and self._pick(key) is None:
                yield event.plain_result(f"查找《{key}》的可用音源…")
            song = await self._resolve_song(key)
            if song is None:
                yield event.plain_result(f"没找到对应的可用音源。曲库：{self._menu()}")
                return
            title = song.get("song", "")
            yield event.plain_result(f"开始翻唱《{title}》，完成后发给你")
            audio = await asyncio.to_thread(self._run, CLIPS / song["file"])
            yield event.chain_result([Comp.Record.fromFileSystem(str(audio))])
            self._log({"song": title, "by": str(event.get_sender_id()), "stage": "rendered", "file": audio.name})
        except Exception as exc:
            self._log({"stage": "failed", "error": error_reason(exc)})
            yield event.plain_result(f"这次没唱成：{error_reason(exc)}")
        finally:
            self._busy = False

    @filter.llm_tool(name="cover_sing")
    async def tool_cover(self, event: AstrMessageEvent, which: str = "") -> str:
        """用鲸鱼娘的音色重新翻唱歌曲。用户让你唱歌、翻唱或唱新歌时用这个工具；曲库条目也是输入音源，会重新分轨、换声、混音。需要播放现有原录音才用 sing_a_clip。

        Args:
            which(string): 歌名或曲库序号，留空随机。
        """
        if self._busy:
            return "正在处理上一首，这次没有开始新的翻唱。"
        self._busy = True
        try:
            song = await self._resolve_song(_clean_query(which))
            if song is None:
                return "没有找到对应的可用音源，可以补充歌手或换一首。"
            audio = await asyncio.to_thread(self._run, CLIPS / song["file"])
            sent = await self.context.send_message(event.unified_msg_origin, MessageChain([Comp.Record.fromFileSystem(str(audio))]))
            self._log({"song": song.get("song"), "by": str(event.get_sender_id()), "stage": "sent" if sent else "delivery_failed", "file": audio.name})
            if not sent:
                return "翻唱已完成，QQ 没有确认发送成功，成品已保留。"
            return f"已完成并发送《{song.get('song', '')}》的翻唱。"
        except Exception as exc:
            self._log({"stage": "failed", "error": error_reason(exc)})
            return "这次没有完成翻唱：" + error_reason(exc)
        finally:
            self._busy = False
