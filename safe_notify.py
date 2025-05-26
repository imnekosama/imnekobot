import asyncio
import logging
from telegram import Message, InlineKeyboardMarkup, InputMedia
from telegram.error import TelegramError, BadRequest
from typing import Optional, Any

logger = logging.getLogger(__name__)

# ✅ 安全回复文本（已集成）
async def safe_reply_text(
    message: Message,
    text: str,
    retries: int = 3,
    delay: float = 2.0,
    **kwargs: Any
):
    for attempt in range(1, retries + 1):
        try:
            return await message.reply_text(text=text, **kwargs)
        except Exception as e:
            logger.warning(f"⚠️ safe_reply_text 第 {attempt}/{retries} 次失败: {e}")
            if attempt < retries:
                await asyncio.sleep(delay)
            else:
                logger.error(f"❌ safe_reply_text 全部重试失败: {e}")
                return None

# ✅ 安全编辑文字
async def safe_edit_message_text(
    bot,
    chat_id: int,
    message_id: int,
    text: str,
    retries: int = 3,
    delay: float = 2.0,
    **kwargs: Any
):
    for attempt in range(1, retries + 1):
        try:
            return await bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, **kwargs)
        except Exception as e:
            logger.warning(f"⚠️ safe_edit_text 第 {attempt}/{retries} 次失败: {e}")
            if attempt < retries:
                await asyncio.sleep(delay)
            else:
                logger.error(f"❌ safe_edit_text 全部重试失败: {e}")
                return None

# ✅ 安全编辑按钮（只修改 reply_markup）
async def safe_edit_button(
    bot,
    chat_id: int,
    message_id: int,
    reply_markup: InlineKeyboardMarkup,
    retries: int = 3,
    delay: float = 2.0,
):
    for attempt in range(1, retries + 1):
        try:
            return await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=reply_markup)
        except Exception as e:
            logger.warning(f"⚠️ safe_edit_button 第 {attempt}/{retries} 次失败: {e}")
            if attempt < retries:
                await asyncio.sleep(delay)
            else:
                logger.error(f"❌ safe_edit_button 全部重试失败: {e}")
                return None

# ✅ 安全替换媒体
async def safe_edit_media(
    bot,
    chat_id: int,
    message_id: int,
    media: InputMedia,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    retries: int = 3,
    delay: float = 2.0,
):
    for attempt in range(1, retries + 1):
        try:
            return await bot.edit_message_media(chat_id=chat_id, message_id=message_id, media=media, reply_markup=reply_markup)
        except Exception as e:
            logger.warning(f"⚠️ safe_edit_media 第 {attempt}/{retries} 次失败: {e}")
            if attempt < retries:
                await asyncio.sleep(delay)
            else:
                logger.error(f"❌ safe_edit_media 全部重试失败: {e}")
                return None

# ✅ 安全删除消息
async def safe_delete_message(
    *,
    bot,
    chat_id: int,
    message_id: int,
    retries: int = 3,
    delay: float = 2.0,
):
    for attempt in range(1, retries + 1):
        try:
            return await bot.delete_message(chat_id=chat_id, message_id=message_id)
        except Exception as e:
            logger.warning(f"⚠️ safe_delete_message 第 {attempt}/{retries} 次失败: {e}")
            if attempt < retries:
                await asyncio.sleep(delay)
            else:
                logger.error(f"❌ safe_delete_message 全部重试失败: {e}")
                return None


