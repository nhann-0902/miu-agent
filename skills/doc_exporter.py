import os
import re
import json
import logging
import fitz
import pandas as pd
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
import docx
from core.utils import now_vn, format_bytes

logger = logging.getLogger(__name__)

EXPORT_DIR = "/data/kb_storage/exports"
os.makedirs(EXPORT_DIR, exist_ok=True)
DEJAVU_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

EXPORT_SYSTEM_INSTRUCTION = """
[SKILL: AUTO DOCUMENT EXPORTER ACTIVATED]
Đạika is requesting a downloadable file (.xlsx, .pdf, .docx, or .csv).
After writing your concise reply in chat, append a valid JSON block wrapped strictly inside <EXPORT_FILE> and </EXPORT_FILE> tags using this exact schema:
<EXPORT_FILE>
{
  "format": "xlsx",
  "filename": "Bao_Gia_MMENU_Combo",
  "title": "BÁO GIÁ GIẢI PHÁP MMENU VIỆT NAM",
  "subtitle": "Khách hàng: ... | Ngày lập: ...",
  "headers": ["STT", "Hạng mục", "ĐVT", "SL", "Đơn giá (VNĐ)", "Thành tiền (VNĐ)"],
  "rows": [
    [1, "Phần mềm MMENU POS", "Gói", 1, 9000000, 9000000]
  ],
  "notes": [
    "Giá trên chưa bao gồm VAT.",
    "Miễn phí đào tạo 2 buổi trực tiếp."
  ]
}
</EXPORT_FILE>
Rules:
- Choose "format" from: "xlsx", "pdf", "docx", "csv" matching what Đạika requested (default "xlsx" for quotes/tables, "docx" for proposals/contracts/letters, "pdf" for formal quotes/reports).
- Ensure numbers in Excel rows are raw integers/floats so formulas/totals calculate cleanly.
- Do NOT explain the XML/JSON tag to Đạika; the runtime will strip it and send the real file automatically.
"""

def _build_xlsx(path: str, spec: dict):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bao_Gia_Du_Lieu"

    title = spec.get("title", "BÁO CÁO DỮ LIỆU")
    subtitle = spec.get("subtitle", f"Ngày xuất: {now_vn().strftime('%d/%m/%Y %H:%M')}")
    headers = spec.get("headers", [])
    rows = spec.get("rows", [])
    notes = spec.get("notes", [])

    ws.append([title])
    ws["A1"].font = Font(name="Calibri", size=14, bold=True, color="1F4E78")
    ws.append([subtitle])
    ws["A2"].font = Font(name="Calibri", size=10, italic=True, color="595959")
    ws.append([])

    if headers:
        ws.append(headers)
        header_row_idx = ws.max_row
        fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=header_row_idx, column=col_idx)
            cell.font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
            cell.fill = fill
            cell.alignment = Alignment(horizontal="center", vertical="center")

    for r in rows:
        ws.append(r)
        cur_row = ws.max_row
        for col_idx, val in enumerate(r, 1):
            cell = ws.cell(row=cur_row, column=col_idx)
            if isinstance(val, (int, float)) and abs(val) >= 1000:
                cell.number_format = "#,##0"

    if notes:
        ws.append([])
        for n in notes:
            ws.append([f"• {n}"])
            ws.cell(row=ws.max_row, column=1).font = Font(italic=True, size=10)

    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for cell in col:
            val_str = str(cell.value or "")
            if cell.row > 2:
                max_len = max(max_len, len(val_str))
        ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 55)

    wb.save(path)

def _build_docx(path: str, spec: dict):
    doc = docx.Document()
    doc.add_heading(spec.get("title", "TÀI LIỆU"), level=1)
    if spec.get("subtitle"):
        p = doc.add_paragraph(spec["subtitle"])
        p.runs[0].italic = True

    headers = spec.get("headers", [])
    rows = spec.get("rows", [])
    if headers and rows:
        table = doc.add_table(rows=1, cols=len(headers))
        table.style = "Table Grid"
        for i, h in enumerate(headers):
            cell = table.rows[0].cells[i]
            cell.text = str(h)
            if cell.paragraphs[0].runs:
                cell.paragraphs[0].runs[0].bold = True
        for r in rows:
            row_cells = table.add_row().cells
            for i in range(min(len(headers), len(r))):
                val = r[i]
                row_cells[i].text = f"{val:,.0f}" if isinstance(val, (int, float)) and abs(val) >= 1000 else str(val)

    notes = spec.get("notes", [])
    if notes:
        doc.add_paragraph("")
        for n in notes:
            doc.add_paragraph(str(n), style="List Bullet")

    doc.save(path)

