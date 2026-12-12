import asyncio
import logging
import re
import time
from typing import List, Optional

import httpx

logger = logging.getLogger(__name__)

# Öncelik sırasıyla ücretsiz Türkiye proxy kaynakları (TR listesi daima önce denenir)
PROXY_SOURCES = [
    "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=10000&country=TR&ssl=all&anonymity=all",
    "https://raw.githubusercontent.com/TheSpeedX/SOCKS-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
]


class FreeProxyRotator:
    """
    Ücretsiz Türkiye proxy'lerini otomatik çeken, test eden ve sırayla rotasyona sokan yönetici.
    Tamamen 0 TL maliyetle çalışır (yalnızca direkt BTK fallback gerektiğinde devreye girer).
    """

    def __init__(self):
        self.working_proxies: List[str] = []
        self.last_fetch_time: float = 0.0
        self.current_index: int = 0
        self._lock: Optional[asyncio.Lock] = None

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def get_working_proxy(self) -> Optional[str]:
        """Çalışan bir proxy döndürür. Havuz boşsa veya eskiyse yeniler."""
        async with self._get_lock():
            if not self.working_proxies or (time.time() - self.last_fetch_time > 1800):
                await self.refresh_pool()

            if not self.working_proxies:
                return None

            proxy = self.working_proxies[self.current_index % len(self.working_proxies)]
            return f"http://{proxy}"

    def mark_proxy_failed(self, proxy_url: str) -> None:
        """Hata veren proxy'yi havuzdan çıkarır ve sıradakine geçer."""
        clean = proxy_url.replace("http://", "").replace("https://", "")
        if clean in self.working_proxies:
            self.working_proxies.remove(clean)
            logger.info(
                f"Hata veren proxy havuzdan silindi: {clean} (Kalan: {len(self.working_proxies)})"
            )
        self.current_index += 1

    async def refresh_pool(self) -> None:
        """İnternetten canlı Türkiye proxy'lerini sırayla çeker ve hızlıca test eder."""
        logger.info("Ücretsiz Türkiye proxy listeleri taranıyor...")
        ordered_candidates: List[str] = []
        seen = set()

        async with httpx.AsyncClient(timeout=6.0, follow_redirects=True) as client:
            for url in PROXY_SOURCES:
                try:
                    resp = await client.get(url)
                    if resp.status_code == 200:
                        for line in resp.text.splitlines():
                            line = line.strip()
                            if line not in seen and re.match(
                                r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}:\d+$", line
                            ):
                                seen.add(line)
                                ordered_candidates.append(line)
                    # İlk TR kaynağından yeterli aday geldiyse global listelere geçme
                    if len(ordered_candidates) >= 25:
                        break
                except Exception as e:
                    logger.debug(f"{url} proxy listesi çekilemedi: {e}")

        logger.info(f"Toplam {len(ordered_candidates)} aday proxy bulundu. Çalışanlar test ediliyor...")
        if not ordered_candidates:
            return

        candidates_to_test = ordered_candidates[:25]
        results = await asyncio.gather(*(self._test_proxy(p) for p in candidates_to_test))

        working = [p for p in results if p is not None]
        if working:
            self.working_proxies = working
            self.last_fetch_time = time.time()
            self.current_index = 0
            logger.info(f"✅ {len(working)} adet çalışan ücretsiz proxy havuza eklendi!")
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


proxy_rotator = FreeProxyRotator()
