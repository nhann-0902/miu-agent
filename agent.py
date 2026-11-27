import os
import asyncio
import logging
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

from core.db import ensure_all_tables, save_message, get_recent_history, upsert_chat_settings
from core.utils import now_vn, format_bytes, keep_typing, send_formatted_reply, call_llm

from skills.memory_core import remember_cmd, memory_cmd, forget_cmd, extract_and_store_memory_tags
from skills.knowledge_base import (
    get_dir_used_bytes, KB_SHORT_DIR, KB_LONG_DIR,
    process_document_upload, list_files_cmd, del_file_cmd, sync_files_cmd,
    promote_file_cmd, cleanup_expired_short_term,
    folders_cmd, mkdir_cmd, use_context_cmd, unuse_context_cmd,
    getfile_cmd, movefile_cmd, maybe_send_requested_file
)
from skills.doc_exporter import process_export_tags
from skills.task_manager import (
    handle_create_task, tasks_cmd, done_task_cmd, del_task_cmd, run_daily_task_digest
)
from skills.voice_transcriber import transcribe_telegram_audio
from skills.web_crawler import crawl_cmd
from skills.integrations import sheet_cmd, lark_cmd
from skills.short_url import short_cmd, maybe_handle_shorturl_or_asset
from skills.sys_monitor import status_cmd
from skills.vision_ocr import process_photo_upload
from skills.mode_manager import mode_cmd
from skills.router import skills_cmd, route_and_build_context

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

with open("/run/secrets/telegram_token", "r") as f:
    BOT_TOKEN = f.read().strip()

HISTORY_LIMIT = 30

def load_core_identity() -> str:
    try:
        with open("/app/system_prompt.txt", "r", encoding="utf-8") as sf:
            content = sf.read().strip()
            if content:
                return content
    except Exception as e:
        logger.warning(f"Không đọc được system_prompt.txt: {e}")
    return "You are Miu. Always refer to yourself as 'em' and address the user as 'Đạika'."

CORE_SYSTEM_PROMPT = load_core_identity()

async def build_prompt_for_upload(chat_id: int, extra_ctx: str = "") -> str:
    today_str = now_vn().strftime("%H:%M ngày %d/%m/%Y")
    base = await route_and_build_context(chat_id, "", CORE_SYSTEM_PROMPT, today_str)
    return f"{base}\n\n{extra_ctx}".strip()

async def process_text_pipeline(update: Update, context: ContextTypes.DEFAULT_TYPE, user_text: str):
    chat_id = update.effective_chat.id
    await upsert_chat_settings(chat_id)

    if await handle_create_task(update, user_text):
        return

    if await maybe_handle_shorturl_or_asset(update.message, user_text):
        return

    if await maybe_send_requested_file(update.message, user_text):
        return

    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(context.bot, chat_id, stop_typing))

    try:
        await save_message(chat_id, "user", user_text)
        history = await get_recent_history(chat_id, HISTORY_LIMIT)

        today_str = now_vn().strftime("%H:%M ngày %d/%m/%Y")
        system_content = await route_and_build_context(chat_id, user_text, CORE_SYSTEM_PROMPT, today_str)

        messages = [{"role": "system", "content": system_content}] + history
        if not history or history[-1]["content"] != user_text:
            messages.append({"role": "user", "content": user_text})

        raw_reply = await call_llm(messages)
        reply_no_mem = await extract_and_store_memory_tags(raw_reply)
        final_reply = await process_export_tags(update.message, reply_no_mem)

        await save_message(chat_id, "assistant", final_reply)
        await send_formatted_reply(update.message, final_reply)
    except Exception as e:
        logger.error(f"Lỗi xử lý tin nhắn: {repr(e)}")
        await update.message.reply_text("Ối Đạika ơi, kết nối AI vừa vấp cục đá tạm thời. Đạika nhắn lại giúp em nhé!")
    finally:
        stop_typing.set()
        await typing_task

async def handle_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await process_text_pipeline(update, context, update.message.text)

