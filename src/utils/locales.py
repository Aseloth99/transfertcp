"""TransferTCP çoklu dil (TR / EN) yerelleştirme modülü."""

from __future__ import annotations

import locale
import os
import sys
from typing import Any

LOCALES: dict[str, dict[str, str]] = {
    "tr": {
        "app_title": "TransferTCP",
        "file": "Dosya",
        "view": "Görünüm",
        "help": "Yardım",
        "send_file": "Dosya Gönder",
        "send_folder": "Klasör Gönder",
        "settings": "Ayarlar",
        "exit": "Çıkış",
        "history": "Transfer Geçmişi",
        "theme": "Tema",
        "theme_system": "Sistem",
        "theme_dark": "Koyu",
        "theme_light": "Açık",
        "minimize": "Simge Durumuna Küçült",
        "about": "Hakkında",
        "quick_connect": "Hızlı Bağlantı",
        "drag_drop_text": "Dosyaları veya klasörleri buraya sürükleyin",
        "select_file": "Dosya Seç",
        "select_folder": "Klasör Seç",
        "clear_list": "Listeyi Temizle",
        "list_cleared": "{n} transfer temizlendi",
        "list_already_clean": "Liste zaten temiz",
        "cancel_all_transfers": "Gönderimleri İptal Et",
        "clear_history": "Transfer Geçmişini Temizle",
        "history_cleared": "Transfer geçmişi temizlendi",
        "devices": "Cihazlar",
        "search_devices": "Cihaz Ara…",
        "transfers": "Transferler",
        "filter_all": "Tümü",
        "filter_active": "Devam Eden",
        "filter_completed": "Tamamlanan",
        "filter_failed": "Başarısız",
        "status_waiting": "Bağlantı bekleniyor…",
        "status_scanning": "Cihazlar taranıyor…",
        "refresh_network": "Ağı Yenile",
        "status_saved": "✓ Ayarlar kaydedildi",
        "tray_show": "Göster",
        "tray_hide": "Gizle",
        "tray_quit": "Çıkış",
        "tray_update_now": "Güncelle · v{version}",
        "open_file": "Dosyayı Aç",
        "show_in_folder": "Klasörde Göster",
        "retry": "Tekrar Dene",
        "cancel": "İptal",
        "remove_from_list": "Listeden Kaldır",
        "menu_pause": "Duraklat",
        "menu_resume": "Sürdür",
        "retry_sender_only": "Bu dosyayı gönderen taraf yeniden gönderebilir",
        "retry_folder_item": "Klasördeki dosya için klasörü yeniden gönderin",
        "settings_title": "Ayarlar",
        "tab_general": "Genel",
        "tab_transfer": "Transfer",
        "tab_appearance": "Görünüm",
        "tab_advanced": "Ağ ve Gelişmiş",
        "device_name": "Cihaz Adı",
        "computer_name": "Bilgisayar Adı",
        "local_ip": "Yerel IP",
        "device_visible_hint": "Bu ad, aynı ağdaki diğer cihazlarda görünür.",
        "add_device": "Cihaz Ekle",
        "add_device_tooltip": "IP adresiyle cihaz ekle (farklı ağlar için)",
        "manual_device_title": "IP ile Cihaz Ekle",
        "manual_device_hint": "Yayın (broadcast) kapalı ağlarda karşı cihazın IP adresini girin. İki cihazda da program açık olmalı.",
        "device_alias": "Görünen Ad",
        "device_alias_placeholder": "Örn. Ofis Bilgisayarı",
        "port_hint": "1024–65535 arasında bir port",
        "invalid_ip": "Geçerli bir IP adresi girin (örn: 192.168.1.42).",
        "device_unreachable": "{ip} adresine ulaşılamadı. IP ve portu kontrol edip tekrar deneyin.",
        "probing_device": "{ip} aranıyor…",
        "local_device_info": "Bu cihaz: {name} · {ip}:{port}",
        "device_online": "Çevrimiçi",
        "device_offline": "Çevrimdışı",
        "drop_target_none": "Önce soldan bir cihaz seçin",
        "drop_target_offline": "{name} çevrimdışı",
        "drop_target_ready": "Hedef: {name} · {ip}",
        "transfers_empty_title": "Henüz transfer yok",
        "transfers_empty_hint": "Soldan bir cihaz seçin, sonra dosya veya klasörleri yukarıdaki alana bırakın.",
        "empty_devices_title": "Henüz cihaz yok",
        "empty_devices_hint": "Aynı ağdaki cihazlar otomatik görünür. Farklı ağdaysanız IP ile ekleyin.",
        "auto_start": "Açılışta Başlat",
        "start_minimized": "Tepside Simge Durumunda Başlat",
        "show_notifications": "Masaüstü Bildirimlerini Göster",
        "play_sounds": "Transfer Seslerini Çal",
        "download_folder": "İndirme Klasörü",
        "browse": "Gözat…",
        "port": "Transfer Portu",
        "auto_open": "Transfer Bitince Dosyayı Otomatik Aç",
        "overwrite_existing": "Aynı Adlı Dosyanın Üzerine Yaz",
        "language": "Dil",
        "enable_logging": "Günlük Tutmayı Etkinleştir",
        "log_level": "Günlük Düzeyi",
        "auto_update": "Güncellemeleri Otomatik Kontrol Et",
        "check_now": "Kontrol Et",
        "update_pill": "Güncelle · v{version}",
        "update_pill_tip": "Yeni sürüm v{version} hazır; ayrıntılar ve kurulum için tıklayın",
        "update_status_current": "Güncel · v{version}",
        "update_status_failed": "Güncelleme kontrol edilemedi",
        "auto_update_install": "Güncellemeleri Otomatik Kur",
        "update_auto_failed": "Güncelleme tamamlanamadı; başlıktaki ↑ simgesinden, Ayarlar'dan ya da tepsi menüsünden yeniden deneyebilirsiniz.",
        "title_update_name": "Güncelle",
        "save": "Kaydet",
        "reset_defaults": "Varsayılanlara Sıfırla",
        "online": "Çevrimiçi",
        "offline": "Çevrimdışı",
        "ip_address": "IP Adresi",
        "status_transfer_complete": "Transfer Tamamlandı",
        "status_transfer_failed": "Transfer Hatası",
        "about_title": "TransferTCP Hakkında",
        "about_tagline": "Modern ve hızlı dosya transfer programı",
        "about_features": "Özellikler",
        "about_feature_discovery": "Otomatik cihaz keşfi",
        "about_feature_bidirectional": "Çift yönlü transfer",
        "about_feature_controls": "Duraklat / Devam et / İptal",
        "about_feature_fast": "Basit ve hızlı aktarım",
        "about_feature_e2ee": "Uçtan uca şifreli güvenli transfer",
        "port_changed": "Port {old} kullanılamadı, {new} ile devam ediliyor",
        "ok": "Tamam",
        "yes": "Evet",
        "no": "Hayır",
        "security": "Güvenlik",
        "encryption_enabled": "Uçtan Uca Şifreleme (TLS 1.3)",
        "accept_from_anyone": "Herkesten Soru Sormadan Dosya Kabul Et",
        "accept_from_anyone_hint": "Kapalıysa gelen gönderimin dosya listesi onayınıza sunulur (güvenilen cihazlar ayarlarına göre sormadan kabul edilir).",
        "your_fingerprint": "Bu cihazın donanım kimliği:",
        "clear_trusted": "Güvenilen Cihazları Temizle",
        "trusted_count": "{count} güvenilen cihaz",
        "trusted_cleared": "Güvenilen cihaz listesi temizlendi.",
        "trusted_clear_confirm": "Tüm güvenilen cihazlar unutulsun mu? Sonraki transferlerde yeniden onay istenecektir.",
        "trust_device_title": "Gelen Transfer",
        "trust_device_text": "{name} ({ip}) size dosya göndermek istiyor.\n\nBu cihazı güvenilir olarak kaydetmek ister misiniz?",
        "trust_device_fingerprint": "Kimlik: {fingerprint}",
        "trust_accept": "Kabul Et",
        "trust_reject": "Reddet",
        "trust_toast_title": "Gelen Transfer İsteği",
        "trust_timeout": "Cihaz onayı zaman aşımına uğradı.",
        "cert_changed_title": "Sertifika Değişti",
        "cert_changed_text": "{name} cihazının sertifikası değişti. Bu, cihazda yeniden kurulum veya farklı bir "
                             "Windows hesabı olabilir; ya da başka bir cihaz onun gibi davranıyor olabilir. Yeni "
                             "sertifikaya güvenip göndermeye devam edilsin mi?",
        "eta_seconds": "{n} sn",
        "eta_minutes": "{m} dk {s} sn",
        "eta_hours": "{h} sa {m} dk",
        "eta_left": "kaldı",
        "eta_about_minutes": "~{m} dk",
        "eta_about_hours": "~{h} sa",
        "eta_about_hours_minutes": "~{h} sa {m} dk",
        "group_device_settings": "Cihaz Ayarları",
        "group_startup": "Başlangıç",
        "group_notifications": "Bildirimler",
        "group_file_location": "Dosya Konumu",
        "group_network_settings": "Ağ Ayarları",
        "group_transfer_settings": "Transfer Ayarları",
        "chunk_size": "Parça Boyutu",
        "speed_limit": "Hız Sınırı",
        "speed_limit_suffix": " MB/s (0 = sınırsız)",
        "concurrent_transfers": "Eşzamanlı Transfer",
        "group_logging": "Günlük",
        "group_updates": "Güncellemeler",
        # Ayarlar (Lumina 1.3 düzeni): satır açıklamaları ve yeni gruplar
        "settings_lang_desc": "Uygulama dilini değiştirin.",
        "settings_theme_desc": "Arayüz temasını belirleyin.",
        "accent_desc": "Arayüzde kullanılan vurgu rengini seçin.",
        "auto_start_desc": "Oturum açtığınızda TransferTCP kendiliğinden başlar.",
        "start_minimized_desc": "Açılışta başlarken pencere gelmez; tepsi simgesinden açılır.",
        "show_notifications_desc": "Transferler, gelen metinler ve güncellemeler için masaüstü bildirimi gösterir.",
        "play_sounds_desc": "Transfer bitince ya da başarısız olunca kısa bir sistem sesi çalar.",
        "download_folder_desc": "Gelen dosyalar bu klasöre kaydedilir.",
        "port_desc": "Bu cihazın dosya almak için dinlediği TCP portu.",
        "chunk_size_desc": "Yalnızca şifresiz gönderimde kullanılır.",
        "speed_limit_desc": "Gönderim ve alım hızını dosya başına sınırlar.",
        "concurrent_transfers_desc": "Aynı anda en fazla bu kadar dosya gönderilir, gerisi sırada bekler.",
        "auto_open_desc": "Tek dosya kendi programıyla, birden çok dosya klasöründe açılır; programlar açılmaz.",
        "overwrite_existing_desc": "Kapalıysa gelen dosya yeni bir adla kaydedilir: ad (1).uzantı",
        "encryption_desc": "Dosyalar ve metinler TLS 1.3 ile şifrelenerek aktarılır.",
        "security_identity_group": "Kimlik ve Güven",
        "trusted_devices_title": "Güvenilen Cihazlar",
        "files_one": "{n} dosya",
        "files_many": "{n} dosya",
        "folders_one": "{n} klasör",
        "folders_many": "{n} klasör",
        "and_join": " ve ",
        "devices_count": "{n} cihaz",
        "incoming_title": "Gelen Gönderim",
        "incoming_one_file_text": "{name} size bir dosya göndermek istiyor",
        "incoming_files_text": "{name} size {count} dosya göndermek istiyor",
        "incoming_text_text": "{name} size bir metin göndermek istiyor",
        "incoming_device_line": "{ip} · Kimlik: {fingerprint}",
        "incoming_new_device": "Bu cihaz size ilk kez gönderiyor. Tanımıyorsanız reddedin.",
        "incoming_warn_cert": "Bu cihazın güvenlik sertifikası değişmiş. TransferTCP yeniden kurulduysa normaldir; değilse başka bir cihaz onun yerine geçiyor olabilir.",
        "incoming_warn_unverified": "Bu bağlantı cihazın kimliğini kanıtlamadı (eski sürüm ya da şifresiz bağlantı). Beklemiyorsanız reddedin.",
        "incoming_warn_mismatch": "Bu adreste daha önce başka bir cihaz vardı. Beklemiyorsanız reddedin.",
        "incoming_warn_moved": "Bu cihaz daha önce başka bir adresten güvenilmişti ve kimliğini henüz kanıtlamadı; başka bir cihaz onun adını kullanıyor olabilir. Beklemiyorsanız reddedin.",
        "incoming_grant_folder": "Kabul ederseniz bu klasörün geri kalanı (en çok {n} dosya daha) sorulmadan alınır.",
        "incoming_grant_window": "Gönderen cihaz eski bir sürüm: kabul ederseniz {seconds} saniye içinde bu cihazdan gelen en çok {n} dosya daha (toplam en çok {size}) sorulmadan alınır; programlar her zaman ayrıca sorulur.",
        "incoming_note_first_proof": "Bu cihaz daha önceki bir sürümle güvenilmişti ve kimliğini ilk kez kanıtlıyor. Kabul ederseniz kimliği kaydedilir; bundan sonra sormadan kabul etmek için kutuyu işaretleyin.",
        "incoming_note_no_proof": "Bu cihaz eski bir sürüm kullanıyor ve kimliğini kanıtlayamıyor; gönderimleri her seferinde sorulur.",
        "incoming_more": "+{n} öğe daha",
        "incoming_total": "Toplam: {total}",
        "incoming_always_new": "Bu cihaza güven ve bundan sonra sormadan kabul et",
        "incoming_always_known": "Bu cihazdan bundan sonra sormadan kabul et",
        "incoming_timeout_hint": "Yanıt verilmezse 2 dakika sonra reddedilir.",
        "trusted_manage": "Yönet",
        "trusted_dialog_hint": "Bu cihazlar size dosya gönderebilir. «Sormadan Kabul Et» kapalıysa her gönderimde dosya listesi onayınıza sunulur. Kaldırılan cihaz bir sonraki gönderiminde yeniden onay ister.",
        "trusted_empty": "Henüz güvenilen cihaz yok. Bir cihazdan gelen ilk gönderimi kabul ettiğinizde burada görünür.",
        "trusted_auto_accept": "Sormadan Kabul Et",
        "trusted_auto_accept_tip": "Açıksa bu cihazın gönderdiği dosyalar size sorulmadan alınır.",
        "trusted_auto_accept_unpinned_tip": "Bu cihaz kimliğini kanıtladığında (bir sonraki onayınızda) açılabilir.",
        "trusted_remove": "Güvenilenlerden Kaldır",
        "trusted_remove_all": "Tümünü Kaldır",
        "trusted_identity": "Kimlik: {fingerprint}",
        "trusted_last_seen": "Son: {time}",
        "trusted_cert_pinned": "Doğrulandı (sertifika sabit)",
        "trusted_cert_not_pinned": "Doğrulanmadı (sertifika henüz sabit değil)",
        "trusted_save_failed": "Değişiklik kaydedilemedi. Güvenilen cihazlar dosyası başka bir program tarafından kullanılıyor olabilir.",
        "send_picker_title": "TransferTCP ile Gönder",
        "send_picker_devices": "Hangi cihazlara?",
        "send_picker_empty": "Çevrimiçi cihaz aranıyor… Diğer bilgisayarda TransferTCP açık olmalı.",
        "send_picker_send": "Gönder",
        "send_picker_send_n": "{n} Cihaza Gönder",
        "send_picker_missing": "Gönderilecek dosya bulunamadı (taşınmış ya da silinmiş olabilir).",
        "drop_target_many": "Hedef: {n} cihaz · {names}",
        "drop_target_all_offline": "Seçili {n} cihazın hepsi çevrimdışı",
        "drop_target_skipped": "{n} çevrimdışı cihaz atlanır",
        "status_awaiting_receiver": "Alıcının onayı bekleniyor…",
        "transfer_info_verified": "✓ Tamamlandı · {device} · SHA-256 doğrulandı",
        "integrity_tooltip": "SHA-256: {hash}\nGönderen ve alan bilgisayardaki özet aynı: dosya bozulmadan ulaştı.",
        "copy_sha256": "SHA-256'yı Kopyala",
        "sha256_copied": "SHA-256 özeti kopyalandı",
        "group_explorer": "Dosya Gezgini",
        "shell_menu": "Sağ Tık Menüsüne Ekle",
        "shell_menu_desc": "Dosya ve klasörlere sağ tıklayınca «TransferTCP ile Gönder» çıkar; birden çok öğe için «Gönder» menüsünde TransferTCP olur.",
        "shell_menu_verb": "TransferTCP ile Gönder",
        "shell_menu_failed": "Sağ tık menüsü değiştirilemedi.",
        "computer_name_desc": "İşletim sisteminin bu bilgisayara verdiği ad.",
        "local_ip_desc": "Diğer cihazlar bu adresle bağlanır.",
        "enable_logging_desc": "Sorunları incelemek için olaylar günlük dosyasına yazılır.",
        "log_level_desc": "Günlüğe yazılacak en düşük önem düzeyi.",
        "group_history": "Geçmiş",
        "group_incoming": "Gelen Dosyalar",
        "group_sending": "Hız ve Sıra",
        "tab_network": "Ağ",
        "tab_advanced_short": "Gelişmiş",
        "history_open": "Göster",
        "history_desc": "Gönderilen ve alınan dosyaların listesi.",
        "about_version_short": "Sürüm {}",
        "about_highlights": "Öne Çıkanlar",
        "checking_updates": "Kontrol ediliyor…",
        "select_download_folder": "İndirme Klasörünü Seç",
        "warning": "Uyarı",
        "autostart_failed": "Açılışta başlatma ayarı yapılamadı.",
        "drop_zone_text": "Dosyaları buraya\nsürükleyin veya",
        "window_minimize": "Küçült",
        "window_maximize": "Ekranı Kapla",
        "window_restore": "Geri Yükle",
        "window_close": "Kapat",
        "refresh": "Yenile",
        "refresh_devices_tooltip": "Cihazları Yenile",
        "devices_online_short": "{online}/{total} çevrimiçi",
        "devices_online_tip": "{total} cihazın {online} tanesi çevrimiçi",
        "context_send_file": "Dosya Gönder…",
        "context_remove_favorite": "Favorilerden Çıkar",
        "context_add_favorite": "Favorilere Ekle",
        "copy_ip": "IP'yi Kopyala",
        "ip_copied": "IP adresi kopyalandı: {ip}",
        "device_removed_toast": "{name} listeden kaldırıldı",
        "toast_undo": "Geri Al",
        "transfer_status_pending": "Bekliyor",
        "transfer_status_connecting": "Onay bekliyor",
        "transfer_status_transferring": "Aktarılıyor",
        "transfer_status_paused": "Duraklatıldı",
        "transfer_status_completed": "Tamamlandı",
        "transfer_status_failed": "Başarısız",
        "transfer_status_cancelled": "İptal Edildi",
        "transfer_status_unknown": "Bilinmiyor",
        "transfer_info_completed": "✓ Tamamlandı · {device}",
        "transfer_info_failed": "✕ Başarısız · {error}",
        "transfer_info_cancelled": "İptal Edildi · {device}",
        "status_pending_short": "Bekliyor…",
        "status_retrying": "Yeniden deneniyor…",
        "transfer_retrying": "Yeniden deneniyor ({n})…",
        "transfer_queued": "Sırada (aynı anda en fazla {n})",
        "status_waiting_approval": "Onay bekliyor…",
        "pause_tooltip": "Duraklat",
        "pause_local_tooltip": "Duraklat (sadece bu tarafta)",
        "cancel_tooltip": "İptal Et",
        "resume_tooltip": "Devam Et",
        "folder_default": "Klasör",
        "active_count": "{count} aktif",
        "stats_sent_received": "Gönderilen: {sent}  ·  Alınan: {received}",
        "update_available_title": "Güncelleme Mevcut",
        "update_version_heading": "TransferTCP Sürüm {version} Mevcut",
        "update_version_line": "Mevcut sürüm: {current} → Yeni sürüm: {new}",
        "update_notes": "Sürüm Notları",
        "update_available_plain": "Güncelleme mevcut.",
        "update_later": "Daha Sonra",
        "update_now": "Şimdi Güncelle",
        "update_downloading": "İndiriliyor…",
        "update_background_hint": "Bu pencereyi kapatabilirsiniz; indirme arka planda sürer, bitince güncelleme kurulur ve uygulama yeniden başlar.",
        "pct": "%{}",
        "update_downloaded_bytes": "{bytes} indirildi",
        "update_download_done": "İndirme tamamlandı",
        "update_installing": "Kuruluyor, lütfen bekleyin…",
        "update_restarting": "Kurulum tamamlandı. Uygulama yeniden başlatılıyor…",
        "update_check_title": "Güncelleme Kontrolü",
        "update_current": "TransferTCP güncel.\n\nMevcut sürüm: {version}",
        "update_check_failed_msg": "Güncelleme kontrol edilemedi.\nLütfen internet bağlantınızı kontrol edin.",
        "update_check_error": "Güncelleme kontrolü sırasında bir hata oluştu:\n{error}",
        "tray_update_tooltip": "TransferTCP - Güncelleme mevcut (v{version})",
        "update_size_line": "İndirme boyutu: {size}",
        "update_retry": "Tekrar Dene",
        "update_failed_inline": "Güncelleme tamamlanamadı: {error}",
        "update_installed_toast": "{app} v{version} sürümüne güncellendi.",
        "update_blocked_inline": "Şu anda {count} dosya aktarımı sürüyor. Aktarımlar bitince Şimdi Güncelle'ye yeniden basın.",
        "update_busy_inline": "Önceki indirme kapatılıyor; birkaç saniye sonra yeniden deneyin.",
        "update_after_transfers": "Aktarım Bitince Güncelle",
        "update_install_now": "Şimdi Kur",
        "update_busy_line": "{count} aktarım sürüyor: güncelleme aktarımlar bitince kurulur.",
        "update_waiting_line": "Güncelleme hazır: aktarımlar bitince kurulacak.",
        "update_stopping_line": "Güncelleme indirilince kurulacak; süren aktarımlar kesilecek.",
        "update_stop_title": "Aktarımlar Kesilsin mi?",
        "update_stop_text": "Güncellemeyi şimdi kurmak için süren {count} aktarım yarıda kesilecek. Yarım kalan dosyalar silinmez; aynı dosya yeniden gönderildiğinde kaldığı yerden devam edebilir.",
        "update_stop_yes": "Kes ve Güncelle",
        "update_stop_no": "Vazgeç",
        "update_wait_downloading": "Güncelleme indiriliyor · aktarımlar bitince kurulacak",
        "update_wait_ready": "Güncelleme hazır · aktarımlar bitince kurulacak",
        "update_wait_stopping": "Güncelleme indirilince hemen kurulacak",
        "update_wait_tip": "Güncelleme süren aktarımlar bitince kurulur; uygulama kısa süre yeniden başlar. Seçenekler için tıklayın.",
        "update_wait_install_now": "Şimdi Kur",
        "update_wait_postpone": "Kurulumu Ertele",
        "update_wait_details": "Ayrıntılar",
        "notify_update_ready": "Güncelleme İndirildi",
        "update_ready_click": "Kurmak için tıklayın; uygulama kısa süre yeniden başlar. Açık bir pencere olduğu için beklendi.",
        "update_no_write": "Uygulamanın bulunduğu klasöre ({folder}) yazılamıyor. Uygulamayı yazılabilir bir klasöre (ör. Masaüstü) taşıyıp yeniden deneyin.",
        "update_unsupported_source": "Uygulama kaynak koddan çalıştığı için kendini güncelleyemez. Paketlenmiş (exe) sürümü macik.com.tr adresinden indirin.",
        "update_unsupported_os": "Otomatik kurulum yalnızca Windows'ta yapılabilir. Yeni sürümü macik.com.tr adresinden indirin.",
        "device_joined": "{name} ağa katıldı",
        "device_left": "{name} ağdan ayrıldı",
        "sending_folder": "{folder} klasörü ({count} dosya) {device}'e gönderiliyor…",
        "sending_files": "{count} dosya {device}'e gönderiliyor…",
        "transfer_paused": "{filename} duraklatıldı",
        "transfer_cannot_resume": "Gönderim devam ettirilemez. Lütfen yeniden gönderin.",
        "transfer_resumed": "{filename} devam ediyor",
        "folder_transfer_complete_title": "Klasör Transferi Tamamlandı",
        "folder_transfer_complete_toast": "{folder} klasörü ({count} dosya) başarıyla {direction}",
        "direction_sent": "gönderildi",
        "direction_received": "alındı",
        "transfer_complete_title": "Transfer Tamamlandı",
        "transfer_complete_toast": "{filename} başarıyla {direction}",
        "file_complete_progress": "✓ {filename} tamamlandı ({completed}/{total})",
        "file_complete": "✓ {filename} tamamlandı",
        "file_failed_folder": "✕ {folder} klasörü transferi başarısız",
        "file_failed": "✕ {filename} - {error}",
        "transfer_failed_generic": "Transfer başarısız",
        "unknown_error": "Bilinmeyen hata",
        "devices_found": "✓ {count} cihaz bulundu",
        "receiving_file": "{filename} alınıyor ({device})…",
        "refreshing_devices": "Cihazlar yenileniyor…",
        "msg_select_device_title": "Cihaz Seçin",
        "msg_select_device_text": "Önce sol panelden dosya göndermek istediğiniz cihazı seçin.",
        "msg_select_folder_device_text": "Önce sol panelden klasör göndermek istediğiniz cihazı seçin.",
        "msg_device_offline_title": "Cihaz Çevrimdışı",
        "msg_device_offline_text": "{name} şu anda çevrimdışı.\nLütfen cihazın açık ve ağa bağlı olduğundan emin olun.",
        "msg_device_offline_send": "{name} şu anda erişilebilir değil.\n\nCihazın açık ve ağa bağlı olduğundan emin olun.",
        "msg_target_required_title": "Hedef Cihaz Gerekli",
        "msg_target_files_text": "Lütfen sol panelden dosya göndermek istediğiniz cihazı seçin.",
        "msg_target_folder_text": "Lütfen sol panelden klasör göndermek istediğiniz cihazı seçin.",
        "msg_device_unavailable_title": "Cihaz Kullanılamıyor",
        "msg_device_unavailable_text": "{name} şu anda çevrimdışı.\n\nCihazın açık ve ağa bağlı olduğundan emin olun.",
        "msg_folder_empty_title": "Klasör Boş",
        "msg_folder_empty_text": "Seçilen klasörde gönderilecek dosya bulunamadı.",
        "msg_many_files_title": "Çok Sayıda Dosya",
        "msg_many_files_confirm": "Seçilen klasör {count} dosya içeriyor.\n\nTüm dosyaları {name}'e göndermek istediğinizden emin misiniz?",
        "dlg_send_files_title": "Dosyaları {name}'e Gönder",
        "dlg_send_folder_title": "Klasörü {name}'e Gönder",
        "history_dialog_title": "Transfer Geçmişi",
        "history_search_placeholder": "Dosya adı, metin ya da cihaz adıyla ara",
        "history_col_file": "Dosya / Metin",
        "history_col_device": "Cihaz",
        "history_col_size": "Boyut",
        "history_col_date": "Tarih",
        "history_count": "{count} kayıt",
        "history_no_match_title": "Eşleşen transfer yok",
        "history_no_match_hint": "Başka bir dosya ya da cihaz adı deneyin.",
        "history_file_missing": "Dosya artık bu konumda değil",
        "all_files": "Tüm Dosyalar (*.*)",
        "lang_auto": "Otomatik (Sistem)",
        "close": "Kapat",
        "accent": "Renk",
        "accent_default": "(varsayılan)",
        "accent_cyan": "Turkuaz",
        "accent_blue": "Mavi",
        "accent_teal": "Zümrüt",
        "accent_indigo": "İndigo",
        "accent_violet": "Mor",
        "accent_rose": "Gül",
        "accent_orange": "Kehribar",
        "accent_red": "Kırmızı",
        "accent_green": "Yeşil",
        "accent_yellow": "Sarı",
        "auto_update_tip": "Yeni sürüm bulunduğunda arka planda indirilir ve uygulama kullanılmıyorken kurulur.",
        "log_debug": "Hata Ayıklama",
        "log_info": "Bilgi",
        "log_warning": "Uyarı",
        "log_error": "Hata",
        "history_empty_title": "Henüz transfer geçmişi yok",
        "history_empty_hint": "Gönderdiğiniz ve aldığınız dosyalar ile metinler burada listelenir. Başlamak için soldan bir cihaz seçip dosyaları bırakın.",
        "history_outgoing": "Giden ↑",
        "history_incoming": "Gelen ↓",
        "clear_history_confirm": "Transfer geçmişini temizlemek istediğinizden emin misiniz?",
        "welcome_title": "TransferTCP'ye Hoş Geldiniz",
        "welcome_intro": "Başlamadan önce bu cihaza bir ad verin; aynı ağdaki diğer cihazlar sizi bu adla görür. İndirme klasörünü de seçebilirsiniz.",
        "welcome_tip": "Dosya göndermek için soldan bir cihaz seçip dosyaları pencereye bırakın. Pencereyi kapatınca uygulama tepside çalışmaya devam eder. Bu ayarların hepsini sonradan Ayarlar'dan değiştirebilirsiniz.",
        "welcome_start": "Başla",
        "send_text": "Metin Gönder",
        "menu_send_text": "Metin Gönder…",
        "menu_send_file": "Dosya Gönder…",
        "menu_send_folder": "Klasör Gönder…",
        "reset_confirm_title": "Varsayılanlara Sıfırla",
        "reset_confirm_text": "Tüm ayarlar varsayılan değerlerine dönsün mü?\n\nCihaz adınız korunur. Kaydet'e basana kadar hiçbir şey değişmez.",
        "notify_update_installed": "Güncelleme Kuruldu",
        "notify_update_failed": "Güncelleme Kurulamadı",
        "notify_text_received": "Metin Alındı",
        "notify_folder_failed": "Klasör Transferi Başarısız",
        "send_text_title": "Metin Gönder · {name}",
        "send_text_hint": "Kısa bir yazı ya da bağlantı gönderin. Karşı cihazda bir pencerede açılır, tek tıkla kopyalanır.",
        "send_text_placeholder": "Yazın ya da yapıştırın (Ctrl+V)",
        "send_text_shortcut": "Ctrl+Enter ile gönderilir",
        "send_text_button": "Gönder",
        "send_text_sending": "Gönderiliyor…",
        "send_text_too_long": "Metin çok uzun: en fazla {max} karakter.",
        "text_sent_status": "✓ Metin gönderildi: {name}",
        "text_send_failed_status": "✕ Metin gönderilemedi ({name}): {error}",
        "received_text_title": "Gelen Metin",
        "sent_text_title": "Giden Metin",
        "text_from": "{name} gönderdi · {time}",
        "text_to": "{name} cihazına gönderildi · {time}",
        "copy_text": "Kopyala",
        "copy_text_tip": "Metni panoya kopyalar ve pencereyi kapatır",
        "open_link": "Bağlantıyı Aç",
        "text_copied_status": "Metin panoya kopyalandı",
        "text_received_toast": "{name} bir metin gönderdi",
        "history_text_kind": "Metin",
        "history_copy_text": "Metni Kopyala",
        "history_show_text": "Metni Göster",
    },
    "en": {
        "app_title": "TransferTCP",
        "file": "File",
        "view": "View",
        "help": "Help",
        "send_file": "Send File",
        "send_folder": "Send Folder",
        "settings": "Settings",
        "exit": "Exit",
        "history": "Transfer History",
        "theme": "Theme",
        "theme_system": "System",
        "theme_dark": "Dark",
        "theme_light": "Light",
        "minimize": "Minimize to Tray",
        "about": "About",
        "quick_connect": "Quick Connect",
        "drag_drop_text": "Drag and drop files or folders here",
        "select_file": "Select File",
        "select_folder": "Select Folder",
        "clear_list": "Clear List",
        "list_cleared": "{n} transfers cleared",
        "list_already_clean": "The list is already clean",
        "cancel_all_transfers": "Cancel Transfers",
        "clear_history": "Clear Transfer History",
        "history_cleared": "Transfer history cleared",
        "devices": "Devices",
        "search_devices": "Search Devices…",
        "transfers": "Transfers",
        "filter_all": "All",
        "filter_active": "In Progress",
        "filter_completed": "Completed",
        "filter_failed": "Failed",
        "status_waiting": "Waiting for connection…",
        "status_scanning": "Scanning for devices…",
        "refresh_network": "Refresh Network",
        "status_saved": "✓ Settings saved",
        "tray_show": "Show",
        "tray_hide": "Hide",
        "tray_quit": "Exit",
        "tray_update_now": "Update · v{version}",
        "open_file": "Open File",
        "show_in_folder": "Show in Folder",
        "retry": "Try Again",
        "cancel": "Cancel",
        "remove_from_list": "Remove from List",
        "menu_pause": "Pause",
        "menu_resume": "Resume",
        "retry_sender_only": "Only the sender can send this file again",
        "retry_folder_item": "Send the folder again to retry a file from it",
        "settings_title": "Settings",
        "tab_general": "General",
        "tab_transfer": "Transfer",
        "tab_appearance": "Appearance",
        "tab_advanced": "Network & Advanced",
        "device_name": "Device Name",
        "computer_name": "Computer Name",
        "local_ip": "Local IP",
        "device_visible_hint": "This name is visible to other devices on the same network.",
        "add_device": "Add Device",
        "add_device_tooltip": "Add device by IP address (for different networks)",
        "manual_device_title": "Add Device by IP",
        "manual_device_hint": "On networks with broadcast disabled, enter the other device's IP address. The app must be open on both devices.",
        "device_alias": "Display Name",
        "device_alias_placeholder": "e.g. Office Computer",
        "port_hint": "A port between 1024 and 65535",
        "invalid_ip": "Enter a valid IP address (e.g. 192.168.1.42).",
        "device_unreachable": "Could not reach {ip}. Check the IP and port, then try again.",
        "probing_device": "Probing {ip}…",
        "local_device_info": "This device: {name} · {ip}:{port}",
        "device_online": "Online",
        "device_offline": "Offline",
        "drop_target_none": "Select a device on the left first",
        "drop_target_offline": "{name} is offline",
        "drop_target_ready": "Target: {name} · {ip}",
        "transfers_empty_title": "No transfers yet",
        "transfers_empty_hint": "Select a device on the left, then drop files or folders on the area above.",
        "empty_devices_title": "No devices yet",
        "empty_devices_hint": "Devices on the same network appear automatically. If on a different network, add by IP.",
        "auto_start": "Start at Login",
        "start_minimized": "Start Minimized to Tray",
        "show_notifications": "Show Desktop Notifications",
        "play_sounds": "Play Transfer Sounds",
        "download_folder": "Download Folder",
        "browse": "Browse…",
        "port": "Transfer Port",
        "auto_open": "Automatically Open File After Transfer",
        "overwrite_existing": "Overwrite Files with the Same Name",
        "language": "Language",
        "enable_logging": "Enable Logging",
        "log_level": "Log Level",
        "auto_update": "Check for Updates Automatically",
        "check_now": "Check for Updates",
        "update_pill": "Update · v{version}",
        "update_pill_tip": "Version v{version} is ready; click for details and installation",
        "update_status_current": "Up to date · v{version}",
        "update_status_failed": "Could not check for updates",
        "auto_update_install": "Install Updates Automatically",
        "update_auto_failed": "The update could not be completed; you can retry from the ↑ icon in the title bar, Settings or the tray menu.",
        "title_update_name": "Update",
        "save": "Save",
        "reset_defaults": "Reset to Defaults",
        "online": "Online",
        "offline": "Offline",
        "ip_address": "IP Address",
        "status_transfer_complete": "Transfer Completed",
        "status_transfer_failed": "Transfer Failed",
        "about_title": "About TransferTCP",
        "about_tagline": "A modern and fast file transfer app",
        "about_features": "Features",
        "about_feature_discovery": "Automatic device discovery",
        "about_feature_bidirectional": "Bidirectional transfers",
        "about_feature_controls": "Pause / Resume / Cancel",
        "about_feature_fast": "Simple, high-speed transfers",
        "about_feature_e2ee": "End-to-end encrypted (TLS 1.3) secure transfer",
        "port_changed": "Port {old} was busy, continuing on {new}",
        "ok": "OK",
        "yes": "Yes",
        "no": "No",
        "security": "Security",
        "encryption_enabled": "End-to-End Encryption (TLS 1.3)",
        "accept_from_anyone": "Accept Files from Anyone Without Asking",
        "accept_from_anyone_hint": "When off, you approve the file list of incoming transfers (trusted devices follow their own setting).",
        "your_fingerprint": "This device hardware identity:",
        "clear_trusted": "Clear Trusted Devices",
        "trusted_count": "{count} trusted devices",
        "trusted_cleared": "Trusted device list cleared.",
        "trusted_clear_confirm": "Forget all trusted devices? Future transfers will ask for approval again.",
        "trust_device_title": "Incoming Transfer",
        "trust_device_text": "{name} ({ip}) wants to send you a file.\n\nTrust this device for future transfers?",
        "trust_device_fingerprint": "Identity: {fingerprint}",
        "trust_accept": "Accept",
        "trust_reject": "Decline",
        "trust_toast_title": "Incoming Transfer Request",
        "trust_timeout": "Device approval timed out.",
        "cert_changed_title": "Certificate Changed",
        "cert_changed_text": "The certificate of {name} has changed. This may be a reinstall on that device or a "
                             "different Windows account, or another device may be pretending to be it. Trust the new "
                             "certificate and continue sending?",
        "eta_seconds": "{n}s",
        "eta_minutes": "{m}m {s}s",
        "eta_hours": "{h}h {m}m",
        "eta_left": "left",
        "eta_about_minutes": "~{m} min",
        "eta_about_hours": "~{h} h",
        "eta_about_hours_minutes": "~{h} h {m} min",
        "group_device_settings": "Device Settings",
        "group_startup": "Startup",
        "group_notifications": "Notifications",
        "group_file_location": "File Location",
        "group_network_settings": "Network Settings",
        "group_transfer_settings": "Transfer Settings",
        "chunk_size": "Chunk Size",
        "speed_limit": "Speed Limit",
        "speed_limit_suffix": " MB/s (0 = unlimited)",
        "concurrent_transfers": "Concurrent Transfers",
        "group_logging": "Logging",
        "group_updates": "Updates",
        # Settings (Lumina 1.3 layout): row descriptions and new groups
        "settings_lang_desc": "Change application language.",
        "settings_theme_desc": "Choose interface theme.",
        "accent_desc": "Choose the accent color used across the interface.",
        "auto_start_desc": "TransferTCP starts automatically when you sign in.",
        "start_minimized_desc": "When started at login, the window stays hidden; open it from the tray icon.",
        "show_notifications_desc": "Shows desktop notifications for transfers, incoming text and updates.",
        "play_sounds_desc": "Plays a short system sound when a transfer finishes or fails.",
        "download_folder_desc": "Received files are saved to this folder.",
        "port_desc": "The TCP port this device listens on to receive files.",
        "chunk_size_desc": "Used only when sending unencrypted.",
        "speed_limit_desc": "Limits sending and receiving speed per file.",
        "concurrent_transfers_desc": "At most this many files are sent at once; the rest wait in the queue.",
        "auto_open_desc": "Opens one file in its app, or the folder for several; never programs.",
        "overwrite_existing_desc": "When off, the incoming file is saved under a new name: name (1).ext",
        "encryption_desc": "Files and text are transferred encrypted with TLS 1.3.",
        "security_identity_group": "Identity & Trust",
        "trusted_devices_title": "Trusted Devices",
        "files_one": "{n} file",
        "files_many": "{n} files",
        "folders_one": "{n} folder",
        "folders_many": "{n} folders",
        "and_join": " and ",
        "devices_count": "{n} devices",
        "incoming_title": "Incoming Transfer",
        "incoming_one_file_text": "{name} wants to send you a file",
        "incoming_files_text": "{name} wants to send you {count} files",
        "incoming_text_text": "{name} wants to send you a text",
        "incoming_device_line": "{ip} · Identity: {fingerprint}",
        "incoming_new_device": "This device is sending to you for the first time. Decline if you don't recognise it.",
        "incoming_warn_cert": "This device's security certificate has changed. That is normal if TransferTCP was reinstalled; otherwise another device may be posing as it.",
        "incoming_warn_unverified": "This connection did not prove the device's identity (older version or unencrypted connection). Decline if you weren't expecting it.",
        "incoming_warn_mismatch": "A different device used this address before. Decline if you weren't expecting it.",
        "incoming_warn_moved": "This device was trusted from a different address before and hasn't proved its identity yet; another device may be using its name. Decline if you weren't expecting it.",
        "incoming_grant_folder": "If you accept, the rest of this folder (at most {n} more files) is received without asking.",
        "incoming_grant_window": "The sending device runs an older version: if you accept, at most {n} more files from it (up to {size} in total) within {seconds} seconds are received without asking; programs are always asked about separately.",
        "incoming_note_first_proof": "This device was trusted with an earlier version and is proving its identity for the first time. If you accept, its identity is saved; tick the box to accept from it without asking from now on.",
        "incoming_note_no_proof": "This device runs an older version and cannot prove its identity; its transfers are asked about every time.",
        "incoming_more": "+{n} more",
        "incoming_total": "Total: {total}",
        "incoming_always_new": "Trust this device and accept from it without asking",
        "incoming_always_known": "Accept from this device without asking from now on",
        "incoming_timeout_hint": "Declined automatically after 2 minutes without an answer.",
        "trusted_manage": "Manage",
        "trusted_dialog_hint": "These devices can send you files. With «Accept Without Asking» off, you approve the file list of every transfer. A removed device has to be approved again the next time it sends.",
        "trusted_empty": "No trusted devices yet. A device appears here once you accept its first transfer.",
        "trusted_auto_accept": "Accept Without Asking",
        "trusted_auto_accept_tip": "When on, files from this device are received without asking you.",
        "trusted_auto_accept_unpinned_tip": "Available once this device proves its identity (at your next approval).",
        "trusted_remove": "Remove from Trusted",
        "trusted_remove_all": "Remove All",
        "trusted_identity": "Identity: {fingerprint}",
        "trusted_last_seen": "Last: {time}",
        "trusted_cert_pinned": "Verified (certificate pinned)",
        "trusted_cert_not_pinned": "Not verified (certificate not pinned yet)",
        "trusted_save_failed": "The change could not be saved. The trusted devices file may be in use by another program.",
        "send_picker_title": "Send with TransferTCP",
        "send_picker_devices": "To which devices?",
        "send_picker_empty": "Looking for online devices… TransferTCP must be open on the other computer.",
        "send_picker_send": "Send",
        "send_picker_send_n": "Send to {n} Devices",
        "send_picker_missing": "Nothing to send was found (it may have been moved or deleted).",
        "drop_target_many": "Target: {n} devices · {names}",
        "drop_target_all_offline": "All {n} selected devices are offline",
        "drop_target_skipped": "{n} offline skipped",
        "status_awaiting_receiver": "Waiting for the receiver…",
        "transfer_info_verified": "✓ Completed · {device} · SHA-256 verified",
        "integrity_tooltip": "SHA-256: {hash}\nThe digest matches on both computers: the file arrived intact.",
        "copy_sha256": "Copy SHA-256",
        "sha256_copied": "SHA-256 digest copied",
        "group_explorer": "File Explorer",
        "shell_menu": "Add to Right-Click Menu",
        "shell_menu_desc": "Right-click files and folders for «Send with TransferTCP»; for several items, TransferTCP appears in the «Send to» menu.",
        "shell_menu_verb": "Send with TransferTCP",
        "shell_menu_failed": "The right-click menu could not be changed.",
        "computer_name_desc": "The name the operating system gives this computer.",
        "local_ip_desc": "Other devices connect to this address.",
        "enable_logging_desc": "Events are written to a log file for troubleshooting.",
        "log_level_desc": "The lowest severity written to the log.",
        "group_history": "History",
        "group_incoming": "Incoming Files",
        "group_sending": "Speed and Queue",
        "tab_network": "Network",
        "tab_advanced_short": "Advanced",
        "history_open": "Show",
        "history_desc": "The list of sent and received files.",
        "about_version_short": "Version {}",
        "about_highlights": "Highlights",
        "checking_updates": "Checking…",
        "select_download_folder": "Select Download Folder",
        "warning": "Warning",
        "autostart_failed": "Could not set up starting at login.",
        "drop_zone_text": "Drag files here\nor select below",
        "window_minimize": "Minimize",
        "window_maximize": "Maximize",
        "window_restore": "Restore Down",
        "window_close": "Close",
        "refresh": "Refresh",
        "refresh_devices_tooltip": "Refresh Devices",
        "devices_online_short": "{online}/{total} online",
        "devices_online_tip": "{online} of {total} devices online",
        "context_send_file": "Send File…",
        "context_remove_favorite": "Remove from Favorites",
        "context_add_favorite": "Add to Favorites",
        "copy_ip": "Copy IP",
        "ip_copied": "IP address copied: {ip}",
        "device_removed_toast": "{name} removed from the list",
        "toast_undo": "Undo",
        "transfer_status_pending": "Pending",
        "transfer_status_connecting": "Awaiting approval",
        "transfer_status_transferring": "Transferring",
        "transfer_status_paused": "Paused",
        "transfer_status_completed": "Completed",
        "transfer_status_failed": "Failed",
        "transfer_status_cancelled": "Cancelled",
        "transfer_status_unknown": "Unknown",
        "transfer_info_completed": "✓ Completed · {device}",
        "transfer_info_failed": "✕ Failed · {error}",
        "transfer_info_cancelled": "Cancelled · {device}",
        "status_pending_short": "Pending…",
        "status_retrying": "Retrying…",
        "transfer_retrying": "Retrying ({n})…",
        "transfer_queued": "Queued (max {n} at once)",
        "status_waiting_approval": "Awaiting approval…",
        "pause_tooltip": "Pause",
        "pause_local_tooltip": "Pause (local only)",
        "cancel_tooltip": "Cancel",
        "resume_tooltip": "Resume",
        "folder_default": "Folder",
        "active_count": "{count} active",
        "stats_sent_received": "Sent: {sent}  ·  Received: {received}",
        "update_available_title": "Update Available",
        "update_version_heading": "TransferTCP Version {version} Available",
        "update_version_line": "Current version: {current} → New version: {new}",
        "update_notes": "Release Notes",
        "update_available_plain": "An update is available.",
        "update_later": "Later",
        "update_now": "Update Now",
        "update_downloading": "Downloading…",
        "update_background_hint": "You can close this window; the download continues in the background, then the update installs and the app restarts.",
        "pct": "{}%",
        "update_downloaded_bytes": "{bytes} downloaded",
        "update_download_done": "Download complete",
        "update_installing": "Installing, please wait…",
        "update_restarting": "Installation complete. Restarting the app…",
        "update_check_title": "Update Check",
        "update_current": "TransferTCP is up to date.\n\nCurrent version: {version}",
        "update_check_failed_msg": "Could not check for updates.\nPlease check your internet connection.",
        "update_check_error": "An error occurred while checking for updates:\n{error}",
        "tray_update_tooltip": "TransferTCP - Update available (v{version})",
        "update_size_line": "Download size: {size}",
        "update_retry": "Try Again",
        "update_failed_inline": "The update could not be completed: {error}",
        "update_installed_toast": "{app} was updated to v{version}.",
        "update_blocked_inline": "{count} file transfer(s) are in progress. Press Update Now again when they finish.",
        "update_busy_inline": "The previous download is being stopped; try again in a few seconds.",
        "update_after_transfers": "Update After Transfers",
        "update_install_now": "Install Now",
        "update_busy_line": "{count} transfer(s) in progress: the update installs when they finish.",
        "update_waiting_line": "Update ready: it installs when the transfers finish.",
        "update_stopping_line": "The update installs once downloaded; running transfers will be interrupted.",
        "update_stop_title": "Interrupt Transfers?",
        "update_stop_text": "To install the update now, {count} running transfer(s) will be interrupted. Partly received files are kept; sending the same file again can resume where it stopped.",
        "update_stop_yes": "Interrupt and Update",
        "update_stop_no": "Cancel",
        "update_wait_downloading": "Update downloading · installs after transfers",
        "update_wait_ready": "Update ready · installs after transfers",
        "update_wait_stopping": "Update installs as soon as it downloads",
        "update_wait_tip": "The update installs when the running transfers finish; the app restarts briefly. Click for options.",
        "update_wait_install_now": "Install Now",
        "update_wait_postpone": "Postpone Install",
        "update_wait_details": "Details",
        "notify_update_ready": "Update Downloaded",
        "update_ready_click": "Click to install it; the app restarts briefly. It waited because a window was open.",
        "update_no_write": "Cannot write to the folder the app is in ({folder}). Move the app to a writable folder (for example the Desktop) and try again.",
        "update_unsupported_source": "The app is running from source code and cannot update itself. Download the packaged (exe) version from macik.com.tr.",
        "update_unsupported_os": "Automatic installation is only available on Windows. Download the new version from macik.com.tr.",
        "device_joined": "{name} joined the network",
        "device_left": "{name} left the network",
        "sending_folder": "Sending folder {folder} ({count} files) to {device}…",
        "sending_files": "Sending {count} file(s) to {device}…",
        "transfer_paused": "{filename} paused",
        "transfer_cannot_resume": "Cannot resume sending. Please send again.",
        "transfer_resumed": "{filename} resumed",
        "folder_transfer_complete_title": "Folder Transfer Complete",
        "folder_transfer_complete_toast": "{folder} folder ({count} files) {direction} successfully",
        "direction_sent": "sent",
        "direction_received": "received",
        "transfer_complete_title": "Transfer Complete",
        "transfer_complete_toast": "{filename} {direction} successfully",
        "file_complete_progress": "✓ {filename} complete ({completed}/{total})",
        "file_complete": "✓ {filename} complete",
        "file_failed_folder": "✕ {folder} folder transfer failed",
        "file_failed": "✕ {filename} - {error}",
        "transfer_failed_generic": "Transfer failed",
        "unknown_error": "Unknown error",
        "devices_found": "✓ {count} device(s) found",
        "receiving_file": "Receiving {filename} ({device})…",
        "refreshing_devices": "Refreshing devices…",
        "msg_select_device_title": "Select Device",
        "msg_select_device_text": "Please select the device you want to send files to from the left panel first.",
        "msg_select_folder_device_text": "Please select the device you want to send folder to from the left panel first.",
        "msg_device_offline_title": "Device Offline",
        "msg_device_offline_text": "{name} is currently offline.\nPlease make sure the device is on and connected to the network.",
        "msg_device_offline_send": "{name} is currently unreachable.\n\nMake sure the device is on and connected to the network.",
        "msg_target_required_title": "Target Device Required",
        "msg_target_files_text": "Please select the device you want to send files to from the left panel.",
        "msg_target_folder_text": "Please select the device you want to send folder to from the left panel.",
        "msg_device_unavailable_title": "Device Unavailable",
        "msg_device_unavailable_text": "{name} is currently offline.\n\nMake sure the device is on and connected to the network.",
        "msg_folder_empty_title": "Folder Empty",
        "msg_folder_empty_text": "No files found to send in the selected folder.",
        "msg_many_files_title": "Many Files",
        "msg_many_files_confirm": "The selected folder contains {count} files.\n\nAre you sure you want to send all files to {name}?",
        "dlg_send_files_title": "Send Files to {name}",
        "dlg_send_folder_title": "Send Folder to {name}",
        "history_dialog_title": "Transfer History",
        "history_search_placeholder": "Search by file name, text or device name",
        "history_col_file": "File / Text",
        "history_col_device": "Device",
        "history_col_size": "Size",
        "history_col_date": "Date",
        "history_count": "{count} entries",
        "history_no_match_title": "No matching transfers",
        "history_no_match_hint": "Try a different file or device name.",
        "history_file_missing": "The file is no longer at this location",
        "all_files": "All Files (*.*)",
        "lang_auto": "Auto (System)",
        "close": "Close",
        "accent": "Color",
        "accent_default": "(default)",
        "accent_cyan": "Cyan",
        "accent_blue": "Blue",
        "accent_teal": "Teal",
        "accent_indigo": "Indigo",
        "accent_violet": "Violet",
        "accent_rose": "Rose",
        "accent_orange": "Amber",
        "accent_red": "Red",
        "accent_green": "Green",
        "accent_yellow": "Yellow",
        "auto_update_tip": "When a new version is found, it is downloaded in the background and installed while the app is idle.",
        "log_debug": "Debug",
        "log_info": "Info",
        "log_warning": "Warning",
        "log_error": "Error",
        "history_empty_title": "No transfer history yet",
        "history_empty_hint": "Files and texts you send and receive are listed here. To get started, select a device on the left and drop files.",
        "history_outgoing": "Outgoing ↑",
        "history_incoming": "Incoming ↓",
        "clear_history_confirm": "Are you sure you want to clear transfer history?",
        "welcome_title": "Welcome to TransferTCP",
        "welcome_intro": "Before you start, give this device a name; other devices on the same network will see you by it. You can also choose the download folder.",
        "welcome_tip": "To send files, select a device on the left and drop files on the window. Closing the window keeps the app running in the tray. You can change all of these later in Settings.",
        "welcome_start": "Start",
        "send_text": "Send Text",
        "menu_send_text": "Send Text…",
        "menu_send_file": "Send File…",
        "menu_send_folder": "Send Folder…",
        "reset_confirm_title": "Reset to Defaults",
        "reset_confirm_text": "Reset all settings to their defaults?\n\nYour device name is kept. Nothing changes until you press Save.",
        "notify_update_installed": "Update Installed",
        "notify_update_failed": "Update Failed",
        "notify_text_received": "Text Received",
        "notify_folder_failed": "Folder Transfer Failed",
        "send_text_title": "Send Text · {name}",
        "send_text_hint": "Send a short note or a link. It opens in a window on the other device, one click to copy.",
        "send_text_placeholder": "Type or paste (Ctrl+V)",
        "send_text_shortcut": "Ctrl+Enter sends",
        "send_text_button": "Send",
        "send_text_sending": "Sending…",
        "send_text_too_long": "The text is too long: at most {max} characters.",
        "text_sent_status": "✓ Text sent to {name}",
        "text_send_failed_status": "✕ Could not send the text to {name}: {error}",
        "received_text_title": "Incoming Text",
        "sent_text_title": "Sent Text",
        "text_from": "From {name} · {time}",
        "text_to": "Sent to {name} · {time}",
        "copy_text": "Copy",
        "copy_text_tip": "Copies the text to the clipboard and closes the window",
        "open_link": "Open Link",
        "text_copied_status": "Text copied to the clipboard",
        "text_received_toast": "{name} sent you a text",
        "history_text_kind": "Text",
        "history_copy_text": "Copy Text",
        "history_show_text": "Show Text",
    },
}

