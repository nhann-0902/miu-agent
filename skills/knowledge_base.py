import os
import re
import math
import time
import html
import shutil
import asyncio
import logging
import datetime
from collections import Counter
import fitz
import pandas as pd
import docx
import pytesseract
from PIL import Image
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes
from core.db import get_db_conn, save_message
from core.utils import format_bytes, strip_accents, now_vn, keep_typing, call_llm, md_to_telegram_html

logger = logging.getLogger(__name__)

KB_SHORT_DIR = os.environ.get("KB_SHORT_DIR", "/data/kb_storage")
KB_SHORT_MAX = int(os.environ.get("KB_SHORT_MAX_BYTES", str(5 * 1024 * 1024 * 1024)))
KB_LONG_DIR = os.environ.get("KB_LONG_DIR", "/data/kb_longterm")
KB_LONG_MAX = int(os.environ.get("KB_LONG_MAX_BYTES", str(15 * 1024 * 1024 * 1024)))
TTL_DAYS = int(os.environ.get("SHORT_TERM_TTL_DAYS", "7"))

os.makedirs(KB_SHORT_DIR, exist_ok=True)
os.makedirs(KB_LONG_DIR, exist_ok=True)

def get_dir_used_bytes(folder: str) -> int:
    total = 0
    if not os.path.exists(folder):
        return 0
    for root, _, files in os.walk(folder):
        for fn in files:
            fp = os.path.join(root, fn)
            if os.path.isfile(fp):
                total += os.path.getsize(fp)
    return total

def get_storage_used_bytes() -> int:
    return get_dir_used_bytes(KB_SHORT_DIR)

def extract_text_from_file_sync(file_path: str) -> str:
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == ".pdf":
            doc = fitz.open(file_path)
            pages = []
            for idx, page in enumerate(doc, 1):
                txt = page.get_text("text").strip()
                if txt:
                    pages.append(f"[Trang {idx}]\n{txt}")
            full_txt = "\n\n".join(pages).strip()
            if len(full_txt) < 40 and len(doc) > 0:
                ocr_pages = []
                for idx in range(min(len(doc), 20)):
                    pix = doc[idx].get_pixmap(dpi=180)
                    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    ocr_txt = pytesseract.image_to_string(img, lang="vie+eng").strip()
                    if ocr_txt:
                        ocr_pages.append(f"[Trang {idx+1} - OCR]\n{ocr_txt}")
                full_txt = "\n\n".join(ocr_pages).strip()
            doc.close()
            return full_txt
        elif ext == ".docx":
            d = docx.Document(file_path)
            parts = [p.text.strip() for p in d.paragraphs if p.text.strip()]
            for t in d.tables:
                for row in t.rows:
                    vals = [c.text.strip().replace("\n", " ") for c in row.cells]
                    if any(vals):
                        parts.append(" | ".join(vals))
            return "\n".join(parts)
        elif ext in (".xlsx", ".xls"):
            xl = pd.ExcelFile(file_path)
            sheets_txt = []
            for sname in xl.sheet_names:
                df = xl.parse(sname).fillna("")
                if not df.empty:
                    sheets_txt.append(f"[Sheet: {sname}]\n{df.to_string(index=False)}")
            return "\n\n".join(sheets_txt)
        elif ext == ".csv":
            return pd.read_csv(file_path).fillna("").to_string(index=False)
        elif ext in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"):
            return pytesseract.image_to_string(Image.open(file_path), lang="vie+eng").strip()
        else:
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
    except Exception as e:
        logger.error(f"Lỗi trích xuất file {file_path}: {e}")
        return ""

def chunk_text(text: str, chunk_size: int = 1600, overlap: int = 220) -> list[str]:
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        return []
    chunks, start, n = [], 0, len(text)
    while start < n:
        end = min(start + chunk_size, n)
        chunks.append(text[start:end])
        if end >= n:
            break
        start += (chunk_size - overlap)
    return chunks

async def _resolve_folder_cat(conn, folder_id: int) -> str:
    cur, guard = folder_id, 0
    while cur and guard < 10:
        row = await conn.fetchrow("SELECT slug, parent_id FROM kb_folders WHERE id = $1", cur)
        if not row:
            break
        if row["slug"] in ("tai_lieu", "newfeed", "report"):
            return row["slug"]
        cur = row["parent_id"] or 0
        guard += 1
    return "tai_lieu"

def _collect_descendant_folder_ids(all_folders: list, root_id: int) -> set[int]:
    result = {root_id}
    added = True
    while added:
        added = False
        for fld in all_folders:
            if (fld["parent_id"] or 0) in result and fld["id"] not in result:
                result.add(fld["id"])
                added = True
    return result