def _build_pdf(path: str, spec: dict):
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)  # A4
    font_kwargs = {"fontname": "dejavu", "fontfile": DEJAVU_FONT} if os.path.exists(DEJAVU_FONT) else {}

    y = 50
    page.insert_text((45, y), spec.get("title", "BÁO CÁO"), fontsize=15, color=(0.12, 0.3, 0.47), **font_kwargs)
    y += 22
    if spec.get("subtitle"):
        page.insert_text((45, y), spec["subtitle"], fontsize=10, color=(0.35, 0.35, 0.35), **font_kwargs)
        y += 24

    headers = spec.get("headers", [])
    rows = spec.get("rows", [])
    if headers:
        header_line = " | ".join(str(h) for h in headers)
        page.insert_text((45, y), header_line[:95], fontsize=10, color=(0, 0, 0), **font_kwargs)
        y += 6
        page.draw_line((45, y), (550, y))
        y += 16

    for r in rows:
        if y > 780:
            page = doc.new_page(width=595, height=842)
            y = 50
        formatted_cells = [
            f"{v:,.0f}" if isinstance(v, (int, float)) and abs(v) >= 1000 else str(v)
            for v in r
        ]
        line = " | ".join(formatted_cells)
        page.insert_text((45, y), line[:100], fontsize=9.5, **font_kwargs)
        y += 16

    notes = spec.get("notes", [])
    if notes:
        y += 12
        for n in notes:
            if y > 790:
                page = doc.new_page(width=595, height=842)
                y = 50
            page.insert_text((45, y), f"• {n}"[:100], fontsize=9.5, color=(0.2, 0.2, 0.2), **font_kwargs)
            y += 15

    doc.save(path)
    doc.close()

def _build_csv(path: str, spec: dict):
    df = pd.DataFrame(spec.get("rows", []), columns=spec.get("headers") or None)
    df.to_csv(path, index=False, encoding="utf-8-sig")

async def process_export_tags(message, reply_text: str) -> str:
    match = re.search(r"<EXPORT_FILE>\s*(\{.*?\})\s*</EXPORT_FILE>", reply_text, flags=re.S)
    if not match:
        return reply_text

    clean_text = re.sub(r"<EXPORT_FILE>.*?</EXPORT_FILE>", "", reply_text, flags=re.S).strip()
    try:
        spec = json.loads(match.group(1))
        fmt = spec.get("format", "xlsx").lower().strip(".")
        if fmt not in ("xlsx", "pdf", "docx", "csv"):
            fmt = "xlsx"
        raw_fn = re.sub(r"[^\w\-.À-ỹ]", "_", spec.get("filename", "Miu_Export"))
        ts = now_vn().strftime("%Y%m%d_%H%M%S")
        out_name = f"{raw_fn}_{ts}.{fmt}"
        out_path = os.path.join(EXPORT_DIR, out_name)

        if fmt == "xlsx":
            _build_xlsx(out_path, spec)
        elif fmt == "docx":
            _build_docx(out_path, spec)
        elif fmt == "pdf":
            _build_pdf(out_path, spec)
        elif fmt == "csv":
            _build_csv(out_path, spec)

        if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            with open(out_path, "rb") as f:
                await message.reply_document(
                    document=f,
                    filename=out_name,
                    caption=f"📎 File của Đạika đây ({format_bytes(os.path.getsize(out_path))})"
                )
    except Exception as e:
        logger.error(f"Lỗi xuất file tự động: {repr(e)}")
        clean_text += f"\n\n⚠️ <i>(Em gặp trục trặc nhỏ khi đóng gói file tải về: {repr(e)[:120]})</i>"

    return clean_text
