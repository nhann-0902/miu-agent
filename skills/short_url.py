import os
import re
import html
import logging
import httpx
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes
from core.db import get_db_conn
from core.utils import format_bytes

logger = logging.getLogger(__name__)

MIU_BASE_URL = os.getenv("MIU_PUBLIC_BASE_URL", "https://nhan.serveousercontent.com").rstrip("/")

_STOPWORDS = {"logo", "file", "tệp", "ảnh", "hình", "link", "tài", "liệu", "của", "thư", "mục"}


def _clean_search_phrase(raw: str) -> str:
    s = (raw or "").strip().strip("\"'`.,!?")
    while True:
        new_s = re.sub(
            r"(?i)\s+(?:cho\s+anh|giúp\s+anh|giùm\s+anh|với|nhé|nha|đi|em\s*ơi|em|ơi|ạ|luôn|ngay|liền|được\s+không|nhỉ)\s*$",
            "",
            s,
        ).strip()
        if new_s == s:
            break
        s = new_s
    return s


async def shorten_url(long_url: str) -> str:
    """Rút gọn URL qua TinyURL (miễn phí, không cần key), tự động dự phòng sang is.gd."""
    clean_url = (long_url or "").strip()
    if not clean_url:
        return ""

    async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
        try:
            resp = await client.get(
                "https://tinyurl.com/api-create.php",
                params={"url": clean_url},
            )
            txt = resp.text.strip()
            if resp.status_code == 200 and txt.startswith("http"):
                return txt
        except Exception as e:
            logger.warning(f"TinyURL lỗi, chuyển sang is.gd: {e}")

        try:
            resp = await client.get(
                "https://is.gd/create.php",
                params={"format": "simple", "url": clean_url},
            )
            txt = resp.text.strip()
            if resp.status_code == 200 and txt.startswith("http"):
                return txt
        except Exception as e:
            logger.warning(f"is.gd lỗi: {e}")

    return clean_url


async def _find_storage_asset(keyword: str, prefer_logo: bool = False):
    """Tìm tệp trong Miu Storage theo từng từ khóa (bỏ qua dấu gạch dưới và từ đệm)."""
    cleaned = _clean_search_phrase(keyword)
    raw_tokens = [t for t in re.split(r"[\s_\-]+", cleaned) if t]
    tokens = [t for t in raw_tokens if t.lower() not in _STOPWORDS] or raw_tokens
    if not tokens:
        return None

    where_clauses = []
    params = []
    for idx, tok in enumerate(tokens, start=1):
        where_clauses.append(f"(REPLACE(f.file_name, '_', ' ') ILIKE ${idx} OR COALESCE(f.caption, '') ILIKE ${idx})")
        params.append(f"%{tok}%")

    logo_order = "CASE WHEN f.folder_id = 18 OR fld.name ILIKE '%logo%' THEN 0 ELSE 1 END," if prefer_logo else ""
    sql = f"""
        SELECT
            f.id,
            f.file_name,
            f.file_type,
            f.file_size,
            f.uploaded_at,
            COALESCE(fld.name, 'Chưa phân thư mục') AS folder_name
        FROM kb_files f
        LEFT JOIN kb_folders fld ON f.folder_id = fld.id
        WHERE {' AND '.join(where_clauses)}
        ORDER BY {logo_order} (CASE WHEN f.tier = 'long_term' THEN 0 ELSE 1 END), f.uploaded_at DESC
        LIMIT 1
    """

    conn = await get_db_conn()
    try:
        return await conn.fetchrow(sql, *params)
    finally:
        await conn.close()