async def index_file_to_db(
    file_name: str,
    file_path: str,
    file_size: int,
    caption: str = "",
    tier: str = "short_term",
    category: str = "chat_upload",
    folder_id: int = 0
) -> tuple[int, int]:
    raw_text = await asyncio.to_thread(extract_text_from_file_sync, file_path)
    if caption:
        raw_text = f"[Ghi chú: {caption}]\n\n{raw_text}".strip()
    chunks = chunk_text(raw_text)
    ext = os.path.splitext(file_name)[1].lower() or "file"

    conn = await get_db_conn()
    try:
        row = await conn.fetchrow("""
            INSERT INTO kb_files (file_name, file_path, file_size, file_type, char_count, chunk_count, caption, tier, category, folder_id, uploaded_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, NOW())
            ON CONFLICT (tier, folder_id, file_name) DO UPDATE SET
                file_path = EXCLUDED.file_path,
                file_size = EXCLUDED.file_size,
                file_type = EXCLUDED.file_type,
                char_count = EXCLUDED.char_count,
                chunk_count = EXCLUDED.chunk_count,
                caption = CASE WHEN EXCLUDED.caption <> '' THEN EXCLUDED.caption ELSE kb_files.caption END,
                category = EXCLUDED.category,
                uploaded_at = NOW()
            RETURNING id
        """, file_name, file_path, file_size, ext, len(raw_text), len(chunks), caption, tier, category, folder_id)
        file_id = row["id"]
        await conn.execute("DELETE FROM kb_chunks WHERE file_id = $1", file_id)
        if chunks:
            records = [(file_id, file_name, idx, ch, tier, category, folder_id) for idx, ch in enumerate(chunks)]
            await conn.executemany(
                "INSERT INTO kb_chunks (file_id, file_name, chunk_index, content, tier, category, folder_id) VALUES ($1, $2, $3, $4, $5, $6, $7)",
                records
            )
    finally:
        await conn.close()
    return len(raw_text), len(chunks)

async def cleanup_expired_short_term():
    conn = await get_db_conn()
    try:
        expired_files = await conn.fetch(
            "SELECT id, file_name, file_path FROM kb_files WHERE tier = 'short_term' AND uploaded_at < NOW() - ($1 || ' days')::INTERVAL",
            str(TTL_DAYS)
        )
        for f in expired_files:
            if f["file_path"] and os.path.exists(f["file_path"]):
                try:
                    os.remove(f["file_path"])
                except Exception:
                    pass
            await conn.execute("DELETE FROM kb_files WHERE id = $1", f["id"])

        await conn.execute(
            "DELETE FROM chat_history WHERE created_at < NOW() - ($1 || ' days')::INTERVAL",
            str(TTL_DAYS)
        )

        exp_dir = os.path.join(KB_SHORT_DIR, "exports")
        if os.path.exists(exp_dir):
            cutoff = time.time() - TTL_DAYS * 86400
            for fn in os.listdir(exp_dir):
                fp = os.path.join(exp_dir, fn)
                if os.path.isfile(fp) and os.path.getmtime(fp) < cutoff:
                    os.remove(fp)
    except Exception as e:
        logger.error(f"Lỗi cleanup_expired_short_term: {repr(e)}")
    finally:
        await conn.close()

async def maybe_send_requested_file(message, user_text: str) -> bool:
    """Nếu Đạika yêu cầu gửi lại tệp gốc về Telegram, tự động tìm và gửi ngay."""
    m = re.search(r"(?i)(?:gửi lại file|gửi file gốc|lấy file gốc|tải file|gửi cho anh file|gửi tệp)\s+[\"']?([^\"'\n]+?)[\"']?$", user_text.strip())
    if not m:
        return False
    target = m.group(1).strip()
    if len(target) < 2:
        return False
    conn = await get_db_conn()
    row = await conn.fetchrow("SELECT file_name, file_path, file_size FROM kb_files WHERE file_name ILIKE $1 ORDER BY uploaded_at DESC LIMIT 1", f"%{target}%")
    await conn.close()
    if row and row["file_path"] and os.path.exists(row["file_path"]):
        with open(row["file_path"], "rb") as f:
            await message.reply_document(
                document=f,
                filename=row["file_name"],
                caption=f"📎 Tệp gốc của Đạika đây ({format_bytes(row['file_size'])})"
            )
        return True
    return False

