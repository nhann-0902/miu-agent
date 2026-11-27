import os
import re
import io
import html
import asyncio
import logging
import httpx
import pandas as pd
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes
from core.db import get_db_conn
from core.utils import keep_typing, call_llm, send_formatted_reply

logger = logging.getLogger(__name__)

DEFAULT_LARK_WEBHOOK = os.environ.get("LARK_WEBHOOK_URL", "").strip()

async def fetch_google_sheet_text(url: str) -> str:
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", url)
    if not m:
        return ""
    sheet_id = m.group(1)
    gid_match = re.search(r"gid=(\d+)", url)
    gid = gid_match.group(1) if gid_match else "0"
    export_url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            r = await client.get(export_url)
            r.raise_for_status()
            df = pd.read_csv(io.BytesIO(r.content)).fillna("")
            return f"[Dữ liệu Google Sheet (ID: {sheet_id}, {len(df)} dòng)]:\n{df.head(120).to_string(index=False)}"
    except Exception as e:
        return f"(Không đọc được Google Sheet — kiểm tra quyền chia sẻ 'Bất kỳ ai có liên kết đều xem được': {e})"

async def sheet_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = " ".join(context.args).strip()
    url_match = re.search(r"https?://docs\.google\.com/spreadsheets/[^\s]+", args)
    if not url_match:
        await update.message.reply_text("Đạika dán link Google Sheet (đã mở quyền xem) kèm câu hỏi nhé:\n<code>/sheet https://docs.google.com/spreadsheets/d/... tổng hợp doanh thu</code>", parse_mode=ParseMode.HTML)
        return
    url = url_match.group(0)
    question = args.replace(url, "").strip() or "Phân tích và tóm tắt số liệu chính trong bảng tính này."
    chat_id = update.effective_chat.id
    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(context.bot, chat_id, stop_typing))
    try:
        sheet_data = await fetch_google_sheet_text(url)
        reply = await call_llm([
            {"role": "system", "content": "Bạn là Miu (xưng em - gọi Đạika). Phân tích chính xác số liệu Google Sheet, trình bày gạch đầu dòng rõ ràng, không dùng bảng |---|."},
            {"role": "user", "content": f"Yêu cầu của Đạika: {question}\n\n{sheet_data}"}
        ])
        await send_formatted_reply(update.message, reply)
    finally:
        stop_typing.set()
        await typing_task

async def lark_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    text = " ".join(context.args).strip()
    if text.startswith("http"):
        conn = await get_db_conn()
        await conn.execute("UPDATE bot_settings SET lark_webhook = $1, updated_at = NOW() WHERE chat_id = $2", text, chat_id)
        await conn.close()
        await update.message.reply_text("Đã lưu Lark Webhook cho Đạika rồi nha! Gõ <code>/lark nội_dung</code> để bắn tin sang Lark ngay.", parse_mode=ParseMode.HTML)
        return

    if not text:
        await update.message.reply_text("Đạika gõ <code>/lark nội_dung_thông_báo</code> (hoặc <code>/lark https://open.larksuite.com/...</code> để cài webhook).", parse_mode=ParseMode.HTML)
        return

    conn = await get_db_conn()
    webhook = await conn.fetchval("SELECT lark_webhook FROM bot_settings WHERE chat_id = $1", chat_id)
    await conn.close()
    webhook = webhook or DEFAULT_LARK_WEBHOOK

    if not webhook:
        await update.message.reply_text("Chưa có Lark Webhook Đạika ơi! Dán link webhook bằng lệnh <code>/lark https://...</code> trước nhé.", parse_mode=ParseMode.HTML)
        return

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(webhook, json={"msg_type": "text", "content": {"text": f"[Miu Bot - Đạika]: {text}"}})
            r.raise_for_status()
        await update.message.reply_text(f"Đã bắn tin sang Lark thành công nha Đạika!\n📨 <i>{html.escape(text)}</i>", parse_mode=ParseMode.HTML)
    except Exception as e:
        await update.message.reply_text(f"Lỗi gửi Lark Webhook: {repr(e)[:150]}")
