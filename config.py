import logging
import os
from dataclasses import dataclass
from typing import List, Optional

from dotenv import load_dotenv

load_dotenv()

_logger = logging.getLogger(__name__)


def _env_int(key: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(key, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        _logger.warning(f"Geçersiz {key}='{raw}', varsayılan {default} kullanılıyor.")
        return default


def _env_float(key: str, default: float, minimum: float = 1.0) -> float:
    raw = os.getenv(key, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        _logger.warning(f"Geçersiz {key}='{raw}', varsayılan {default} kullanılıyor.")
        return default


@dataclass(frozen=True)
class Settings:
    # Telegram Bot Token (BotFather'dan temin edilir)
    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

    # Bildirim gönderilecek ve komut yetkisi olan Telegram Chat/Grup ID'leri (virgülle birden fazla girilebilir)
    NOTIFICATION_CHAT_ID: Optional[str] = (
        os.getenv("NOTIFICATION_CHAT_ID", "").strip() or None
    )

    # Ek yetkili Telegram kullanıcı ID'leri (opsiyonel, virgülle ayrılmış)
    ALLOWED_USER_IDS: Optional[str] = (
        os.getenv("ALLOWED_USER_IDS", "").strip() or None
    )

    # Arka planda gerçek kontrol periyodu (Saniye cinsinden, minimum 15 sn, varsayılan: 60 sn)
    CHECK_INTERVAL_SECONDS: int = _env_int("CHECK_INTERVAL_SECONDS", 60, minimum=15)

    # "Site Temiz / Sorunsuz" periyodik durum raporu aralığı (Dakika cinsinden, varsayılan: 30 dk)
    HEARTBEAT_INTERVAL_MINUTES: int = _env_int("HEARTBEAT_INTERVAL_MINUTES", 30, minimum=1)

    # Birincil Sorgu Kaynağı: tib.zone (VPN / Yurtdışı bulut sunucularından TR DNS/TİB kontrolü)
    USE_TIB_ZONE: bool = os.getenv("USE_TIB_ZONE", "true").strip().lower() in ("1", "true", "yes")
    TIB_ZONE_API_URL: str = os.getenv("TIB_ZONE_API_URL", "https://tib.zone/api.php").strip()

    # Türkiye dışındaki sunucularda direkt BTK fallback için opsiyonel Türkiye Proxy
    BTK_PROXY: Optional[str] = (
        os.getenv("BTK_PROXY", "").strip() or None
    )

    # Captcha fallback maksimum deneme sayısı ve istek zaman aşımı
    MAX_RETRIES: int = _env_int("MAX_RETRIES", 4, minimum=1)
    REQUEST_TIMEOUT: float = _env_float("REQUEST_TIMEOUT", 35.0, minimum=5.0)

    # BTK Sorgu Adresleri (opsiyonel fallback)
    BTK_BASE_URL: str = os.getenv(
        "BTK_BASE_URL", "https://internet.btk.gov.tr/sitesorgu/"
    ).strip()
    BTK_FALLBACK_URL: str = os.getenv(
        "BTK_FALLBACK_URL", "https://internet2.btk.gov.tr/sitesorgu/"
    ).strip()

    # Slack Gelen Bildirim Webhook URL'si (yalnızca tek yönlü bildirim gönderimi)
    SLACK_WEBHOOK_URL: Optional[str] = (
        os.getenv("SLACK_WEBHOOK_URL", "").strip() or None
    )

    # Loglama seviyesi
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO").strip()

    def get_notification_chat_ids(self) -> List[str]:
        """Virgülle ayrılmış bir veya birden fazla Telegram Chat/Grup ID'si döndürür."""
        if not self.NOTIFICATION_CHAT_ID:
            return []
        return [c.strip() for c in self.NOTIFICATION_CHAT_ID.split(",") if c.strip()]

    def get_allowed_user_ids(self) -> List[str]:
        """Ek yetkili Telegram kullanıcı ID listesini döndürür."""
        if not self.ALLOWED_USER_IDS:
            return []
        return [u.strip() for u in self.ALLOWED_USER_IDS.split(",") if u.strip()]


settings = Settings()