async def retrieve_kb_context(query: str, target_file: str = None, max_chars: int = 14000, chat_id: int = None) -> str:
    try:
        conn = await get_db_conn()
        folders = await conn.fetch("SELECT id, name, slug, parent_id, icon, description FROM kb_folders ORDER BY id ASC")
        files = await conn.fetch(
            "SELECT id, file_name, tier, category, COALESCE(folder_id, 0) AS folder_id FROM kb_files ORDER BY (CASE WHEN tier='long_term' THEN 0 ELSE 1 END), uploaded_at DESC"
        )
        pinned_folder_id, pinned_file_id = 0, 0
        if chat_id:
            st = await conn.fetchrow("SELECT COALESCE(active_folder_id, 0) AS af, COALESCE(active_file_id, 0) AS afl FROM bot_settings WHERE chat_id = $1", chat_id)
            if st:
                pinned_folder_id, pinned_file_id = st["af"], st["afl"]

        if not files and not folders:
            await conn.close()
            return ""

        q_lower = query.lower()
        q_norm = strip_accents(q_lower)

        # 1. Phát hiện gọi thư mục (@tên_folder hoặc nhắc tên thư mục trong câu)
        matched_folder_ids = set()
        summoned_folder_names = []
        for fld in folders:
            fn_low = fld["name"].lower()
            fn_norm = strip_accents(fn_low)
            if len(fn_norm) >= 3 and (fn_low in q_lower or fn_norm in q_norm):
                desc_ids = _collect_descendant_folder_ids(folders, fld["id"])
                matched_folder_ids.update(desc_ids)
                summoned_folder_names.append(f"{fld['icon']} {fld['name']}")

        # Nếu có câu lệnh gọi thư mục tường minh ("gọi thư mục X" / "mở folder X") -> tự động ghim vào chat_id!
        if chat_id and matched_folder_ids and re.search(r"(?i)(gọi thư mục|gọi folder|mở thư mục|mở folder|dùng thư mục|dùng folder|vào thư mục|vào folder)", query):
            first_fld = next((fld for fld in folders if fld["id"] in matched_folder_ids), None)
            if first_fld:
                await conn.execute("UPDATE bot_settings SET active_folder_id = $1, active_file_id = 0 WHERE chat_id = $2", first_fld["id"], chat_id)
                pinned_folder_id = first_fld["id"]
                pinned_file_id = 0

        if pinned_folder_id > 0:
            matched_folder_ids.update(_collect_descendant_folder_ids(folders, pinned_folder_id))

        # 2. Phát hiện gọi tệp cụ thể
        matched_file_ids = set()
        if pinned_file_id > 0:
            matched_file_ids.add(pinned_file_id)

        for f in files:
            fn_lower = f["file_name"].lower()
            base_no_ext = os.path.splitext(fn_lower)[0]
            if (target_file and fn_lower == target_file.lower()) or \
               (len(base_no_ext) >= 3 and (base_no_ext in q_lower or strip_accents(base_no_ext) in q_norm)):
                matched_file_ids.add(f["id"])
                if chat_id and re.search(r"(?i)(gọi tệp|gọi file|mở tệp|mở file|dùng tệp|dùng file)", query):
                    await conn.execute("UPDATE bot_settings SET active_file_id = $1, active_folder_id = 0 WHERE chat_id = $2", f["id"], chat_id)
                    pinned_file_id = f["id"]

        preferred_cats = set()
        if re.search(r"(?i)(newfeed|newsfeed|bài đăng|status|content|bài viết)", query):
            preferred_cats.add("newfeed")
        if re.search(r"(?i)(report|báo cáo|thống kê|phân tích số liệu|kpi)", query):
            preferred_cats.add("report")
        if re.search(r"(?i)(tài liệu|quy trình|hướng dẫn|bảng giá|báo giá|hợp đồng|chính sách)", query):
            preferred_cats.add("tai_lieu")

        stop_words = {
            "miu", "oi", "anh", "em", "daika", "file", "tep", "thu", "muc", "folder",
            "tai", "lieu", "cho", "hoi", "ve", "trong", "nay", "kia", "giup", "xem",
            "tom", "tat", "noi", "dung", "la", "gi", "co", "khong", "bao", "nhieu", "xuat", "viet", "goi", "dung"
        }
        raw_tokens = re.findall(r"[a-zA-Z0-9À-ỹ_.-]{2,}", q_lower)
        tokens = [t for t in raw_tokens if strip_accents(t) not in stop_words]
        norm_tokens = [strip_accents(t) for t in tokens]

        file_intent = bool(matched_file_ids) or bool(matched_folder_ids) or bool(preferred_cats) or bool(re.search(
            r"(?i)(file|tệp|thư mục|folder|tài liệu|hợp đồng|bảng giá|báo giá|báo cáo|report|newfeed|newsfeed|quy trình|hướng dẫn|pdf|word|excel|kho|drive|dữ liệu|mmenu|combo|thiết bị|phần mềm|15gb|5gb)",
            query
        ))
        if not tokens and not file_intent:
            await conn.close()
            return ""

        if matched_file_ids:
            rows = await conn.fetch("SELECT file_id, file_name, chunk_index, content, tier, category, COALESCE(folder_id, 0) AS folder_id FROM kb_chunks WHERE file_id = ANY($1::int[])", list(matched_file_ids))
        else:
            rows = await conn.fetch("SELECT file_id, file_name, chunk_index, content, tier, category, COALESCE(folder_id, 0) AS folder_id FROM kb_chunks LIMIT 3000")
        await conn.close()
        if not rows:
            return ""

        N = len(rows)
        doc_freqs = Counter()
        tokenized_docs = []
        for r in rows:
            doc_norm = strip_accents(r["content"].lower())
            words = set(re.findall(r"[a-z0-9_.-]{2,}", doc_norm))
            tokenized_docs.append((doc_norm, Counter(re.findall(r"[a-z0-9_.-]{2,}", doc_norm))))
            for w in words:
                doc_freqs[w] += 1

        scored = []
        for idx, r in enumerate(rows):
            doc_norm, tf_counter = tokenized_docs[idx]
            c_lower = r["content"].lower()
            score = 0.0

            if r["file_id"] in matched_file_ids:
                score += 38.0
                if r["chunk_index"] < 3:
                    score += (5.0 - r["chunk_index"])

            if r["folder_id"] in matched_folder_ids:
                score += 32.0
                if r["chunk_index"] < 2:
                    score += 4.0

            if r["tier"] == "long_term":
                score += 2.0
                if (r["category"] or "tai_lieu") in preferred_cats:
                    score += 10.0

            for tk, ntk in zip(tokens, norm_tokens):
                df = doc_freqs.get(ntk, 0)
                idf = math.log(1.0 + (N - df + 0.5) / (df + 0.5))
                tf = tf_counter.get(ntk, 0)
                if tf > 0:
                    score += idf * (tf * 2.2) / (tf + 1.2)
                elif ntk in doc_norm:
                    score += idf * 1.5
                if tk in c_lower:
                    score += 1.2

            if score > 0:
                scored.append((score, r["file_name"], r["tier"], r["folder_id"], r["chunk_index"], r["content"]))

        if not scored and file_intent:
            for r in rows:
                if r["chunk_index"] == 0:
                    bonus = 10.0 if (r["folder_id"] in matched_folder_ids or r["file_id"] in matched_file_ids) else 1.0
                    scored.append((bonus, r["file_name"], r["tier"], r["folder_id"], 0, r["content"]))

        scored.sort(key=lambda x: (-x[0], x[1], x[4]))
        top_chunks = scored[:11]
        if not top_chunks:
            return ""

        fld_map = {fld["id"]: f"{fld['icon']} {fld['name']}" for fld in folders}
        blocks = []
        used = 0
        for sc, fname, tier, fid, cidx, content in top_chunks:
            loc = fld_map.get(fid, "Kho 15GB") if tier == "long_term" else "Kho 5GB - 7 ngày"
            piece = f"--- Trích từ tệp: {fname} [Thư mục: {loc}] (Đoạn #{cidx + 1}) ---\n{content}"
            if used + len(piece) > max_chars:
                break
            blocks.append(piece)
            used += len(piece)

        active_note = ""
        if pinned_folder_id > 0 and pinned_folder_id in fld_map:
            in_fld_files = [f["file_name"] for f in files if f["folder_id"] in matched_folder_ids]
            active_note = f"[VÙNG LÀM VIỆC ĐANG GỌI (PINNED FOLDER): {fld_map[pinned_folder_id]} — gồm các tệp: {', '.join(in_fld_files) or 'trống'}]\n"
        elif pinned_file_id > 0:
            pf = next((f["file_name"] for f in files if f["id"] == pinned_file_id), "")
            if pf:
                active_note = f"[TỆP ĐANG GỌI (PINNED FILE): {pf}]\n"

        folder_tree_str = ", ".join(f"{fld['icon']} {fld['name']}" for fld in folders)
        return f"{active_note}[Cây thư mục Miu Drive: {folder_tree_str}]\n\n" + "\n\n".join(blocks)
    except Exception as e:
        logger.error(f"Lỗi truy xuất KB: {repr(e)}")
        return ""

