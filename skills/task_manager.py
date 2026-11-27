import re
import html
import datetime
import logging
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes
from core.db import get_db_conn, save_message
from core.utils import now_vn, send_formatted_reply

logger = logging.getLogger(__name__)

async def handle_create_task(update: Update, user_text: str) -> bool:
    if not user_text.lower().startswith(("tạo task:", "giao việc:")):
        return False

    chat_id = update.effective_chat.id
    content = re.sub(r"(?i)^(tạo task|giao việc):?\s*", "", user_text).strip()
    task_assignee = "Đạika"
    task_priority = "Medium"
    task_due = None

    match_assignee = re.search(r"(?i)(?:giao cho|cho)\s+([A-Za-zÀ-ỹ\s]+?)(?:,|$|ưu tiên|hạn chót)", content)
    if match_assignee:
        task_assignee = match_assignee.group(1).strip().title()
        content = content.replace(match_assignee.group(0), "")

    if re.search(r"(?i)ưu tiên cao|gấp", content):
        task_priority = "High"
        content = re.sub(r"(?i),?\s*(ưu tiên cao|gấp)", "", content)

    today = now_vn().date()
    if re.search(r"(?i)hôm nay", content):
        task_due = today
        content = re.sub(r"(?i),?\s*hạn chót hôm nay|,?\s*hôm nay", "", content)
    elif re.search(r"(?i)ngày mai", content):
        task_due = today + datetime.timedelta(days=1)
        content = re.sub(r"(?i),?\s*hạn chót ngày mai|,?\s*ngày mai", "", content)

    task_title = content.strip(" ,")
    conn = await get_db_conn()
    try:
        row = await conn.fetchrow(
            "INSERT INTO tasks (title, status, priority, assignee, due_date) VALUES ($1, 'Todo', $2, $3, $4) RETURNING id",
            task_title, task_priority, task_assignee, task_due
        )
        tid = row["id"]
    finally:
        await conn.close()

    due_str = task_due.strftime("%d/%m/%Y") if task_due else "Chưa đặt"
    reply = (
        f"Chốt kèo nha Đạika! Em đã ghim việc **#{tid}** vào sổ tay rồi đây:\n\n"
        f"• **Đầu việc:** {task_title}\n"
        f"• **Phụ trách:** {task_assignee}\n"
        f"• **Ưu tiên:** {task_priority}\n"
        f"• **Hạn chót:** {due_str}\n\n"
        f"Gõ `/tasks` để xem toàn bộ danh sách hoặc `/done {tid}` khi xử lý xong nhé!"
    )
    await send_formatted_reply(update.message, reply)
    await save_message(chat_id, "user", user_text)
    await save_message(chat_id, "assistant", reply)
    return True

