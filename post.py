# post.py
import asyncio
import os
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import uuid4

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    InputMediaPhoto, InputMediaVideo, ChatMemberUpdated
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application, ApplicationBuilder, CommandHandler, MessageHandler,
    CallbackQueryHandler, ChatMemberHandler, ContextTypes, filters
)

# ======== 安全发帖模块 ========
from safe_post import safe_send, safe_send_media

# ======== 安全通知模块 ========
from safe_notify import safe_reply_text, safe_edit_message_text, safe_edit_media, safe_delete_message, safe_edit_button


# ================================
# 常量路径与初始化
# ================================
CONFIG_FILE = "config.json"
POSTS_FILE = "posts.json"

# ================================
# 日志配置
# ================================
logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ================================
# 内存状态
# ================================
pending_post: Dict[int, Dict[str, Any]] = {}  # user_id -> 当前发帖状态
media_group_cache: Dict[str, List[Any]] = {}  # media_group_id -> 消息列表缓存
media_group_timer: Dict[str, asyncio.TimerHandle] = {}  # 媒体组延迟处理计时

# ================================
# 通用工具函数
# ================================

def load_json(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):  
            return {"posts": data}
        return data
    except Exception:
        return {"posts": []} if "posts" in path else {}

def save_json(path: str, data: Dict[str, Any]):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def load_config() -> Dict[str, Any]:
    return load_json(CONFIG_FILE)

def save_config(config: Dict[str, Any]):
    save_json(CONFIG_FILE, config)

def is_admin(user_id: int) -> bool:
    return user_id in load_config().get("admin_ids", [])

def get_default_channel_id() -> Optional[str]:
    return load_config().get("default_channel_id")

def get_all_channels() -> Dict[str, Any]:
    return load_config().get("channels", {})

def get_post_buttons() -> List[Dict[str, str]]:
    return load_config().get("post_buttons", [])

def get_post_button_layout() -> Optional[List[int]]:
    return load_config().get("post_button_layout")

def build_buttons(buttons_config: List[Dict[str, str]], layout: Optional[List[int]] = None) -> InlineKeyboardMarkup:
    buttons = []
    layout = layout or get_post_button_layout()
    if not layout:
        for btn in buttons_config:
            buttons.append([InlineKeyboardButton(btn["text"], url=btn["url"])])
    else:
        idx = 0
        for row_count in layout:
            row = []
            for _ in range(row_count):
                if idx >= len(buttons_config):
                    break
                btn = buttons_config[idx]
                row.append(InlineKeyboardButton(btn["text"], url=btn["url"]))
                idx += 1
            if row:
                buttons.append(row)
    return InlineKeyboardMarkup(buttons)

# ================================
# 发帖记录操作
# ================================

def save_post(post: Dict[str, Any]):
    data = load_json(POSTS_FILE)
    data.setdefault("posts", []).append(post)
    save_json(POSTS_FILE, data)

def update_post(post_id: str, update: Dict[str, Any]):
    data = load_json(POSTS_FILE)
    for post in data.get("posts", []):
        if post["id"] == post_id:
            post.update(update)
            save_json(POSTS_FILE, data)
            return

def delete_post(post_id: str):
    data = load_json(POSTS_FILE)
    before = len(data.get("posts", []))
    data["posts"] = [p for p in data["posts"] if p.get("id") != post_id]
    after = len(data["posts"])
    save_json(POSTS_FILE, data)

# ================================
# 管理按钮生成
# ================================

def build_post_manage_buttons(post_id: str, post_type: str) -> InlineKeyboardMarkup:
    if post_type == "media_group":
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("🗑 删除帖子", callback_data=f"delete:{post_id}")]
        ])
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ 修改文字", callback_data=f"edit_text:{post_id}"), InlineKeyboardButton("📎 替换媒体", callback_data=f"edit_media:{post_id}")],
        [InlineKeyboardButton("🔗 修改按钮", callback_data=f"edit_buttons:{post_id}"), InlineKeyboardButton("🗑 删除帖子", callback_data=f"delete:{post_id}")]
    ])

# ================================
# 媒体组聚合缓存（用于延迟收集完整组）
# ================================