async def process_document_upload(update: Update, context: ContextTypes.DEFAULT_TYPE, system_prompt_builder):
    chat_id = update.effective_chat.id
    caption = (update.message.caption or "").strip()

    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(context.bot, chat_id, stop_typing))

    try:
        doc = update.message.document
        orig_name = os.path.basename(doc.file_name or f"doc_{doc.file_unique_id}")
        reported_size = doc.file_size or 0
        tg_file = await context.bot.get_file(doc.file_id)

        used_bytes = get_dir_used_bytes(KB_SHORT_DIR)
        if used_bytes + reported_size > KB_SHORT_MAX:
            await update.message.reply_text(
                f"Ối Đạika ơi, kho ngắn hạn 5 GB đầy rồi ({format_bytes(used_bytes)} / 5.00 GB). "
                f"Đạika gõ /files để dọn bớt hoặc /promote chuyển tệp sang kho 15 GB nhé!"
            )
            return

        safe_name = re.sub(r"[^\w\-.()\sÀ-ỹ]", "_", orig_name).strip()
        dest_path = os.path.join(KB_SHORT_DIR, safe_name)

        if tg_file.file_path and os.path.exists(tg_file.file_path):
            shutil.copy2(tg_file.file_path, dest_path)
        else:
            await tg_file.download_to_drive(custom_path=dest_path)

        actual_size = os.path.getsize(dest_path)
        char_count, chunk_count = await index_file_to_db(safe_name, dest_path, actual_size, caption, tier="short_term", category="chat_upload", folder_id=0)
        new_used = get_dir_used_bytes(KB_SHORT_DIR)

        if caption:
            await save_message(chat_id, "user", f"[Tải lên tệp ngắn hạn '{safe_name}' kèm yêu cầu]: {caption}")
            kb_ctx = await retrieve_kb_context(caption, target_file=safe_name, chat_id=chat_id)
            sys_prompt = await system_prompt_builder(chat_id, extra_ctx=f"Dữ liệu từ Kho tài liệu:\n{kb_ctx}")
            messages = [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": f"Em đã lưu tệp '{safe_name}' vào kho ngắn hạn 5GB (tự xóa sau 7 ngày). Trả lời yêu cầu của Đạika: {caption}"}
            ]
            ai_reply = await call_llm(messages)
            footer = f"\n\n⚡ <i>Kho ngắn hạn 5GB: <b>{html.escape(safe_name)}</b> ({format_bytes(actual_size)} | tự xóa sau 7 ngày | {format_bytes(new_used)}/5.00 GB)</i>"
            await save_message(chat_id, "assistant", ai_reply)
            for i in range(0, len(ai_reply), 3600):
                chunk = ai_reply[i:i+3600]
                is_last = (i + 3600 >= len(ai_reply))
                await update.message.reply_text(
                    md_to_telegram_html(chunk) + (footer if is_last else ""),
                    parse_mode=ParseMode.HTML
                )
        else:
            msg = (
                f"Ngon lành nha Đạika! Em đã nạp tệp vào <b>Kho ngắn hạn 5 GB</b> (tự động dọn sau 7 ngày):\n\n"
                f"• <b>Tên tệp:</b> {html.escape(safe_name)}\n"
                f"• <b>Dung lượng:</b> {format_bytes(actual_size)} ({char_count:,} ký tự | {chunk_count} đoạn)\n"
                f"• <b>Bộ nhớ ngắn hạn:</b> {format_bytes(new_used)} / 5.00 GB\n\n"
                f"💡 Muốn cất vĩnh viễn vào thư mục 15 GB, Đạika gõ: <code>/promote {html.escape(safe_name)} -> Tên_Thư_Mục</code>"
            )
            await update.message.reply_text(msg, parse_mode=ParseMode.HTML)
            await save_message(chat_id, "user", f"[Tải lên tệp ngắn hạn: {safe_name}]")
            await save_message(chat_id, "assistant", f"Đã lưu tệp {safe_name} vào kho ngắn hạn 5GB.")
    except Exception as e:
        logger.error(f"Lỗi upload file: {repr(e)}")
        await update.message.reply_text(f"Ối Đạika ơi, lúc nạp tệp bị vấp cục đá: {repr(e)[:180]}")
    finally:
        stop_typing.set()
        await typing_task