SUPPORTED_LANGUAGES: tuple[str, ...] = tuple(LOCALES.keys())
FALLBACK_LANGUAGE = "tr"
AUTO_LANGUAGE = "auto"

LANGUAGE_NAMES: dict[str, str] = {
    "tr": "Türkçe",
    "en": "English",
}


_FLAG_ICONS_CACHE: dict[str, Any] = {}


def create_language_icon(code: str = "auto") -> Any:
    """Windows emoji bayrakları desteklemediği için gerçek vektörel bayrak ikonu döner."""
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtGui import QIcon, QPixmap, QPainter, QColor, QPainterPath, QPolygonF, QPen
    from PyQt6.QtCore import Qt, QPointF, QRectF
    import math

    if QApplication.instance() is None:
        from PyQt6.QtGui import QIcon
        return QIcon()

    raw_key = (code or "auto").lower()
    is_auto = raw_key in ("auto", "", "none")

    if is_auto:
        detected = get_system_language() or "tr"
        code_key = (detected or "tr").lower()
        cache_key = f"auto_{code_key}"
    else:
        code_key = raw_key
        cache_key = code_key

    if cache_key in _FLAG_ICONS_CACHE:
        return _FLAG_ICONS_CACHE[cache_key]

    w, h = 48, 32
    pix = QPixmap(w, h)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    clip = QPainterPath()
    clip.addRoundedRect(QRectF(1.0, 1.0, w - 2, h - 2), 5.0, 5.0)
    p.setClipPath(clip)

    if code_key == "tr":
        p.fillRect(QRectF(0, 0, w, h), QColor("#E30A17"))

        # Hilal
        c_outer = QPainterPath()
        c_outer.addEllipse(QPointF(w * 0.38, h * 0.5), h * 0.32, h * 0.32)
        c_inner = QPainterPath()
        c_inner.addEllipse(QPointF(w * 0.45, h * 0.5), h * 0.25, h * 0.25)
        p.fillPath(c_outer.subtracted(c_inner), QColor("#ffffff"))

        # Yıldız
        star_center = QPointF(w * 0.63, h * 0.5)
        star_r_out = h * 0.14
        star_r_in = star_r_out * 0.382
        pts = []
        angle_offset = -math.pi / 2
        for i in range(10):
            r = star_r_out if i % 2 == 0 else star_r_in
            a = angle_offset + i * math.pi / 5
            pts.append(QPointF(star_center.x() + r * math.cos(a), star_center.y() + r * math.sin(a)))
        star_path = QPainterPath()
        star_path.addPolygon(QPolygonF(pts))
        p.fillPath(star_path, QColor("#ffffff"))

    elif code_key in ("en", "us"):
        stripe_h = h / 7.0
        for i in range(7):
            col = QColor("#B22234") if i % 2 == 0 else QColor("#FFFFFF")
            p.fillRect(QRectF(0, i * stripe_h, w, stripe_h + 0.5), col)
        canton_w = w * 0.45
        canton_h = stripe_h * 4.0
        p.fillRect(QRectF(0, 0, canton_w, canton_h), QColor("#3C3B6E"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        for r in range(2):
            for c in range(3):
                sx = canton_w * 0.2 + c * (canton_w * 0.3)
                sy = canton_h * 0.28 + r * (canton_h * 0.44)
                p.drawEllipse(QPointF(sx, sy), 1.4, 1.4)
    else:
        p.fillRect(QRectF(0, 0, w, h), QColor("#1e293b"))
        cx, cy = w / 2.0, h / 2.0
        r = min(w, h) * 0.4
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#0ea5e9"))
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.setPen(QPen(QColor("#ffffff"), 1.6))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(cx - r, cy), QPointF(cx + r, cy))
        p.drawLine(QPointF(cx, cy - r), QPointF(cx, cy + r))
        p.drawEllipse(QPointF(cx, cy), r * 0.5, r)

    # Otomatik mod rozeti (Sağ üst köşede şık mavi mini küre)
    if is_auto:
        p.setClipping(False)
        badge_cx, badge_cy, badge_r = w - 8.5, 8.5, 5.5
        p.setPen(QPen(QColor("#ffffff"), 1.2))
        p.setBrush(QColor("#0284c7"))
        p.drawEllipse(QPointF(badge_cx, badge_cy), badge_r, badge_r)
        p.setPen(QPen(QColor("#ffffff"), 0.9))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(badge_cx - badge_r + 1.0, badge_cy), QPointF(badge_cx + badge_r - 1.0, badge_cy))
        p.drawLine(QPointF(badge_cx, badge_cy - badge_r + 1.0), QPointF(badge_cx, badge_cy + badge_r - 1.0))
        p.drawEllipse(QPointF(badge_cx, badge_cy), badge_r * 0.5, badge_r * 0.9)

    # Açık ve koyu temalarda sınırları belirginleştiren zarif kontur
    p.setClipping(False)
    p.setPen(QPen(QColor(15, 23, 42, 70), 1.5))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(1.0, 1.0, w - 2, h - 2), 5.0, 5.0)

    p.end()
    icon = QIcon(pix)
    _FLAG_ICONS_CACHE[cache_key] = icon
    return icon


