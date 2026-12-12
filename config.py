import os
from dataclasses import dataclass
from typing import Optional
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    # Telegram Bot Token (BotFather'dan temin edilir)
    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

    # Otomatik kararlar ve geçiş bildirimlerinin gönderileceği Telegram Chat ID veya Kanal ID
    NOTIFICATION_CHAT_ID: Optional[str] = (
        os.getenv("NOTIFICATION_CHAT_ID", "").strip() or None
    )

    # Arka planda gerçek kontrol periyodu (Saniye cinsinden, varsayılan: 60 saniye / 1 dakika)
    CHECK_INTERVAL_SECONDS: int = int(os.getenv("CHECK_INTERVAL_SECONDS", "60"))

    # "Site Temiz / Sorunsuz" periyodik durum raporu aralığı (Dakika cinsinden, varsayılan: 30 dakika)
    HEARTBEAT_INTERVAL_MINUTES: int = int(os.getenv("HEARTBEAT_INTERVAL_MINUTES", "30"))

    # Türkiye dışındaki sunucularda BTK bağlantısı engellenebildiği için
    # opsiyonel Türkiye HTTP/SOCKS5 proxy adresi
    BTK_PROXY: Optional[str] = (
        os.getenv("BTK_PROXY", "").strip() or None
    )

    # Birincil Sorgu Kaynağı: tib.zone (VPN / Yurtdışı bulut sunucularından TR DNS/TİB kontrolü)
    USE_TIB_ZONE: bool = os.getenv("USE_TIB_ZONE", "true").lower() in ("1", "true", "yes")
    TIB_ZONE_API_URL: str = os.getenv("TIB_ZONE_API_URL", "https://tib.zone/api.php")

    # Güvenlik kodu (Captcha) yanlış çözülürse maksimum deneme sayısı
    MAX_RETRIES: int = int(os.getenv("MAX_RETRIES", "4"))

    # İstek zaman aşımı süresi (saniye) - tib.zone DNS kontrolü bazen 15-25 sn sürebilir
    REQUEST_TIMEOUT: float = float(os.getenv("REQUEST_TIMEOUT", "35.0"))

    # BTK Sorgu Adresleri
    BTK_BASE_URL: str = os.getenv(
        "BTK_BASE_URL", "https://internet.btk.gov.tr/sitesorgu/"
    )
    BTK_FALLBACK_URL: str = os.getenv(
        "BTK_FALLBACK_URL", "https://internet2.btk.gov.tr/sitesorgu/"
    )

    # Loglama seviyesi
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")


settings = Settings()
