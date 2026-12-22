"""Validated file handling for the existing WSL RVC cover renderer."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

FFMPEG = Path(r"C:\Users\venti\miniforge3\Library\bin\ffmpeg.EXE")
DISTRO = "Ubuntu-22.04"
PYTHON = "/root/.local/share/feiyu-voice/cuda/rvc/venv/bin/python"
RENDERER = "/root/cover_a.py"
VARIANTS = ("拼接", "串烧", "混剪", "片段", "试听", "加速", "降速", "升调", "降调", "伴奏", "纯音乐", "remix", "dj版")


def allowed_source(title: str, query: str = "") -> bool:
    title, query = title.casefold(), query.casefold()
    return not any(tag in title and tag not in query for tag in VARIANTS)


def wsl_path(path: Path) -> str:
    path = path.resolve()
    if not re.fullmatch(r"[A-Za-z]:", path.drive):
        raise ValueError("音频路径需要位于本机磁盘")
    return "/mnt/" + path.drive[0].lower() + path.as_posix()[2:]


def audio_info(path: Path) -> dict:
    result = subprocess.run(
        [str(FFMPEG.with_name("ffprobe.exe")), "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,sample_rate,channels", "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    if result.returncode:
        raise RuntimeError("音频文件无法解码")
    data = json.loads(result.stdout)
    duration = float(data.get("format", {}).get("duration") or 0)
    streams = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    if not streams or not math.isfinite(duration) or duration <= 0:
        raise RuntimeError("音频文件没有有效音轨")
    return {"duration": duration, "sample_rate": int(streams[0].get("sample_rate") or 0),
            "channels": int(streams[0].get("channels") or 0)}


def error_reason(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if response is not None and getattr(response, "status_code", None):
        return f"音源服务返回 {response.status_code}"
    if isinstance(exc, subprocess.TimeoutExpired):
        return "处理超时，本次没有可确认的新成品"
    if isinstance(exc, (ValueError, RuntimeError)):
        return str(exc)[:180]
    return type(exc).__name__


def render_cover(source: Path, out: Path, covers: Path) -> Path:
    source = source.resolve(strict=True)
    source_info = audio_info(source)
    out.mkdir(parents=True, exist_ok=True)
    covers.mkdir(parents=True, exist_ok=True)
    final = covers / f"cover_{source.stem}.mp3"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=".cover-job-", dir=out) as folder:
        folder = Path(folder)
        wave = folder / "render.wav"
        process = subprocess.run(
            ["wsl", "-d", DISTRO, "--", PYTHON, RENDERER, wsl_path(source), "--out", wsl_path(wave)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800,
        )
        if process.returncode or not wave.is_file():
            (out / f"cover_{source.stem}.failed.log").write_text(
                ((process.stdout or "") + "\n" + (process.stderr or ""))[-30000:], encoding="utf-8"
            )
            # Never accept an old final or native file as success for this job.
            raise RuntimeError(f"换声程序未完成（退出码 {process.returncode}），本次未产出新音频")
        wave_info = audio_info(wave)
        if abs(wave_info["duration"] - source_info["duration"]) > .25:
            raise RuntimeError("换声前后时长不一致，已停止发送")
        encoded = folder / "final.mp3"
        encoding = subprocess.run(
            [str(FFMPEG), "-nostdin", "-y", "-v", "error", "-i", str(wave),
             "-c:a", "libmp3lame", "-b:a", "192k", str(encoded)],
            capture_output=True, text=True, timeout=600,
        )
        if encoding.returncode or not encoded.is_file():
            raise RuntimeError("翻唱编码失败，本次未产出新成品")
        encoded_info = audio_info(encoded)
        if abs(encoded_info["duration"] - source_info["duration"]) > .25:
            raise RuntimeError("成品时长校验失败，已停止发送")
        with source.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        metadata = {
            "source": source.name, "source_sha256": digest, "source_audio": source_info,
            "output_audio": encoded_info, "renderer": RENDERER,
            "route": [line for line in (process.stdout or "").splitlines()
                      if line.startswith(("换声：", "伴奏：", "伴奏已", "保留 ", "纯伴奏校验"))],
            "elapsed_seconds": round(time.monotonic() - started, 2),
        }
        manifest = folder / "render.json"
        manifest.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        native = folder / "render_native.wav"
        if native.is_file():
            os.replace(native, out / f"cover_{source.stem}_native.wav")
        os.replace(encoded, final)
        os.replace(manifest, final.with_suffix(".render.json"))
    return final
