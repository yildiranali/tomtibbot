import asyncio
import logging
import re
import time
from typing import List, Optional
import httpx

logger = logging.getLogger(__name__)

# Ücretsiz Türkiye proxy listesi kaynakları
PROXY_SOURCES = [
    "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=10000&country=TR&ssl=all&anonymity=all",
    "https://raw.githubusercontent.com/TheSpeedX/SOCKS-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
]


class FreeProxyRotator:
    """
    Ücretsiz Türkiye proxy'lerini otomatik çeken, test eden ve sırayla rotasyona sokan yönetici.
    Tamamen 0 TL maliyetle çalışır.
    """

    def __init__(self):
        self.working_proxies: List[str] = []
        self.last_fetch_time: float = 0
        self.current_index: int = 0
        self._lock = asyncio.Lock()

    async def get_working_proxy(self) -> Optional[str]:
        """Çalışan bir proxy döndürür. Havuz boşsa veya eskiyse yeniler."""
        async with self._lock:
            # Havuz boşsa veya son çekimden 30 dakika geçtiyse yenile
            if not self.working_proxies or (time.time() - self.last_fetch_time > 1800):
                await self.refresh_pool()

            if not self.working_proxies:
                return None

            proxy = self.working_proxies[self.current_index % len(self.working_proxies)]
            return f"http://{proxy}"

    def mark_proxy_failed(self, proxy_url: str):
        """Hata veren proxy'yi havuzdan çıkarır veya sıradakine geçer."""
        clean = proxy_url.replace("http://", "").replace("https://", "")
        if clean in self.working_proxies:
            self.working_proxies.remove(clean)
            logger.info(f"Hata veren proxy havuzdan silindi: {clean} (Kalan: {len(self.working_proxies)})")
        self.current_index += 1

    async def refresh_pool(self):
        """İnternetten canlı Türkiye proxy'lerini çeker ve hızlıca test eder."""
        logger.info("Ücretsiz Türkiye proxy listeleri taranıyor...")
        raw_candidates = set()

        async with httpx.AsyncClient(timeout=6.0, follow_redirects=True) as client:
            for url in PROXY_SOURCES:
                try:
                    resp = await client.get(url)
                    if resp.status_code == 200:
                        lines = resp.text.splitlines()
                        for line in lines:
                            line = line.strip()
                            if re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+$", line):
                                raw_candidates.add(line)
                except Exception as e:
                    logger.debug(f"{url} proxy listesi çekilemedi: {e}")

        logger.info(f"Toplam {len(raw_candidates)} aday proxy bulundu. Çalışanlar test ediliyor...")
        if not raw_candidates:
            return

        # İlk 25 adayı hızlıca test et
        candidates_to_test = list(raw_candidates)[:25]
        tasks = [self._test_proxy(p) for p in candidates_to_test]
        results = await asyncio.gather(*tasks)

        working = [p for p in results if p is not None]
        if working:
            self.working_proxies = working
            self.last_fetch_time = time.time()
            self.current_index = 0
            logger.info(f"✅ {len(working)} adet çalışan ücretsiz Türkiye proxy'si havuza eklendi!")
        else:
            logger.warning("Hızlı testte aktif ücretsiz proxy bulunamadı.")

    async def _test_proxy(self, proxy: str) -> Optional[str]:
        """Proxy'nin yaşayıp yaşamadığını 4 saniyede test eder."""
        try:
            async with httpx.AsyncClient(
                proxy=f"http://{proxy}",
                timeout=4.0,
                verify=False,
            ) as client:
                resp = await client.get("http://api.ipify.org")
                if resp.status_code == 200:
                    return proxy
        except Exception:
            pass
        return None


# Global tekil örnek
proxy_rotator = FreeProxyRotator()
