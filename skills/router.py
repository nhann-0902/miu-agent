import re
import html
import logging
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes
from skills.knowledge_base import retrieve_kb_context
from skills.web_crawler import gather_web_context
from skills.integrations import fetch_google_sheet_text
from skills.doc_exporter import EXPORT_SYSTEM_INSTRUCTION
from skills.memory_core import get_memory_context
from skills.mode_manager import get_chat_mode, MODES

logger = logging.getLogger(__name__)

REGISTERED_SKILLS = [
    ("1. Auto File Exporter", "Xuất file Excel (.xlsx), PDF, Word (.docx), CSV từ dữ liệu chat/kho 20GB"),
    ("2. Task Manager & Digest", "Tạo việc, xem /tasks, chốt /done, tự động nhắc việc lúc 08:30 sáng"),
    ("3. Voice-to-Text", "Nghe & chuyển tin nhắn thoại Telegram tiếng Việt thành lệnh thực thi"),
    ("4. Dynamic Web Crawler", "Đọc nội dung URL (/crawl) & tìm kiếm web thời gian thực 3 tầng"),
    ("5. Google Sheets & Lark", "Đọc bảng tính Google Sheet (/sheet) & bắn thông báo Lark (/lark)"),
    ("6. 20GB Knowledge Base", "Lưu trữ & tìm kiếm lai (BM25 + từ khóa) trên PDF/OCR, Word, Excel, CSV"),
    ("7. Server & Docker Monitor", "Kiểm tra CPU, RAM, ổ đĩa, DB & Docker containers (/status)"),
    ("8. Vision Card & Receipt OCR", "Quét danh thiếp, hóa đơn từ ảnh chụp & lưu vào Excel tổng hợp"),
    ("9. Flexible Persona Mode", "Đổi vai trò xử lý linh hoạt (/mode cotnha | sale | tech | strict)"),
    ("10. Skill Router & Core Memory", "Định tuyến ý định thông minh & ghi nhớ bền vững (/remember, /memory)")
]

async def skills_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lines = ["⚡ <b>DANH SÁCH 10 SKILL ĐANG CHẠY TRÊN MIU</b>\n"]
    for name, desc in REGISTERED_SKILLS:
        lines.append(f"• <b>{html.escape(name)}:</b> {html.escape(desc)}")
    lines.append("\n<i>Gõ lệnh tương ứng hoặc nhắn tự nhiên để em tự động kích hoạt nhé Đạika!</i>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

async def route_and_build_context(chat_id: int, user_text: str, base_prompt: str, today_str: str) -> str:
    mode_key = await get_chat_mode(chat_id)
    mode_prompt = MODES.get(mode_key, {}).get("prompt", "")

    sections = [
        base_prompt,
        f"Current Vietnam Time (UTC+7): {today_str}."
    ]
    if mode_prompt:
        sections.append(mode_prompt)

    # 1. Durable Memory
    mem_ctx = await get_memory_context()
    if mem_ctx:
        sections.append(mem_ctx)

    # 2. Export File Trigger
    export_triggers = r"(?i)(xuất file|tạo file|làm file|gửi file|xuất excel|xuất pdf|xuất word|xuất csv|\.xlsx|\.pdf|\.docx|\.csv)"
    if re.search(export_triggers, user_text):
        sections.append(EXPORT_SYSTEM_INSTRUCTION)

    # 3. Google Sheet Inline Link
    sheet_urls = re.findall(r"https?://docs\.google\.com/spreadsheets/[^\s]+", user_text)
    for su in sheet_urls[:1]:
        s_ctx = await fetch_google_sheet_text(su)
        if s_ctx:
            sections.append(s_ctx)

    # 4. 20GB Knowledge Base Retrieval
    kb_ctx = await retrieve_kb_context(user_text, chat_id=chat_id)
    if kb_ctx:
        sections.append(f"[Dữ liệu từ Kho tài liệu 20GB]:\n{kb_ctx}")

    # 5. Web Search & URL Crawler (bỏ qua link Google Sheet đã xử lý riêng)
    non_sheet_text = re.sub(r"https?://docs\.google\.com/spreadsheets/[^\s]+", "", user_text)
    web_ctx = await gather_web_context(non_sheet_text)
    if web_ctx:
        sections.append(f"[Dữ liệu tra cứu Web thời gian thực]:\n{web_ctx}")

    return "\n\n".join(sections)
