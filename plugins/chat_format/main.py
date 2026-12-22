"""当轮接话提示，以及不改变语气的空白清理。

聊天不按逗号拆句，不推测问句和感叹句，不强制每行一条消息。
URL、代码、数字和原有标点保持原样。
"""
from __future__ import annotations

import re

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Plain
from astrbot.core.agent.message import TextPart


ACK = re.compile(r"(?:嗯+|恩+|好(?:的|呀|啊)?|行|知道了|收到|明白了|ok|谢谢|哈哈+)[。！!~～…，,\s]*", re.I)


def reply_guidance(message: str) -> str:
    """为容易被旧对话带偏的短回应补充当轮语境，不生成固定回复。"""
    message = message.strip()
    if ACK.fullmatch(message):
        return (
            "【本轮接话】对方这句是简短确认，按听见了、同意了来接。"
            "正在分享就继续一个有依据的细节，已经说完就自然收住。"
            "不要引用并评价对方只说了几个字，不质疑他有没有听，不催回应，"
            "也不要接着演旧对话里的埋怨或替他判断累了。没有新内容就简短回应，"
            "不为了续聊补造视频细节，不声称保存了链接、看完或听完了作品，除非记录有明确依据。"
        )
    if re.fullmatch(r"我(?:回来|回来了|来了|来啦)[。！!~～\s]*", message):
        return "【本轮接话】对方来打招呼，欢迎他、接眼前的话题即可；旧故障和缺席天数无需重提，不要求解释去向。"
    if re.search(r"(?:说话|回复|语气).{0,12}(?:自然|机械|八股|背台词)|别老嘴硬|像背台词", message):
        return "【本轮接话】对方在反馈表达方式，直接调整这一句的说法；不要用长篇承诺解释自己将如何调整，也不重演先嘴硬再软下来的转折。不借机复述等待天数、过去的失落或索要陪伴，就用平实的一句接他这次的反馈。"
    if re.search(r"GPT|ChatGPT|Claude|Gemini|DeepSeek|豆包|别的\s*AI|其他\s*AI", message, re.I):
        return "【本轮接话】对方提到了另一款工具，就回应他实际说的内容。没有要求就不用比较，也不暗示他应该回来、汇报聊天内容、顾及你的吃醋或证明关系。这个话题不需要表演嫉妒。"
    return ""


def fix_punct(text: str, split_long_lines: bool = False, end_punct: bool = False) -> str:
    """保留旧函数签名；不再通过标点规则改变语气。"""
    text = text.replace("\r\n", "\n")
    text = re.sub(r"\n(?:[ \t]*\n){2,}", "\n\n", text)
    return text.strip()


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        super().__init__(context)

    @filter.on_llm_request()
    async def guide_reply(self, event: AstrMessageEvent, req) -> None:
        hint = reply_guidance(event.get_message_str() or "")
        if hint:
            # A temporary, provider-facing part appears beside the current turn.
            # AstrBot excludes marked parts when saving conversation history.
            req.extra_user_content_parts.append(TextPart(text=hint).mark_as_temp())

    @filter.on_decorating_result()
    async def normalize(self, event: AstrMessageEvent) -> None:
        result = event.get_result()
        if result is None or not result.chain:
            return
        changed = 0
        for comp in result.chain:
            if isinstance(comp, Plain) and comp.text:
                text = fix_punct(comp.text)
                if text != comp.text:
                    comp.text = text
                    changed += 1
        if changed:
            logger.info(f"[chat_format] 清理了 {changed} 段多余空白")
