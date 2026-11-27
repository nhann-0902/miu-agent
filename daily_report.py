import os, asyncio, asyncpg, datetime
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
import httpx

DB_PASS = os.environ.get("DB_PASS")
BOT_TOKEN = open("/run/secrets/telegram_token").read().strip()
CHAT_ID = open("/run/secrets/telegram_chat_id").read().strip()
API_URL = "http://miu-telegram-api:8081/bot"

async def create_report_pdf(tasks, title, filename):
    c = canvas.Canvas(filename, pagesize=A4)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(50, 800, title)
    c.setFont("Helvetica", 12)
    y = 760
    for t in tasks:
        status = "[x]" if t['status'] == 'Done' else "[ ]"
        prio = f"({t['priority']})"
        text = f"{status} {prio} {t['title']} - Hạn: {t['due_date']}"
        c.drawString(50, y, text)
        y -= 25
        if y < 50:
            c.showPage()
            y = 800
    c.save()

async def main():
    conn = await asyncpg.connect(f"postgresql://{os.environ.get('DB_USER', 'miu_app')}:{DB_PASS}@{os.environ.get('DB_HOST', 'miu-postgres')}:5432/miu")
    today = datetime.date.today()
    
    # Lấy tasks
    tasks = await conn.fetch("SELECT * FROM tasks ORDER BY status ASC, priority DESC")
    tasks = [dict(t) for t in tasks]
    await conn.close()
    
    now = datetime.datetime.now()
    hour = now.hour
    
    if hour < 12:
        title = f"BÁO CÁO CÔNG VIỆC SÁNG NGÀY {today}"
    elif hour < 20:
        title = f"BÁO CÁO TIẾN ĐỘ CHIỀU NGÀY {today}"
    else:
        title = f"BÁO CÁO TIẾN ĐỘ TỐI NGÀY {today}"

    filename = f"/tmp/report_{hour}.pdf"
    await create_report_pdf(tasks, title, filename)

    # Gửi qua Telegram
    async with httpx.AsyncClient() as client:
        with open(filename, "rb") as f:
            files = {"document": (filename, f, "application/pdf")}
            data = {"chat_id": CHAT_ID, "caption": title}
            await client.post(f"{API_URL}{BOT_TOKEN}/sendDocument", data=data, files=files)

if __name__ == "__main__":
    asyncio.run(main())