def language_display_name(code: str) -> str:
    native = LANGUAGE_NAMES.get(code, code.upper())
    code_label = "US" if code == "en" else code.upper()
    return f"{code_label} · {native}"


_LANGUAGE_NAME_TO_CODE: dict[str, str] = {
    "turkce": "tr",
    "türkçe": "tr",
    "turkish": "tr",
    "turk": "tr",
    "english": "en",
    "ingilizce": "en",
    "german": "de",
    "deutsch": "de",
    "almanca": "de",
    "french": "fr",
    "francais": "fr",
    "français": "fr",
    "fransizca": "fr",
    "fransızca": "fr",
    "spanish": "es",
    "espanol": "es",
    "español": "es",
    "ispanyolca": "es",
    "italian": "it",
    "italiano": "it",
    "italyanca": "it",
}

_WIN_PRIMARY_LANG_TO_CODE: dict[int, str] = {
    0x1F: "tr",
    0x09: "en",
    0x07: "de",
    0x0C: "fr",
    0x0A: "es",
    0x10: "it",
    0x13: "nl",
    0x19: "ru",
    0x01: "ar",
}


def _normalize_lang_code(raw: str | None) -> str | None:
    """'tr-TR', 'tr_TR.UTF-8', 'Turkish_Turkiye', 'tr:en_US:en' gibi girdilerden dil kodu çıkarır."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip().lower()
    if not s or s in ("c", "c.utf8", "c.utf-8", "posix"):
        return None
    if ":" in s or ";" in s:
        for part in s.replace(";", ":").split(":"):
            code = _normalize_lang_code(part)
            if code:
                return code
        return None
    for sep in (".", "@"):
        if sep in s:
            s = s.split(sep, 1)[0]
    s = s.strip()
    if not s:
        return None
    if s in _LANGUAGE_NAME_TO_CODE:
        cand = _LANGUAGE_NAME_TO_CODE[s]
        if cand in LOCALES:
            return cand
    tokens = s.replace("-", "_").split("_")
    if not tokens:
        return None
    first = tokens[0].strip()
    if first in _LANGUAGE_NAME_TO_CODE:
        first = _LANGUAGE_NAME_TO_CODE[first]
    if first in LOCALES:
        return first
    return None


def _locale_code_from_system() -> str | None:
    """Windows / macOS / Linux'ta gerçek arayüz dilini tespit eder."""
    # Windows'ta Qt'nin bölgesel ayarı, Windows görüntüleme dilinden
    # farklı olabilir. Görüntüleme dilini doğrudan Win32 API'den öncele.
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            for func in ("GetUserDefaultUILanguage", "GetSystemDefaultUILanguage"):
                try:
                    lcid = int(getattr(kernel32, func)())
                    code = _WIN_PRIMARY_LANG_TO_CODE.get(lcid & 0x3FF)
                    if code and code in LOCALES:
                        return code
                except Exception:
                    continue
            buf = ctypes.create_unicode_buffer(85)
            if kernel32.GetUserDefaultLocaleName(buf, 85):
                code = _normalize_lang_code(buf.value)
                if code:
                    return code
        except Exception:
            pass

    for env in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        try:
            val = os.environ.get(env)
            if val:
                for part in val.replace(";", ":").split(":"):
                    code = _normalize_lang_code(part)
                    if code:
                        return code
        except Exception:
            pass
    try:
        from PyQt6.QtCore import QLocale
        ql = QLocale.system()
        try:
            for ui_lang in (ql.uiLanguages() or []):
                code = _normalize_lang_code(ui_lang)
                if code:
                    return code
        except Exception:
            pass
        for candidate in (ql.bcp47Name(), ql.name()):
            try:
                code = _normalize_lang_code(candidate)
            except Exception:
                code = None
            if code:
                return code
    except Exception:
        pass
    try:
        if sys.platform == "win32":
            import ctypes
            try:
                kernel32 = ctypes.windll.kernel32
                for func in ("GetUserDefaultUILanguage", "GetSystemDefaultUILanguage"):
                    try:
                        lcid = int(getattr(kernel32, func)())
                        code = _WIN_PRIMARY_LANG_TO_CODE.get(lcid & 0x3FF)
                        if code and code in LOCALES:
                            return code
                    except Exception:
                        continue
                try:
                    buf = ctypes.create_unicode_buffer(85)
                    if kernel32.GetUserDefaultLocaleName(buf, 85):
                        code = _normalize_lang_code(buf.value)
                        if code:
                            return code
                except Exception:
                    pass
            except Exception:
                pass
    except Exception:
        pass
    try:
        if sys.platform == "darwin":
            import subprocess
            try:
                out = subprocess.check_output(
                    ["defaults", "read", "-g", "AppleLanguages"],
                    text=True, timeout=2,
                )
                import re
                for m in re.findall(r'"([^"]+)"', out or ""):
                    code = _normalize_lang_code(m)
                    if code:
                        return code
            except Exception:
                pass
    except Exception:
        pass
    try:
        try:
            loc = locale.getlocale()[0] or ""
            code = _normalize_lang_code(loc)
            if code:
                return code
        except Exception:
            pass
        try:
            loc2 = (locale.getdefaultlocale()[0] or "")
            code = _normalize_lang_code(loc2)
            if code:
                return code
        except Exception:
            pass
    except Exception:
        pass
    return None


