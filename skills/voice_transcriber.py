import os
import shutil
import asyncio
import logging
from pydub import AudioSegment
import speech_recognition as sr
from core.utils import now_vn

logger = logging.getLogger(__name__)

VOICE_TMP_DIR = "/tmp/miu_voice"
os.makedirs(VOICE_TMP_DIR, exist_ok=True)

def _transcribe_sync(src_path: str) -> str:
    wav_path = src_path + ".wav"
    try:
        audio = AudioSegment.from_file(src_path)
        audio.export(wav_path, format="wav")
        recognizer = sr.Recognizer()
        with sr.AudioFile(wav_path) as source:
            audio_data = recognizer.record(source)
        return recognizer.recognize_google(audio_data, language="vi-VN")
    finally:
        for p in (src_path, wav_path):
            if os.path.exists(p):
                os.remove(p)

async def transcribe_telegram_audio(bot, file_id: str) -> str:
    tg_file = await bot.get_file(file_id)
    ts = now_vn().strftime("%Y%m%d_%H%M%S_%f")
    local_src = os.path.join(VOICE_TMP_DIR, f"voice_{ts}.ogg")
    if tg_file.file_path and os.path.exists(tg_file.file_path):
        shutil.copy2(tg_file.file_path, local_src)
    else:
        await tg_file.download_to_drive(custom_path=local_src)
    return await asyncio.to_thread(_transcribe_sync, local_src)
