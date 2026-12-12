import html
import logging
import os
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

# Windows konsolunda UTF-8 karakter (emoji) desteği
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from btk_service import BTKQueryResult, BTKService
from config import settings
from domain_manager import DomainManager

# Loglama ayarları
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    handlers=[
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger(__name__)

# Servisler
btk_service = BTKService()
domain_manager = DomainManager()
last_check_status = {"ok": False, "error": "Henüz ilk kontrol tamamlanmadı"}


def format_result_message(result: BTKQueryResult) -> str:
    """Sorgu sonucunu Telegram için şık bir HTML mesajına dönüştürür."""
    time_str = result.query_time.strftime("%d.%m.%Y %H:%M:%S")
    clean_dom = html.escape(result.domain)

    if result.error:
        return (
            f"⚠️ <b>BTK Sorgusu Başarısız Oldu</b>\n\n"
            f"🌐 <b>Alan Adı:</b> <code>{clean_dom}</code>\n"
            f"❌ <b>Hata Açıklaması:</b>\n"
            f"<blockquote>{html.escape(result.error)}</blockquote>\n\n"
            f"🕒 <i>Zaman: {time_str}</i>"
        )

    if result.has_decision and result.decisions:
        decisions_html = ""
        for idx, dec in enumerate(result.decisions, 1):
            esc_dec = html.escape(dec.strip())
            decisions_html += f"<b>Karar {idx}:</b>\n<blockquote>{esc_dec}</blockquote>\n"

        return (
            f"🚫 <b>RESMİ KARAR BULUNDU (Erişime Engelli)</b>\n\n"
            f"🌐 <b>Alan Adı:</b> <code>{clean_dom}</code>\n"
            f"⚖️ <b>Durum:</b> Erişim Engeli / İdari Tedbir Kararı Mevcut\n\n"
            f"📜 <b>Resmi Karar Detayı:</b>\n"
            f"{decisions_html}\n"
            f"🕒 <i>Sorgu Zamanı: {time_str} ({result.attempts}. denemede doğrulandı)</i>"
        )

    return (
        f"✅ <b>RESMİ KARAR BULUNAMADI</b>\n\n"
        f"🌐 <b>Alan Adı:</b> <code>{clean_dom}</code>\n"
        f"🟢 <b>Durum:</b> Temiz / Karar Yok\n\n"
        f"ℹ️ <i>Bilgi Teknolojileri ve İletişim Kurumu (BTK) sisteminde bu alan adına "
        f"yönelik kayıtlı herhangi bir idari tedbir veya mahkeme kararı bulunmamaktadır.</i>\n\n"
        f"🕒 <i>Sorgu Zamanı: {time_str}</i>"
    )


# ==========================================
# ⏰ PERİYODİK OTOMATİK KONTROL VE GEÇİŞ
# ==========================================
async def check_active_domain_job(context: ContextTypes.DEFAULT_TYPE):
    """
    Arka planda (örn. 60 saniyede bir) çalışan sessiz denetim:
    Aktif domaini sorgular. Eğer karar çıkmışsa sıradaki domaine geçer ve ANINDA bildirim yollar.
    """
    active_domain = domain_manager.get_active_domain()
    if not active_domain:
        logger.info("Takip edilecek aktif domain kalmadı.")
        return

    logger.info(f"[Arka Plan Kontrolü] Aktif domain taranıyor: {active_domain}")
    domain_manager.update_last_checked()
    result = await btk_service.query_domain(active_domain)

    if result.error:
        logger.warning(f"[Arka Plan Kontrolü] {active_domain} sorgu hatası: {result.error}")
        last_check_status["ok"] = False
        last_check_status["error"] = result.error
        return

    last_check_status["ok"] = True
    last_check_status["error"] = None

    # Karar tespit edildi mi?
    if result.has_decision:
        logger.warning(f"🚨 {active_domain} için BTK kararı bulundu! Sıradaki domaine geçiliyor...")
        decision_summary = result.raw_message or "Resmi erişim engeli kararı tespit edildi."

        # Sıradaki domaine geç
        next_domain = domain_manager.mark_blocked_and_advance(decision_summary)

        # Bildirim Mesajı Hazırla
        time_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        if next_domain:
            alert_text = (
                f"🚨 <b>ERİŞİM ENGELİ TESPİT EDİLDİ - OTOMATİK GEÇİŞ!</b>\n\n"
                f"🚫 <b>Engellenen Site:</b> <code>{html.escape(active_domain)}</code>\n"
                f"📜 <b>Resmi Karar:</b>\n"
                f"<blockquote>{html.escape(decision_summary)}</blockquote>\n\n"
                f"🔄 <b>YENİ AKTİF DOMAİN:</b> <code>{html.escape(next_domain)}</code>\n"
                f"ℹ️ <i>Bot artık arka planda her {settings.CHECK_INTERVAL_SECONDS} saniyede bir <code>{html.escape(next_domain)}</code> adresini denetleyecek.</i>\n\n"
                f"🕒 <i>İşlem Zamanı: {time_str}</i>"
            )
        else:
            alert_text = (
                f"🚨 <b>DİKKAT: TÜM DOMAİN LİSTESİ TÜKENDİ!</b>\n\n"
                f"🚫 <b>Son Engellenen Site:</b> <code>{html.escape(active_domain)}</code>\n"
                f"📜 <b>Resmi Karar:</b>\n"
                f"<blockquote>{html.escape(decision_summary)}</blockquote>\n\n"
                f"⚠️ <i>Listede geçiş yapılacak başka domain kalmadı. Lütfen <code>/ekle yeni-site.com</code> komutuyla yeni adresler ekleyin.</i>"
            )

        target_chat = settings.NOTIFICATION_CHAT_ID
        if target_chat:
            try:
                await context.bot.send_message(
                    chat_id=target_chat,
                    text=alert_text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
            except Exception as e:
                logger.error(f"Bildirim gönderme hatası ({target_chat}): {e}")


# ==========================================
# 🟢 YARIM SAATTE BİR "TEMİZ / SORUNSUZ" RAPORU
# ==========================================
async def periodic_heartbeat_job(context: ContextTypes.DEFAULT_TYPE):
    """
    Her 30 dakikada bir Telegram'a "Sistem aktif ve site temiz" durum mesajı gönderir.
    """
    active_item = domain_manager.get_active_item()
    if not active_item:
        return

    active_dom = active_item.domain
    last_check = active_item.last_checked_at or datetime.now().strftime("%d.%m.%Y %H:%M:%S")

    interval_desc = f"{settings.CHECK_INTERVAL_SECONDS} saniyede bir" if settings.CHECK_INTERVAL_SECONDS < 60 else f"{settings.CHECK_INTERVAL_SECONDS // 60} dakikada bir"

    if last_check_status["ok"]:
        status_title = "🟢 <b>PERİYODİK DURUM RAPORU (TEMİZ)</b>"
        status_line = "✅ <b>Durum:</b> Sorunsuz / Erişim Engeli Bulunmuyor"
    else:
        err_msg = html.escape(str(last_check_status["error"] or "Bilinmeyen hata"))
        status_title = "🟡 <b>PERİYODİK DURUM RAPORU (SORGULAMA HATASI)</b>"
        status_line = f"⚠️ <b>Son Sorgu Hatası:</b> <code>{err_msg}</code>"

    report_text = (
        f"{status_title}\n\n"
        f"🌐 <b>Aktif Takipteki Domain:</b> <code>{html.escape(active_dom)}</code>\n"
        f"{status_line}\n"
        f"⏱️ <b>Arka Plan Kontrolü:</b> {interval_desc}\n"
        f"🕒 <b>Son Kontrol Saati:</b> {last_check}\n\n"
        f"ℹ️ <i>Sistem 7/24 aralıksız taramaktadır. Herhangi bir erişim engeli tespit edildiği anda anında alarm verilip sıradaki domaine geçilecektir.</i>"
    )

    target_chat = settings.NOTIFICATION_CHAT_ID
    if target_chat:
        try:
            await context.bot.send_message(
                chat_id=target_chat,
                text=report_text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except Exception as e:
            logger.error(f"Heartbeat raporu gönderme hatası ({target_chat}): {e}")


# ==========================================
# 💬 KOMUTLAR
# ==========================================
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Karşılama ve genel bilgilendirme."""
    user = update.effective_user
    first_name = html.escape(user.first_name) if user else "Kullanıcı"
    active_dom = domain_manager.get_active_domain() or "Tanımlı Değil"

    interval_desc = f"{settings.CHECK_INTERVAL_SECONDS} saniyede bir" if settings.CHECK_INTERVAL_SECONDS < 60 else f"{settings.CHECK_INTERVAL_SECONDS // 60} dakikada bir"

    text = (
        f"👋 <b>Merhaba {first_name}!</b>\n\n"
        f"Bu bot, sıralı alan adı listenizi otomatik takip eder.\n"
        f"Mevcut domain hakkında BTK resmi kararı çıktığı anda <b>sıradaki domaine geçer (+1)</b> ve anında haber verir.\n\n"
        f"🟢 <b>Şu Anki Aktif Takipteki Domain:</b> <code>{html.escape(active_dom)}</code>\n"
        f"⏱️ <b>Arka Plan Kontrolü:</b> {interval_desc}\n"
        f"📢 <b>Düzenli Durum Bildirimi:</b> Her {settings.HEARTBEAT_INTERVAL_MINUTES} dakikada bir\n\n"
        f"📌 <b>Kullanabileceğiniz Komutlar:</b>\n"
        f"• <b>/durum</b> - Takip durumunu ve son kontrolü gösterir.\n"
        f"• <b>/liste</b> - Tüm domain kuyruğunu ve engellenenleri listeler.\n"
        f"• <b>/kontrol</b> - Beklemeden şu an anlık BTK kontrolü yapar.\n"
        f"• <b>/ekle &lt;site.com&gt;</b> - Sıranın sonuna yeni domain ekler.\n"
        f"• <b>/gec</b> - Manuel olarak sıradaki domaine atlar.\n"
        f"• <b>/id</b> - Bu sohbetin Chat ID'sini verir.\n"
        f"• <b>/sorgu &lt;site.com&gt;</b> - Listeden bağımsız tek seferlik sorgu yapar."
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def durum_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Mevcut takip durumunu gösterir."""
    active_item = domain_manager.get_active_item()
    total_count = len(domain_manager.domains)
    active_idx = domain_manager.active_index + 1 if active_item else 0

    if not active_item:
        await update.message.reply_text(
            "⚠️ Takip edilecek aktif bir domain bulunamadı.\n"
            "Yeni domain eklemek için: <code>/ekle tombet500.com</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    last_check = active_item.last_checked_at or "Henüz yapılmadı"
    interval_desc = f"{settings.CHECK_INTERVAL_SECONDS} saniyede bir" if settings.CHECK_INTERVAL_SECONDS < 60 else f"{settings.CHECK_INTERVAL_SECONDS // 60} dakikada bir"

    text = (
        f"📊 <b>OTOMATİK TAKİP DURUMU</b>\n\n"
        f"🟢 <b>Aktif Takipteki Domain:</b> <code>{html.escape(active_item.domain)}</code>\n"
        f"📍 <b>Sıra:</b> {active_idx} / {total_count}\n"
        f"🕒 <b>Son Kontrol:</b> {last_check}\n"
        f"⏱️ <b>Kontrol Aralığı:</b> {interval_desc}\n"
        f"📢 <b>Temiz Raporu:</b> Her {settings.HEARTBEAT_INTERVAL_MINUTES} dakikada bir gönderilir\n\n"
        f"<i>Şu an hemen denetlemek için: /kontrol</i>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def liste_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Domain listesini ve durumlarını listeler."""
    items = domain_manager.get_all_summary()
    if not items:
        await update.message.reply_text(
            "📋 Liste şu an boş. Eklemek için: <code>/ekle siteadi.com</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    lines = ["📋 <b>DOMAİN TAKİP LİSTESİ</b>\n"]
    for idx, it in enumerate(items, 1):
        dom = html.escape(it["domain"])
        st = it["status"]
        if st == "active":
            lines.append(f"<b>{idx}.</b> 🟢 <code>{dom}</code> <b>[AKTİF TAKİPTE]</b>")
        elif st == "blocked":
            lines.append(f"<b>{idx}.</b> 🔴 <s>{dom}</s> <i>(Engellendi - {it.get('blocked_at', '')})</i>")
        elif st == "skipped":
            lines.append(f"<b>{idx}.</b> ⚪ <s>{dom}</s> <i>(Atlandı)</i>")
        else:
            lines.append(f"<b>{idx}.</b> ⏳ <code>{dom}</code> <i>(Sırada bekliyor)</i>")

    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def kontrol_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Aktif domaini beklemeden hemen sorgular."""
    active_domain = domain_manager.get_active_domain()
    if not active_domain:
        await update.message.reply_text("⚠️ Takipte aktif bir domain yok.")
        return

    wait_msg = await update.message.reply_text(
        f"🔍 <b>{html.escape(active_domain)}</b> için hemen BTK sorgusu yapılıyor...",
        parse_mode=ParseMode.HTML,
    )

    domain_manager.update_last_checked()
    result = await btk_service.query_domain(active_domain)

    if result.has_decision:
        next_domain = domain_manager.mark_blocked_and_advance(result.raw_message)
        response_text = (
            f"🚨 <b>ERİŞİM ENGELİ KARARI TESPİT EDİLDİ!</b>\n\n"
            f"🚫 <b>Engellenen Site:</b> <code>{html.escape(active_domain)}</code>\n"
            f"📜 <b>Resmi Karar:</b>\n"
            f"<blockquote>{html.escape(result.raw_message)}</blockquote>\n\n"
            f"🔄 <b>YENİ AKTİF DOMAİN:</b> <code>{html.escape(next_domain or 'Liste Bitti')}</code>"
        )
    else:
        response_text = format_result_message(result)

    await wait_msg.edit_text(response_text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


async def ekle_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Kuyruğa yeni bir domain ekler."""
    if not context.args:
        await update.message.reply_text(
            "⚠️ Lütfen eklenecek domaini belirtin.\n"
            "<b>Örnek:</b> <code>/ekle tombet511.com</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    dom_input = context.args[0]
    clean_dom = BTKService.clean_domain(dom_input)

    if not BTKService.is_valid_domain(clean_dom):
        await update.message.reply_text("❌ Geçersiz alan adı formatı.")
        return

    success = domain_manager.add_domain(clean_dom)
    if success:
        await update.message.reply_text(
            f"✅ <code>{html.escape(clean_dom)}</code> sıraya eklendi!\n"
            f"Listeyi görmek için: /liste",
            parse_mode=ParseMode.HTML,
        )
    else:
        await update.message.reply_text(
            f"ℹ️ <code>{html.escape(clean_dom)}</code> zaten listede mevcut.",
            parse_mode=ParseMode.HTML,
        )


async def gec_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Mevcut aktif domaini manuel olarak atlayıp sıradakine geçer."""
    current = domain_manager.get_active_domain()
    next_dom = domain_manager.force_skip_to_next()

    if next_dom:
        await update.message.reply_text(
            f"⏭️ <code>{html.escape(current)}</code> atlandı.\n"
            f"👉 <b>Yeni Aktif Domain:</b> <code>{html.escape(next_dom)}</code>",
            parse_mode=ParseMode.HTML,
        )
    else:
        await update.message.reply_text("⚠️ Sıradaki domain kalmadı veya liste bitti.")


async def id_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Bu sohbetin veya kanalın Chat ID'sini verir."""
    chat = update.effective_chat
    await update.message.reply_text(
        f"🆔 <b>Bu Sohbetin Chat ID'si:</b> <code>{chat.id}</code>\n\n"
        f"<i>Otomatik bildirimleri buraya almak için bu ID'yi <code>.env</code> dosyasındaki <code>NOTIFICATION_CHAT_ID</code> kısmına yazabilirsiniz.</i>",
        parse_mode=ParseMode.HTML,
    )


async def sorgu_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Listeden bağımsız, tek seferlik manuel sorgu."""
    if not context.args:
        await update.message.reply_text(
            "⚠️ Lütfen sorgulamak istediğiniz siteyi belirtin.\n"
            "<b>Örnek:</b> <code>/sorgu eksisozluk.com</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    domain_input = context.args[0]
    clean_dom = BTKService.clean_domain(domain_input)

    wait_msg = await update.message.reply_text(
        f"⏳ <b>{html.escape(clean_dom)}</b> için BTK kayıtları taranıyor...",
        parse_mode=ParseMode.HTML,
    )
    result = await btk_service.query_domain(clean_dom)
    response_text = format_result_message(result)

    await wait_msg.edit_text(response_text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


class HealthCheckHandler(BaseHTTPRequestHandler):
    """Hugging Face Spaces için HTTP 200 yanıtı veren sağlık kontrol sunucusu"""

    def do_GET(self):
        item = domain_manager.get_active_item()
        active_domain = item.domain if item else "Belirtilmemiş"
        last_check = item.last_checked_at if (item and item.last_checked_at) else "Henüz yapılmadı"
        blocked_count = sum(1 for d in domain_manager.domains if d.status == "blocked")

        response_body = (
            f"🛡️ BTK Domain Monitor Bot (HF Spaces)\n"
            f"----------------------------------------\n"
            f"Status: RUNNING (24/7 Active)\n"
            f"Active Monitored Domain: {active_domain}\n"
            f"Blocked Domains Count: {blocked_count}\n"
            f"Last Checked: {last_check}\n"
            f"Port: {self.server.server_port}\n"
        ).encode("utf-8")

        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(response_body)))
        self.end_headers()
        self.wfile.write(response_body)

    def log_message(self, format, *args):
        # Healthcheck log gürültüsünü engelle
        pass


def start_health_server(port: int = None):
    """Hugging Face Spaces port 7860 sağlık sunucusunu arka planda başlatır."""
    if port is None:
        port = int(os.environ.get("PORT", 7860))
    try:
        server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        logger.info(f"✅ HF Spaces sağlık sunucusu 0.0.0.0:{port} portunda başlatıldı.")
    except Exception as e:
        logger.warning(f"Sağlık sunucusu başlatılamadı ({port}): {e}")


def main():
    """Bot uygulamasını ve arka plan görevlerini başlatır."""
    # Hugging Face Spaces port 7860 canlılık sunucusunu başlat
    start_health_server()

    if not settings.TELEGRAM_BOT_TOKEN:
        logger.error("HATA: TELEGRAM_BOT_TOKEN tanımlanmamış!")
        print("\n[!] LÜTFEN .env DOSYASINA TELEGRAM_BOT_TOKEN DEĞERİNİ YAZIN!\n")
        sys.exit(1)

    app = ApplicationBuilder().token(settings.TELEGRAM_BOT_TOKEN).build()

    # Komut Yöneticileri
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("durum", durum_command))
    app.add_handler(CommandHandler("liste", liste_command))
    app.add_handler(CommandHandler("kontrol", kontrol_command))
    app.add_handler(CommandHandler("ekle", ekle_command))
    app.add_handler(CommandHandler("gec", gec_command))
    app.add_handler(CommandHandler("id", id_command))
    app.add_handler(CommandHandler("sorgu", sorgu_command))

    # 1. Görev: Arka Planda Sessiz Denetim (Her 60 saniyede bir kontrol)
    app.job_queue.run_repeating(
        check_active_domain_job,
        interval=settings.CHECK_INTERVAL_SECONDS,
        first=5,
        name="btk_periodic_check",
    )

    # 2. Görev: Düzenli Durum Raporu (Her 30 dakikada bir "Temiz/Sorunsuz" mesajı)
    heartbeat_seconds = settings.HEARTBEAT_INTERVAL_MINUTES * 60
    app.job_queue.run_repeating(
        periodic_heartbeat_job,
        interval=heartbeat_seconds,
        first=60,  # Bot başladıktan 1 dakika sonra ilk durum raporunu ilet
        name="btk_heartbeat_report",
    )

    logger.info(
        f"Bot hazır. Arka plan kontrolü: {settings.CHECK_INTERVAL_SECONDS} sn | Rapor aralığı: {settings.HEARTBEAT_INTERVAL_MINUTES} dk."
    )
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
