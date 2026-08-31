import os
import re
import sqlite3
import logging
import threading
from pathlib import Path

import yt_dlp
from flask import Flask
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatType
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

# ============ الإعدادات ============
BOT_TOKEN = os.environ.get("BOT_TOKEN")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))
PORT = int(os.environ.get("PORT", "10000"))
DB_PATH = "bot_data.db"
DOWNLOAD_DIR = "downloads"

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

Path(DOWNLOAD_DIR).mkdir(exist_ok=True)

URL_REGEX = re.compile(r"https?://\S+")

# ============ قاعدة البيانات ============
def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS groups (
        chat_id INTEGER PRIMARY KEY,
        title TEXT
    )""")
    conn.commit()
    conn.close()


def save_user(user_id: int, username: str):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "INSERT OR IGNORE INTO users (user_id, username) VALUES (?, ?)",
        (user_id, username or ""),
    )
    conn.commit()
    conn.close()


def save_group(chat_id: int, title: str):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "INSERT OR IGNORE INTO groups (chat_id, title) VALUES (?, ?)",
        (chat_id, title or ""),
    )
    conn.commit()
    conn.close()


def get_stats():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM users")
    users_count = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM groups")
    groups_count = c.fetchone()[0]
    conn.close()
    return users_count, groups_count


def get_all_user_ids():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT user_id FROM users")
    ids = [row[0] for row in c.fetchall()]
    conn.close()
    return ids


def get_all_group_ids():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT chat_id FROM groups")
    ids = [row[0] for row in c.fetchall()]
    conn.close()
    return ids


# ============ تسجيل المستخدمين تلقائياً ============
async def track_chat(update: Update):
    chat = update.effective_chat
    user = update.effective_user
    if chat.type == ChatType.PRIVATE and user:
        save_user(user.id, user.username or user.first_name)
    elif chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        save_group(chat.id, chat.title or "")


# ============ أوامر عامة ============
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await track_chat(update)
    await update.message.reply_text(
        "أهلاً بك 👋\n"
        "أرسل لي رابط فيديو من تيك توك / انستقرام / يوتيوب / سناب شات وغيرها "
        "وسأقوم بتحميله لك، مع خيار تحميله كفيديو أو صوت فقط."
    )


# ============ استقبال الروابط ============
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await track_chat(update)
    text = update.message.text or ""
    match = URL_REGEX.search(text)
    if not match:
        return

    url = match.group(0)
    context.user_data["pending_url"] = url

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🎥 فيديو", callback_data="video"),
                InlineKeyboardButton("🎵 صوت فقط", callback_data="audio"),
            ]
        ]
    )
    await update.message.reply_text("تريد تحميله كـ فيديو أم صوت؟", reply_markup=keyboard)


# ============ التحميل الفعلي ============
def download_media(url: str, mode: str) -> str:
    """mode = 'video' or 'audio'. يرجع مسار الملف الناتج."""
    output_template = os.path.join(DOWNLOAD_DIR, "%(id)s.%(ext)s")

    if mode == "audio":
        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": output_template,
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }
            ],
            "quiet": True,
            "no_warnings": True,
        }
    else:
        ydl_opts = {
            "format": "best[ext=mp4]/best",
            "outtmpl": output_template,
            "quiet": True,
            "no_warnings": True,
        }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filepath = ydl.prepare_filename(info)
        if mode == "audio":
            filepath = os.path.splitext(filepath)[0] + ".mp3"
        return filepath


async def handle_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    mode = query.data  # 'video' or 'audio'
    url = context.user_data.get("pending_url")

    if not url:
        await query.edit_message_text("انتهت صلاحية الطلب، أرسل الرابط من جديد.")
        return

    await query.edit_message_text("⏳ جاري التحميل، الرجاء الانتظار...")

    filepath = None
    try:
        filepath = download_media(url, mode)
        if mode == "audio":
            await query.message.reply_audio(audio=open(filepath, "rb"))
        else:
            await query.message.reply_video(video=open(filepath, "rb"))
    except Exception as e:
        logger.exception("فشل التحميل")
        await query.message.reply_text(f"❌ فشل التحميل: {e}")
    finally:
        if filepath and os.path.exists(filepath):
            os.remove(filepath)


# ============ لوحة تحكم الأدمن (عبر أوامر تيليجرام) ============
def is_admin(update: Update) -> bool:
    return update.effective_user and update.effective_user.id == ADMIN_ID


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    users_count, groups_count = get_stats()
    await update.message.reply_text(
        f"📊 الإحصائيات:\n"
        f"👤 عدد المستخدمين: {users_count}\n"
        f"👥 عدد المجموعات: {groups_count}"
    )


async def broadcast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    if not context.args:
        await update.message.reply_text("الاستخدام: /broadcast رسالتك هنا")
        return

    message = " ".join(context.args)
    sent, failed = 0, 0

    for uid in get_all_user_ids():
        try:
            await context.bot.send_message(chat_id=uid, text=message)
            sent += 1
        except Exception:
            failed += 1

    for gid in get_all_group_ids():
        try:
            await context.bot.send_message(chat_id=gid, text=message)
            sent += 1
        except Exception:
            failed += 1

    await update.message.reply_text(f"✅ تم الإرسال إلى {sent} | فشل: {failed}")


# ============ خادم صغير لإبقاء البوت مستيقظ على Render ============
flask_app = Flask(__name__)


@flask_app.route("/")
def health():
    return "Bot is alive", 200


def run_flask():
    flask_app.run(host="0.0.0.0", port=PORT)


# ============ التشغيل ============
def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN غير موجود في متغيرات البيئة")

    init_db()

    threading.Thread(target=run_flask, daemon=True).start()

    application = Application.builder().token(BOT_TOKEN).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("stats", stats_cmd))
    application.add_handler(CommandHandler("broadcast", broadcast_cmd))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    application.add_handler(CallbackQueryHandler(handle_choice))

    logger.info("Bot starting...")
    application.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
