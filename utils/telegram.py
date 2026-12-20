import httpx
from config import (
    CHAT_ID, TELEGRAM_TOKEN, logger,
    TELEGRAM_NOTIFY_FILL, TELEGRAM_NOTIFY_ORDER,
)
from typing import Literal
NotifyCategory = Literal["order", "fill", "system"]

def is_telegram_enabled(category: NotifyCategory = "system") -> bool:
    if category == "order":
        return TELEGRAM_NOTIFY_ORDER
    if category == "fill":
        return TELEGRAM_NOTIFY_FILL
    return True

async def send_telegram( client: httpx.AsyncClient, text: str, 
    category: NotifyCategory = "system",
):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        logger.warning("[텔레그램 미설정] TELEBOT_TKN 또는 TELEBOT_CID 없음")
        return
    if not is_telegram_enabled(category):
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    try:
        resp = await client.post(
            url,
            json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"},
            timeout=5.0,
        )
        resp.raise_for_status()
    except Exception as e:
        logger.error(f"[텔레그램 발송 실패] {e}")