# 🛡️ BTK / TİB.ZONE Sıralı Domain Takip & Otomatik Geçiş Botu

Bu bot, belirlediğiniz sıralı bir alan adı listesini (**tombet520.com, tombet521.com...**) arka planda her 60 saniyede bir denetler.
Sorgulama için **TİB.ZONE** gerçek zamanlı Türk ISP / DNS analiz servisini kullandığından **VPN veya yurtdışı bulut sunucularında (Render vb.) Türkiye proxy'si olmadan** çalışır.

### 🎯 Temel Çalışma Mantığı:
1. Bot, listedeki aktif domaini arka planda her **60 saniyede bir** sessizce kontrol eder.
2. Her **30 dakikada bir** Telegram'a "Sorunsuz / Temiz" durum raporu gönderir.
3. Erişim engeli tespit edildiği anda (teyitli):
   - Telegram'a **acil uyarı** gönderir.
   - Adresi engellendi olarak işaretler ve otomatik olarak sıradaki domaine (**+1**) geçer.

---

## 📁 Proje Dosyaları

- `bot.py`: Telegram komutları, 60s periyodik kontrol, 30dk rapor ve port sağlık sunucusu (`PORT` / `7860`).
- `btk_service.py`: TİB.ZONE API sorgu motoru (teyitli engel kontrolü) + opsiyonel BTK fallback.
- `domain_manager.py`: Sıralı kuyruk ve otomatik `+1` domain artırma motoru.
- `domains.txt`: Takip edilecek sıralı domain listesi.
- `state.json`: Aktif takip edilen domainin kalıcı durumu.
- `Dockerfile` & `requirements.txt`: Hafif bulut (Render Free Tier) uyumlu paketler.

---

## 💬 Bot Komutları

| Komut | Açıklama |
| :--- | :--- |
| **/durum** | Şu an hangi domainin aktif takipte olduğunu, sırasını ve son kontrol saatini gösterir. |
| **/liste** | Tüm domain listesini (Aktif, Engellendi, Sırada Bekliyor) detaylı listeler. |
| **/kontrol** | Zamanlayıcıyı beklemeden aktif domaini hemen sorgular. |
| **/kontrol &lt;site.com&gt;** / **/sorgu &lt;site.com&gt;** | İstediğin domaini listeyi bozmadan anlık kontrol eder. |
| **/listedegistir &lt;site1.com&gt; [site2.com ...]** | Düzenli takip listesini tamamen yeni domainlerle değiştirir. |
| **/ekle &lt;site.com&gt;** | Sıranın en sonuna yeni bir yedek domain ekler. |
| **/gec** | Mevcut aktif domaini manuel olarak atlayıp sıradakine (+1) geçirir. |
| **/gec &lt;site.com&gt;** / **/degistir &lt;site.com&gt;** | İstediğin farklı bir domaine anında geçiş yapar. |
| **/id** | Sohbetinizin Chat ID'sini verir. |
| **/sorgu &lt;site.com&gt;** | Listeden bağımsız herhangi bir siteyi tek seferlik sorgular. |