# === TELEGRAM COMMANDS CHO CÂY THƯ MỤC & GỌI/SỬ DỤNG TỆP ===
async def folders_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = await get_db_conn()
    folders = await conn.fetch("SELECT id, name, parent_id, icon, description FROM kb_folders ORDER BY id ASC")
    files = await conn.fetch("SELECT folder_id, tier FROM kb_files")
    await conn.close()

    def build_lines(pid: int, prefix: str = ""):
        out = []
        children = [f for f in folders if (f["parent_id"] or 0) == pid]
        for f in children:
            cnt = sum(1 for x in files if x["tier"] == "long_term" and (x["folder_id"] or 0) == f["id"])
            desc = f" — <i>{html.escape(f['description'])}</i>" if f["description"] else ""
            out.append(f"{prefix}{f['icon']} <b>{html.escape(f['name'])}</b> ({cnt} tệp){desc}")
            out.extend(build_lines(f["id"], prefix + "   ↳ "))
        return out

    tree = build_lines(0)
    short_cnt = sum(1 for x in files if x["tier"] != "long_term")
    msg = (
        "🗂️ <b>CÂY THƯ MỤC MIU DRIVE (20 GB)</b>\n\n"
        "🏛️ <b>Kho Dài Hạn 15 GB (Vĩnh viễn):</b>\n" + ("\n".join(tree) or "• Trống") +
        f"\n\n⚡ <b>Kho Ngắn Hạn 5 GB (7 ngày):</b> {short_cnt} tệp\n\n"
        "💡 <i>Tạo thư mục:</i> <code>/mkdir Tên_Thư_Mục</code>\n"
        "💡 <i>Gọi & dùng thư mục/tệp:</i> <code>/use Tên_Thư_Mục</code>"
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.HTML)