async def cache_media_group(msg, context):
    group_id = msg.media_group_id
    group = media_group_cache.setdefault(group_id, [])
    group.append(msg)
    await asyncio.sleep(1.2)
    return media_group_cache.pop(group_id, group)

# ================================
# 工具：生成频道帖子的跳转链接
# ================================

def build_post_link(channel_id: str, message_id: int) -> Optional[str]:
    if channel_id.startswith("-100"):
        short_id = channel_id[4:]
        return f"https://t.me/c/{short_id}/{message_id}"
    return None

def get_post_type_label(post_type: str) -> str:
    return {
        "text": "文字类",
        "media": "图文类",
        "media_group": "媒体组"
    }.get(post_type, "未知类型")

def get_post_snippet(post: Dict[str, Any]) -> str:
    if post["type"] == "text":
        return post["content"][:40].replace("\n", " ")
    elif post["type"] == "media":
        return (post["content"][0].get("caption") or "")[:40].replace("\n", " ")
    elif post["type"] == "media_group":
        return "[媒体组内容]"
    return ""

# ================================
# /post 发布流程
# ================================

async def cmd_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_admin(user_id):
        return await safe_reply_text(update.message, "你不是管理员，不能使用该命令。")

    # 获取默认频道 ID
    channel_id = get_default_channel_id()
    if not channel_id:
        return await safe_reply_text(update.message, "未设置默认频道，请使用 /channel 设置。")

    # 获取 config.json 中频道信息
    config = load_config()
    channels = config.get("channels", {})
    default_channel = channels.get(channel_id)

    # 根据频道信息构造跳转链接
    if default_channel:
        title = default_channel.get("title", "频道")
        username = default_channel.get("username")
        if username:
            # 公开频道，直接跳转 t.me 链接
            channel_text = f"[{title}](https://t.me/{username})"
        else:
            # 私密频道（无 username），构造 t.me/c/ 内部跳转链接（仅频道成员可用）
            # 注意：频道 ID 为 -100 开头，去掉前四位数字
            internal_id = channel_id[4:] if channel_id.startswith("-100") else channel_id
            channel_text = f"[{title}](https://t.me/c/{internal_id}/1)"
    else:
        # fallback：没有找到频道信息
        channel_text = f"`{channel_id}`"

    # 保存用户状态
    pending_post[user_id] = {
        "state": "awaiting_content",
        "channel_id": channel_id
    }

    # 美观的 Markdown 提示消息
    message = (
        "📝 *请发送你要发布的内容*\n"
        "🖇 支持文字、图片、视频或媒体组\n"
        f"📡 将发布到：{channel_text}\n\n"
        "🚫 发送 /cancel 可取消本次操作"
    )

    await safe_reply_text(
        update.message,
        message,
        parse_mode="Markdown"
    )

# ================================
# 处理发帖内容（文本、图文、媒体组）
# ================================

