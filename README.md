# 🛡️ BTK / TİB.ZONE Sıralı Domain Takip & Otomatik Geçiş Botu

Bu bot, belirlediğiniz sıralı alan adı listesini (**tombet520.com, tombet521.com...**) arka planda her 60 saniyede bir TİB.ZONE gerçek zamanlı Türk ISP / DNS analiz servisiyle denetler ve engel tespit ettiğinde Telegram ile Slack üzerinden anında haber verip otomatik `+1` domaine geçer.

### 🎯 Temel Özellikler
- **Proxy ve Captcha'sız Bulut Çalışması:** TİB.ZONE API kullandığından yurtdışı bulut sunucularında (Render vb.) doğrudan çalışır.
- **Teyitli Engel Algılama:** Engel dönen adresler 2 saniye sonra ikinci kez doğrulanır; belirsiz/hata durumunda yanlış geçiş yapılmaz.
- **Kalıcı Hafıza (`TIBSTATE`):** Aktif domain ve kuyruk, Telegram'da tek bir sabitlenmiş mesajda yedeklenir; sunucu yeniden başlasa bile kaldığı yerden devam eder.
- **Telegram + Slack Çift Bildirim:** Acil geçiş alarmları ve 30 dakikalık periyodik raporlar hem Telegram sohbet/gruplarına hem de Slack kanalına iletilir.
- **Yetkilendirme & UptimeRobot Uyumlu:** Yalnızca yetkili sohbet/kullanıcılar botu yönetebilir; HTTP sunucusu `GET` ve `HEAD` isteklerine 200 OK döner.

---

## 📁 Proje Dosyaları

- `bot.py`: Telegram komutları, kilitli periyodik tarama, kalıcı hafıza, yetkilendirme ve `GET`/`HEAD` sağlık sunucusu.
- `btk_service.py`: TİB.ZONE API sorgu motoru (teyitli engel kontrolü) + opsiyonel BTK fallback.
- `domain_manager.py`: Atomik `state.json` kaydı, sıralı kuyruk ve otomatik `+1` domain artırma motoru.
- `slack_service.py`: Tek yönlü Slack Incoming Webhook bildirim servisi (tekrar denemeli).
- `config.py`: Güvenli ortam değişkeni okuyucusu (`NOTIFICATION_CHAT_ID`, `SLACK_WEBHOOK_URL` vb.).
- `domains.txt` & `state.json`: Başlangıç domain listesi ve yerel durum kaydı.

---

## 💬 Telegram Komutları

| Komut | Açıklama |
| :--- | :--- |
| **/kontrol** | Aktif takipteki domaini hemen sorgular. |
| **/kontrol &lt;site.com&gt;** / **/sorgu &lt;site.com&gt;** | İstediğin domaini listeyi bozmadan anlık sorgular. |
| **/listedegistir &lt;site1.com&gt; [site2.com ...]** | Düzenli takip listesini tamamen yeni domainlerle değiştirir (kısayol: `/takip`). |
| **/gec** | Mevcut aktif domaini atlayıp sıradakine (`+1`) geçer. |
| **/gec &lt;site.com&gt;** / **/degistir &lt;site.com&gt;** | İstediğin farklı bir domaine anında geçiş yapar. |
| **/ekle &lt;site.com&gt;** | Mevcut listenin sonuna yedek domain ekler. |
| **/durum** | Aktif takip edilen domaini, son kontrolü ve Slack durumunu gösterir. |
| **/liste** | Domain kuyruğunu listeler. |
| **/id** | Sohbetin veya Telegram grubunun Chat ID'sini verir. |