async def mkdir_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = " ".join(context.args).strip()
    if not raw:
        await update.message.reply_text(
            "Đạika gõ: <code>/mkdir Tên_Thư_Mục</code> hoặc <code>/mkdir Tên_Thư_Mục_Con -> Tên_Thư_Mục_Cha</code>",
            parse_mode=ParseMode.HTML
        )
        return
    conn = await get_db_conn()
    parent_id = 0
    parent_label = "Thư mục gốc (Kho 15GB)"
    if "->" in raw:
        child_name, parent_name = [x.strip() for x in raw.split("->", 1)]
        p_row = await conn.fetchrow("SELECT id, name, icon FROM kb_folders WHERE name ILIKE $1 LIMIT 1", f"%{parent_name}%")
        if p_row:
            parent_id = p_row["id"]
            parent_label = f"{p_row['icon']} {p_row['name']}"
    else:
        child_name = raw

    slug = re.sub(r"[^a-z0-9_]", "_", strip_accents(child_name.lower()))[:40]
    await conn.execute(
        "INSERT INTO kb_folders (name, slug, parent_id, tier, icon) VALUES ($1, $2, $3, 'long_term', '📁')",
        child_name, slug, parent_id
    )
    await conn.close()
    await update.message.reply_text(
        f"Đã quy hoạch xong thư mục 📁 <b>{html.escape(child_name)}</b> bên trong <b>{html.escape(parent_label)}</b> (đã đồng bộ lên Web Drive) nha Đạika!",
        parse_mode=ParseMode.HTML
    )

async def use_context_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    target = " ".join(context.args).strip()
    if not target:
        await update.message.reply_text(
            "Đạika gõ tên thư mục hoặc tệp cần gọi nhé, ví dụ:\n<code>/use Tài liệu</code> hoặc <code>/use MMenu Vietnam</code>\n(Gõ <code>/unuse</code> để thoát chế độ ghim)",
            parse_mode=ParseMode.HTML
        )
        return

    conn = await get_db_conn()
    fld = await conn.fetchrow("SELECT id, name, icon FROM kb_folders WHERE name ILIKE $1 LIMIT 1", f"%{target}%")
    if fld:
        folders = await conn.fetch("SELECT id, parent_id FROM kb_folders")
        desc_ids = list(_collect_descendant_folder_ids(folders, fld["id"]))
        f_rows = await conn.fetch("SELECT file_name FROM kb_files WHERE tier = 'long_term' AND folder_id = ANY($1::int[])", desc_ids)
        await conn.execute("UPDATE bot_settings SET active_folder_id = $1, active_file_id = 0 WHERE chat_id = $2", fld["id"], chat_id)
        await conn.close()
        flist = "\n".join(f"• {html.escape(r['file_name'])}" for r in f_rows[:15]) or "• <i>(Thư mục đang trống)</i>"
        await update.message.reply_text(
            f"🎯 <b>ĐÃ GỌI THƯ MỤC: {fld['icon']} {html.escape(fld['name'])}</b> ({len(f_rows)} tệp)\n\n"
            f"{flist}\n\n"
            f"Đạika muốn dùng đống tệp này để viết Newsfeed, lập Report hay xuất file gì thì ra lệnh luôn nhé!",
            parse_mode=ParseMode.HTML
        )
        return

    f_rec = await conn.fetchrow("SELECT id, file_name, char_count FROM kb_files WHERE file_name ILIKE $1 ORDER BY uploaded_at DESC LIMIT 1", f"%{target}%")
    if f_rec:
        await conn.execute("UPDATE bot_settings SET active_file_id = $1, active_folder_id = 0 WHERE chat_id = $2", f_rec["id"], chat_id)
        await conn.close()
        await update.message.reply_text(
            f"🎯 <b>ĐÃ GỌI TỆP: 📄 {html.escape(f_rec['file_name'])}</b> ({f_rec['char_count']:,} ký tự)\n"
            f"Mọi câu hỏi tiếp theo em sẽ bám sát tệp này cho Đạika! (Gõ <code>/unuse</code> để bỏ ghim)",
            parse_mode=ParseMode.HTML
        )
        return

    await conn.close()
    await update.message.reply_text(f"Em lục khắp vũ trụ Drive mà chưa thấy thư mục hay tệp nào khớp <b>{html.escape(target)}</b> Đạika ơi!", parse_mode=ParseMode.HTML)

