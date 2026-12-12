import base64
import json
import logging
import os
import re
import tempfile
import zlib
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

TR_TZ = timezone(timedelta(hours=3))

logger = logging.getLogger(__name__)

STATE_FILE = "state.json"
DOMAINS_FILE = "domains.txt"
DEFAULT_FALLBACK_DOMAIN = "tombet520.com"


@dataclass
class DomainItem:
    domain: str
    status: str = "pending"  # "pending", "active", "blocked", "skipped"
    decision_text: Optional[str] = None
    blocked_at: Optional[str] = None
    last_checked_at: Optional[str] = None


class DomainManager:
    """
    Sıralı alan adı takibini yönetir (Örn: tombet520.com -> tombet521.com).
    Sayısal kalıpları (prefix + sayı + uzantı) otomatik algılayarak
    liste bitse dahi +1 artırarak sonsuz geçiş yapabilir.
    """

    def __init__(self, state_file: str = STATE_FILE, domains_file: str = DOMAINS_FILE):
        self.state_file = state_file
        self.domains_file = domains_file
        self.domains: List[DomainItem] = []
        self.active_index: int = 0
        self.load()

    @staticmethod
    def increment_domain(domain: str) -> Optional[str]:
        """
        'tombet520.com' gibi bir domaini algılayıp 'tombet521.com' yapar.
        Sıfır dolgulu sayıları korur (ör. site09.com -> site10.com).
        """
        match = re.match(r"^([a-zA-Z0-9_\-]+?)(\d+)(\.[a-zA-Z0-9.\-]+)$", domain)
        if match:
            prefix, num_str, suffix = match.groups()
            next_num = int(num_str) + 1
            next_num_str = f"{next_num:0{len(num_str)}d}"
            return f"{prefix}{next_num_str}{suffix}"
        return None

    def _normalize_active_index(self) -> None:
        """Aktif indexin geçerli aralıkta ve tutarlı olmasını garanti eder."""
        if not self.domains:
            self.active_index = 0
            return
        if self.active_index < 0:
            self.active_index = 0
        elif self.active_index > len(self.domains):
            self.active_index = len(self.domains)

    def load(self) -> None:
        """state.json varsa yükler; yoksa veya bozuksa domains.txt'den oluşturur."""
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                raw_domains = data.get("domains", [])
                if raw_domains:
                    valid_fields = {"domain", "status", "decision_text", "blocked_at", "last_checked_at"}
                    self.domains = [
                        DomainItem(**{k: v for k, v in item.items() if k in valid_fields})
                        for item in raw_domains
                        if isinstance(item, dict) and item.get("domain")
                    ]
                    self.active_index = int(data.get("active_index", 0))
                    self._normalize_active_index()
                    logger.info(
                        f"{len(self.domains)} domain state.json'dan yüklendi. Aktif index: {self.active_index}"
                    )
                    return
            except Exception as e:
                logger.error(f"state.json okunurken hata ({e}), domains.txt kullanılacak.")

        self.import_from_txt()

    def import_from_txt(self) -> None:
        """domains.txt dosyasındaki domainleri sırayla ve tekilleştirerek içeri aktarır."""
        if not os.path.exists(self.domains_file):
            with open(self.domains_file, "w", encoding="utf-8") as f:
                f.write(f"{DEFAULT_FALLBACK_DOMAIN}\n")

        lines: List[str] = []
        with open(self.domains_file, "r", encoding="utf-8") as f:
            for raw_line in f:
                cleaned = raw_line.strip().lower()
                if cleaned and not cleaned.startswith("#") and cleaned not in lines:
                    lines.append(cleaned)

        if not lines:
            lines = [DEFAULT_FALLBACK_DOMAIN]

        self.domains = [
            DomainItem(domain=d, status="active" if i == 0 else "pending")
            for i, d in enumerate(lines)
        ]
        self.active_index = 0
        self.save()
        logger.info(f"domains.txt dosyasından {len(self.domains)} domain yüklendi.")

    def save(self) -> None:
        """Mevcut durumu state.json dosyasına atomik olarak kaydeder (yarım yazma/bozulma önlenir)."""
        data = {
            "active_index": self.active_index,
            "domains": [asdict(d) for d in self.domains],
            "updated_at": datetime.now(TR_TZ).isoformat(),
        }
        state_dir = os.path.dirname(os.path.abspath(self.state_file)) or "."
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=state_dir,
                prefix=".state_",
                suffix=".tmp",
                delete=False,
            ) as tmp_f:
                tmp_path = tmp_f.name
                json.dump(data, tmp_f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self.state_file)
        except Exception as e:
            logger.error(f"state.json kaydedilirken hata: {e}")
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def get_active_domain(self) -> Optional[str]:
        """Şu an takip edilen aktif domaini döndürür."""
        if 0 <= self.active_index < len(self.domains):
            return self.domains[self.active_index].domain
        return None

    def get_active_item(self) -> Optional[DomainItem]:
        """Aktif domain objesini döndürür."""
        if 0 <= self.active_index < len(self.domains):
            return self.domains[self.active_index]
        return None

    def update_last_checked(self, expected_domain: Optional[str] = None) -> None:
        """Aktif domainin son kontrol zamanını günceller."""
        if 0 <= self.active_index < len(self.domains):
            current = self.domains[self.active_index]
            if expected_domain and current.domain != expected_domain:
                return
            current.last_checked_at = datetime.now(TR_TZ).strftime("%d.%m.%Y %H:%M:%S")
            self.save()

    def mark_blocked_and_advance(
        self, decision_text: str, expected_domain: Optional[str] = None
    ) -> Optional[str]:
        """
        Aktif domaini 'blocked' yapar ve sıradakine geçer.
        expected_domain verilirse ve sorgu sırasında aktif domain manuel değişmişse
        yanlış domaini engelli işaretlememek için işlemi atlar.
        Liste tükenmişse sayısal kalıptan otomatik +1 domain türetir.
        """
        if not (0 <= self.active_index < len(self.domains)):
            return None

        current = self.domains[self.active_index]
        if expected_domain and current.domain != expected_domain:
            logger.warning(
                f"Aktif domain sorgu sırasında değişti ({expected_domain} -> {current.domain}); "
                f"otomatik geçiş atlandı."
            )
            return None

        current.status = "blocked"
        current.decision_text = decision_text
        current.blocked_at = datetime.now(TR_TZ).strftime("%d.%m.%Y %H:%M:%S")

        self.active_index += 1

        # Eğer listede sırada domain kalmadıysa otomatik +1 türet
        if self.active_index >= len(self.domains):
            auto_next = self.increment_domain(current.domain)
            if auto_next:
                logger.info(f"Otomatik +1 artış ile yeni domain üretildi: {auto_next}")
                self.domains.append(DomainItem(domain=auto_next, status="active"))
                self.save()
                return auto_next
            self.save()
            return None

        self.domains[self.active_index].status = "active"
        self.save()
        return self.domains[self.active_index].domain

    def add_domain(self, domain: str) -> bool:
        """Yeni bir domaini sıranın sonuna ekler (aktif/bekleyen kuyrukta zaten varsa False döner)."""
        clean = domain.strip().lower()
        if any(d.domain == clean and d.status in ("active", "pending") for d in self.domains):
            return False

        is_first = len(self.domains) == 0 or self.active_index >= len(self.domains)
        status = "active" if is_first else "pending"
        self.domains.append(DomainItem(domain=clean, status=status))
        if is_first:
            self.active_index = len(self.domains) - 1
        self.save()
        return True

    def force_skip_to_next(self) -> Optional[str]:
        """Manuel olarak bir sonraki domaine geçiş yapar."""
        if not (0 <= self.active_index < len(self.domains)):
            return None

        current = self.domains[self.active_index]
        current.status = "skipped"
        self.active_index += 1

        if self.active_index >= len(self.domains):
            auto_next = self.increment_domain(current.domain)
            if auto_next:
                self.domains.append(DomainItem(domain=auto_next, status="active"))
                self.save()
                return auto_next
            self.save()
            return None

        self.domains[self.active_index].status = "active"
        self.save()
        return self.domains[self.active_index].domain

    def switch_to_domain(self, target_domain: str) -> str:
        """
        Manuel olarak belirli bir domaine geçiş yapar.
        - Listede varsa o domaine atlar ve aktif hale getirir.
        - Listede yoksa önceki bekleyen kuyruğu atlar, yeni domaini ekleyip aktif yapar
          (sonraki otomatik +1 geçişleri yeni domain üzerinden devam eder).
        """
        clean = target_domain.strip().lower()
        existing_idx = next((i for i, d in enumerate(self.domains) if d.domain == clean), None)

        if existing_idx is not None:
            if existing_idx == self.active_index:
                self.domains[existing_idx].status = "active"
                self.save()
                return clean

            if 0 <= self.active_index < len(self.domains):
                cur = self.domains[self.active_index]
                if cur.status == "active":
                    cur.status = "skipped" if existing_idx > self.active_index else "pending"

            if existing_idx > self.active_index:
                for i in range(self.active_index + 1, existing_idx):
                    if self.domains[i].status == "pending":
                        self.domains[i].status = "skipped"

            self.active_index = existing_idx
            target_item = self.domains[existing_idx]
            target_item.status = "active"
            target_item.blocked_at = None
            target_item.decision_text = None
            self.save()
            logger.info(f"Manuel olarak mevcut listedeki domaine geçildi: {clean}")
            return clean

        # Listede olmayan farklı bir domain: mevcut aktifi ve bekleyen eski kuyruğu skipped yap
        for d in self.domains:
            if d.status in ("active", "pending"):
                d.status = "skipped"

        self.domains.append(DomainItem(domain=clean, status="active"))
        self.active_index = len(self.domains) - 1
        self.save()
        logger.info(f"Manuel olarak yeni domaine geçildi: {clean}")
        return clean

    def replace_list(self, new_domains: List[str]) -> str:
        """
        Düzenli kontrol listesini tamamen yeni verilen domainlerle değiştirir.
        İlk domaini 'active', diğerlerini 'pending' olarak ayarlar ve hem state.json hem domains.txt'yi günceller.
        """
        cleaned: List[str] = []
        for d in new_domains:
            c = d.strip().lower()
            if c and c not in cleaned:
                cleaned.append(c)

        if not cleaned:
            raise ValueError("En az bir geçerli domain verilmelidir.")

        self.domains = [
            DomainItem(domain=d, status="active" if i == 0 else "pending")
            for i, d in enumerate(cleaned)
        ]
        self.active_index = 0
        self.save()

        try:
            with open(self.domains_file, "w", encoding="utf-8") as f:
                f.write("\n".join(cleaned) + "\n")
        except Exception as e:
            logger.warning(f"domains.txt güncellenemedi: {e}")

        logger.info(f"Düzenli takip listesi yenilendi ({len(cleaned)} domain). Aktif: {cleaned[0]}")
        return cleaned[0]

    def export_compact_state(self) -> str:
        """
        Mevcut kuyruğu Telegram sabitlenmiş mesajında saklanabilecek kısa sıkıştırılmış koda dönüştürür.
        Son 5 geçmiş + aktif + sonraki 25 bekleyen domaini korur.
        """
        start_idx = max(0, self.active_index - 5)
        end_idx = min(len(self.domains), self.active_index + 26)
        window = self.domains[start_idx:end_idx]
        rel_active = self.active_index - start_idx

        payload = {
            "a": rel_active,
            "d": [[item.domain, item.status, item.blocked_at] for item in window],
        }
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        compressed = zlib.compress(raw, level=9)
        return base64.urlsafe_b64encode(compressed).decode("ascii")

    def import_compact_state(self, encoded: str) -> bool:
        """Telegram sabitlenmiş mesajından sıkıştırılmış durumu geri yükler."""
        try:
            compressed = base64.urlsafe_b64decode(encoded.strip().encode("ascii"))
            raw = zlib.decompress(compressed).decode("utf-8")
            payload = json.loads(raw)
            items_data = payload.get("d", [])
            if not items_data:
                return False

            restored: List[DomainItem] = []
            for row in items_data:
                if not row or not isinstance(row[0], str):
                    continue
                dom = row[0].strip().lower()
                st = row[1] if len(row) > 1 else "pending"
                bat = row[2] if len(row) > 2 else None
                restored.append(DomainItem(domain=dom, status=st, blocked_at=bat))

            if not restored:
                return False

            self.domains = restored
            self.active_index = int(payload.get("a", 0))
            self._normalize_active_index()
            self.save()
            logger.info(
                f"Bulut hafızasından {len(self.domains)} domain geri yüklendi. Aktif: {self.get_active_domain()}"
            )
            return True
        except Exception as e:
            logger.warning(f"Sıkıştırılmış durum geri yüklenemedi: {e}")
            return False

    def get_all_summary(self) -> List[Dict]:
        return [asdict(d) for d in self.domains]