async def handle_voice_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(context.bot, chat_id, stop_typing))
    try:
        voice = update.message.voice or update.message.audio
        transcript = await transcribe_telegram_audio(context.bot, voice.file_id)
        stop_typing.set()
        await typing_task
        await update.message.reply_text(f"🎙️ <i>Em nghe Đạika nói:</i> \"{transcript}\"", parse_mode=ParseMode.HTML)
        await process_text_pipeline(update, context, transcript)
    except Exception as e:
        stop_typing.set()
        await typing_task
        logger.error(f"Lỗi voice-to-text: {repr(e)}")
        await update.message.reply_text(f"Ối Đạika nói nhanh quá hay ồn nên em nghe chưa rõ: {repr(e)[:120]}")

async def handle_doc_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await upsert_chat_settings(update.effective_chat.id)
    await process_document_upload(update, context, build_prompt_for_upload)

async def handle_photo_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await upsert_chat_settings(update.effective_chat.id)
    await process_photo_upload(update, context, build_prompt_for_upload)

async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    await upsert_chat_settings(chat_id)
    used = get_dir_used_bytes(KB_SHORT_DIR)
    await update.message.reply_text(
        f"Ối giời, Đạika triệu hồi em đấy à! Em là <b>Miu</b> (Core Intelligence + 10 Skills sẵn sàng, kho 10GB đang dùng {format_bytes(used)}/10.00 GB).\n\n"
        f"• Gõ <code>/skills</code> để xem toàn bộ 10 năng lực của em.\n"
        f"• Gửi file (PDF, Word, Excel, CSV, TXT, Ảnh, Voice) hoặc nhắn thẳng yêu cầu để em xử lý ngay!",
        parse_mode=ParseMode.HTML
    )

async def background_supervisor(bot):
    tick = 0
    while True:
        try:
            await run_daily_task_digest(bot)
            if tick % 15 == 0:
                await cleanup_expired_short_term()
        except Exception as e:
            logger.error(f"Supervisor error: {e}")
        tick += 1
        await asyncio.sleep(60)

async def post_init(application: Application):
    await ensure_all_tables()
    asyncio.create_task(background_supervisor(application.bot))
    logger.info("✅ PostgreSQL tables & Background Supervisor initialized.")

def main():
    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .base_url("http://miu-telegram-api:8081/bot")
        .post_init(post_init)
        .build()
    )

    application.add_handler(CommandHandler("start", start_cmd))
    application.add_handler(CommandHandler("skills", skills_cmd))
    application.add_handler(CommandHandler("status", status_cmd))
    application.add_handler(CommandHandler("mode", mode_cmd))

    # KB 10GB
    application.add_handler(CommandHandler("files", list_files_cmd))
    application.add_handler(CommandHandler("delfile", del_file_cmd))
    application.add_handler(CommandHandler("syncfiles", sync_files_cmd))
    application.add_handler(CommandHandler("promote", promote_file_cmd))
    application.add_handler(CommandHandler("folders", folders_cmd))
    application.add_handler(CommandHandler("mkdir", mkdir_cmd))
    application.add_handler(CommandHandler("use", use_context_cmd))
    application.add_handler(CommandHandler("unuse", unuse_context_cmd))
    application.add_handler(CommandHandler("getfile", getfile_cmd))
    application.add_handler(CommandHandler("movefile", movefile_cmd))
    application.add_handler(CommandHandler("short", short_cmd))

    # Tasks
    application.add_handler(CommandHandler("tasks", tasks_cmd))
    application.add_handler(CommandHandler("done", done_task_cmd))
    application.add_handler(CommandHandler("deltask", del_task_cmd))

    # Memory
    application.add_handler(CommandHandler("remember", remember_cmd))
    application.add_handler(CommandHandler("memory", memory_cmd))
    application.add_handler(CommandHandler("forget", forget_cmd))

    # Web & Integrations
    application.add_handler(CommandHandler("crawl", crawl_cmd))
    application.add_handler(CommandHandler("sheet", sheet_cmd))
    application.add_handler(CommandHandler("lark", lark_cmd))

    # Media & Text
    application.add_handler(MessageHandler(filters.Document.ALL, handle_doc_message))
    application.add_handler(MessageHandler(filters.PHOTO, handle_photo_message))
    application.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, handle_voice_message))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_message))

    application.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