async def unuse_context_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    conn = await get_db_conn()
    await conn.execute("UPDATE bot_settings SET active_folder_id = 0, active_file_id = 0 WHERE chat_id = $1", chat_id)
    await conn.close()
    await update.message.reply_text("Đã nhả ghim thư mục/tệp rồi nha Đạika! Em quay về chế độ truy vấn tự do toàn kho 20 GB.")

async def getfile_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target = " ".join(context.args).strip()
    if not target:
        await update.message.reply_text("Đạika gõ tên tệp cần tải về nhé: <code>/getfile tên_tệp</code>", parse_mode=ParseMode.HTML)
        return
    conn = await get_db_conn()
    row = await conn.fetchrow("SELECT file_name, file_path, file_size FROM kb_files WHERE file_name ILIKE $1 ORDER BY uploaded_at DESC LIMIT 1", f"%{target}%")
    await conn.close()
    if not row or not row["file_path"] or not os.path.exists(row["file_path"]):
        await update.message.reply_text(f"Không tìm thấy tệp gốc khớp <b>{html.escape(target)}</b> Đạika ơi!", parse_mode=ParseMode.HTML)
        return
    with open(row["file_path"], "rb") as f:
        await update.message.reply_document(
            document=f,
            filename=row["file_name"],
            caption=f"📎 Tệp gốc của Đạika đây ({format_bytes(row['file_size'])})"
        )

async def move_or_promote_file(update: Update, raw_args: str, only_short: bool = False):
    if "->" in raw_args:
        file_q, folder_q = [x.strip() for x in raw_args.split("->", 1)]
    else:
        file_q, folder_q = raw_args.strip(), ""

    if not file_q:
        await update.message.reply_text("Đạika gõ: <code>/movefile tên_tệp -> tên_thư_mục</code>", parse_mode=ParseMode.HTML)
        return

    conn = await get_db_conn()
    if only_short:
        row = await conn.fetchrow("SELECT * FROM kb_files WHERE tier = 'short_term' AND file_name ILIKE $1 LIMIT 1", f"%{file_q}%")
    else:
        row = await conn.fetchrow("SELECT * FROM kb_files WHERE file_name ILIKE $1 ORDER BY uploaded_at DESC LIMIT 1", f"%{file_q}%")

    if not row:
        await conn.close()
        await update.message.reply_text(f"Không tìm thấy tệp nào khớp <b>{html.escape(file_q)}</b> Đạika ơi!", parse_mode=ParseMode.HTML)
        return

    folder_id = 0
    folder_label = "Thư mục gốc (Kho 15GB)"
    if folder_q:
        fld = await conn.fetchrow("SELECT id, name, icon FROM kb_folders WHERE name ILIKE $1 LIMIT 1", f"%{folder_q}%")
        if not fld:
            await conn.close()
            await update.message.reply_text(f"Chưa có thư mục <b>{html.escape(folder_q)}</b>. Đạika dùng <code>/mkdir {html.escape(folder_q)}</code> tạo trước nhé!", parse_mode=ParseMode.HTML)
            return
        folder_id = fld["id"]
        folder_label = f"{fld['icon']} {fld['name']}"

    cat = await _resolve_folder_cat(conn, folder_id)
    target_dir = os.path.join(KB_LONG_DIR, f"fld_{folder_id}") if folder_id > 0 else KB_LONG_DIR
    os.makedirs(target_dir, exist_ok=True)
    src = row["file_path"]
    dst = os.path.join(target_dir, row["file_name"])
    if src and os.path.exists(src) and os.path.abspath(src) != os.path.abspath(dst):
        shutil.move(src, dst)

    await conn.execute(
        "UPDATE kb_files SET tier = 'long_term', category = $1, folder_id = $2, file_path = $3, uploaded_at = NOW() WHERE id = $4",
        cat, folder_id, dst, row["id"]
    )
    await conn.execute(
        "UPDATE kb_chunks SET tier = 'long_term', category = $1, folder_id = $2 WHERE file_id = $3",
        cat, folder_id, row["id"]
    )
    await conn.close()

    await update.message.reply_text(
        f"Chốt đơn! Đã chuyển <b>{html.escape(row['file_name'])}</b> vào <b>{html.escape(folder_label)}</b> (Kho 15 GB vĩnh viễn) rồi nha Đạika!",
        parse_mode=ParseMode.HTML
    )

async def promote_file_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await move_or_promote_file(update, " ".join(context.args), only_short=True)

async def movefile_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await move_or_promote_file(update, " ".join(context.args), only_short=False)