def _format_asset_reply(row, short_link: str) -> str:
    fname = html.escape(row["file_name"] or "file")
    folder_name = html.escape(row["folder_name"] or "Miu Storage")
    ext = os.path.splitext(row["file_name"] or "")[1].lstrip(".").upper() or (row["file_type"] or "FILE").upper()
    size_str = format_bytes(row["file_size"] or 0)
    dt_str = row["uploaded_at"].strftime("%d/%m/%Y") if row["uploaded_at"] else "N/A"
    safe_link = html.escape(short_link)

    return (
        f"Đây là link từ Miu Storage anh ạ 😌\n\n"
        f"📎 <b>{fname}</b>\n"
        f"• <b>Thư mục:</b> {folder_name}\n"
        f"• <b>Định dạng:</b> {ext} — {size_str}\n"
        f"• <b>Tải lên:</b> {dt_str}\n"
        f"• <b>Link:</b> {safe_link}"
    )


async def short_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Lệnh /short <url hoặc tên_tệp> để tạo link rút gọn ngay lập tức."""
    arg = " ".join(context.args).strip()
    if not arg:
        await update.message.reply_text(
            "Đạika gõ <code>/short https://...</code> hoặc <code>/short tên_logo_hoặc_tệp</code> nhé!",
            parse_mode=ParseMode.HTML,
        )
        return

    if re.match(r"^https?://\S+$", arg, re.IGNORECASE):
        short_link = await shorten_url(arg)
        await update.message.reply_text(
            f"🔗 <b>Link rút gọn:</b> {html.escape(short_link)}",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    row = await _find_storage_asset(arg, prefer_logo=("logo" in arg.lower()))
    if not row:
        await update.message.reply_text(
            f"Em tìm trong Miu Storage chưa thấy tệp nào khớp <b>{html.escape(arg)}</b> anh ạ!",
            parse_mode=ParseMode.HTML,
        )
        return

    raw_url = f"{MIU_BASE_URL}/api/storage/files/{row['id']}/download"
    short_link = await shorten_url(raw_url)
    await update.message.reply_text(
        _format_asset_reply(row, short_link),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def maybe_handle_shorturl_or_asset(message, user_text: str) -> bool:
    """Tự động bắt yêu cầu rút gọn URL hoặc lấy link logo/tệp trong chat tự nhiên."""
    text = (user_text or "").strip()
    if not text:
        return False

    # Trường hợp 1: Rút gọn một đường dẫn URL cụ thể
    m_url = re.search(
        r"(?i)(?:rút gọn|tạo link ngắn|làm ngắn|short)\s*(?:link|url)?\s*(https?://\S+)",
        text,
    )
    if m_url:
        target_url = m_url.group(1).rstrip(".,;)")
        short_link = await shorten_url(target_url)
        await message.reply_text(
            f"🔗 <b>Link rút gọn của Đạika:</b> {html.escape(short_link)}",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return True

    # Trường hợp 2: Hỏi lấy logo hoặc lấy link tệp trong Miu Storage
    target_kw = ""
    prefer_logo = False

    m_logo = re.search(
        r"(?i)^(?:miu\s*(?:ơi)?\s*,?\s*)?(?:gửi|lấy|tìm|cho\s+anh|xin|đưa)\s+(?:xin\s+|lại\s+|giúp\s+anh\s+)?(?:link\s+)?logo\s+([^\n?!]+)$",
        text,
    )
    if m_logo:
        target_kw = m_logo.group(1).strip()
        prefer_logo = True
    else:
        m_link = re.search(
            r"(?i)^(?:miu\s*(?:ơi)?\s*,?\s*)?(?:gửi\s+link|lấy\s+link|tạo\s+link|cho\s+anh\s+link|xin\s+link|link\s+tải|link\s+file|link\s+tệp)\s+([^\n?!]+)$",
            text,
        )
        if m_link:
            target_kw = m_link.group(1).strip()
            prefer_logo = "logo" in target_kw.lower()

    if not target_kw:
        return False

    row = await _find_storage_asset(target_kw, prefer_logo=prefer_logo)
    if not row:
        return False

    raw_url = f"{MIU_BASE_URL}/api/storage/files/{row['id']}/download"
    short_link = await shorten_url(raw_url)
    await message.reply_text(
        _format_asset_reply(row, short_link),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )
    return True
