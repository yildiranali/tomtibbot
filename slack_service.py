import asyncio
import logging

import httpx

from config import settings

logger = logging.getLogger(__name__)


async def send_slack_message(text: str, retries: int = 2) -> bool:
    """
    Slack Incoming Webhook adresine tek yönlü bildirim gönderir.
    Geçici ağ hatalarında kısa bekleme ile tekrar dener.
    """
    webhook_url = settings.SLACK_WEBHOOK_URL
    if not webhook_url:
        return False

    payload = {
        "text": text,
        "mrkdwn": True,
    }

    async with httpx.AsyncClient(timeout=10.0) as client:
        for attempt in range(1, retries + 1):
            try:
                resp = await client.post(webhook_url, json=payload)
                if resp.status_code in (200, 201, 204):
                    return True
                logger.warning(
                    f"Slack bildirim hatası (Deneme {attempt}/{retries}, HTTP {resp.status_code}): {resp.text[:200]}"
                )
            except Exception as e:
                logger.warning(f"Slack gönderim hatası (Deneme {attempt}/{retries}): {e}")

            if attempt < retries:
                await asyncio.sleep(1.5)

    return False