async def list_files_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    conn = await get_db_conn()
    folders = await conn.fetch("SELECT id, name, icon FROM kb_folders")
    rows = await conn.fetch("SELECT file_name, file_size, tier, COALESCE(folder_id, 0) AS folder_id, uploaded_at FROM kb_files ORDER BY uploaded_at DESC")
    await conn.close()

    fld_map = {f["id"]: f"{f['icon']} {f['name']}" for f in folders}
    short_used = get_dir_used_bytes(KB_SHORT_DIR)
    long_used = get_dir_used_bytes(KB_LONG_DIR)
    now = datetime.datetime.utcnow()

    long_rows = [r for r in rows if (r["tier"] or "short_term") == "long_term"]
    short_rows = [r for r in rows if (r["tier"] or "short_term") != "long_term"]

    lines = [f"🏛️ <b>KHO DÀI HẠN 15 GB</b> ({format_bytes(long_used)} / 15.00 GB)"]
    if not long_rows:
        lines.append("• <i>Chưa có tệp</i>")
    else:
        for idx, r in enumerate(long_rows[:25], 1):
            loc = fld_map.get(r["folder_id"], "Gốc 15GB")
            lines.append(f"{idx}. <b>{html.escape(r['file_name'])}</b> [{loc}] — {format_bytes(r['file_size'])}")

    lines.append(f"\n⚡ <b>KHO NGẮN HẠN 5 GB</b> ({format_bytes(short_used)} / 5.00 GB — 7 ngày)")
    if not short_rows:
        lines.append("• <i>Trống</i>")
    else:
        for idx, r in enumerate(short_rows[:20], 1):
            up = r["uploaded_at"] or now
            days_left = max(0, TTL_DAYS - (now - up).days)
            lines.append(f"{idx}. <b>{html.escape(r['file_name'])}</b> — {format_bytes(r['file_size'])} (còn {days_left}d)")

    lines.append("\n💡 <i>Gọi & dùng:</i> <code>/use tên</code> | <i>Chuyển thư mục:</i> <code>/movefile tệp -> thư_mục</code>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

async def del_file_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target = " ".join(context.args).strip()
    if not target:
        await update.message.reply_text("Đạika gõ kèm tên tệp cần xóa nhé: <code>/delfile tên_tệp</code>", parse_mode=ParseMode.HTML)
        return
    conn = await get_db_conn()
    rows = await conn.fetch("SELECT id, file_name, file_path, tier FROM kb_files WHERE file_name ILIKE $1", f"%{target}%")
    if not rows:
        await conn.close()
        await update.message.reply_text(f"Không thấy tệp nào khớp <b>{html.escape(target)}</b> Đạika ơi!", parse_mode=ParseMode.HTML)
        return
    if len(rows) > 1:
        exact = [r for r in rows if r["file_name"].lower() == target.lower()]
        if len(exact) == 1:
            rows = exact
        else:
            await conn.close()
            names = "\n".join(f"• <code>{html.escape(r['file_name'])}</code> ({r['tier']})" for r in rows)
            await update.message.reply_text(f"Có {len(rows)} tệp khớp từ khóa này, Đạika gõ rõ hơn nhé:\n{names}", parse_mode=ParseMode.HTML)
            return
    rec = rows[0]
    if rec["file_path"] and os.path.exists(rec["file_path"]):
        os.remove(rec["file_path"])
    await conn.execute("DELETE FROM kb_files WHERE id = $1", rec["id"])
    await conn.close()
    await update.message.reply_text(f"Đã tiễn tệp <b>{html.escape(rec['file_name'])}</b> khỏi hệ thống rồi nha Đạika!", parse_mode=ParseMode.HTML)

async def sync_files_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(context.bot, chat_id, stop_typing))
    try:
        conn = await get_db_conn()
        count = 0
        for tier, base_dir, default_cat in [("long_term", KB_LONG_DIR, "tai_lieu"), ("short_term", KB_SHORT_DIR, "chat_upload")]:
            for root, _, files in os.walk(base_dir):
                if os.path.basename(root) == "exports":
                    continue
                m = re.match(r"^fld_(\d+)$", os.path.basename(root))
                inferred_fld = int(m.group(1)) if m else 0
                for fn in files:
                    fp = os.path.join(root, fn)
                    if os.path.isfile(fp):
                        old = await conn.fetchrow("SELECT category, COALESCE(folder_id, 0) AS folder_id FROM kb_files WHERE file_path = $1", fp)
                        fld_id = old["folder_id"] if old else inferred_fld
                        cat = (old["category"] if old else None) or (await _resolve_folder_cat(conn, fld_id) if tier == "long_term" else default_cat)
                        await index_file_to_db(fn, fp, os.path.getsize(fp), tier=tier, category=cat, folder_id=fld_id)
                        count += 1
        await conn.close()
        await update.message.reply_text(f"Đồng bộ xong <b>{count} tệp</b> trên toàn vũ trụ Drive (5GB + 15GB) rồi nha Đạika!", parse_mode=ParseMode.HTML)
    finally:
        stop_typing.set()
        await typing_task

# Alias tương thích ngược cho vision_ocr.py
KB_DIR = KB_SHORT_DIR
