import re
import html
import logging
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes
from core.db import get_db_conn

logger = logging.getLogger(__name__)

async def save_fact(category: str, fact: str):
    fact = fact.strip()
    if not fact:
        return
    conn = await get_db_conn()
    try:
        exists = await conn.fetchval(
            "SELECT id FROM agent_memory WHERE LOWER(fact) = LOWER($1)", fact
        )
        if not exists:
            await conn.execute(
                "INSERT INTO agent_memory (category, fact, updated_at) VALUES ($1, $2, NOW())",
                category.strip()[:60] or "general", fact
            )
    finally:
        await conn.close()

async def extract_and_store_memory_tags(reply_text: str) -> str:
    pattern = r"\[SAVE_MEMORY:\s*([^|\]]+)\|\s*([^\]]+)\]"
    matches = re.findall(pattern, reply_text)
    for cat, fact in matches:
        try:
            await save_fact(cat, fact)
            logger.info(f"Đã tự động lưu trí nhớ [{cat.strip()}]: {fact.strip()}")
        except Exception as e:
            logger.error(f"Lỗi lưu auto-memory: {e}")
    cleaned = re.sub(pattern, "", reply_text).strip()
    return cleaned

async def get_memory_context(limit: int = 25) -> str:
    try:
        conn = await get_db_conn()
        rows = await conn.fetch(
            "SELECT id, category, fact, updated_at FROM agent_memory ORDER BY updated_at DESC LIMIT $1",
            limit
        )
        await conn.close()
        if not rows:
            return ""
        lines = ["[DURABLE MEMORY — THÔNG TIN & QUY TẮC ĐÃ GHI NHỚ CỦA ĐẠIKA]:"]
        for r in reversed(rows):
            dt = r["updated_at"].strftime("%d/%m/%Y") if r["updated_at"] else ""
            lines.append(f"- (#{r['id']} | {r['category']} | {dt}) {r['fact']}")
        return "\n".join(lines)
    except Exception as e:
        logger.error(f"Lỗi đọc agent_memory: {e}")
        return ""

async def remember_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = " ".join(context.args).strip()
    if not raw:
        await update.message.reply_text(
            "Đạika gõ nội dung cần em ghi nhớ dài hạn nhé, ví dụ:\n<code>/remember Khách MMENU gói POS 1 màn giá chuẩn 9tr chưa VAT</code>",
            parse_mode=ParseMode.HTML
        )
        return
    cat = "business" if any(k in raw.lower() for k in ["mmenu", "giá", "khách", "sale", "pos"]) else "general"
    await save_fact(cat, raw)
    await update.message.reply_text(
        f"Đã khắc cốt ghi tâm vào bộ nhớ PostgreSQL rồi nha Đạika!\n🧠 <b>[{cat}]</b> {html.escape(raw)}",
        parse_mode=ParseMode.HTML
    )

async def memory_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = await get_db_conn()
    rows = await conn.fetch("SELECT id, category, fact, updated_at FROM agent_memory ORDER BY id DESC LIMIT 30")
    await conn.close()
    if not rows:
        await update.message.reply_text("Bộ nhớ dài hạn đang trống trơn Đạika ơi! Dùng <code>/remember nội_dung</code> để nạp nhé.", parse_mode=ParseMode.HTML)
        return
    lines = ["🧠 <b>TRÍ NHỚ BỀN VỮNG CỦA MIU</b>\n"]
    for r in rows:
        lines.append(f"• <b>#{r['id']}</b> [{html.escape(r['category'])}]: {html.escape(r['fact'])}")
    lines.append("\n💡 <i>Xóa mục nhớ:</i> <code>/forget ID</code>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

async def forget_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    arg = " ".join(context.args).strip().lstrip("#")
    if not arg.isdigit():
        await update.message.reply_text("Đạika gõ kèm số ID cần xóa nhé, ví dụ: <code>/forget 3</code>", parse_mode=ParseMode.HTML)
        return
    conn = await get_db_conn()
    deleted = await conn.execute("DELETE FROM agent_memory WHERE id = $1", int(arg))
    await conn.close()
    if deleted == "DELETE 0":
        await update.message.reply_text(f"Không tìm thấy mục nhớ #{arg} Đạika ơi!")
    else:
        await update.message.reply_text(f"Đã xóa sạch mục nhớ <b>#{arg}</b> khỏi đầu em rồi nha Đạika!", parse_mode=ParseMode.HTML)