def get_system_language() -> str:
    """Sistem dilini desteklenen kodlardan birine çözümler."""
    return _locale_code_from_system() or FALLBACK_LANGUAGE


def _resolve_language_choice(value: str | None) -> str:
    if value and value != AUTO_LANGUAGE and value in LOCALES:
        return value
    return get_system_language()


def get_active_language(config_or_lang: Any = None) -> str:
    """Config nesnesi veya dize üzerinden etkin dili döner."""
    if isinstance(config_or_lang, str):
        return _resolve_language_choice(config_or_lang)
    if config_or_lang is not None and hasattr(config_or_lang, "get"):
        return _resolve_language_choice(config_or_lang.get("ui", "language", AUTO_LANGUAGE))
    return get_system_language()


def configured_language() -> str:
    """Kullanıcının uygulamada seçtiği dil ('auto' ise sistem dili); arayüz parçaları buradan okur."""
    try:
        from .config import get_config

        return get_active_language(get_config())
    except Exception:
        return get_system_language()


def language_choices(
    include_auto: bool = False,
    lang: str | None = None,
) -> list[tuple[str, str]]:
    """Dil seçici için (kod, etiket) çiftleri döner."""
    detected = get_system_language()
    active = lang or detected
    choices: list[tuple[str, str]] = []
    if include_auto:
        base = t("lang_auto", active)
        detected_label = language_display_name(detected)
        if base.endswith(")"):
            auto_label = f"{base[:-1]} - {detected_label})"
        else:
            auto_label = f"{base} - {detected_label}"
        choices.append((AUTO_LANGUAGE, auto_label))
    for code in LOCALES.keys():
        choices.append((code, language_display_name(code)))
    return choices


