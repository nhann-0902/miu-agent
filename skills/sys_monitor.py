import os
import time
import shutil
import logging
import httpx
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes
from core.db import get_db_conn
from core.utils import format_bytes, FREELLM_URL, LITELLM_URL
from skills.knowledge_base import get_dir_used_bytes, KB_SHORT_DIR, KB_LONG_DIR

logger = logging.getLogger(__name__)

def get_system_metrics() -> dict:
    load1, load5, load15 = os.getloadavg()
    cpu_count = os.cpu_count() or 1
    mem_total, mem_avail = 0, 0
    try:
        with open("/proc/meminfo", "r") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    mem_total = int(line.split()[1]) * 1024
                elif line.startswith("MemAvailable:"):
                    mem_avail = int(line.split()[1]) * 1024
    except Exception:
        pass
    mem_used = max(mem_total - mem_avail, 0)
    mem_pct = (mem_used / mem_total * 100) if mem_total else 0

    disk = shutil.disk_usage("/")
    disk_pct = disk.used / disk.total * 100
    kb_short = get_dir_used_bytes(KB_SHORT_DIR)
    kb_long = get_dir_used_bytes(KB_LONG_DIR)

    return {
        "load": f"{load1:.2f} / {load5:.2f} ({cpu_count} vCPU)",
        "ram": f"{format_bytes(mem_used)} / {format_bytes(mem_total)} ({mem_pct:.1f}%)",
        "disk": f"{format_bytes(disk.used)} / {format_bytes(disk.total)} ({disk_pct:.1f}%)",
        "kb": f"Ngắn hạn: {format_bytes(kb_short)}/5GB | Dài hạn: {format_bytes(kb_long)}/15GB",
    }

async def check_docker_containers() -> list[str]:
    sock = "/var/run/docker.sock"
    if not os.path.exists(sock):
        return ["• Docker Socket chưa gắn"]
    try:
        transport = httpx.AsyncHTTPTransport(uds=sock)
        async with httpx.AsyncClient(transport=transport, base_url="http://docker", timeout=5.0) as client:
            r = await client.get("/containers/json?all=1")
            r.raise_for_status()
            items = []
            for c in r.json():
                name = (c.get("Names") or ["/unknown"])[0].lstrip("/")
                if "miu" in name:
                    state = c.get("State", "unknown")
                    icon = "🟢" if state == "running" else "🔴"
                    items.append(f"• {icon} <b>{name}</b>: {state} ({c.get('Status', '')})")
            return items or ["• Không thấy container miu-*"]
    except Exception as e:
        return [f"• Lỗi đọc Docker: {e}"]

async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = get_system_metrics()
    t0 = time.monotonic()
    try:
        conn = await get_db_conn()
        await conn.fetchval("SELECT 1")
        await conn.close()
        pg_status = f"🟢 OK ({(time.monotonic() - t0)*1000:.0f} ms)"
    except Exception as e:
        pg_status = f"🔴 Lỗi ({e})"

    containers = await check_docker_containers()
    msg = (
        f"🖥️ <b>SỨC KHỎE HỆ THỐNG MIU-SERVER</b>\n\n"
        f"• <b>CPU Load:</b> {m['load']}\n"
        f"• <b>RAM:</b> {m['ram']}\n"
        f"• <b>Ổ cứng Server:</b> {m['disk']}\n"
        f"• <b>Kho tri thức 10GB:</b> {m['kb']}\n"
        f"• <b>PostgreSQL:</b> {pg_status}\n\n"
        f"🐳 <b>Trạng thái Docker Containers:</b>\n" + "\n".join(containers)
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.HTML)