async def tasks_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    filter_arg = " ".join(context.args).strip().lower()
    conn = await get_db_conn()
    try:
        if filter_arg == "all":
            rows = await conn.fetch("SELECT id, title, status, priority, assignee, due_date FROM tasks ORDER BY id DESC LIMIT 30")
        else:
            rows = await conn.fetch("SELECT id, title, status, priority, assignee, due_date FROM tasks WHERE status != 'Done' ORDER BY due_date ASC NULLS LAST, id DESC LIMIT 30")
    finally:
        await conn.close()

    if not rows:
        await update.message.reply_text("Sổ việc đang sạch bong, không còn task tồn đọng nào hết Đạika ơi! 🎉")
        return

    lines = ["📋 <b>DANH SÁCH CÔNG VIỆC CỦA ĐẠIKA</b>\n"]
    for r in rows:
        icon = "✅" if r["status"] == "Done" else ("🔥" if r["priority"] == "High" else "📌")
        due = r["due_date"].strftime("%d/%m") if r["due_date"] else "Không hạn"
        lines.append(
            f"{icon} <b>#{r['id']}</b> [{html.escape(r['priority'])}] {html.escape(r['title'])} "
            f"— <i>{html.escape(r['assignee'] or 'Đạika')}</i> (Hạn: {due})"
        )
    lines.append("\n💡 <i>Hoàn thành:</i> <code>/done ID</code> | <i>Xem tất cả:</i> <code>/tasks all</code>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

async def done_task_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    arg = " ".join(context.args).strip().lstrip("#")
    if not arg.isdigit():
        await update.message.reply_text("Đạika gõ kèm ID task đã xong nhé, ví dụ: <code>/done 1</code>", parse_mode=ParseMode.HTML)
        return
    conn = await get_db_conn()
    row = await conn.fetchrow("UPDATE tasks SET status = 'Done' WHERE id = $1 RETURNING id, title", int(arg))
    await conn.close()
    if not row:
        await update.message.reply_text(f"Em tìm không thấy task #{arg} Đạika ơi!")
        return
    await update.message.reply_text(
        f"Đỉnh của chóp! Em đã gạch xong task <b>#{row['id']}</b> (<i>{html.escape(row['title'])}</i>) rồi nha Đạika! 🎉",
        parse_mode=ParseMode.HTML
    )

async def del_task_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    arg = " ".join(context.args).strip().lstrip("#")
    if not arg.isdigit():
        await update.message.reply_text("Đạika gõ kèm ID task cần xóa nhé: <code>/deltask 1</code>", parse_mode=ParseMode.HTML)
        return
    conn = await get_db_conn()
    res = await conn.execute("DELETE FROM tasks WHERE id = $1", int(arg))
    await conn.close()
    if res == "DELETE 0":
        await update.message.reply_text(f"Không có task #{arg} để xóa Đạika ơi!")
    else:
        await update.message.reply_text(f"Đã xóa gọn task <b>#{arg}</b> khỏi danh sách rồi nha Đạika!", parse_mode=ParseMode.HTML)

async def run_daily_task_digest(bot):
    now = now_vn()
    if now.hour != 8 or now.minute < 30:
        return
    today = now.date()
    conn = await get_db_conn()
    try:
        chats = await conn.fetch("SELECT chat_id FROM bot_settings WHERE daily_digest = TRUE AND (last_digest_date IS NULL OR last_digest_date < $1)", today)
        if not chats:
            return
        pending = await conn.fetch("SELECT id, title, priority, assignee, due_date FROM tasks WHERE status != 'Done' ORDER BY due_date ASC NULLS LAST LIMIT 15")
        if not pending:
            for c in chats:
                await conn.execute("UPDATE bot_settings SET last_digest_date = $1 WHERE chat_id = $2", today, c["chat_id"])
            return

        lines = [f"☀️ <b>CHÀO BUỔI SÁNG ĐẠIKA ({today.strftime('%d/%m/%Y')})!</b>\nEm điểm danh nhanh các việc đang chờ xử lý hôm nay nè:\n"]
        for t in pending:
            due_note = ""
            if t["due_date"]:
                if t["due_date"] < today:
                    due_note = f" ⚠️ <b>QUÁ HẠN ({t['due_date'].strftime('%d/%m')})</b>"
                elif t["due_date"] == today:
                    due_note = " 🔥 <b>HẠN HÔM NAY</b>"
                else:
                    due_note = f" (Hạn: {t['due_date'].strftime('%d/%m')})"
            lines.append(f"• <b>#{t['id']}</b> {html.escape(t['title'])} — <i>{html.escape(t['assignee'] or 'Đạika')}</i>{due_note}")
        lines.append("\nChúc Đạika chốt đơn rầm rầm nha! Xong việc nào nhắn <code>/done ID</code> cho em gạch sổ.")
        msg = "\n".join(lines)

        for c in chats:
            try:
                await bot.send_message(chat_id=c["chat_id"], text=msg, parse_mode=ParseMode.HTML)
                await conn.execute("UPDATE bot_settings SET last_digest_date = $1 WHERE chat_id = $2", today, c["chat_id"])
            except Exception as e:
                logger.error(f"Lỗi gửi digest cho {c['chat_id']}: {e}")
    finally:
        await conn.close()
