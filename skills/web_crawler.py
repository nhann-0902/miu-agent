import os
import re
import html
import asyncio
import logging
import urllib.parse
import httpx
from bs4 import BeautifulSoup
from duckduckgo_search import DDGS
from telegram import Update
from telegram.ext import ContextTypes
from core.utils import keep_typing, call_llm, send_formatted_reply

logger = logging.getLogger(__name__)

LIGHTPANDA_WS_URL = os.environ.get("LIGHTPANDA_WS_URL", "").strip()

def _ddg_search_sync(query: str, max_results: int = 5):
    try:
        with DDGS() as ddgs:
            return list(ddgs.text(query, max_results=max_results))
    except Exception as e:
        logger.warning(f"DDGS API lỗi: {e}")
        return []

async def web_search_multi(query: str) -> str:
    clean_q = re.sub(r"(?i)^(miu ơi[,\s]*|tra cứu giúp anh|tìm kiếm giúp anh|tìm giúp anh|xem giúp anh)\s*", "", query).strip()
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"}

    ddg_res = await asyncio.to_thread(_ddg_search_sync, clean_q, 5)
    if ddg_res:
        return "\n".join(f"{i}. {r.get('title','')} ({r.get('href','')})\n   {r.get('body','')}" for i, r in enumerate(ddg_res, 1))

    try:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            r = await client.post("https://html.duckduckgo.com/html/", data={"q": clean_q}, headers=headers)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, "html.parser")
                items = soup.select(".result__body")[:5]
                if items:
                    lines = []
                    for i, it in enumerate(items, 1):
                        t = it.select_one(".result__a")
                        s = it.select_one(".result__snippet")
                        lines.append(f"{i}. {t.get_text(' ', strip=True) if t else ''} ({t.get('href', '') if t else ''})\n   {s.get_text(' ', strip=True) if s else ''}")
                    return "\n".join(lines)
    except Exception as e:
        logger.warning(f"DDG HTML lỗi: {e}")

    try:
        encoded_q = urllib.parse.quote(clean_q)
        rss_url = f"https://news.google.com/rss/search?q={encoded_q}&hl=vi&gl=VN&ceid=VN:vi"
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            r = await client.get(rss_url, headers=headers)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, "html.parser")
                items = soup.find_all("item")[:6]
                if items:
                    return "\n".join(f"{i}. {it.title.get_text(strip=True) if it.title else ''} (Ngày: {it.pubdate.get_text(strip=True) if it.pubdate else ''})" for i, it in enumerate(items, 1))
    except Exception as e:
        logger.warning(f"Google News RSS lỗi: {e}")

    return ""

async def fetch_url_text(url: str) -> str:
    # Nếu có cấu hình LIGHTPANDA_WS_URL -> ưu tiên gọi qua Lightpanda HTTP/CDP bridge nếu có, fallback httpx
    try:
        headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"}
        async with httpx.AsyncClient(timeout=18.0, follow_redirects=True) as client:
            r = await client.get(url, headers=headers)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
            for tag in soup(["script", "style", "noscript", "header", "footer", "nav"]):
                tag.decompose()
            title = soup.title.get_text(strip=True) if soup.title else ""
            text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
            return f"Tiêu đề: {title}\nNội dung: {text[:5500]}"
    except Exception as e:
        return f"(Không đọc được URL {url}: {e})"

async def gather_web_context(user_text: str) -> str:
    contexts = []
    urls = re.findall(r"https?://[^\s]+", user_text)
    for u in urls[:2]:
        page_text = await fetch_url_text(u)
        contexts.append(f"[Nội dung trích xuất từ {u}]:\n{page_text}")

    search_triggers = r"(?i)(tìm kiếm|tra cứu|search|google|tin tức|mới nhất|hôm nay|giá vàng|giá xăng|tỷ giá|lãi suất|thời tiết|kết quả|cập nhật|xem giúp|lên mạng|tra giúp|tìm giúp|crawl)"
    if re.search(search_triggers, user_text) and not urls:
        search_text = await web_search_multi(user_text)
        if search_text:
            contexts.append("[Kết quả tìm kiếm web thời gian thực]:\n" + search_text)

    return "\n\n".join(contexts)

async def crawl_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    url = " ".join(context.args).strip()
    if not url.startswith("http"):
        await update.message.reply_text("Đạika gửi kèm URL chuẩn nhé, ví dụ: <code>/crawl https://mmenu.vn</code>", parse_mode="HTML")
        return
    chat_id = update.effective_chat.id
    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(context.bot, chat_id, stop_typing))
    try:
        raw = await fetch_url_text(url)
        summary = await call_llm([
            {"role": "system", "content": "Bạn là Miu, xưng em gọi Đạika. Tóm tắt sắc bén nội dung trang web được cung cấp thành gạch đầu dòng in đậm, không dùng bảng |---|."},
            {"role": "user", "content": f"Tóm tắt nội dung trang {url}:\n\n{raw}"}
        ])
        await send_formatted_reply(update.message, summary)
    finally:
        stop_typing.set()
        await typing_task
