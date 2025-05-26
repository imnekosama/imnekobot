# safe_post.py - 安全发送模块（含 MarkdownV2 转义 + 重试机制）

import logging
import asyncio
import re
from typing import List, Dict, Optional, Callable, Any
from telegram import (
    Bot, InputMediaPhoto, InputMediaVideo, InlineKeyboardMarkup, Message
)
from telegram.constants import ParseMode

logger = logging.getLogger(__name__)

# ================================
# MarkdownV2 特殊字符转义函数
# ================================
def escape_markdown_v2(text: str) -> str:
    """
    转义 Telegram MarkdownV2 格式中要求转义的特殊字符。
    参考：https://core.telegram.org/bots/api#markdownv2-style
    """
    if not text:
        return text
    return re.sub(r'([_*[\]()~`>#+=\-|{}.!])', r'\\\1', text)

# ================================
# 安全发送文本消息（带重试）
# ================================
async def safe_send(
    bot: Bot,
    func: Callable[..., Any],
    max_retries: int = 3,
    retry_delay: float = 2.0,
    user_id: Optional[int] = None,
    user_info: str = "",
    **kwargs
) -> Optional[Message]:
    """
    通用的安全发送函数（如 send_message 等），带重试机制和 MarkdownV2 安全转义支持。
    ✅ 仅当 parse_mode 为 MARKDOWN_V2 时，会对 text 字段进行自动转义。
    """
    for attempt in range(1, max_retries + 1):
        try:
            if kwargs.get("parse_mode") == ParseMode.MARKDOWN_V2 and "text" in kwargs:
                kwargs["text"] = escape_markdown_v2(kwargs["text"])

            result = await func(**kwargs)
            logger.info(f"[safe_send] 成功发送内容到 {kwargs.get('chat_id')} | 用户信息: {user_info}")
            return result
        except Exception as e:
            logger.warning(
                f"⚠️ [safe_send] 第 {attempt}/{max_retries} 次尝试失败: {e} | user_id={user_id} | info={user_info}"
            )
            if attempt == max_retries:
                logger.error(f"❌ [safe_send] 所有重试失败: {e} | user_id={user_id} | info={user_info}")
                return None
            await asyncio.sleep(retry_delay)

# ================================
# 安全发送单图/视频 或 媒体组（带重试）
# ================================
async def safe_send_media(
    bot: Bot,
    chat_id: str,
    content: List[Dict],
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    max_retries: int = 5,
    retry_delay: float = 2.5
) -> List[Message]:
    """
    安全发送媒体（单图/视频或媒体组），带 MarkdownV2 支持和 retry 重试机制。
    ✅ 自动对 caption 执行 escape_markdown_v2()（仅当 parse_mode=MARKDOWN_V2）
    ❗ send_media_group 不支持按钮
    """
    if not content:
        raise ValueError("内容为空")

    for attempt in range(1, max_retries + 1):
        try:
            # === 单图/视频 ===
            if len(content) == 1:
                media = content[0]
                caption = escape_markdown_v2(media.get("caption", ""))

                if media["type"] == "photo":
                    msg = await bot.send_photo(
                        chat_id=chat_id,
                        photo=media["file_id"],
                        caption=caption,
                        parse_mode=ParseMode.MARKDOWN_V2,
                        reply_markup=reply_markup
                    )
                elif media["type"] == "video":
                    msg = await bot.send_video(
                        chat_id=chat_id,
                        video=media["file_id"],
                        caption=caption,
                        parse_mode=ParseMode.MARKDOWN_V2,
                        reply_markup=reply_markup
                    )
                else:
                    raise ValueError("不支持的媒体类型")

                logger.info(f"[safe_send_media] 成功发送单图/视频到 {chat_id}")
                return [msg]

            # === 媒体组 ===
            media_group = []
            for i, m in enumerate(content):
                caption = escape_markdown_v2(m.get("caption", "")) if i == 0 else None
                if m["type"] == "photo":
                    media_group.append(InputMediaPhoto(media=m["file_id"], caption=caption, parse_mode=ParseMode.MARKDOWN_V2))
                elif m["type"] == "video":
                    media_group.append(InputMediaVideo(media=m["file_id"], caption=caption, parse_mode=ParseMode.MARKDOWN_V2))
                else:
                    raise ValueError("不支持的媒体类型")

            msgs = await bot.send_media_group(chat_id=chat_id, media=media_group)
            logger.info(f"[safe_send_media] 成功发送媒体组到 {chat_id}")
            return msgs

        except Exception as e:
            logger.warning(f"[safe_send_media] 第 {attempt} 次尝试发送失败: {e}")
            if attempt == max_retries:
                raise
            await asyncio.sleep(retry_delay)