def t(key: str, lang: str | None = None) -> str:
    """Belirtilen dilde metni döner."""
    if lang is None:
        try:
            from .config import get_config
            cfg = get_config()
            lang = get_active_language(cfg)
        except Exception:
            lang = get_system_language()
    table = LOCALES.get(lang) or LOCALES[FALLBACK_LANGUAGE]
    return table.get(key, LOCALES[FALLBACK_LANGUAGE].get(key, key))


_qt_translators: list = []


def install_qt_translations(lang: str | None = None) -> None:
    """Qt'nin kendi yazılarını (Tamam / İptal / Evet / Hayır, metin kutusu sağ tık menüsü…) uygulama diline çevirir.

    Paketlenmiş uygulamada da çalışır: PyInstaller Qt çevirilerini (`qtbase_*.qm`) pakete koyar. Çeviri
    dosyası bulunamazsa sessizce İngilizce kalır; her çağrı öncekini kaldırıp yenisini kurar.
    """
    try:
        from PyQt6.QtCore import QCoreApplication, QLibraryInfo, QLocale, QTranslator
    except ImportError:
        return
    app = QCoreApplication.instance()
    if app is None:
        return
    for old in _qt_translators:
        try:
            app.removeTranslator(old)
        except RuntimeError:  # önceki QApplication yok edilmiş (testler, yeniden başlatma)
            pass
    _qt_translators.clear()
    code = lang or get_system_language()
    folders = [QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)]
    bundle = getattr(sys, "_MEIPASS", "")
    if bundle:
        folders.append(os.path.join(bundle, "PyQt6", "Qt6", "translations"))
    for folder in folders:
        translator = QTranslator(app)
        if translator.load(QLocale(code), "qtbase", "_", folder):
            app.installTranslator(translator)
            _qt_translators.append(translator)
            break
    _install_key_names(app)


def _install_key_names(app) -> None:
    """Kısayol adlarını (menülerdeki "Ctrl+Shift+N") çevirmeden bırakır.

    Qt'nin Türkçe çevirisi bunları "Kontrol+Üst Karakter+N" yapıyordu; klavyedeki tuşlar ise Ctrl/Shift/Alt
    yazar. En son kurulan çevirici önce sorulduğu için bu, qtbase çevirisinin "QShortcut" bölümünü geçersiz
    kılar. macOS'ta Qt zaten ⌘⇧N gibi simgeler kullanır, bunun etkisi olmaz.
    """
    from PyQt6.QtCore import QTranslator

    class _KeyNames(QTranslator):
        def isEmpty(self) -> bool:  # noqa: N802
            return False

        def translate(self, context, source_text, disambiguation=None, n=-1):
            return source_text if context == "QShortcut" else None

    translator = _KeyNames()  # parent'sız: uygulama yok edilince C++ tarafı Python'dan önce silinmesin
    app.installTranslator(translator)
    _qt_translators.append(translator)
