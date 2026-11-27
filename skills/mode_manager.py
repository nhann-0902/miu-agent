import html
import logging
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes
from core.db import get_db_conn, upsert_chat_settings

logger = logging.getLogger(__name__)

MODES = {
    "cotnha": {
        "name": "Cợt nhả (Mặc định)",
        "desc": "Mở đầu cà khịa nhẹ, vào việc focus 100%, chốt câu trêu duyên dáng.",
        "prompt": ""
    },
    "sale": {
        "name": "Chốt Sale B2B MMENU",
        "desc": "Tư vấn giải pháp F&B/Bán lẻ, tính combo POS/QR Order/Zalo Mini App, soạn pitch thuyết phục.",
        "prompt": "[ACTIVE MODE: SALE B2B MMENU] Tập trung tư vấn giải pháp quản lý nhà hàng/bán lẻ MMENU, nêu rõ lợi ích vận hành, tối ưu chi phí và gợi ý kịch bản chốt khách thực chiến."
    },
    "tech": {
        "name": "Kỹ thuật & DevOps",
        "desc": "Đi thẳng vào kiến trúc, code, lệnh bash, log và phương án tối ưu hệ thống.",
        "prompt": "[ACTIVE MODE: SENIOR TECH & DEVOPS] Trả lời cực kỳ súc tích, chuẩn xác kỹ thuật, ưu tiên lệnh thực thi và giải pháp kiến trúc sạch, bỏ bớt đùa cợt."
    },
    "strict": {
        "name": "Nghiêm túc / Hành chính",
        "desc": "Văn phong chuyên nghiệp 100%, sẵn sàng copy gửi đối tác, khách hàng hoặc báo cáo.",
        "prompt": "[ACTIVE MODE: STRICT PROFESSIONAL] Tắt hoàn toàn yếu tố cợt nhả/troll. Trình bày chuẩn mực, trang trọng, mạch lạc để Đạika dùng ngay cho công việc đối ngoại."
    }
}

async def get_chat_mode(chat_id: int) -> str:
    try:
        conn = await get_db_conn()
        mode = await conn.fetchval("SELECT mode FROM bot_settings WHERE chat_id = $1", chat_id)
        await conn.close()
        return mode if mode in MODES else "cotnha"
    except Exception:
        return "cotnha"

async def mode_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    await upsert_chat_settings(chat_id)
    arg = " ".join(context.args).strip().lower()

    if arg not in MODES:
        cur = await get_chat_mode(chat_id)
        lines = [f"🎭 <b>CHẾ ĐỘ HOẠT ĐỘNG CỦA MIU</b> (Đang bật: <b>{cur}</b>)\n"]
        for k, v in MODES.items():
            mark = "✅" if k == cur else "•"
            lines.append(f"{mark} <code>/mode {k}</code> — <b>{html.escape(v['name'])}</b>: {html.escape(v['desc'])}")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
        return

    conn = await get_db_conn()
    await conn.execute("UPDATE bot_settings SET mode = $1, updated_at = NOW() WHERE chat_id = $2", arg, chat_id)
    await conn.close()
    await update.message.reply_text(
        f"Đã chuyển sang chế độ <b>{html.escape(MODES[arg]['name'])}</b> (<code>{arg}</code>) rồi nha Đạika!",
        parse_mode=ParseMode.HTML
    )
