import os
import re
import html
import asyncio
import logging
import datetime
import unicodedata
import httpx
from telegram.constants import ChatAction, ParseMode

logger = logging.getLogger(__name__)

VN_TZ = datetime.timezone(datetime.timedelta(hours=7))

FREELLM_URL = os.environ.get("FREELLM_URL", "http://miu-freellmapi:3001/v1/chat/completions")
FREELLM_KEY = os.environ.get("FREELLMAPI_API_KEY", "freellmapi-local")
FREELLM_MODEL = os.environ.get("FREELLMAPI_TEXT_MODEL", "auto")

LITELLM_URL = os.environ.get("LITELLM_URL", "http://miu-litellm:4000/v1/chat/completions")
MASTER_KEY = os.environ.get("MASTER_KEY", "")

def now_vn() -> datetime.datetime:
    return datetime.datetime.now(VN_TZ)

def format_bytes(size: int) -> str:
    val = float(size)
    for unit in ["B", "KB", "MB", "GB"]:
        if val < 1024.0:
            return f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{val:.2f} TB"

def strip_accents(s: str) -> str:
    s = s.replace("đ", "d").replace("Đ", "D")
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")

def md_to_telegram_html(text: str) -> str:
    cleaned_lines = []
    for line in text.splitlines():
        if re.match(r"^\s*\|?[\s:-]+\|[\s|:-]*$", line):
            continue
        if line.strip().startswith("|") and line.strip().endswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|") if c.strip()]
            if cells:
                cleaned_lines.append("• " + " — ".join(cells))
            continue
        cleaned_lines.append(line)

    escaped = html.escape("\n".join(cleaned_lines))
    escaped = re.sub(r"```(?:\w+)?\n?(.*?)```", lambda m: f"<pre>{m.group(1).strip()}</pre>", escaped, flags=re.S)
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"<b>\1</b>", escaped)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped, flags=re.S)
    escaped = re.sub(r"(?<!\w)\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"<i>\1</i>", escaped)
    escaped = re.sub(r"(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)", r"<i>\1</i>", escaped)
    return escaped

async def keep_typing(bot, chat_id: int, stop_event: asyncio.Event):
    while not stop_event.is_set():
        try:
            await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=4.0)
        except asyncio.TimeoutError:
            continue

async def send_formatted_reply(message, text: str):
    if not text or not text.strip():
        return
    for i in range(0, len(text), 3800):
        chunk = text[i:i+3800]
        try:
            await message.reply_text(md_to_telegram_html(chunk), parse_mode=ParseMode.HTML)
        except Exception as e:
            logger.warning(f"Lỗi parse HTML ({e}), gửi fallback plain text.")
            await message.reply_text(chunk)

async def call_llm(messages: list, max_tokens: int = 3000, temperature: float = 0.5) -> str:
    try:
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {FREELLM_KEY}"}
        payload = {
            "model": FREELLM_MODEL,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            res = await client.post(FREELLM_URL, headers=headers, json=payload)
            res.raise_for_status()
            return res.json()["choices"][0]["message"]["content"]
    except Exception as e:
        logger.warning(f"FreeLLMAPI lỗi ({repr(e)}), chuyển sang LiteLLM dự phòng...")

    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {MASTER_KEY}"}
    payload = {
        "model": "deepseek-flash",
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature
    }
    async with httpx.AsyncClient(timeout=70.0) as client:
        res = await client.post(LITELLM_URL, headers=headers, json=payload)
        res.raise_for_status()
        return res.json()["choices"][0]["message"]["content"]
