import os
import logging
import asyncpg

logger = logging.getLogger(__name__)

DB_PASS = os.environ.get("DB_PASS", "")
DB_HOST = os.environ.get("DB_HOST", "miu-postgres")
DB_USER = os.environ.get("DB_USER", "miu_app")
DB_NAME = os.environ.get("DB_NAME", "miu")

async def get_db_conn():
    return await asyncpg.connect(f"postgresql://{DB_USER}:{DB_PASS}@{DB_HOST}:5432/{DB_NAME}")

async def ensure_all_tables():
    conn = await get_db_conn()
    try:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_history (
                id SERIAL PRIMARY KEY,
                chat_id BIGINT NOT NULL,
                role VARCHAR(20) NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_chat_history_chat_id ON chat_history(chat_id, id DESC);

            CREATE TABLE IF NOT EXISTS kb_files (
                id SERIAL PRIMARY KEY,
                file_name TEXT UNIQUE NOT NULL,
                file_path TEXT NOT NULL,
                file_size BIGINT NOT NULL,
                file_type VARCHAR(32),
                char_count INT DEFAULT 0,
                chunk_count INT DEFAULT 0,
                caption TEXT,
                uploaded_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS kb_chunks (
                id SERIAL PRIMARY KEY,
                file_id INT REFERENCES kb_files(id) ON DELETE CASCADE,
                file_name TEXT NOT NULL,
                chunk_index INT NOT NULL,
                content TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_kb_chunks_file_id ON kb_chunks(file_id);

            CREATE TABLE IF NOT EXISTS tasks (
                id SERIAL PRIMARY KEY,
                title TEXT NOT NULL,
                status VARCHAR(32) DEFAULT 'Todo',
                priority VARCHAR(32) DEFAULT 'Medium',
                assignee VARCHAR(100) DEFAULT 'Đạika',
                due_date DATE,
                reminded_on DATE,
                created_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS agent_memory (
                id SERIAL PRIMARY KEY,
                category VARCHAR(64) DEFAULT 'general',
                fact TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS bot_settings (
                chat_id BIGINT PRIMARY KEY,
                mode VARCHAR(32) DEFAULT 'cotnha',
                lark_webhook TEXT,
                daily_digest BOOLEAN DEFAULT TRUE,
                last_digest_date DATE,
                updated_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS scanned_records (
                id SERIAL PRIMARY KEY,
                record_type VARCHAR(32) NOT NULL,
                file_name TEXT,
                raw_text TEXT,
                structured_json TEXT,
                created_at TIMESTAMP DEFAULT NOW()
            );
        """)
    finally:
        await conn.close()

async def save_message(chat_id: int, role: str, content: str):
    try:
        conn = await get_db_conn()
        await conn.execute(
            "INSERT INTO chat_history (chat_id, role, content) VALUES ($1, $2, $3)",
            chat_id, role, content
        )
        await conn.close()
    except Exception as e:
        logger.error(f"Lỗi lưu chat_history: {repr(e)}")

async def get_recent_history(chat_id: int, limit: int = 30) -> list[dict]:
    try:
        conn = await get_db_conn()
        rows = await conn.fetch(
            "SELECT role, content FROM chat_history WHERE chat_id = $1 ORDER BY id DESC LIMIT $2",
            chat_id, limit
        )
        await conn.close()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]
    except Exception as e:
        logger.error(f"Lỗi đọc chat_history: {repr(e)}")
        return []

async def upsert_chat_settings(chat_id: int):
    try:
        conn = await get_db_conn()
        await conn.execute("""
            INSERT INTO bot_settings (chat_id) VALUES ($1)
            ON CONFLICT (chat_id) DO NOTHING
        """, chat_id)
        await conn.close()
    except Exception as e:
        logger.error(f"Lỗi upsert_chat_settings: {repr(e)}")
