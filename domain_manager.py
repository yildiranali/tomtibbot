import json
import logging
import os
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

STATE_FILE = "state.json"
DOMAINS_FILE = "domains.txt"


@dataclass
class DomainItem:
    domain: str
    status: str = "pending"  # "pending", "active", "blocked", "skipped"
    decision_text: Optional[str] = None
    blocked_at: Optional[str] = None
    last_checked_at: Optional[str] = None


class DomainManager:
    """
    Sıralı alan adı takibini yönetir (Örn: tombet500.com -> tombet501.com).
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
        'tombet500.com' gibi bir domaini algılayıp 'tombet501.com' yapar.
        """
        match = re.match(r"^([a-zA-Z0-9_\-]+?)(\d+)(\.[a-zA-Z0-9.\-]+)$", domain)
        if match:
            prefix, num_str, suffix = match.groups()
            next_num = int(num_str) + 1
            next_num_str = f"{next_num:0{len(num_str)}d}"
            return f"{prefix}{next_num_str}{suffix}"
        return None

    def load(self):
        """state.json varsa yükler; yoksa domains.txt'den oluşturur."""
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.active_index = data.get("active_index", 0)
                    self.domains = [DomainItem(**item) for item in data.get("domains", [])]
                logger.info(f"{len(self.domains)} domain state.json'dan yüklendi. Aktif index: {self.active_index}")
                return
            except Exception as e:
                logger.error(f"state.json okunurken hata: {e}")

        # Eğer state.json yoksa domains.txt'den oku
        self.import_from_txt()

    def import_from_txt(self):
        """domains.txt dosyasındaki domainleri sırayla içeri aktarır."""
        if not os.path.exists(self.domains_file):
            with open(self.domains_file, "w", encoding="utf-8") as f:
                f.write("tombet500.com\n")

        with open(self.domains_file, "r", encoding="utf-8") as f:
            lines = [l.strip().lower() for l in f if l.strip() and not l.startswith("#")]

        if not lines:
            lines = ["tombet500.com"]

        self.domains = []
        for i, d in enumerate(lines):
            status = "active" if i == 0 else "pending"
            self.domains.append(DomainItem(domain=d, status=status))

        self.active_index = 0
        self.save()
        logger.info(f"domains.txt dosyasından {len(self.domains)} domain yüklendi.")

    def save(self):
        """Mevcut durumu state.json dosyasına kaydeder."""
        data = {
            "active_index": self.active_index,
            "domains": [asdict(d) for d in self.domains],
            "updated_at": datetime.now().isoformat(),
        }
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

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

    def update_last_checked(self):
        """Aktif domainin son kontrol zamanını günceller."""
        if 0 <= self.active_index < len(self.domains):
            self.domains[self.active_index].last_checked_at = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
            self.save()

    def mark_blocked_and_advance(self, decision_text: str) -> Optional[str]:
        """
        Aktif domaini 'blocked' yapar ve sıradakine geçer.
        Eğer liste tükenmişse sayısal kalıptan otomatik +1 domain türetir (Örn: tombet500 -> tombet501).
        """
        if 0 <= self.active_index < len(self.domains):
            current = self.domains[self.active_index]
            current.status = "blocked"
            current.decision_text = decision_text
            current.blocked_at = datetime.now().strftime("%d.%m.%Y %H:%M:%S")

            # Sıradaki indexe geç
            self.active_index += 1

            # Eğer listede sırada domain kalmadıysa otomatik +1 türet
            if self.active_index >= len(self.domains):
                auto_next = self.increment_domain(current.domain)
                if auto_next:
                    logger.info(f"Otomatik +1 artış ile yeni domain üretildi: {auto_next}")
                    self.domains.append(DomainItem(domain=auto_next, status="active"))
                    self.save()
                    return auto_next
                return None

            self.domains[self.active_index].status = "active"
            self.save()
            return self.domains[self.active_index].domain

        return None

    def add_domain(self, domain: str) -> bool:
        """Yeni bir domaini sıranın sonuna ekler."""
        clean = domain.strip().lower()
        if any(d.domain == clean for d in self.domains):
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
        if 0 <= self.active_index < len(self.domains):
            current = self.domains[self.active_index]
            current.status = "skipped"
            self.active_index += 1

            if self.active_index >= len(self.domains):
                auto_next = self.increment_domain(current.domain)
                if auto_next:
                    self.domains.append(DomainItem(domain=auto_next, status="active"))
                    self.save()
                    return auto_next
                return None

            self.domains[self.active_index].status = "active"
            self.save()
            return self.domains[self.active_index].domain

        return None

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

    def get_all_summary(self) -> List[Dict]:
        return [asdict(d) for d in self.domains]
