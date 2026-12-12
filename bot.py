import asyncio
import html
import logging
import os
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

TR_TZ = timezone(timedelta(hours=3))

# Windows konsolunda UTF-8 karakter (emoji) desteği
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from telegram import BotCommand, Update
from telegram.constants import ParseMode
from telegram.error import NetworkError, TimedOut
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes

from btk_service import BTKQueryResult, BTKService
from config import settings
from domain_manager import DomainManager
from slack_service import send_slack_message

# Loglama ayarları
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    handlers=[logging.StreamHandler(sys.stdout)],
)
# httpx'in her polling isteğini INFO seviyesinde basmasını engelle
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# Servisler ve çalışma durumu
btk_service = BTKService()
domain_manager = DomainManager()
last_check_status = {"ok": False, "error": "Henüz ilk kontrol tamamlanmadı"}
pinned_state_msg: dict = {"id": None}
_check_lock: Optional[asyncio.Lock] = None


def _get_check_lock() -> asyncio.Lock:
    """Aktif domain sorgularının çakışmasını (çift geçişi) önleyen kilit."""
    global _check_lock
    if _check_lock is None:
        _check_lock = asyncio.Lock()
    return _check_lock


def _format_interval(seconds: int) -> str:
    if seconds >= 60 and seconds % 60 == 0:
        return f"{seconds // 60} dakikada bir"
    return f"{seconds} saniyede bir"


def _get_primary_tg_chat() -> Optional[str]:
    chats = settings.get_notification_chat_ids()
    return chats[0] if chats else None


def _is_authorized(update: Update) -> bool:
    """
    Yalnızca NOTIFICATION_CHAT_ID veya ALLOWED_USER_IDS içinde tanımlı
    sohbet/grup veya kullanıcıların botu yönetmesine izin verir.
    """
    allowed_ids = set(settings.get_notification_chat_ids() + settings.get_allowed_user_ids())
    if not allowed_ids:
        return True

    chat = update.effective_chat
    user = update.effective_user
    if chat and str(chat.id) in allowed_ids:
        return True
    if user and str(user.id) in allowed_ids:
        return True
    return False


async def _require_auth(update: Update) -> bool:
    """Yetkisiz kullanıcıları nazikçe reddeder."""
    if _is_authorized(update):
        return True
    msg = update.effective_message
    if msg:
        await msg.reply_text("⛔ Bu botu yönetme yetkiniz bulunmamaktadır.")
    return False


async def broadcast_telegram(bot, text: str) -> None:
    """Bildirimi tanımlı tüm Telegram sohbet ve grup ID'lerine gönderir."""
    for chat_id in settings.get_notification_chat_ids():
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except Exception as e:
            logger.error(f"Telegram bildirim gönderme hatası ({chat_id}): {e}")


# ==========================================
# 📌 TELEGRAM SABİTLENMİŞ KALICI HAFIZA
# ==========================================
def _build_pinned_state_text() -> str:
    """Telegram sohbetinin tepesinde kalıcı hafıza olarak tutulacak mesaj metnini oluşturur."""
    active_dom = domain_manager.get_active_domain() or "Yok"
    pending_list = [
        d.domain
        for d in domain_manager.domains[domain_manager.active_index + 1 : domain_manager.active_index + 6]
    ]
    pending_str = ", ".join(pending_list) if pending_list else "Otomatik +1"
    time_str = datetime.now(TR_TZ).strftime("%d.%m.%Y %H:%M:%S")
    encoded = domain_manager.export_compact_state()

    return (
        f"📌 <b>KALICI TAKİP HAFIZASI</b>\n\n"
        f"🟢 <b>Aktif Domain:</b> <code>{html.escape(active_dom)}</code>\n"
        f"⏳ <b>Sıradakiler:</b> <code>{html.escape(pending_str)}</code>\n"
        f"🕒 <b>Güncelleme:</b> {time_str}\n\n"
        f"<i>(Sunucu yeniden başlasa dahi kaldığı domaini unutmamak için sabitlenmiştir, lütfen silmeyiniz.)</i>\n"
        f"<code>TIBSTATE:{encoded}</code>"
    )


