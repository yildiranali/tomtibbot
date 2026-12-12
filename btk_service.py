import asyncio
import logging
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import List, Optional

TR_TZ = timezone(timedelta(hours=3))

import httpx
from bs4 import BeautifulSoup

from config import settings
from proxy_rotator import proxy_rotator

logger = logging.getLogger(__name__)

# OCR motorunu lazy-load (ihtiyaç halinde tek seferlik başlatma)
_ocr_instance = None


def get_ocr():
    global _ocr_instance
    if _ocr_instance is None:
        try:
            import ddddocr

            _ocr_instance = ddddocr.DdddOcr(show_ad=False)
            logger.info("ddddocr motoru başarıyla yüklendi.")
        except Exception as e:
            logger.debug(f"Opsiyonel ddddocr yüklü değil ({e}); TİB.ZONE modu kullanılıyor.")
            _ocr_instance = False
    return _ocr_instance


@dataclass
class BTKQueryResult:
    domain: str
    is_blocked: bool
    has_decision: bool
    decisions: List[str] = field(default_factory=list)
    raw_message: str = ""
    query_time: datetime = field(default_factory=lambda: datetime.now(TR_TZ))
    attempts: int = 1
    error: Optional[str] = None


class BTKService:
    """
    BTK Site Bilgileri Sorgulama Servisi
    (internet.btk.gov.tr / internet2.btk.gov.tr)
    """

    DEFAULT_HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": (
            "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "image/avif,image/webp,image/apng,*/*;q=0.8"
        ),
        "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }

    @staticmethod
    def clean_domain(raw_input: str) -> str:
        """
        Kullanıcıdan gelen URL veya alan adı girdisini temizler.
        Örnek: 'https://www.eksisozluk.com/entry/123' -> 'eksisozluk.com'
        """
        raw = raw_input.strip().lower()
        if not raw:
            return ""
        if not raw.startswith(("http://", "https://")):
            raw = "http://" + raw

        try:
            parsed = urllib.parse.urlparse(raw)
            host = parsed.netloc or parsed.path
            # Olası user:pass@ kısmını temizle
            if "@" in host:
                host = host.rsplit("@", 1)[-1]
            # Port varsa ayıkla
            host = host.split(":")[0]
            # 'www.' önekini kaldır
            if host.startswith("www."):
                host = host[4:]
            # Sondaki olası slash ve noktaları temizle
            host = host.strip("/.")
            return host
        except Exception:
            return raw_input.strip().lower().strip("/.")

    @staticmethod
    def is_valid_domain(domain: str) -> bool:
        """RFC uyumlu alan adı format doğrulaması (geçerli TLD dahil)."""
        if not domain or len(domain) > 253 or "." not in domain:
            return False
        pattern = (
            r"^(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+"
            r"(?:[a-zA-Z]{2,63}|xn--[a-zA-Z0-9-]{2,59})$"
        )
        return bool(re.match(pattern, domain))

    def _solve_captcha(self, image_bytes: bytes) -> str:
        """Görseldeki güvenlik kodunu OCR ile çözer (Securimage boşluklarını kırpar)."""
        ocr = get_ocr()
        if ocr:
            try:
                import io
                from PIL import Image

                img = Image.open(io.BytesIO(image_bytes)).convert("L")
                # Koyu renkli karakterlerin bounding box'ını bul
                bbox = img.point(lambda p: 255 if p < 180 else 0).getbbox()
                if bbox and (bbox[2] - bbox[0] > 35):
                    m = 4
                    box = (
                        max(0, bbox[0] - m),
                        max(0, bbox[1] - m),
                        min(img.width, bbox[2] + m),
                        min(img.height, bbox[3] + m),
                    )
                    cropped = img.crop(box)
                    buf = io.BytesIO()
                    cropped.save(buf, format="PNG")
                    res = ocr.classification(buf.getvalue())
                else:
                    res = ocr.classification(image_bytes)

                cleaned = re.sub(r"[^a-zA-Z0-9]", "", res).strip()
                return cleaned
            except Exception as e:
                logger.error(f"ddddocr çözümleme hatası: {e}")

        # Fallback: pytesseract
        try:
            import io
            from PIL import Image
            import pytesseract

            img = Image.open(io.BytesIO(image_bytes)).convert("L")
            res = pytesseract.image_to_string(
                img, config="--psm 8 -c tessedit_char_whitelist=0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
            )
            return re.sub(r"[^a-zA-Z0-9]", "", res).strip()
        except Exception as e:
            logger.error(f"pytesseract fallback hatası: {e}")

        return ""

    async def _query_via_tib_zone(self, domain: str) -> Optional[BTKQueryResult]:
        """
        tib.zone API üzerinden gerçek zamanlı Türk ISP / DNS erişim engeli sorgusu yapar.
        VPN / Yurtdışı bulut sunucularından (Render vb.) proxy veya Captcha olmadan çalışır.
        """
        headers = {
            **self.DEFAULT_HEADERS,
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": "https://tib.zone",
            "Referer": "https://tib.zone/",
        }
        timeout = max(settings.REQUEST_TIMEOUT, 35.0)
        last_err: Optional[str] = None

        async with httpx.AsyncClient(headers=headers, timeout=timeout, follow_redirects=True) as client:
            for attempt in range(1, 3):
                try:
                    logger.info(f"[{domain}] TİB.ZONE sorgusu (Deneme {attempt}/2)...")
                    resp = await client.post(
                        settings.TIB_ZONE_API_URL,
                        json={"domain": domain},
                    )
                    if resp.status_code != 200:
                        last_err = f"TİB.ZONE HTTP {resp.status_code}"
                        logger.warning(f"[{domain}] {last_err}")
                        await asyncio.sleep(1.5)
                        continue

                    try:
                        data = resp.json()
                    except ValueError:
                        last_err = "TİB.ZONE geçersiz JSON yanıtı döndürdü"
                        logger.warning(f"[{domain}] {last_err}")
                        await asyncio.sleep(1.5)
                        continue

                    blocked = data.get("blocked") if isinstance(data, dict) else None

                    if blocked is False:
                        return BTKQueryResult(
                            domain=domain,
                            is_blocked=False,
                            has_decision=False,
                            decisions=[],
                            raw_message="TİB.ZONE (Türk ISP / DNS) kontrolünde erişim engeli tespit edilmedi.",
                            attempts=attempt,
                        )

                    if blocked is True:
                        # Yanlış pozitif (false positive) riskini sıfırlamak için 2 sn sonra zorunlu teyit sorgusu
                        logger.info(f"[{domain}] TİB.ZONE engelli döndü, teyit ediliyor...")
                        await asyncio.sleep(2.0)
                        confirm_resp = await client.post(
                            settings.TIB_ZONE_API_URL,
                            json={"domain": domain},
                        )
                        if confirm_resp.status_code != 200:
                            last_err = f"TİB.ZONE teyit sorgusu başarısız (HTTP {confirm_resp.status_code})"
                            logger.warning(f"[{domain}] {last_err}")
                            await asyncio.sleep(1.5)
                            continue

                        try:
                            confirm_data = confirm_resp.json()
                        except ValueError:
                            last_err = "TİB.ZONE teyit yanıtı geçersiz JSON"
                            logger.warning(f"[{domain}] {last_err}")
                            await asyncio.sleep(1.5)
                            continue

                        confirm_blocked = confirm_data.get("blocked") if isinstance(confirm_data, dict) else None
                        if confirm_blocked is False:
                            logger.info(f"[{domain}] Teyit sorgusu TEMİZ döndü, geçici hata atlandı.")
                            return BTKQueryResult(
                                domain=domain,
                                is_blocked=False,
                                has_decision=False,
                                decisions=[],
                                raw_message="TİB.ZONE (Türk ISP / DNS) kontrolünde erişim engeli tespit edilmedi.",
                                attempts=attempt + 1,
                            )

                        if confirm_blocked is True:
                            decision_msg = (
                                f"{domain} adresi TİB.ZONE (Türk ISP / DNS altyapısı) üzerinden "
                                f"erişime engelli olarak tespit edildi."
                            )
                            return BTKQueryResult(
                                domain=domain,
                                is_blocked=True,
                                has_decision=True,
                                decisions=[decision_msg],
                                raw_message=decision_msg,
                                attempts=attempt + 1,
                            )

                        last_err = "TİB.ZONE teyit sorgusu belirsiz sonuç döndürdü (blocked=null)"
                        logger.warning(f"[{domain}] {last_err}")
                        await asyncio.sleep(1.5)
                        continue

                    # blocked is None -> BELİRSİZ
                    last_err = "TİB.ZONE belirsiz sonuç döndürdü (blocked=null)"
                    logger.warning(f"[{domain}] {last_err}")
                    await asyncio.sleep(1.5)

                except Exception as e:
                    last_err = f"TİB.ZONE bağlantı hatası: {e}"
                    logger.warning(f"[{domain}] {last_err}")
                    await asyncio.sleep(1.5)

        return BTKQueryResult(
            domain=domain,
            is_blocked=False,
            has_decision=False,
            error=last_err or "TİB.ZONE servisine ulaşılamadı.",
        )

    async def query_domain(self, domain_input: str) -> BTKQueryResult:
        """
        Belirtilen alan adını önce TİB.ZONE (ve gerekirse BTK resmi sorgu sistemi) üzerinden sorgular.
        """
        domain = self.clean_domain(domain_input)
        if not domain or not self.is_valid_domain(domain):
            return BTKQueryResult(
                domain=domain_input,
                is_blocked=False,
                has_decision=False,
                error="Geçersiz alan adı formatı. Lütfen geçerli bir site adresi girin (Örn: example.com).",
            )

        # 1. Aşama: TİB.ZONE API (VPN / Yurtdışı bulut uyumlu, Captcha'sız)
        tib_error = None
        if settings.USE_TIB_ZONE:
            tib_result = await self._query_via_tib_zone(domain)
            if tib_result is not None and not tib_result.error:
                return tib_result
            tib_error = tib_result.error if tib_result else "TİB.ZONE yanıt vermedi."
            logger.warning(f"[{domain}] TİB.ZONE başarısız oldu: {tib_error}")

            # OCR motoru (ddddocr) kurulu değilse BTK Captcha fallback çalıştırılamaz
            if not get_ocr():
                return BTKQueryResult(
                    domain=domain,
                    is_blocked=False,
                    has_decision=False,
                    error=tib_error,
                )

        # 2. Aşama (Fallback): Doğrudan BTK + Captcha OCR
        client_kwargs = {
            "headers": self.DEFAULT_HEADERS,
            "timeout": settings.REQUEST_TIMEOUT,
            "follow_redirects": True,
            "verify": False,  # Bazı kurum SSL ara sertifika sorunlarına karşı esneklik
        }

        # Eğer Türkiye proxy tanımlıysa kullan
        if settings.BTK_PROXY:
            client_kwargs["proxy"] = settings.BTK_PROXY
            logger.info(f"BTK sorgusu için proxy kullanılıyor: {settings.BTK_PROXY}")

        urls_to_try = [settings.BTK_BASE_URL, settings.BTK_FALLBACK_URL]
        last_error = None

        # İlk aşama: Mevcut ayarlarla dene (Direkt veya tanımlı proxy)
        for base_url in urls_to_try:
            try:
                result = await self._execute_query(domain, base_url, client_kwargs)
                if result is not None and not result.error:
                    return result
            except (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.TimeoutException) as e:
                logger.warning(f"{base_url} doğrudan bağlantıda zaman aşımı, ücretsiz Türkiye proxy deneniyor...")
                last_error = str(e)
            except Exception as e:
                last_error = str(e)

        # İkinci aşama: Eğer direkt bağlantı zaman aşımına uğradıysa (yurtdışı bulut sunucusu ise)
        # otomatik ücretsiz Türkiye proxy havuzunu devreye sok
        logger.info("Otomatik ücretsiz Türkiye proxy havuzu deneniyor...")
        for _ in range(3):
            free_proxy = await proxy_rotator.get_working_proxy()
            if not free_proxy:
                break
            client_kwargs["proxy"] = free_proxy
            logger.info(f"Ücretsiz proxy ile deneniyor: {free_proxy}")
            try:
                result = await self._execute_query(domain, settings.BTK_BASE_URL, client_kwargs)
                if result is not None and not result.error:
                    return result
            except Exception as e:
                logger.warning(f"Ücretsiz proxy ({free_proxy}) başarısız oldu: {e}")
                proxy_rotator.mark_proxy_failed(free_proxy)

        return BTKQueryResult(
            domain=domain,
            is_blocked=False,
            has_decision=False,
            error=last_error or "BTK sorgulama servisine ulaşılamadı.",
        )

    async def _execute_query(
        self, domain: str, base_url: str, client_kwargs: dict
    ) -> Optional[BTKQueryResult]:
        """Tek bir URL üzerinden Captcha çözümlemeli oturum çalıştırır."""
        async with httpx.AsyncClient(**client_kwargs) as client:
            for attempt in range(1, settings.MAX_RETRIES + 1):
                logger.info(
                    f"[{domain}] BTK sorgu denemesi {attempt}/{settings.MAX_RETRIES} -> {base_url}"
                )

                # 1. Ana sayfayı çek (Çerezleri ve Captcha URL'sini al)
                get_resp = await client.get(base_url)
                if get_resp.status_code != 200:
                    logger.warning(
                        f"Ana sayfa yanıt kodu: {get_resp.status_code} ({base_url})"
                    )
                    continue

                soup = BeautifulSoup(get_resp.text, "html.parser")

                # Captcha görsel tagini bul
                captcha_img = None
                img_tag = soup.find("img", id="security_code_image")
                if img_tag and img_tag.get("src"):
                    captcha_img = img_tag.get("src")
                else:
                    for img in soup.find_all("img"):
                        src = img.get("src", "")
                        if "captcha.php" in src or "secureimage" in src:
                            captcha_img = src
                            break

                if captcha_img:
                    captcha_url = urllib.parse.urljoin(base_url, captcha_img)
                else:
                    import time
                    captcha_url = urllib.parse.urljoin(
                        base_url, f"secureimage/captcha.php?_CAPTCHA=1&t={int(time.time()*1000)}"
                    )

                # 2. Captcha görselini indir
                captcha_resp = await client.get(
                    captcha_url, headers={"Referer": base_url}
                )
                if captcha_resp.status_code != 200:
                    logger.warning(f"Captcha görseli indirilemedi: {captcha_resp.status_code}")
                    continue

                # 3. OCR ile Captcha'yı çöz
                solved_code = self._solve_captcha(captcha_resp.content)
                logger.info(f"Çözülen güvenlik kodu (Deneme {attempt}): '{solved_code}'")

                if not solved_code or len(solved_code) < 3:
                    await asyncio.sleep(0.3)
                    continue

                # 4. Formu POST et
                post_data = {
                    "deger": domain,
                    "ipw": "",
                    "kat": "",
                    "tr": "",
                    "eg": "",
                    "ayrintili": "0",
                    "submit": "Sorgula",
                    "security_code": solved_code,
                }

                post_headers = {
                    **self.DEFAULT_HEADERS,
                    "Origin": base_url.split("/sitesorgu")[0],
                    "Referer": base_url,
                    "Content-Type": "application/x-www-form-urlencoded",
                }

                post_resp = await client.post(
                    base_url, data=post_data, headers=post_headers
                )

                if post_resp.status_code != 200:
                    logger.warning(f"POST yanıt kodu: {post_resp.status_code}")
                    continue

                html = post_resp.text
                html_lower = html.lower()

                # 5. Sonucu Ayrıştır
                # Durum 1: Güvenlik kodu hatalı -> Tekrar dene
                if (
                    "güvenlik kodu hatalı" in html_lower
                    or "güvenlik kodunu yanlış" in html_lower
                    or "kod hatalı" in html_lower
                ):
                    logger.warning(f"Güvenlik kodu BTK tarafından reddedildi, yeniden deneniyor...")
                    await asyncio.sleep(0.5)
                    continue

                # Durum 2: Karar bulunamadı (Temiz site)
                if (
                    "karar bulunamadı" in html_lower
                    or "uygulanan bir karar bulunamadı" in html_lower
                    or "herhangi bir karar bulunamadı" in html_lower
                ):
                    return BTKQueryResult(
                        domain=domain,
                        is_blocked=False,
                        has_decision=False,
                        decisions=[],
                        raw_message="Bilgi Teknolojileri ve İletişim Kurumu tarafından uygulanan bir karar bulunamadı.",
                        attempts=attempt,
                    )

                # Durum 3: Resmi karar mevcut (Erişim engeli var)
                decisions = self._parse_decisions(html, domain)
                if decisions:
                    return BTKQueryResult(
                        domain=domain,
                        is_blocked=True,
                        has_decision=True,
                        decisions=decisions,
                        raw_message="\n\n".join(decisions),
                        attempts=attempt,
                    )

                # Durum 4: Özel bir karar ifadesi geçiyorsa ama ayrıştırıcı kaçırdıysa genel metin taraması
                if "erişime engellenmiştir" in html_lower or "sayılı kararıyla" in html_lower:
                    extracted_text = self._extract_raw_decision_text(html)
                    return BTKQueryResult(
                        domain=domain,
                        is_blocked=True,
                        has_decision=True,
                        decisions=[extracted_text] if extracted_text else ["Erişim engeli kararı tespit edildi."],
                        raw_message=extracted_text,
                        attempts=attempt,
                    )

                # Yanıt anlaşılmadıysa veya sayfa boş geldiyse
                logger.info(f"Beklenmeyen sayfa yanıtı (Deneme {attempt}).")

            # Döngü bitti ama geçerli captcha veya sonuç alınamadıysa
            return BTKQueryResult(
                domain=domain,
                is_blocked=False,
                has_decision=False,
                error=f"Güvenlik kodu (Captcha) {settings.MAX_RETRIES} denemede doğrulanamadı. Lütfen birkaç saniye sonra tekrar deneyin.",
            )

        return None

    def _parse_decisions(self, html: str, domain: str) -> List[str]:
        """
        HTML yanıtı içerisindeki mahkeme ve BTK resmi kararlarını ayıklar.
        """
        soup = BeautifulSoup(html, "html.parser")
        decisions: List[str] = []

        # 1. Regex ile tam karar cümlesini ayıkla (Örn: "... tarihli ve ... sayılı ... kararıyla erişime engellenmiştir.")
        text_all = soup.get_text(separator="\n")
        pattern = re.compile(
            r"([^\n\r\t]*?\d{1,2}/\d{1,2}/\d{4}[^\n\r\t]*?(?:sayılı|kararıyla|istinaden)[^\n\r\t]*?engellenmiştir\.?)",
            re.IGNORECASE,
        )
        matches = pattern.findall(text_all)
        for m in matches:
            clean_m = " ".join(m.split()).strip()
            # "İlgili Kararlar ⇩" gibi başlıkları temizle
            if "kararlar:" in clean_m.lower():
                clean_m = clean_m.split("kararlar:", 1)[1].strip()
            if clean_m and clean_m not in decisions:
                decisions.append(clean_m)

        if decisions:
            return decisions

        # 2. Alternatif olarak ilgili paragrafları tara
        elements = soup.find_all(["div", "p", "td", "span", "li"])
        for el in elements:
            text = el.get_text(separator=" ", strip=True)
            text_lower = text.lower()

            if "tarihli ve" in text_lower and "engellenmiştir" in text_lower:
                if 20 < len(text) < 400 and text not in decisions:
                    if not any(text in existing for existing in decisions):
                        decisions.append(text)

        return decisions

    def _extract_raw_decision_text(self, html: str) -> str:
        """HTML içerisinden sonuç bloğunu kaba olarak çeker."""
        soup = BeautifulSoup(html, "html.parser")
        # Script ve style etiketlerini temizle
        for s in soup(["script", "style", "nav", "header", "footer"]):
            s.decompose()
        text = soup.get_text(separator="\n", strip=True)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        relevant_lines = [
            l for l in lines
            if any(k in l.lower() for k in ["tarihli", "sayılı", "engellenmiştir", "sulh ceza", "karar"])
        ]
        return "\n".join(relevant_lines[:5])
