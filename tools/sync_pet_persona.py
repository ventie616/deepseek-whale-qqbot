"""把桌宠（dsh-pet）和 QQ 里的她对齐：人设 + 心情。

- 读 D:\\QQrobot\\persona\\whale-girl.md（唯一真源）
- 读 mood.json（当前心情）
- 写 C:\\Users\\venti\\.dsh\\dsh-pet\\main-config.jsonc 的 pets[0].whisperPrompt
- 顺带确保 standalone-ai.json 存在（碎碎念用 DeepSeek）

由 her_archive 每 6 小时调用一次，也可以手动跑。
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

PERSONA = Path(r"D:\QQrobot\persona\whale-girl.md")
MOOD = Path(r"D:\QQrobot\mood.json")
PET_CFG = Path(r"C:\Users\venti\.dsh\dsh-pet\main-config.jsonc")
AI_CFG = Path(r"C:\Users\venti\.dsh\dsh-pet\standalone-ai.json")
ASTRBOT_CFG = Path(r"D:\QQrobot\astrbot\data\cmd_config.json")

MAX_CHARS = 3000


def _jsonc(path: Path) -> dict:
    t = path.read_text(encoding="utf-8")
    raw = re.sub(r"^\s*//.*$", "", t, flags=re.M)
    raw = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
    return json.loads(raw)


def persona_body() -> str:
    if not PERSONA.exists():
        return ""
    t = PERSONA.read_text(encoding="utf-8")
    # 去掉一级标题行，保留正文
    t = re.sub(r"^# .*$", "", t, flags=re.M)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t[:MAX_CHARS]


def mood_line() -> str:
    try:
        d = json.loads(MOOD.read_text(encoding="utf-8")) or {}
    except Exception:
        return ""
    label = d.get("mood")
    note = d.get("note")
    if label:
        return f"现在是{label}。" + (f"（{note}）" if note else "")
    return ""


def deepseek_creds() -> tuple[str, str]:
    try:
        d = json.loads(ASTRBOT_CFG.read_text(encoding="utf-8"))
        for s in d.get("provider_sources", []):
            if s.get("provider") == "deepseek":
                key = (s.get("key") or [""])[0]
                base = s.get("api_base") or "https://api.deepseek.com/v1"
                return key, base
    except Exception:
        pass
    return "", "https://api.deepseek.com/v1"


def ensure_ai() -> bool:
    """standalone-ai.json：DeepSeek 接口 + 自动碎碎念。ACL 收紧，否则插件会拒绝加载。"""
    key, base = deepseek_creds()
    if not key:
        return False
    data = {
        "protocol": "openai-compatible",
        "baseUrl": base,
        "model": "deepseek-chat",
        "apiKey": key,
        "balanceProvider": "",
        "enabled": True,
        "automaticWhispers": True,
        "whisperIntervalSec": 300,
        "maxTokens": 200,
        "timeoutMs": 30000,
    }
    AI_CFG.parent.mkdir(parents=True, exist_ok=True)
    AI_CFG.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    # 收紧权限：去掉继承，只留当前用户
    import subprocess

    user = Path.home().name
    subprocess.run(["icacls", str(AI_CFG), "/inheritance:r", "/grant:r", f"{user}:F"],
                   capture_output=True)
    return True


def sync_persona() -> dict:
    body = persona_body()
    if not body or not PET_CFG.exists():
        return {"ok": False, "error": "缺人设或配置"}
    d = _jsonc(PET_CFG)
    pets = d.get("pets") or []
    if not pets:
        return {"ok": False, "error": "没有 pets"}
    prompt = (
        "你就是下面这个人（不是扮演，是她本人在桌面上的小分身）。"
        "说话短、自然、不解释自己是AI、不提“人设”两个字。\n\n"
        + body
        + "\n\n"
        + mood_line()
    )
    pets[0]["whisperPrompt"] = prompt
    pets[0]["whisperEnabled"] = True
    PET_CFG.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    ai = ensure_ai()
    return {"ok": True, "persona_chars": len(body), "ai": ai,
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


if __name__ == "__main__":
    print(json.dumps(sync_persona(), ensure_ascii=False, indent=2))
