import os
import re
import json
import html
import shutil
import asyncio
import logging
import openpyxl
import pytesseract
from PIL import Image
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes
from core.db import get_db_conn, save_message
from core.utils import now_vn, keep_typing, call_llm, send_formatted_reply
from skills.knowledge_base import KB_DIR, index_file_to_db

logger = logging.getLogger(__name__)

SCAN_XLSX_PATH = os.path.join(KB_DIR, "Tong_Hop_Danh_Thiep_Hoa_Don.xlsx")

def _ocr_image_sync(img_path: str) -> str:
    img = Image.open(img_path)
    return pytesseract.image_to_string(img, lang="vie+eng").strip()

def _append_to_excel(record_type: str, data: dict, file_name: str):
    if os.path.exists(SCAN_XLSX_PATH):
        wb = openpyxl.load_workbook(SCAN_XLSX_PATH)
    else:
        wb = openpyxl.Workbook()
        ws0 = wb.active
        ws0.title = "Danh_Thiep"
        ws0.append(["Thời gian", "Họ tên", "Chức vụ", "Công ty", "Điện thoại", "Email", "Địa chỉ", "File nguồn"])
        ws1 = wb.create_sheet("Hoa_Don")
        ws1.append(["Thời gian", "Đơn vị bán", "Ngày hóa đơn", "Nội dung", "Tổng tiền", "VAT", "File nguồn"])

    ts = now_vn().strftime("%d/%m/%Y %H:%M")
    if record_type == "card":
        ws = wb["Danh_Thiep"] if "Danh_Thiep" in wb.sheetnames else wb.active
        ws.append([
            ts,
            data.get("name", ""),
            data.get("title", ""),
            data.get("company", ""),
            data.get("phone", ""),
            data.get("email", ""),
            data.get("address", ""),
            file_name
        ])
    else:
        ws = wb["Hoa_Don"] if "Hoa_Don" in wb.sheetnames else wb.active
        ws.append([
            ts,
            data.get("vendor", ""),
            data.get("date", ""),
            data.get("items", ""),
            data.get("total", ""),
            data.get("vat", ""),
            file_name
        ])
    wb.save(SCAN_XLSX_PATH)

async def process_photo_upload(update: Update, context: ContextTypes.DEFAULT_TYPE, system_prompt_builder):
    chat_id = update.effective_chat.id
    caption = (update.message.caption or "").strip()

    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(context.bot, chat_id, stop_typing))

    try:
        photo = update.message.photo[-1]
        ts = now_vn().strftime("%Y%m%d_%H%M%S")
        file_name = f"anh_{ts}_{photo.file_unique_id[:6]}.jpg"
        dest_path = os.path.join(KB_DIR, file_name)

        tg_file = await context.bot.get_file(photo.file_id)
        if tg_file.file_path and os.path.exists(tg_file.file_path):
            shutil.copy2(tg_file.file_path, dest_path)
        else:
            await tg_file.download_to_drive(custom_path=dest_path)

        ocr_text = await asyncio.to_thread(_ocr_image_sync, dest_path)
        await index_file_to_db(file_name, dest_path, os.path.getsize(dest_path), caption)

        is_card = bool(re.search(r"(?i)(danh thiếp|name\s*card|visit|liên hệ|khách hàng)", caption))
        is_receipt = bool(re.search(r"(?i)(hóa đơn|bill|phiếu thu|chi phí|thanh toán|receipt)", caption))

        if is_card or is_receipt:
            rtype = "card" if is_card else "receipt"
            schema_hint = (
                '{"name":"","title":"","company":"","phone":"","email":"","address":""}'
                if is_card else
                '{"vendor":"","date":"","items":"","total":"","vat":""}'
            )
            prompt = (
                f"Trích xuất thông tin có cấu trúc từ văn bản OCR sau thành JSON đúng chuẩn {schema_hint} (chỉ trả về JSON thuần, không markdown):\n\n{ocr_text}"
            )
            raw_json = await call_llm([{"role": "user", "content": prompt}], max_tokens=800, temperature=0.1)
            m = re.search(r"\{.*\}", raw_json, flags=re.S)
            parsed = json.loads(m.group(0)) if m else {}

            await asyncio.to_thread(_append_to_excel, rtype, parsed, file_name)
            await index_file_to_db("Tong_Hop_Danh_Thiep_Hoa_Don.xlsx", SCAN_XLSX_PATH, os.path.getsize(SCAN_XLSX_PATH))

            conn = await get_db_conn()
            await conn.execute(
                "INSERT INTO scanned_records (record_type, file_name, raw_text, structured_json) VALUES ($1, $2, $3, $4)",
                rtype, file_name, ocr_text, json.dumps(parsed, ensure_ascii=False)
            )
            await conn.close()

            label = "DANH THIẾP KHÁCH HÀNG" if is_card else "HÓA ĐƠN / CHỨNG TỪ"
            fields_str = "\n".join(f"• <b>{html.escape(str(k).upper())}:</b> {html.escape(str(v))}" for k, v in parsed.items() if v)
            reply = (
                f"Quét nét căng nha Đạika! Em đã bóc tách <b>{label}</b> và lưu thẳng vào file Excel <code>Tong_Hop_Danh_Thiep_Hoa_Don.xlsx</code> trong kho 10GB:\n\n"
                f"{fields_str or '• Chưa nhận diện rõ trường dữ liệu, Đạika kiểm tra lại ảnh nét hơn nhé.'}"
            )
            await update.message.reply_text(reply, parse_mode=ParseMode.HTML)
            await save_message(chat_id, "user", f"[Gửi ảnh {label}: {file_name}]")
            await save_message(chat_id, "assistant", reply)
        else:
            sys_prompt = await system_prompt_builder(chat_id)
            user_q = caption or "Đọc nội dung trong ảnh này và tóm tắt ý chính giúp anh."
            ai_reply = await call_llm([
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": f"Đạika vừa gửi ảnh '{file_name}'. Văn bản OCR đọc được từ ảnh:\n{ocr_text or '(Ảnh ít chữ)'}\n\nYêu cầu của Đạika: {user_q}"}
            ])
            await send_formatted_reply(update.message, ai_reply)
            await save_message(chat_id, "user", f"[Gửi ảnh {file_name}]: {user_q}")
            await save_message(chat_id, "assistant", ai_reply)
    except Exception as e:
        logger.error(f"Lỗi xử lý ảnh: {repr(e)}")
        await update.message.reply_text(f"Ối Đạika ơi, lúc đọc ảnh bị vấp cục đá: {repr(e)[:150]}")
    finally:
        stop_typing.set()
        await typing_task