async def sync_state_to_telegram(bot) -> None:
    """Aktif domain ve kuyruk durumunu Telegram sabitlenmiş mesajına yedekler."""
    target_chat = _get_primary_tg_chat()
    if not target_chat:
        return

    text = _build_pinned_state_text()
    try:
        if pinned_state_msg["id"]:
            try:
                await bot.edit_message_text(
                    chat_id=target_chat,
                    message_id=pinned_state_msg["id"],
                    text=text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                return
            except Exception as edit_err:
                if "not modified" in str(edit_err).lower():
                    return
                logger.info(f"Sabitlenmiş mesaj düzenlenemedi ({edit_err}), yenisi oluşturuluyor...")
                pinned_state_msg["id"] = None

        sent = await bot.send_message(
            chat_id=target_chat,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            disable_notification=True,
        )
        pinned_state_msg["id"] = sent.message_id
        try:
            await bot.pin_chat_message(
                chat_id=target_chat,
                message_id=sent.message_id,
                disable_notification=True,
            )
        except Exception as pin_err:
            logger.warning(f"Mesaj sabitlenemedi: {pin_err}")
    except Exception as e:
        logger.warning(f"Telegram kalıcı hafıza senkronizasyon hatası: {e}")


async def restore_state_from_telegram(bot) -> None:
    """Bot açılışında Telegram sabitlenmiş mesajından en son takip durumunu geri yükler."""
    target_chat = _get_primary_tg_chat()
    if not target_chat:
        return

    try:
        chat = await bot.get_chat(chat_id=target_chat)
        pinned = chat.pinned_message
        if pinned and pinned.text:
            match = re.search(r"TIBSTATE:([A-Za-z0-9_\-=]+)", pinned.text)
            if match:
                pinned_state_msg["id"] = pinned.message_id
                if domain_manager.import_compact_state(match.group(1)):
                    logger.info(
                        f"✅ Telegram hafızasından geri yüklendi. Aktif: {domain_manager.get_active_domain()}"
                    )
                    return
    except Exception as e:
        logger.warning(f"Telegram hafızası okunamadı: {e}")

    await sync_state_to_telegram(bot)


def format_result_message(result: BTKQueryResult) -> str:
    """Sorgu sonucunu Telegram için şık bir HTML mesajına dönüştürür."""
    time_str = result.query_time.strftime("%d.%m.%Y %H:%M:%S")
    clean_dom = html.escape(result.domain)

    if result.error:
        return (
            f"⚠️ <b>Sorgu Başarısız Oldu</b>\n\n"
            f"🌐 <b>Alan Adı:</b> <code>{clean_dom}</code>\n"
            f"❌ <b>Hata Açıklaması:</b>\n"
            f"<blockquote>{html.escape(result.error)}</blockquote>\n\n"
            f"🕒 <i>Zaman: {time_str}</i>"
        )

    if result.has_decision and result.decisions:
        decisions_html = ""
        for idx, dec in enumerate(result.decisions, 1):
            esc_dec = html.escape(dec.strip())
            decisions_html += f"<b>Detay {idx}:</b>\n<blockquote>{esc_dec}</blockquote>\n"

        return (
            f"🚫 <b>ERİŞİM ENGELİ TESPİT EDİLDİ</b>\n\n"
            f"🌐 <b>Alan Adı:</b> <code>{clean_dom}</code>\n"
            f"⚖️ <b>Durum:</b> Erişime Engelli\n\n"
            f"📜 <b>Sorgu Detayı:</b>\n"
            f"{decisions_html}\n"
            f"🕒 <i>Sorgu Zamanı: {time_str} ({result.attempts}. denemede teyit edildi)</i>"
        )

    return (
        f"✅ <b>ERİŞİM ENGELİ BULUNAMADI</b>\n\n"
        f"🌐 <b>Alan Adı:</b> <code>{clean_dom}</code>\n"
        f"🟢 <b>Durum:</b> Temiz / Erişim Engeli Yok\n\n"
        f"ℹ️ <i>{html.escape(result.raw_message or 'TİB.ZONE / BTK sorgusunda bu alan adına yönelik erişim engeli tespit edilmemiştir.')}</i>\n\n"
        f"🕒 <i>Sorgu Zamanı: {time_str}</i>"
    )


# ==========================================
# ⏰ PERİYODİK OTOMATİK KONTROL VE GEÇİŞ
# ==========================================
async def check_active_domain_job(context: ContextTypes.DEFAULT_TYPE):
    """
    Arka planda (örn. 60 saniyede bir) çalışan sessiz denetim:
    Aktif domaini sorgular. Engel tespit edilirse sıradaki domaine geçer ve
    Telegram + Slack'e anında bildirim yollar.
    """
    lock = _get_check_lock()
    if lock.locked():
        logger.debug("Önceki arka plan kontrolü henüz devam ediyor, bu tur atlandı.")
        return

    async with lock:
        active_domain = domain_manager.get_active_domain()
        if not active_domain:
            logger.info("Takip edilecek aktif domain kalmadı.")
            return

        logger.info(f"[Arka Plan Kontrolü] Aktif domain taranıyor: {active_domain}")
        result = await btk_service.query_domain(active_domain)

        # Sorgu sırasında kullanıcı manuel olarak farklı bir domaine geçtiyse sonucu eski domaine yazma
        if domain_manager.get_active_domain() != active_domain:
            logger.info(f"Sorgu sırasında aktif domain değiştiği için {active_domain} sonucu yoksayıldı.")
            return

        domain_manager.update_last_checked(expected_domain=active_domain)

        if result.error:
            logger.warning(f"[Arka Plan Kontrolü] {active_domain} sorgu hatası: {result.error}")
            last_check_status["ok"] = False
            last_check_status["error"] = result.error
            return

        last_check_status["ok"] = True
        last_check_status["error"] = None

        if result.has_decision:
            logger.warning(f"🚨 {active_domain} için erişim engeli bulundu! Sıradaki domaine geçiliyor...")
            decision_summary = result.raw_message or "Erişim engeli tespit edildi."

            next_domain = domain_manager.mark_blocked_and_advance(
                decision_summary, expected_domain=active_domain
            )
            await sync_state_to_telegram(context.bot)

            time_str = datetime.now(TR_TZ).strftime("%d.%m.%Y %H:%M:%S")
            interval_desc = _format_interval(settings.CHECK_INTERVAL_SECONDS)

            if next_domain:
                alert_text = (
                    f"🚨 <b>ERİŞİM ENGELİ TESPİT EDİLDİ - OTOMATİK GEÇİŞ!</b>\n\n"
                    f"🚫 <b>Engellenen Site:</b> <code>{html.escape(active_domain)}</code>\n"
                    f"📜 <b>Detay:</b>\n"
                    f"<blockquote>{html.escape(decision_summary)}</blockquote>\n\n"
                    f"🔄 <b>YENİ AKTİF DOMAİN:</b> <code>{html.escape(next_domain)}</code>\n"
                    f"ℹ️ <i>Bot artık arka planda {interval_desc} <code>{html.escape(next_domain)}</code> adresini denetleyecek.</i>\n\n"
                    f"🕒 <i>İşlem Zamanı: {time_str}</i>"
                )
                slack_alert = (
                    f"🚨 *ERİŞİM ENGELİ TESPİT EDİLDİ - OTOMATİK GEÇİŞ!*\n\n"
                    f"🚫 *Engellenen Site:* `{active_domain}`\n"
                    f"📜 *Detay:* {decision_summary}\n"
                    f"🔄 *YENİ AKTİF DOMAİN:* `{next_domain}`\n"
                    f"🕒 _İşlem Zamanı: {time_str}_"
                )
            else:
                alert_text = (
                    f"🚨 <b>DİKKAT: TÜM DOMAİN LİSTESİ TÜKENDİ!</b>\n\n"
                    f"🚫 <b>Son Engellenen Site:</b> <code>{html.escape(active_domain)}</code>\n"
                    f"📜 <b>Detay:</b>\n"
                    f"<blockquote>{html.escape(decision_summary)}</blockquote>\n\n"
                    f"⚠️ <i>Listede geçiş yapılacak başka domain kalmadı. Lütfen <code>/listedegistir yeni-site.com</code> ile yeni adres tanımlayın.</i>"
                )
                slack_alert = (
                    f"🚨 *DİKKAT: TÜM DOMAİN LİSTESİ TÜKENDİ!*\n\n"
                    f"🚫 *Son Engellenen Site:* `{active_domain}`\n"
                    f"📜 *Detay:* {decision_summary}\n"
                    f"⚠️ _Lütfen Telegram üzerinden yeni domain tanımlayın._"
                )

            await asyncio.gather(
                broadcast_telegram(context.bot, alert_text),
                send_slack_message(slack_alert),
            )


# ==========================================
# 🟢 YARIM SAATTE BİR "TEMİZ / SORUNSUZ" RAPORU
# ==========================================
async def periodic_heartbeat_job(context: ContextTypes.DEFAULT_TYPE):
    """Her 30 dakikada bir Telegram ve Slack'e sistem durum raporu gönderir."""
    active_item = domain_manager.get_active_item()
    if not active_item:
        return

    active_dom = active_item.domain
    last_check = active_item.last_checked_at or datetime.now(TR_TZ).strftime("%d.%m.%Y %H:%M:%S")
    interval_desc = _format_interval(settings.CHECK_INTERVAL_SECONDS)

    if last_check_status["ok"]:
        status_title = "🟢 <b>PERİYODİK DURUM RAPORU (TEMİZ)</b>"
        status_line = "✅ <b>Durum:</b> Sorunsuz / Erişim Engeli Bulunmuyor"
        slack_report = (
            f"🟢 *PERİYODİK DURUM RAPORU (TEMİZ)*\n"
            f"🌐 *Aktif Domain:* `{active_dom}` | ✅ Sorunsuz / Erişim Engeli Yok\n"
            f"⏱️ *Kontrol:* {interval_desc} | 🕒 *Son Kontrol:* {last_check}"
        )
    else:
        err_text = str(last_check_status["error"] or "Bilinmeyen hata")
        status_title = "🟡 <b>PERİYODİK DURUM RAPORU (SORGULAMA HATASI)</b>"
        status_line = f"⚠️ <b>Son Sorgu Hatası:</b> <code>{html.escape(err_text)}</code>"
        slack_report = (
            f"🟡 *PERİYODİK DURUM RAPORU (SORGULAMA HATASI)*\n"
            f"🌐 *Aktif Domain:* `{active_dom}` | ⚠️ `{err_text}`\n"
            f"🕒 *Son Kontrol:* {last_check}"
        )

    report_text = (
        f"{status_title}\n\n"
        f"🌐 <b>Aktif Takipteki Domain:</b> <code>{html.escape(active_dom)}</code>\n"
        f"{status_line}\n"
        f"⏱️ <b>Arka Plan Kontrolü:</b> {interval_desc}\n"
        f"🕒 <b>Son Kontrol Saati:</b> {last_check}\n\n"
        f"ℹ️ <i>Sistem 7/24 aralıksız taramaktadır. Herhangi bir erişim engeli tespit edildiği anda anında alarm verilip sıradaki domaine geçilecektir.</i>"
    )

    await asyncio.gather(
        broadcast_telegram(context.bot, report_text),
        send_slack_message(slack_report),
    )


# ==========================================
# 💬 TELEGRAM KOMUTLARI
# ==========================================
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Karşılama ve komut listesi."""
    if not await _require_auth(update):
        return
    msg = update.effective_message
    if not msg:
        return

    user = update.effective_user
    first_name = html.escape(user.first_name) if user else "Kullanıcı"
    active_dom = domain_manager.get_active_domain() or "Tanımlı Değil"
    interval_desc = _format_interval(settings.CHECK_INTERVAL_SECONDS)

    text = (
        f"👋 <b>Merhaba {first_name}!</b>\n\n"
        f"Bu bot, sıralı alan adı listenizi 7/24 takip eder.\n"
        f"Mevcut domain engellendiği anda <b>sıradaki domaine geçer (+1)</b> ve Telegram ile Slack üzerinden anında haber verir.\n\n"
        f"🟢 <b>Aktif Takipteki Domain:</b> <code>{html.escape(active_dom)}</code>\n"
        f"⏱️ <b>Arka Plan Kontrolü:</b> {interval_desc}\n"
        f"📢 <b>Düzenli Durum Raporu:</b> Her {settings.HEARTBEAT_INTERVAL_MINUTES} dakikada bir\n\n"
        f"📌 <b>Kullanabileceğiniz Komutlar:</b>\n"
        f"• <b>/kontrol &lt;site.com&gt;</b> (veya <b>/sorgu &lt;site.com&gt;</b>) - İstediğin domaini anlık sorgular (listeyi bozmaz).\n"
        f"• <b>/kontrol</b> - Aktif takipteki domaini hemen sorgular.\n"
        f"• <b>/listedegistir &lt;site1.com&gt; [site2.com ...]</b> - Düzenli kontrol listesini tamamen yeniler.\n"
        f"• <b>/gec</b> - Sıradaki domaine (+1) geçer.\n"
        f"• <b>/gec &lt;site.com&gt;</b> / <b>/degistir &lt;site.com&gt;</b> - Aktif domaini anında değiştirir.\n"
        f"• <b>/ekle &lt;site.com&gt;</b> - Mevcut listenin sonuna yedek domain ekler.\n"
        f"• <b>/durum</b> - Aktif takip durumunu gösterir.\n"
        f"• <b>/liste</b> - Domain kuyruğunu listeler.\n"
        f"• <b>/id</b> - Bu sohbetin veya grubun Chat ID'sini verir."
    )
    await msg.reply_text(text, parse_mode=ParseMode.HTML)


async def durum_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Mevcut takip durumunu gösterir."""
    if not await _require_auth(update):
        return
    msg = update.effective_message
    if not msg:
        return

    active_item = domain_manager.get_active_item()
    total_count = len(domain_manager.domains)
    active_idx = domain_manager.active_index + 1 if active_item else 0

    if not active_item:
        await msg.reply_text(
            "⚠️ Takip edilecek aktif bir domain bulunamadı.\n"
            "Yeni liste tanımlamak için: <code>/listedegistir tombet520.com</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    last_check = active_item.last_checked_at or "Henüz yapılmadı"
    interval_desc = _format_interval(settings.CHECK_INTERVAL_SECONDS)
    slack_state = "Aktif ✅" if settings.SLACK_WEBHOOK_URL else "Kapalı"
    health_line = "✅ Sorunsuz" if last_check_status["ok"] else f"⚠️ {html.escape(str(last_check_status['error']))}"

    text = (
        f"📊 <b>OTOMATİK TAKİP DURUMU</b>\n\n"
        f"🟢 <b>Aktif Takipteki Domain:</b> <code>{html.escape(active_item.domain)}</code>\n"
        f"📍 <b>Sıra:</b> {active_idx} / {total_count}\n"
        f"🩺 <b>Son Kontrol Sonucu:</b> {health_line}\n"
        f"🕒 <b>Son Kontrol:</b> {last_check}\n"
        f"⏱️ <b>Kontrol Aralığı:</b> {interval_desc}\n"
        f"📢 <b>Temiz Raporu:</b> Her {settings.HEARTBEAT_INTERVAL_MINUTES} dakikada bir\n"
        f"💬 <b>Slack Bildirimi:</b> {slack_state}\n\n"
        f"<i>Hemen denetlemek için: /kontrol</i>"
    )
    await msg.reply_text(text, parse_mode=ParseMode.HTML)


async def liste_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Domain listesini 4096 karakter sınırını aşmadan akıllı pencereyle listeler."""
    if not await _require_auth(update):
        return
    msg = update.effective_message
    if not msg:
        return

    items = domain_manager.get_all_summary()
    if not items:
        await msg.reply_text(
            "📋 Liste şu an boş. Eklemek için: <code>/listedegistir siteadi.com</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    total = len(items)
    start_idx = max(0, domain_manager.active_index - 8)
    end_idx = min(total, domain_manager.active_index + 21)

    lines = [f"📋 <b>DOMAİN TAKİP LİSTESİ (Toplam: {total})</b>\n"]
    if start_idx > 0:
        lines.append(f"<i>...önceki {start_idx} kayıt gizlendi...</i>")

    for idx in range(start_idx, end_idx):
        it = items[idx]
        num = idx + 1
        dom = html.escape(it["domain"])
        st = it["status"]
        if st == "active":
            lines.append(f"<b>{num}.</b> 🟢 <code>{dom}</code> <b>[AKTİF TAKİPTE]</b>")
        elif st == "blocked":
            lines.append(f"<b>{num}.</b> 🔴 <s>{dom}</s> <i>(Engellendi - {it.get('blocked_at', '')})</i>")
        elif st == "skipped":
            lines.append(f"<b>{num}.</b> ⚪ <s>{dom}</s> <i>(Atlandı)</i>")
        else:
            lines.append(f"<b>{num}.</b> ⏳ <code>{dom}</code> <i>(Sırada bekliyor)</i>")

    if end_idx < total:
        lines.append(f"<i>...ve sırada {total - end_idx} domain daha...</i>")

    await msg.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def kontrol_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Anlık manuel kontrol:
    - /kontrol <site.com> -> İstediğin domaini listeden bağımsız anında sorgular.
    - /kontrol -> Aktif takipteki domaini beklemeden hemen sorgular.
    """
    if not await _require_auth(update):
        return
    msg = update.effective_message
    if not msg:
        return

    if context.args:
        clean_dom = BTKService.clean_domain(context.args[0])
        if not BTKService.is_valid_domain(clean_dom):
            await msg.reply_text(
                "❌ Geçersiz alan adı formatı.\n"
                "<b>Örnek:</b> <code>/kontrol tombet521.com</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        wait_msg = await msg.reply_text(
            f"🔍 <b>{html.escape(clean_dom)}</b> için anlık TİB/BTK sorgusu yapılıyor...",
            parse_mode=ParseMode.HTML,
        )
        result = await btk_service.query_domain(clean_dom)
        response_text = format_result_message(result)
        await wait_msg.edit_text(response_text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        return

    active_domain = domain_manager.get_active_domain()
    if not active_domain:
        await msg.reply_text(
            "⚠️ Takipte aktif bir domain yok.\n"
            "Belirli bir siteyi sorgulamak için: <code>/kontrol siteadi.com</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    wait_msg = await msg.reply_text(
        f"🔍 <b>{html.escape(active_domain)}</b> için hemen TİB/BTK sorgusu yapılıyor...",
        parse_mode=ParseMode.HTML,
    )

    async with _get_check_lock():
        current_active = domain_manager.get_active_domain()
        if not current_active:
            await wait_msg.edit_text("⚠️ Takipte aktif bir domain kalmadı.")
            return

        result = await btk_service.query_domain(current_active)
        domain_manager.update_last_checked(expected_domain=current_active)

        if result.error:
            last_check_status["ok"] = False
            last_check_status["error"] = result.error
            response_text = format_result_message(result)
        elif result.has_decision:
            next_domain = domain_manager.mark_blocked_and_advance(
                result.raw_message, expected_domain=current_active
            )
            await sync_state_to_telegram(context.bot)
            last_check_status["ok"] = False
            last_check_status["error"] = "Yeni domain için ilk kontrol bekleniyor"
            response_text = (
                f"🚨 <b>ERİŞİM ENGELİ TESPİT EDİLDİ!</b>\n\n"
                f"🚫 <b>Engellenen Site:</b> <code>{html.escape(current_active)}</code>\n"
                f"📜 <b>Detay:</b>\n"
                f"<blockquote>{html.escape(result.raw_message)}</blockquote>\n\n"
                f"🔄 <b>YENİ AKTİF DOMAİN:</b> <code>{html.escape(next_domain or 'Liste Bitti')}</code>"
            )
            await send_slack_message(
                f"🚨 *MANUEL KONTROLDE ENGEL TESPİT EDİLDİ!*\n"
                f"🚫 *Engellenen:* `{current_active}`\n"
                f"🔄 *Yeni Aktif Domain:* `{next_domain or 'Liste Bitti'}`"
            )
        else:
            last_check_status["ok"] = True
            last_check_status["error"] = None
            response_text = format_result_message(result)

    await wait_msg.edit_text(response_text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


async def sorgu_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Listeden bağımsız tek seferlik manuel sorgu (/kontrol <site.com> kısayolu)."""
    if not await _require_auth(update):
        return
    msg = update.effective_message
    if not msg:
        return

    if not context.args:
        await msg.reply_text(
            "⚠️ Lütfen sorgulamak istediğiniz siteyi belirtin.\n"
            "<b>Örnek:</b> <code>/sorgu tombet521.com</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    await kontrol_command(update, context)


async def listedegistir_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Düzenli arka plan kontrol listesini tamamen değiştirir.
    Tek domain veya boşluk/virgül/satır ile ayrılmış liste kabul eder.
    """
    if not await _require_auth(update):
        return
    msg = update.effective_message
    if not msg:
        return

    raw_text = msg.text or ""
    parts = raw_text.split(None, 1)
    body = parts[1].strip() if len(parts) > 1 else ""

    if not body:
        await msg.reply_text(
            "⚠️ Lütfen yeni takip listesini yazın.\n\n"
            "<b>Tek başlangıç domaini:</b>\n"
            "<code>/listedegistir tombet525.com</code>\n\n"
            "<b>Veya sıralı liste (boşlukla ya da alt alta):</b>\n"
            "<code>/listedegistir tombet525.com tombet526.com tombet527.com</code>\n\n"
            "<i>Not: Tek domain yazsanız bile engellendiğinde otomatik +1 artırarak devam eder.</i>",
            parse_mode=ParseMode.HTML,
        )
        return

    tokens = [t.strip() for t in re.split(r"[\s,;]+", body) if t.strip()]
    valid_domains = []
    invalid_tokens = []

    for tok in tokens:
        clean_dom = BTKService.clean_domain(tok)
        if BTKService.is_valid_domain(clean_dom):
            if clean_dom not in valid_domains:
                valid_domains.append(clean_dom)
        else:
            invalid_tokens.append(tok)

    if not valid_domains:
        await msg.reply_text(
            "❌ Geçerli bir alan adı bulunamadı.\n"
            "<b>Örnek:</b> <code>/listedegistir tombet525.com tombet526.com</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    active_dom = domain_manager.replace_list(valid_domains)
    last_check_status["ok"] = False
    last_check_status["error"] = "Yeni liste için ilk kontrol bekleniyor"

    await asyncio.gather(
        sync_state_to_telegram(context.bot),
        send_slack_message(
            f"🔄 *DÜZENLİ KONTROL LİSTESİ GÜNCELLENDİ*\n"
            f"🟢 *Yeni Aktif Domain:* `{active_dom}` | 📋 *Toplam:* {len(valid_domains)} domain"
        ),
    )

    preview_list = "\n".join(
        f"{'🟢' if i == 0 else '⏳'} <code>{html.escape(d)}</code>"
        for i, d in enumerate(valid_domains[:10])
    )
    extra = f"\n<i>...ve {len(valid_domains) - 10} domain daha</i>" if len(valid_domains) > 10 else ""
    warn = (
        f"\n\n⚠️ <i>Geçersiz olduğu için atlananlar: {', '.join(html.escape(x) for x in invalid_tokens)}</i>"
        if invalid_tokens
        else ""
    )

    await msg.reply_text(
        f"✅ <b>DÜZENLİ KONTROL LİSTESİ GÜNCELLENDİ!</b>\n\n"
        f"🟢 <b>Yeni Aktif Domain:</b> <code>{html.escape(active_dom)}</code>\n"
        f"📋 <b>Toplam Liste ({len(valid_domains)} adet):</b>\n"
        f"{preview_list}{extra}{warn}\n\n"
        f"ℹ️ <i>Arka plan taraması hemen <code>{html.escape(active_dom)}</code> ile devam edecek.</i>",
        parse_mode=ParseMode.HTML,
    )


async def ekle_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Kuyruğun sonuna yeni bir domain ekler."""
    if not await _require_auth(update):
        return
    msg = update.effective_message
    if not msg:
        return

    if not context.args:
        await msg.reply_text(
            "⚠️ Lütfen eklenecek domaini belirtin.\n"
            "<b>Örnek:</b> <code>/ekle tombet531.com</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    clean_dom = BTKService.clean_domain(context.args[0])
    if not BTKService.is_valid_domain(clean_dom):
        await msg.reply_text("❌ Geçersiz alan adı formatı.")
        return

    if domain_manager.add_domain(clean_dom):
        await sync_state_to_telegram(context.bot)
        await msg.reply_text(
            f"✅ <code>{html.escape(clean_dom)}</code> sıraya eklendi!\n"
            f"Listeyi görmek için: /liste",
            parse_mode=ParseMode.HTML,
        )
    else:
        await msg.reply_text(
            f"ℹ️ <code>{html.escape(clean_dom)}</code> zaten aktif/bekleyen listede mevcut.",
            parse_mode=ParseMode.HTML,
        )


async def gec_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Manuel geçiş komutu:
    - /gec -> Mevcut aktif domaini atlayıp sıradaki domaine (+1) geçer.
    - /gec <site.com> -> Doğrudan belirtilen domaine geçiş yapar.
    """
    if not await _require_auth(update):
        return
    msg = update.effective_message
    if not msg:
        return

    current = domain_manager.get_active_domain()

    if context.args:
        clean_dom = BTKService.clean_domain(context.args[0])
        if not BTKService.is_valid_domain(clean_dom):
            await msg.reply_text(
                "❌ Geçersiz alan adı formatı.\n"
                "<b>Örnek:</b> <code>/gec tombet525.com</code>",
                parse_mode=ParseMode.HTML,
            )
            return

        new_dom = domain_manager.switch_to_domain(clean_dom)
        last_check_status["ok"] = False
        last_check_status["error"] = "Yeni domain için ilk kontrol bekleniyor"

        await asyncio.gather(
            sync_state_to_telegram(context.bot),
            send_slack_message(
                f"🔄 *AKTİF DOMAİN MANUEL DEĞİŞTİRİLDİ*\n"
                f"⏭️ *Önceki:* `{current or '-'}` → 🟢 *Yeni Aktif:* `{new_dom}`"
            ),
        )

        prev_info = f"⏭️ Önceki: <code>{html.escape(current)}</code>\n" if current and current != new_dom else ""
        await msg.reply_text(
            f"{prev_info}"
            f"🔄 <b>Yeni Aktif Domain:</b> <code>{html.escape(new_dom)}</code>\n"
            f"ℹ️ <i>Arka plan taraması artık bu domain üzerinden devam edecek. Hemen denetlemek için: /kontrol</i>",
            parse_mode=ParseMode.HTML,
        )
        return

    next_dom = domain_manager.force_skip_to_next()
    if next_dom:
        last_check_status["ok"] = False
        last_check_status["error"] = "Yeni domain için ilk kontrol bekleniyor"
        await asyncio.gather(
            sync_state_to_telegram(context.bot),
            send_slack_message(
                f"⏭️ *MANUEL GEÇİŞ YAPILDI*\n"
                f"⚪ *Atlanan:* `{current or '-'}` → 🟢 *Yeni Aktif:* `{next_dom}`"
            ),
        )
        await msg.reply_text(
            f"⏭️ <code>{html.escape(current or '-')}</code> atlandı.\n"
            f"👉 <b>Yeni Aktif Domain:</b> <code>{html.escape(next_dom)}</code>",
            parse_mode=ParseMode.HTML,
        )
    else:
        await msg.reply_text("⚠️ Sıradaki domain kalmadı veya liste bitti.")


async def degistir_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Belirtilen farklı bir domaine geçiş yapar (/gec <site.com> kısayolu)."""
    if not await _require_auth(update):
        return
    msg = update.effective_message
    if not msg:
        return

    if not context.args:
        await msg.reply_text(
            "⚠️ Lütfen geçmek istediğiniz domaini yazın.\n"
            "<b>Örnek:</b> <code>/degistir tombet525.com</code>\n"
            "<i>(Sadece bir sonrakine geçmek için /gec yazabilirsiniz)</i>",
            parse_mode=ParseMode.HTML,
        )
        return
    await gec_command(update, context)


async def id_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Bu sohbetin veya grubun Chat ID'sini verir (yeni grup kurulumu için her yerde çalışır)."""
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat:
        return

    await msg.reply_text(
        f"🆔 <b>Bu Sohbetin / Grubun Chat ID'si:</b> <code>{chat.id}</code>\n\n"
        f"<i>Bildirimleri buraya almak için Render Environment Variables içindeki "
        f"<code>NOTIFICATION_CHAT_ID</code> değerine bu ID'yi yazın "
        f"(birden fazla sohbet/grup için virgülle ayırabilirsiniz).</i>",
        parse_mode=ParseMode.HTML,
    )


async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Geçici Telegram ağ hatalarını temiz loglar, botun çökmesini önler."""
    err = context.error
    if isinstance(err, (TimedOut, NetworkError)):
        logger.warning(f"Geçici Telegram ağ hatası: {err}")
    else:
        logger.error(f"Beklenmeyen bot hatası: {err}", exc_info=err)


# ==========================================
# 🌐 SAĞLIK KONTROL HTTP SUNUCUSU (RENDER / UPTIMEROBOT)
# ==========================================
class HealthCheckHandler(BaseHTTPRequestHandler):
    """Render ve UptimeRobot (GET + HEAD) için HTTP 200 dönen canlılık sunucusu."""

    def _build_body(self) -> bytes:
        item = domain_manager.get_active_item()
        active_domain = item.domain if item else "Belirtilmemiş"
        last_check = item.last_checked_at if (item and item.last_checked_at) else "Henüz yapılmadı"
        blocked_count = sum(1 for d in domain_manager.domains if d.status == "blocked")

        return (
            f"🛡️ BTK / TİB.ZONE Domain Monitor Bot\n"
            f"----------------------------------------\n"
            f"Status: RUNNING (24/7 Active)\n"
            f"Active Monitored Domain: {active_domain}\n"
            f"Blocked Domains Count: {blocked_count}\n"
            f"Last Checked: {last_check}\n"
            f"Slack Notifications: {'ENABLED' if settings.SLACK_WEBHOOK_URL else 'DISABLED'}\n"
            f"Port: {self.server.server_port}\n"
        ).encode("utf-8")

    def do_HEAD(self):
        """UptimeRobot ücretsiz monitörlerinin varsayılan HEAD isteklerini 200 OK ile karşılar."""
        body = self._build_body()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()

    def do_GET(self):
        body = self._build_body()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


def start_health_server(port: Optional[int] = None) -> None:
    """Render/Docker port sağlık sunucusunu arka planda çok iş parçacıklı olarak başlatır."""
    if port is None:
        port = int(os.environ.get("PORT", 7860))
    try:
        server = ThreadingHTTPServer(("0.0.0.0", port), HealthCheckHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        logger.info(f"✅ Sağlık sunucusu 0.0.0.0:{port} portunda başlatıldı (GET & HEAD).")
    except Exception as e:
        logger.warning(f"Sağlık sunucusu başlatılamadı ({port}): {e}")


async def post_init(application) -> None:
    """Kalıcı takip hafızasını geri yükler ve Telegram komut menüsünü kaydeder."""
    await restore_state_from_telegram(application.bot)
    commands = [
        BotCommand("kontrol", "Anlık kontrol: /kontrol veya /kontrol site.com"),
        BotCommand("listedegistir", "Düzenli takip listesini yenile: /listedegistir site1.com ..."),
        BotCommand("durum", "Aktif takip edilen domaini ve son kontrolü gör"),
        BotCommand("liste", "Domain kuyruğunu listele"),
        BotCommand("gec", "Sıradakine geç veya /gec site.com ile değiştir"),
        BotCommand("ekle", "Mevcut listenin sonuna domain ekle"),
        BotCommand("sorgu", "Listeden bağımsız tek seferlik sorgu"),
        BotCommand("id", "Sohbet veya grup Chat ID'sini öğren"),
    ]
    try:
        await application.bot.set_my_commands(commands)
    except Exception as e:
        logger.warning(f"Telegram komut menüsü güncellenemedi: {e}")


def main() -> None:
    """Bot uygulamasını ve arka plan görevlerini başlatır."""
    start_health_server()

    if not settings.TELEGRAM_BOT_TOKEN:
        logger.error("HATA: TELEGRAM_BOT_TOKEN tanımlanmamış!")
        print("\n[!] LÜTFEN .env VEYA RENDER AYARLARINA TELEGRAM_BOT_TOKEN DEĞERİNİ YAZIN!\n")
        sys.exit(1)

    app = ApplicationBuilder().token(settings.TELEGRAM_BOT_TOKEN).post_init(post_init).build()

    # Hata yöneticisi
    app.add_error_handler(global_error_handler)

    # Komut Yöneticileri
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("durum", durum_command))
    app.add_handler(CommandHandler("liste", liste_command))
    app.add_handler(CommandHandler("kontrol", kontrol_command))
    app.add_handler(CommandHandler("listedegistir", listedegistir_command))
    app.add_handler(CommandHandler("takip", listedegistir_command))
    app.add_handler(CommandHandler("ekle", ekle_command))
    app.add_handler(CommandHandler("gec", gec_command))
    app.add_handler(CommandHandler("degistir", degistir_command))
    app.add_handler(CommandHandler("id", id_command))
    app.add_handler(CommandHandler("sorgu", sorgu_command))

    # 1. Görev: Arka Planda Sessiz Denetim (Her 60 saniyede bir)
    app.job_queue.run_repeating(
        check_active_domain_job,
        interval=settings.CHECK_INTERVAL_SECONDS,
        first=5,
        name="btk_periodic_check",
    )

    # 2. Görev: Düzenli Durum Raporu (Her 30 dakikada bir Telegram + Slack)
    heartbeat_seconds = settings.HEARTBEAT_INTERVAL_MINUTES * 60
    app.job_queue.run_repeating(
        periodic_heartbeat_job,
        interval=heartbeat_seconds,
        first=60,
        name="btk_heartbeat_report",
    )

    logger.info(
        f"Bot hazır. Kontrol: {settings.CHECK_INTERVAL_SECONDS} sn | "
        f"Rapor: {settings.HEARTBEAT_INTERVAL_MINUTES} dk | "
        f"Slack: {'Aktif' if settings.SLACK_WEBHOOK_URL else 'Kapalı'}"
    )
    app.run_polling(drop_pending_updates=False)


if __name__ == "__main__":
    main()