async def handle_post_content(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # 来自频道等无法识别用户的消息，跳过
    if update.effective_user is None:
        logger.warning("处理发帖内容[handle_post_content] 收到无效用户的消息（可能是频道），忽略处理。")
        return

    user_id = update.effective_user.id
    if not is_admin(user_id):
        return

    msg = update.message
    state = pending_post.get(user_id)
    if not state:
        return

    posts = load_json(POSTS_FILE).get("posts", [])

    # === 编辑文字 ===
    if state["state"] == "editing_text":
        post_id = state["post_id"]
        post = next((p for p in posts if p["id"] == post_id), None)
        if post:
            post["content"] = msg.text
            update_post(post_id, post)
            
            await safe_edit_message_text(
                bot=context.bot,
                chat_id=post["channel_id"],
                message_id=post["message_id"],
                text=msg.text,
                parse_mode="HTML",
                reply_markup=build_buttons(post.get("buttons", []))
            )
            
            await safe_reply_text(msg, "✅ 文字内容已更新。")
        pending_post.pop(user_id, None)
        return

    # === 编辑按钮 ===
    if state["state"] == "editing_buttons":
        try:
            raw = msg.text
            parts = [x.strip() for x in raw.split("|")]
            new_buttons = []
            for part in parts:
                text_url = part.split(" ", 1)
                if len(text_url) == 2:
                    new_buttons.append({"text": text_url[0], "url": text_url[1]})
            post_id = state["post_id"]
            post = next((p for p in posts if p["id"] == post_id), None)
            if post:
                post["buttons"] = new_buttons
                update_post(post_id, post)
                
                await safe_edit_button(
                    bot=context.bot,
                    chat_id=post["channel_id"],
                    message_id=post["message_id"],
                    reply_markup=build_buttons(new_buttons)
                )
                
                await safe_reply_text(msg, "✅ 按钮已更新。")
        except:
            await safe_reply_text(msg, "❌ 格式错误，示例：文字1 链接1 | 文字2 链接2")
        pending_post.pop(user_id, None)
        return

    # === 编辑媒体 ===
    if state["state"] == "editing_media":
        post_id = state["post_id"]
        new_media = []

        # 收集新媒体（支持媒体组或单图/单视频）
        if msg.media_group_id:
            group_id = msg.media_group_id
            media_group_cache.setdefault(group_id, []).append(msg)
            await asyncio.sleep(1.5)
            group = media_group_cache.pop(group_id, [])
            for m in group:
                if m.photo:
                    new_media.append({
                        "type": "photo",
                        "file_id": m.photo[-1].file_id,
                        "caption": m.caption or ""
                    })
                elif m.video:
                    new_media.append({
                        "type": "video",
                        "file_id": m.video.file_id,
                        "caption": m.caption or ""
                    })
        elif msg.photo:
            new_media = [{
                "type": "photo",
                "file_id": msg.photo[-1].file_id,
                "caption": msg.caption or ""
            }]
        elif msg.video:
            new_media = [{
                "type": "video",
                "file_id": msg.video.file_id,
                "caption": msg.caption or ""
            }]

        if new_media:
            post = next((p for p in posts if p["id"] == post_id), None)
            if post:
                post["type"] = "media_group" if len(new_media) > 1 else "media"
                post["content"] = new_media
                update_post(post_id, post)

                # ✅ 如果是单媒体，执行频道内容替换
                if len(new_media) == 1:
                    from telegram import InputMediaPhoto, InputMediaVideo

                    media_info = new_media[0]
                    if media_info["type"] == "photo":
                        media_obj = InputMediaPhoto(media_info["file_id"], caption=media_info["caption"])
                    else:
                        media_obj = InputMediaVideo(media_info["file_id"], caption=media_info["caption"])

                    await safe_edit_media(
                        bot=context.bot,
                        chat_id=post["channel_id"],
                        message_id=post["message_id"],
                        media=media_obj,
                        reply_markup=build_buttons(post.get("buttons", []))
                    )

                    await safe_reply_text(msg, "✅ 媒体内容已替换。")
                else:
                    # 🚫 媒体组无法通过 API 修改，只能提示用户手动删除后重发
                    await safe_reply_text(msg, "⚠️ 当前为媒体组，无法直接替换，请手动删除后重新发布。")
        else:
            await safe_reply_text(msg, "⚠️ 未识别有效媒体。")

        pending_post.pop(user_id, None)
        return


    # === 发帖内容 ===
    if state["state"] == "awaiting_content":
        post_id = f"post_{uuid4().hex}"
        channel_id = state["channel_id"]
        post_data = {
            "id": post_id,
            "channel_id": channel_id,
            "status": "pending",
            "created_time": datetime.now().isoformat(),
            "buttons": get_post_buttons()
        }

    #文字/图文发帖
    if msg.text and not msg.media_group_id:
        post_data["type"] = "text"
        post_data["content"] = msg.text

        pending_post[user_id] = {
            "state": "awaiting_confirmation",
            "post_data": post_data
        }

        keyboard = InlineKeyboardMarkup([
            [
            InlineKeyboardButton("✅ 立即发布", callback_data="confirm_post_now"), 
            InlineKeyboardButton("❌ 取消发布", callback_data="confirm_post_cancel")
            ]
        ])
        await safe_reply_text(msg, "请选择发布方式：", reply_markup=keyboard)
        return

    elif (msg.photo or msg.video) and not msg.media_group_id:
        media_type = "photo" if msg.photo else "video"
        file_id = msg.photo[-1].file_id if msg.photo else msg.video.file_id
        caption = msg.caption or ""

        post_data["type"] = "media"
        post_data["content"] = [{
            "type": media_type,
            "file_id": file_id,
            "caption": caption
        }]

        pending_post[user_id] = {
            "state": "awaiting_confirmation",
            "post_data": post_data
        }

        keyboard = InlineKeyboardMarkup([
            [
            InlineKeyboardButton("✅ 立即发布", callback_data="confirm_post_now"), 
            InlineKeyboardButton("❌ 取消发布", callback_data="confirm_post_cancel")
            ]
        ])
        await safe_reply_text(msg, "请选择发布方式：", reply_markup=keyboard)
        return

    # 媒体组发帖
    if msg.media_group_id:
        group_id = msg.media_group_id
        media_group_cache.setdefault(group_id, []).append(msg)

        # 如果定时器已存在就不重复调度
        if group_id in media_group_timer:
            return

        def process_group():
            # 异步任务，处理聚合后的媒体组
            async def inner():
                group = media_group_cache.pop(group_id, [])
                media_content = []
                for m in group:
                    if m.photo:
                        media_content.append({
                            "type": "photo",
                            "file_id": m.photo[-1].file_id,
                            "caption": m.caption or ""
                        })
                    elif m.video:
                        media_content.append({
                            "type": "video",
                            "file_id": m.video.file_id,
                            "caption": m.caption or ""
                        })
                if not media_content:
                    return

                post_id = f"post_{uuid4().hex}"
                channel_id = state["channel_id"]

                post_data = {
                    "id": post_id,
                    "channel_id": channel_id,
                    "status": "pending",
                    "created_time": datetime.now().isoformat(),
                    "buttons": get_post_buttons(),
                    "type": "media_group",
                    "content": media_content
                }

                pending_post[user_id] = {
                    "state": "awaiting_confirmation",
                    "post_data": post_data
                }

                keyboard = InlineKeyboardMarkup([
                    [
                    InlineKeyboardButton("✅ 立即发布", callback_data="confirm_post_now"), 
                    InlineKeyboardButton("❌ 取消发布", callback_data="confirm_post_cancel")
                    ]
                ])
                await safe_send(
                    bot=context.bot,
                    func=context.bot.send_message,
                    chat_id=user_id,
                    text="请选择发布方式：",
                    reply_markup=keyboard,
                    user_id=user_id,
                    user_info=f"频道发帖媒体组处理：{user_id}"
                )

            asyncio.create_task(inner())
            media_group_timer.pop(group_id, None)

        # 设置 1.5 秒延迟处理媒体组
        media_group_timer[group_id] = asyncio.get_event_loop().call_later(1.5, process_group)
        return

# ================================
# 发布确认回调处理
# ================================

async def handle_post_confirmation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = query.from_user.id
    await query.answer()

    state = pending_post.get(user_id)
    if not state or state.get("state") != "awaiting_confirmation":
        return await query.edit_message_text("当前无待确认的发帖内容。")

    post_data = state["post_data"]
    channel_id = post_data["channel_id"]

    if query.data == "confirm_post_cancel":
        del pending_post[user_id]
        return await query.edit_message_text("发帖操作已取消。")

    elif query.data == "confirm_post_now":
        try:
            kb = build_buttons(post_data.get("buttons"))

            # === 文字帖子 ===
            if post_data["type"] == "text":
                msg = await safe_send(
                    bot=context.bot,
                    func=context.bot.send_message,
                    chat_id=channel_id,
                    text=post_data["content"],
                    reply_markup=kb,
                    user_id=user_id,
                    user_info=f"确认发布文字帖子：{post_data['id']}"
                )
                post_data["message_id"] = msg.message_id

            # === 单图或单视频 ===
            elif post_data["type"] in ["photo", "video", "media"]:
                # 兼容媒体型结构
                if post_data["type"] == "media":
                    content = post_data["content"]
                else:
                    content = [{
                        "type": post_data["type"],
                        "file_id": post_data["file_id"],
                        "caption": post_data.get("caption", "")
                    }]
                msg = await safe_send_media(
                    bot=context.bot,
                    chat_id=channel_id,
                    content=content,
                    reply_markup=kb
                )
                # 如果 msg 是 list，就取第一个
                if isinstance(msg, list):
                    post_data["message_id"] = msg[0].message_id
                else:
                    post_data["message_id"] = msg.message_id

            # === 媒体组 ===
            elif post_data["type"] == "media_group":
                messages = await safe_send_media(
                    bot=context.bot,
                    chat_id=channel_id,
                    content=post_data["content"],  
                    reply_markup=None  # ❌ 不支持按钮
                )
                if not messages:
                    raise ValueError("媒体组发送失败")

                post_data["message_ids"] = [m.message_id for m in messages]
                post_data["message_id"] = messages[0].message_id  # 向后兼容

            else:
                raise ValueError(f"未知的 post 类型：{post_data['type']}")

            # === 记录状态 ===
            post_data["status"] = "published"
            post_data["published_time"] = datetime.now().isoformat()
            save_post(post_data)

            await query.edit_message_text(
                "✅ 帖子已发布成功。",
                reply_markup=build_post_manage_buttons(post_data["id"], post_data["type"])
            )
            del pending_post[user_id]

        except Exception as e:
            await query.edit_message_text(f"❌ 发布失败：{e}")
        return


# ================================
# /post_list 列出已发帖
# ================================

# 封装分页发送函数
async def send_post_list(target_message, context: ContextTypes.DEFAULT_TYPE, page: int = 1):
    posts = load_json(POSTS_FILE).get("posts", [])
    if not posts:
        return await safe_reply_text(target_message, "暂无任何发帖记录。")

    per_page = 10
    start = (page - 1) * per_page
    end = start + per_page

    # ✅ 精简排序逻辑，只按发布时间或创建时间倒序
    posts_sorted = sorted(
        posts,
        key=lambda p: p.get("published_time") or p.get("created_time"),
        reverse=True
    )

    current_posts = posts_sorted[start:end]
    if not current_posts:
        return await safe_reply_text(target_message, "📭 没有更多帖子了，或已被删除。")

    for post in current_posts:
        post_id = post["id"]
        type_label = get_post_type_label(post["type"])
        snippet = get_post_snippet(post)
        time_info = post.get("published_time") or post.get("created_time")
        link = build_post_link(post["channel_id"], post.get("message_id", 0)) or ""

        text = (
            f"<b>🆔 帖子 ID：</b><code>{post_id}</code>\n"
            f"<b>📅 时间：</b>{time_info}\n"
            f"<b>📄 类型：</b>{type_label}\n"
            f"<b>📝 摘要：</b>{snippet}"
        )
        if link:
            text += f"\n<b>🔗 链接：</b><a href=\"{link}\">点击查看</a>"

        # 设置操作按钮
        if post["type"] == "media_group":
            buttons = [[InlineKeyboardButton("🗑 删除帖子", callback_data=f"delete:{post_id}")]]
        else:
            buttons = [
                [
                    InlineKeyboardButton("✏️ 修改文字", callback_data=f"edit_text:{post_id}"),
                    InlineKeyboardButton("🖼 替换媒体", callback_data=f"edit_media:{post_id}")
                ],
                [
                    InlineKeyboardButton("🔘 修改按钮", callback_data=f"edit_buttons:{post_id}"),
                    InlineKeyboardButton("🗑 删除帖子", callback_data=f"delete:{post_id}")
                ]
            ]

        await safe_reply_text(
            target_message,
            text,
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(buttons),
            disable_web_page_preview=True
        )

    # ✅ 添加翻页按钮（如果还有下一页）
    if end < len(posts_sorted):
        nav_buttons = [[
            InlineKeyboardButton("▶️ 下一页", callback_data=f"postlist_page:{page + 1}")
        ]]
        await safe_reply_text(
            target_message,
            "📄 继续查看更多帖子：",
            reply_markup=InlineKeyboardMarkup(nav_buttons)
        )


# ✅ 指令入口：/post_list [页码]
async def cmd_post_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_admin(user_id):
        return

    args = context.args
    page = int(args[0]) if args and args[0].isdigit() else 1

    await send_post_list(update.message, context, page)


# ✅ 翻页按钮入口
async def postlist_page_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    if not is_admin(user_id):
        return await query.edit_message_text("你不是管理员，无法查看列表。")
    try:
        _, page_str = query.data.split(":", 1)
        page = int(page_str)
    except:
        return await query.edit_message_text("❌ 分页数据格式错误。")
    await send_post_list(query.message, context, page)


# =======================
# /find 关键词搜索
# =======================

async def cmd_find(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_admin(user_id):
        return
    args = context.args
    if not args:
        return await safe_reply_text(update.message, "请输入关键词：/find 关键词")

    keyword = " ".join(args).lower()
    results = []
    for post in load_json(POSTS_FILE).get("posts", []):
        content = ""
        if isinstance(post.get("content"), str):
            content += post["content"].lower()
        elif isinstance(post.get("content"), list):
            for media in post["content"]:
                content += (media.get("caption") or "").lower()
        if keyword in content:
            results.append(post)

    if not results:
        return await safe_reply_text(update.message, "未找到相关内容。")

    await send_find_results(update.message, context, results, keyword, page=1)


# ✅ 渲染搜索结果列表（支持分页）
async def send_find_results(message, context, results, keyword, page):
    per_page = 10
    start = (page - 1) * per_page
    end = start + per_page
    page_results = results[start:end]

    for post in page_results:
        summary = post["content"]
        if isinstance(summary, list):
            summary = "[媒体内容]"
        else:
            summary = summary[:30].replace("\n", " ")

        time_info = post.get("published_time") or post.get("scheduled_time") or post.get("created_time")
        link = build_post_link(post["channel_id"], post.get("message_id")) or ""

        text = (
            f"<b>🆔 帖子 ID：</b><code>{post['id']}</code>\n"
            f"<b>📅 时间：</b>{time_info}\n"
            f"<b>📄 摘要：</b>{summary}"
        )
        if link:
            text += f"\n<b>🔗 链接：</b><a href=\"{link}\">点击查看</a>"

        if post["type"] == "media_group":
            buttons = [[InlineKeyboardButton("🗑 删除", callback_data=f"delete:{post['id']}")]]
        else:
            buttons = [
                [
                    InlineKeyboardButton("✏️ 修改文字", callback_data=f"edit_text:{post['id']}"),
                    InlineKeyboardButton("🖼 替换媒体", callback_data=f"edit_media:{post['id']}")
                ],
                [
                    InlineKeyboardButton("🔘 修改按钮", callback_data=f"edit_buttons:{post['id']}"),
                    InlineKeyboardButton("🗑 删除", callback_data=f"delete:{post['id']}")
                ]
            ]

        await safe_reply_text(
            message,
            text,
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(buttons),
            disable_web_page_preview=True
        )

    # 翻页按钮
    if end < len(results):
        callback_keyword = keyword.replace(" ", "_")  # 避免 callback_data 格式问题
        nav_buttons = [[
            InlineKeyboardButton("▶️ 下一页", callback_data=f"find_page:{callback_keyword}:{page + 1}")
        ]]
        await safe_reply_text(
            message,
            "📄 继续查看搜索结果：",
            reply_markup=InlineKeyboardMarkup(nav_buttons)
        )


# ✅ 搜索翻页处理
async def find_page_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    if not is_admin(user_id):
        return await query.edit_message_text("你不是管理员，无法查看。")

    try:
        _, keyword_encoded, page_str = query.data.split(":", 2)
        keyword = keyword_encoded.replace("_", " ")
        page = int(page_str)
    except:
        return await query.edit_message_text("❌ 分页数据格式错误。")

    results = []
    for post in load_json(POSTS_FILE).get("posts", []):
        content = ""
        if isinstance(post.get("content"), str):
            content += post["content"].lower()
        elif isinstance(post.get("content"), list):
            for media in post["content"]:
                content += (media.get("caption") or "").lower()
        if keyword in content:
            results.append(post)

    if not results:
        return await query.edit_message_text("未找到搜索结果。")

    await send_find_results(query.message, context, results, keyword, page)


# ================================
# /post_button 按钮管理
# ================================

async def cmd_post_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_admin(user_id):
        return
    args = context.args
    config = load_config()
    buttons = config.get("post_buttons", [])
    layout = config.get("post_button_layout", [])

    if not args:
        if not buttons:
            return await safe_reply_text(update.message, "当前无默认按钮。")
        text = "🔘 当前默认按钮：\n"
        for i, btn in enumerate(buttons):
            text += f"{i+1}. {btn['text']} - {btn['url']}\n"
        layout_str = "x".join(str(x) for x in layout) if layout else "默认一列"
        text += f"\n当前布局：{layout_str}"
        return await safe_reply_text(update.message, text)

    subcmd = args[0].lower()
    if subcmd == "add" and len(args) >= 3:
        buttons.append({"text": args[1], "url": args[2]})
        config["post_buttons"] = buttons
        save_config(config)
        return await safe_reply_text(update.message, "按钮已添加。")

    if subcmd == "edit" and len(args) >= 4:
        try:
            idx = int(args[1]) - 1
            buttons[idx] = {"text": args[2], "url": args[3]}
            config["post_buttons"] = buttons
            save_config(config)
            return await safe_reply_text(update.message, "按钮已修改。")
        except:
            return await safe_reply_text(update.message, "无效编号或参数错误。")

    if subcmd == "delete" and len(args) >= 2:
        try:
            idx = int(args[1]) - 1
            btn = buttons.pop(idx)
            config["post_buttons"] = buttons
            save_config(config)
            return await safe_reply_text(update.message, f"已删除按钮：{btn['text']}")
        except:
            return await safe_reply_text(update.message, "无效编号。")

    if subcmd == "layout" and len(args) >= 2:
        try:
            layout_str = args[1]
            layout_parts = layout_str.lower().split("x")
            new_layout = [int(x) for x in layout_parts]
            config["post_button_layout"] = new_layout
            save_config(config)
            return await safe_reply_text(update.message, f"按钮布局已更新为：{layout_str}")
        except:
            return await safe_reply_text(update.message, "格式错误，示例：/post_button layout 2x2")
    
    await safe_reply_text(update.message, "无效子命令，支持 add/edit/delete/layout")


# ================================
# /channel 管理频道
# ================================

async def cmd_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not is_admin(user_id):
        return
    args = context.args
    config = load_config()
    channels = config.get("channels", {})
    default_id = config.get("default_channel_id")

    if not args:
        if not channels:
            return await safe_reply_text(update.message, "暂无频道信息。请先将机器人加入频道并设为管理员。")
        text = "📢 当前管理频道列表：\n"
        for ch_id, info in channels.items():
            username = info.get("username")
            link = f"https://t.me/{username}" if username else f"https://t.me/c/{ch_id[4:]}/1"
            is_default = "✅ 默认" if ch_id == default_id else ""
            text += (
                f"\n📌 <a href=\"{link}\">{info.get('title')}</a>\n"
                f"🆔 <code>{ch_id}</code> {is_default}\n"
            )
        return await safe_reply_text(update.message, text, parse_mode=ParseMode.HTML)

    if args[0] == "delete" and len(args) >= 2:
        ch_id = args[1]
        if ch_id in channels:
            del channels[ch_id]
            if default_id == ch_id:
                config["default_channel_id"] = None
            config["channels"] = channels
            save_config(config)
            return await safe_reply_text(update.message, f"已删除频道 {ch_id}")
        return await safe_reply_text(update.message, "频道 ID 不存在。")

    ch_id = args[0]
    if ch_id not in channels:
        return await safe_reply_text(update.message, "频道 ID 不存在，或机器人未加入该频道。")
    config["default_channel_id"] = ch_id
    save_config(config)
    return await safe_reply_text(update.message, f"✅ 已设置默认发帖频道为：{channels[ch_id]['title']}")


# ================================
# 机器人被添加为频道管理员
# ================================

async def on_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    member: ChatMemberUpdated = update.my_chat_member
    if member.new_chat_member.user.id != context.bot.id:
        return
    if member.new_chat_member.status not in ["administrator", "member"]:
        return
    chat = member.chat
    config = load_config()
    channels = config.get("channels", {})
    channels[str(chat.id)] = {
        "title": chat.title,
        "username": chat.username,
        "type": chat.type
    }
    config["channels"] = channels
    save_config(config)

    for admin_id in config.get("admin_ids", []):
        link = f"https://t.me/{chat.username}" if chat.username else f"https://t.me/c/{str(chat.id)[4:]}/1"
        try:
            await safe_send(
                bot=context.bot,
                func=context.bot.send_message,
                chat_id=admin_id,
                text=(
                    f"✅ 机器人已加入频道 <a href=\"{link}\">{chat.title}</a>\n"
                    f"频道 ID: <code>{chat.id}</code>\n请使用 /channel {chat.id} 设置为默认频道。"
                ),
                parse_mode=ParseMode.HTML,
                user_id=admin_id,
                user_info=f"加入频道通知 → {chat.title} ({chat.id})"
            )
        except Exception as e:
            logger.warning(f"⚠️ safe_send 外部捕获失败: {e}")


# ================================
# 管理按钮回调统一处理器
# ================================

async def button_callback_handler(update, context):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    if not is_admin(user_id):
        return await query.edit_message_text("你不是管理员，无法执行此操作。")
    data = query.data
    # ✅ 删除确认操作：先单独处理，不进行拆分
    if data.startswith("confirm_delete:"):
        confirm_post_id = data.split(":", 1)[1]
        posts = load_json(POSTS_FILE).get("posts", [])
        post = next((p for p in posts if p["id"] == confirm_post_id), None)
        if not post:
            return await query.edit_message_text("⚠️ 无法找到帖子信息，可能已被删除。")
        # ✅ 判断是否是媒体组帖子
        if post.get("type") == "media_group" and "message_ids" in post:
            for msg_id in post["message_ids"]:
                await safe_delete_message(
                    bot=context.bot,
                    chat_id=post["channel_id"],
                    message_id=msg_id
                )
        else:
            await safe_delete_message(
                bot=context.bot,
                chat_id=post["channel_id"],
                message_id=post["message_id"]
            )
        delete_post(confirm_post_id)
        return await query.edit_message_text("✅ 帖子已删除。") 
    # ✅ 取消操作单独处理
    if data == "cancel_action":
        return await query.edit_message_text("❎ 操作已取消。")
    # ✅ 其他操作必须是 action:post_id 格式
    if ":" not in data:
        return await query.edit_message_text("无效的操作指令。")
    # ✅ 拆分 action 和 post_id（这里只对 edit_xxx 和 delete 使用）
    action, post_id = data.split(":", 1)
    posts = load_json(POSTS_FILE).get("posts", [])
    post = next((p for p in posts if p["id"] == post_id), None)
    if not post:
        return await query.edit_message_text("未找到该帖子，可能已被删除。")
    # ✅ 删除第一步，发送确认按钮
    if action == "delete":
        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ 确定删除", callback_data=f"confirm_delete:{post_id}"),
                InlineKeyboardButton("❌ 取消操作", callback_data="cancel_action")
            ]
        ])
        return await query.edit_message_text(
            "⚠️ 确定要删除此帖子吗？",
            reply_markup=keyboard
        )
    # ✅ 编辑文本
    elif action == "edit_text":
        pending_post[user_id] = {"state": "editing_text", "post_id": post_id}
        return await query.edit_message_text("请输入新的文字内容：")
    # ✅ 替换媒体
    elif action == "edit_media":
        pending_post[user_id] = {"state": "editing_media", "post_id": post_id}
        return await query.edit_message_text("请发送新的媒体内容（图/视频/媒体组）：")
    # ✅ 编辑附加按钮
    elif action == "edit_buttons":
        pending_post[user_id] = {"state": "editing_buttons", "post_id": post_id}
        return await query.edit_message_text("请发送新的按钮设置（格式：文字1 链接1 | 文字2 链接2 ...）")
    return await query.edit_message_text("未知操作。")




