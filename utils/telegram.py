import httpx
from config import CHAT_ID, TELEGRAM_TOKEN, logger


async def send_telegram(client: httpx.AsyncClient, text: str):
    if not TELEGRAM_TOKEN or not CHAT_ID:
        logger.warning("[텔레그램 미설정] TELEBOT_TKN 또는 TELEBOT_CID 없음")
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