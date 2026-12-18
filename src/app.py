"""TransferTCP uygulama denetleyicisi: çekirdek bileşenleri (sunucu, istemci, keşif) ve arayüzü bağlar."""

from sys import exit
import sys
import threading
import time
from os.path import exists, basename, isdir
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QCoreApplication, QObject, Qt, pyqtSignal, QTimer

from src.gui.main_window import MainWindow
from src.gui.tray_icon import TrayIcon
from src.gui.toast import SystemToast
from src.gui.transfer_feedback import TransferFeedback
from src.gui.palette import install_message_box
from src.core.server import TCPServer
from src.core.client import TCPClient
from src.core.discovery import NetworkDiscovery
from src.core.transfer import TransferManager
from src.models.device import Device
from src.models.transfer import Transfer, TransferDirection, TransferStatus
from src.models.database import get_database
from src.utils.config import configured_max_concurrent, get_config
from src.utils.logger import get_logger
from src.utils.helpers import get_hostname
from src.utils.paths import get_default_download_dir
from src.utils.updater import UpdateChecker
from src.utils import self_update
from src.utils.update_installer import UpdateInstaller, DownloadThread, InstallThread, current_exe, unsupported_reason
from src.utils.startup import update_startup_path_if_needed
from src.utils.ports import DEFAULT_TRANSFER_PORT
from src.utils.error_text import localize_error
from src.utils.locales import get_active_language, t
from typing import Optional

INCOMING_TOAST_GAP = 10.0  # gelen gönderim sorusu bildirimi en sık bu aralıkla (sn)


def _refresh_taskbar(app, active=None) -> None:
    """Görev çubuğu düğmesindeki toplam aktarım ilerlemesi (Windows). Hata asla aktarım akışını bozmaz."""
    try:
        if active is None:
            active = app.transfer_manager.get_active_transfers()
        app.window.refresh_taskbar_progress(list(active))
    except Exception as error:
        try:
            app.logger.debug(f"Görev çubuğu ilerlemesi güncellenemedi: {error}")
        except Exception:
            pass


def update_has_checksum(value) -> bool:
    """Sunucu geçerli bir SHA-256 verdi mi? Kimse görmeden yapılan (otomatik ya da zorunlu) kurulum yalnızca
    doğrulanabilir paketle yapılır; yoksa sürüm düğmede/tepside bekler ve kullanıcı elle kurabilir."""
    from src.utils.update_policy import normalize_checksum
    try:
        return normalize_checksum(value) is not None
    except ValueError:
        return False


HEALTH_RETRY_MS = 60_000   # sağlıklı-sürüm temizliği: tutulan dosya (ör. antivirüs taraması) dakikada bir yeniden denenir
HEALTH_RETRY_TRIES = 30

UPDATE_RESTART_BIND_GRACE = 4.0  # sn: güncelleme yeniden başlatmasında tercih edilen portu bağlamak için en çok bekleme


def _stop_update_threads(app) -> None:
    """Çıkışta süren indirme/kurulum iş parçacığı QThread yıkılırken çökmesin: indirme iptal edilir, kurulum beklenir."""
    thread = getattr(app, "download_thread", None)
    installer = getattr(app, "update_installer", None)
    if thread is not None and thread.isRunning():
        if installer is not None:
            installer.cancel_download()
        if not thread.wait(3000):
            # Ağ okumasında takılı kaldı (en çok 30 sn): çıkıyoruz, QThread çalışırken yıkılıp süreci çökertmesin
            thread.terminate()
            thread.wait(500)
    install = getattr(app, "install_thread", None)
    if install is not None and install.isRunning():
        install.wait(10000)  # exe değiştirme yarıda kalmasın


class _TextDelivery:
    """Sunucu iş parçacığından arayüze giden gelen metin; arayüz gösterince `ok` + `done` ile yanıtlar."""

    def __init__(self, message):
        self.message = message
        self.ok = False
        self.done = threading.Event()


class Application(QObject):
    # Define signals for thread-safe GUI updates
    device_found_signal = pyqtSignal(object)  # Device
    device_lost_signal = pyqtSignal(object)   # Device
    file_received_signal = pyqtSignal(object)  # Transfer
    transfer_progress_signal = pyqtSignal(object)  # Transfer
    transfer_complete_signal = pyqtSignal(object)
    approval_requested = pyqtSignal(object)
    certificate_change_requested = pyqtSignal(object)  # client.CertificateChangeRequest (gönderim iş parçacığından)
    text_received_signal = pyqtSignal(object)  # _TextDelivery (gelen metin + gösterildi mi)
    TEXT_SHOW_WAIT = 5.0  # sunucu iş parçacığı arayüzün metni göstermesini en çok bu kadar bekler
    manual_probe_failed = pyqtSignal(str, int)  # ip, port
    manual_device_offline = pyqtSignal(object)  # Device — ulaşılamadı ama listede dursun

    def __init__(self):
        super().__init__()

        # Track folder transfers: {folder_path: {'total': count, 'completed': count, 'device': Device}}
        self._folder_transfers = {}
        # Track handled transfer completion IDs to prevent duplicate signals
        self._handled_completion_ids = set()
        # stop() idempotent olsun (aboutToQuit + açık çıkış yolları)
        self._stopped = False

        # Initialize components
        self.config = get_config()
        self.logger = get_logger()
        self.database = get_database()

        # Core components
        self.transfer_manager = TransferManager(
            max_concurrent=configured_max_concurrent(self.config)
        )
        self.tcp_server = TCPServer(self.transfer_manager)
        if self._is_update_restart():
            # Güncelleme yeniden başlatması: eski süreç çıkarken port birkaç yüz ms meşgul kalabilir (kısa yeniden deneme)
            # ve bu açılışta başka porta kayılırsa o KALICI olarak kaydedilmez (sonraki açılış yine 38520'yi dener).
            self.tcp_server.bind_retry_seconds = UPDATE_RESTART_BIND_GRACE
            self.tcp_server.remember_port_fallback = False
        self.tcp_client = TCPClient(self.transfer_manager)
        self.discovery = NetworkDiscovery()
        # Aktarım bitince ses (play_sounds) ve gelen dosyayı açma (auto_open_file)
        self._feedback = TransferFeedback(self.config, self.transfer_manager, parent=self)

        # Update checker
        self.update_checker = UpdateChecker()
        self.update_checker.update_available.connect(self._on_update_available)
        self.update_checker.check_message.connect(self._on_update_check_message)

        # Update installer
        self.update_installer = UpdateInstaller()
        self.update_installer.download_progress.connect(self._on_download_progress)
        self.update_installer.download_complete.connect(self._on_download_complete)
        self.update_installer.download_failed.connect(self._on_download_failed)
        self.update_installer.install_started.connect(self._on_install_started)
        self.update_installer.install_complete.connect(self._on_install_complete)
        self.update_installer.install_failed.connect(self._on_install_failed)

        # Update dialog reference
        self.update_dialog = None
        self._pending_update = None
        self._manual_update_request = False
        self._silent_update = False          # kullanıcı onayı beklemeden (otomatik/zorunlu) yürüyen güncelleme
        self._update_requested = False       # indirmeyi kullanıcı başlattı ("Şimdi Güncelle")
        # "Şimdi Güncelle" denip pencere kapatıldı: aktarım yüzünden ertelenen kurulum, aktarımlar bitince (otomatik kurulum
        # kapalı olsa da) yapılır
        self._install_when_ready = False
        self._install_now = False            # aktarım sürerken "Şimdi Güncelle" onaylandı: kurulum onaylanan aktarımları keser
        self._install_now_ids = frozenset()  # onay anında süren aktarımlar (sonradan başlayan aktarım SESSİZCE kesilmez)
        self._notification_click = None      # ("update", zaman): "Güncelleme İndirildi" balonuna tıklanınca pencere açılır
        self._busy_timer = None              # güncelleme penceresi açıkken / kurulum aktarımı beklerken 1 sn'de bir durum
        self._auto_update_timer = None
        self.download_thread = None
        self.install_thread = None
        self._update_phase = "idle"          # "idle" | "downloading" | "installing"
        self._downloading_version = None
        self._ready_update = None            # {'version', 'path'}: indirilmiş + doğrulanmış, henüz kurulmamış paket
        self._quitting_for_update = False    # güncelleme için çıkılıyor: sağlıklı-sürüm temizliği çalışmaz
        self._started_at = time.monotonic()

        # GUI components
        install_message_box()  # özel hata/bilgi/soru kutusu: TCP paleti, simgesi ve dili (pencereden ÖNCE)
        self.window = MainWindow()
        self.window.enable_geometry_memory()  # son boyut/konum/ekranı kapla ve bölme genişliği
        self.window.update_checker = self.update_checker  # Pass reference
        self.update_checker.notice_received.connect(self.window.show_notice)
        self.tray_icon = TrayIcon(lang=get_active_language(self.config))
        self.tray_icon.sync_state = self.window._sync_tray_menus
        self.tray_icon.window_visible = self._main_window_visible
        self.window.tray_icon = self.tray_icon
        # Bildirimler tek ortak yoldan (utils/notify.Notifier): tepsi balonu; tepsi yoksa macOS/Linux araçları
        SystemToast.configure(
            tray_provider=lambda: self.tray_icon.tray if self.tray_icon.is_available() else None,
            icon_provider=lambda: self.window.windowIcon(),
        )

        # Setup
        self._setup_connections()

        self.logger.info("TransferTCP started")

    def _setup_connections(self):
        """Setup signal/slot connections"""
        # Window signals
        self.window.send_files_requested.connect(self._on_send_files)
        self.window.send_groups_requested.connect(self._on_send_groups)
        self.window.pause_transfer_requested.connect(self._on_pause_transfer)
        self.window.resume_transfer_requested.connect(self._on_resume_transfer)
        self.window.cancel_transfer_requested.connect(self._on_cancel_transfer)
        self.window.refresh_devices_requested.connect(self._on_user_refresh_devices)
        self.window.manual_device_requested.connect(self._on_manual_device)
        self.window.text_sender = self._send_text
        self.window.forget_device = self.tcp_server.admission.forget
        self.window.device_remove_requested.connect(self._on_remove_device)
        self.window.device_restore_requested.connect(self._on_restore_device)

        # Tray icon signals
        self.tray_icon.show_window.connect(self._show_window)
        self.tray_icon.hide_window.connect(self.window.hide)
        self.tray_icon.open_settings.connect(self.window._open_settings)
        self.tray_icon.quit_app.connect(self.window.quit_application)
        self.tray_icon.clear_history.connect(self.window.clear_all_transfer_history)
        self.tray_icon.update_requested.connect(self.show_pending_update)
        self.tray_icon.message_clicked.connect(self._on_tray_message_clicked)
        self.window.update_wait_clicked.connect(self._show_update_wait_menu)
        self.window.update_requested.connect(self.show_pending_update)
        self.tray_icon.theme_selected.connect(self.window._change_theme)
        self.tray_icon.language_selected.connect(self.window._change_language)

        # Connect internal signals for thread-safe GUI updates
        self.device_found_signal.connect(
            self._handle_device_found_gui, Qt.ConnectionType.QueuedConnection
        )
        self.device_lost_signal.connect(
            self._handle_device_lost_gui, Qt.ConnectionType.QueuedConnection
        )
        self.manual_probe_failed.connect(
            self._handle_manual_probe_failed_gui, Qt.ConnectionType.QueuedConnection
        )
        self.manual_device_offline.connect(
            self._handle_manual_offline_gui, Qt.ConnectionType.QueuedConnection
        )
        self.file_received_signal.connect(self._handle_file_received_gui, Qt.ConnectionType.QueuedConnection)
        self.transfer_progress_signal.connect(self._handle_transfer_progress_gui)
        self.transfer_complete_signal.connect(self._handle_transfer_complete_gui)
        self.approval_requested.connect(self._handle_device_approval_gui, Qt.ConnectionType.QueuedConnection)
        self.certificate_change_requested.connect(
            self._handle_certificate_change_gui, Qt.ConnectionType.QueuedConnection
        )

        # Discovery callbacks (will emit signals instead of direct GUI updates)
        self.discovery.on_device_found = self._on_device_found_callback
        self.discovery.on_device_lost = self._on_device_lost_callback

        # Transfer manager callbacks (thread-safe via signals)
        self.transfer_manager.on_progress = self._on_transfer_progress_callback
        self.transfer_manager.on_complete = self._on_transfer_complete_callback

        # Server callbacks (thread-safe via signals)
        self.tcp_server.on_connection = self._on_client_connected
        self.tcp_server.on_file_received = self._on_file_received_callback
        self.tcp_server.on_device_approval = self._on_device_approval_callback
        self.tcp_server.on_port_changed = self._on_port_changed
        self.tcp_server.on_text_received = self._on_text_received_callback
        self.text_received_signal.connect(self._handle_text_received_gui, Qt.ConnectionType.QueuedConnection)

        # Client callbacks (will use signals for thread-safety)
        self.tcp_client.on_transfer_started = self._on_transfer_started
        self.tcp_client.on_certificate_changed = self._on_certificate_changed_callback
        # Note: on_complete is handled centrally by self.transfer_manager.on_complete
        self.tcp_client.on_transfer_complete = None

    @staticmethod
    def _is_update_restart(argv=None) -> bool:
        """Bu açılış bir güncellemenin yeniden başlatması mı (`--wait-pid` / `--updated` bayrakları)?"""
        argv = sys.argv if argv is None else argv
        return self_update.flag_value(argv, "--wait-pid") is not None or self_update.updated_from(argv) is not None

    def _run_first_time_setup(self):
        """İlk kurulum: cihaz adı + indirme klasörü tek karşılama penceresinde (eski üç ardışık kutunun yerine).
        Esc / ✕ = varsayılanlarla devam; "Başla" = seçilenlerle. Çıkış istenmişse (tepsiden) hiçbir şey kaydedilmez."""
        from PyQt6.QtWidgets import QApplication
        from src.gui.welcome_dialog import WelcomeDialog
        lang = get_active_language(self.config)

        quitting = {"v": False}
        QApplication.instance().aboutToQuit.connect(lambda: quitting.__setitem__("v", True))

        default_name = get_hostname()
        default_folder = get_default_download_dir()
        dialog = WelcomeDialog(self.window, lang, default_name, default_folder)
        dialog.exec()
        if quitting["v"]:
            # Çıkış (ör. tepsiden) istendi: kurulum yarım kaldı (first_run açık kalır), bir sonraki açılışta yeniden sorulur.
            return

        device_name, download_folder = dialog.values()
        self.config.set('general', 'device_name', device_name)
        self.logger.info(f"Device name set: {device_name}")
        self.config.set('transfer', 'download_folder', download_folder)
        self.config.set('general', 'first_run', False)

    def start(self):
        """Start application components"""
        # Configure logging from settings
        try:
            log_level = self.config.get('advanced', 'log_level', 'WARNING')
            enable_logging = self.config.get('advanced', 'enable_logging', True)
            self.logger.set_level(log_level)
            self.logger.set_enabled(enable_logging)
        except Exception:
            pass

        # Check and update startup registry if program was moved
        if self.config.get('general', 'auto_start', False):
            try:
                start_minimized_pref = self.config.get('general', 'start_minimized', True)
                updated = update_startup_path_if_needed(minimized=start_minimized_pref)
                if updated:
                    self.logger.info("Startup registry path updated (program was moved or flags changed)")
            except Exception as e:
                self.logger.warning(f"Failed to check startup path: {e}")

        # Show tray icon first
        self.tray_icon.show()
        self.window._sync_tray_menus()

        # Check first run IMMEDIATELY - BEFORE starting network
        # Only show setup dialog if this is actually the first run
        was_first_run = self.config.get('general', 'first_run', True)

        # Check if should start minimized (command line flag or user preference, but not on first run)
        start_minimized = self.config.get('general', 'start_minimized', True)
        should_show_window = self._should_show_window(was_first_run, start_minimized, sys.argv)

        # Defer operations to avoid blocking UI
        # Start core components (deferred to avoid blocking UI)
        def start_components():
            try:
                self.transfer_manager.start()
                self.tcp_server.start()
                self.discovery.start()

                # Start update checker (if enabled) - non-blocking
                self.update_checker.start()

                # Update connection status
                self.window.update_connection_status(True)

                # Sağ tık menüsü açıksa: program taşındıysa komutu yenile
                from src.gui.main_window import refresh_shell_menu
                refresh_shell_menu(get_active_language(self.config))

                # If this was first run, trigger an initial network scan after a short delay
                if was_first_run:
                    QTimer.singleShot(2000, self._on_refresh_devices)  # 2 second delay

                self.logger.info("All components started")
            except Exception as e:
                self.logger.error(f"Failed to start components: {e}")

        # Show window AFTER theme is loaded and UI is ready
        def show_window_if_needed():
            if should_show_window:
                self.window.show()
                self.window.raise_()
                self.window.activateWindow()

                # Run first time setup if needed (after window is shown)
                if was_first_run:
                    # Small delay to ensure window is fully rendered
                    QTimer.singleShot(100, self._run_first_time_setup)
            else:
                # Starting minimized - ensure UI is still properly initialized
                self.logger.info("Starting minimized to tray")
                # Refresh devices after a delay to ensure discovery has started
                QTimer.singleShot(3000, self._on_refresh_devices)

        # Defer operations to allow UI to render properly
        # Order: start components -> show window (if needed)
        QTimer.singleShot(50, start_components)
        QTimer.singleShot(200, show_window_if_needed)  # Show window AFTER everything is ready

        self._schedule_update_followups(sys.argv)

    @staticmethod
    def _should_show_window(was_first_run: bool, start_minimized: bool, argv) -> bool:
        """Açılışta ana pencere açılsın mı? Pencere yalnızca `--minimized` ile (otomatik başlatma, tepsideyken yapılan
        güncellemenin yeniden başlatması) gizli kalır; elle açılışta HER ZAMAN görünür. "Tepside Simge Durumunda
        Başlat" ayarı (`start_minimized`) bu yüzden burada okunmaz: o yalnızca otomatik başlatma kaydına
        `--minimized` bayrağının eklenip eklenmeyeceğini belirler (bkz. utils/startup). `--show-window`: güncellemeden
        önce pencere açıktı, yeni sürüm de açar."""
        if was_first_run or self_update.wants_window(argv):
            return True
        return '--minimized' not in argv

    def _schedule_update_followups(self, argv):
        """Güncellemeden sonraki ilk açılış: "v{yeni} sürümüne güncellendi" bildirimi; sağlıklı-sürüm onayı."""
        if self_update.updated_from(argv):
            QTimer.singleShot(1500, self._announce_update_installed)
        self._arm_health_confirmation()

    def _announce_update_installed(self):
        """Yeni sürüm `--updated <eski>` ile açıldı: tepsi balonu (bildirimler açıksa) + durum çubuğu iletisi."""
        lang = get_active_language(self.config)
        text = t("update_installed_toast", lang).format(app="TransferTCP", version=self.update_checker.current_version)
        try:
            self.window.show_status_message(text, 8000)
            if self.config.get('general', 'notifications_enabled', True):
                SystemToast.show(t("notify_update_installed", lang), text)
        except Exception as error:
            self.logger.error(f"Güncelleme bildirimi gösterilemedi: {error}")

    def _arm_health_confirmation(self):
        """Güncellemeden sonra yeni sürüm yeterince çalışınca (60 sn) ve temiz çıkışta (açılıştan >= 10 sn sonra)
        eski sürüm yedeği silinir; yeni sürüm açılışta ölürse `startup_guard` eskisini geri getirir."""
        from src.utils.update_policy import is_frozen
        if not is_frozen():
            return
        exe = current_exe()
        QTimer.singleShot(self_update.HEALTHY_AFTER_SECONDS * 1000, lambda: self._confirm_healthy(exe))
        instance = QApplication.instance()
        if instance is not None:
            instance.aboutToQuit.connect(lambda: self._confirm_healthy_on_quit(exe))

    def _confirm_healthy(self, exe: str, tries_left: int = HEALTH_RETRY_TRIES):
        """Yeni sürüm yeterince çalıştı: eski sürüm yedeği (`keep_dir()` içinde) ve yan dosyalar silinir. O an başka bir
        programın tuttuğu dosya (ör. antivirüs taraması) dakikada bir, en çok `HEALTH_RETRY_TRIES` kez yeniden denenir."""
        if getattr(self, "_quitting_for_update", False):
            return
        if not self_update.confirm_healthy(exe, self_update.keep_dir()) and tries_left > 1:
            QTimer.singleShot(HEALTH_RETRY_MS, lambda: self._confirm_healthy(exe, tries_left - 1))

    def _confirm_healthy_on_quit(self, exe: str):
        if getattr(self, "_quitting_for_update", False):
            return
        if time.monotonic() - getattr(self, "_started_at", time.monotonic()) >= 10:
            self_update.confirm_healthy(exe, self_update.keep_dir())  # çıkışta yeniden deneme zamanlanmaz

    def stop(self):
        """Stop application components.

        Idempotent: hem QApplication.aboutToQuit hem de açık çıkış yolları (_quit_application,
        güncelleme yeniden başlatması) çağırabilir; kapanış adımları yalnızca bir kez çalışır.
        Bir adımın hatası diğerlerini (ör. GOODBYE yayını, DB kapatma) engellemez.
        """
        if getattr(self, "_stopped", False):
            return
        self._stopped = True
        self.logger.info("Stopping application...")

        steps = (
            ("discovery", lambda: self.discovery.stop()),            # GOODBYE yayınını da gönderir
            ("tcp_server", lambda: self.tcp_server.stop()),
            ("transfer_manager", lambda: self.transfer_manager.stop()),
            ("update_threads", lambda: _stop_update_threads(self)),
            ("update_checker", lambda: self.update_checker.stop()),
            ("database", lambda: self.database.close()),
        )
        for name, step in steps:
            try:
                step()
            except Exception as error:
                self.logger.error(f"Kapanışta {name} durdurulamadı: {error}")

        self.logger.info("Application stopped")

    def teardown_qt_objects(self):
        """`exec()` bittikten sonra GUI nesnelerini BİLİNEN sırayla (pencere -> menüler -> tepsi -> ana pencere) yok eder.

        E2E'de gerçek exe ara sıra Python sonlandırmasında (`Py_FinalizeEx` -> PyQt6 atexit -> sip) `access violation` ile çıktı:
        PyQt6 sahipsiz QObject'leri (ana pencere, tepsi, menüler) koşudan koşuya değişen sırayla siler ve bazen serbest belleği okur.
        Her çıkış yolunda çalışır; silinmiş ya da sahte nesneler sessizce atlanır.
        """
        from PyQt6 import sip

        tray = getattr(self, "tray_icon", None)
        victims = (
            getattr(self, "update_dialog", None),
            getattr(tray, "lang_menu", None), getattr(tray, "theme_menu", None), getattr(tray, "menu", None),
            getattr(tray, "tray", None), tray, getattr(self, "window", None),
        )
        for obj in victims:
            try:
                if isinstance(obj, QObject) and not sip.isdeleted(obj):
                    sip.delete(obj)
            except Exception:
                pass

    # Device event handlers (callbacks from discovery thread)
    def _on_device_found_callback(self, device: Device):
        """Handle device discovered (called from discovery thread)"""
        self.logger.info(f"Device found: {device.name} at {device.ip}")
        # Emit signal for thread-safe GUI update
        self.device_found_signal.emit(device)

    def _on_device_lost_callback(self, device: Device):
        """Handle device lost (called from discovery thread)"""
        self.logger.info(f"Device lost: {device.name}")
        # Emit signal for thread-safe GUI update
        self.device_lost_signal.emit(device)

    # GUI update handlers (called in main thread)
    def _handle_device_found_gui(self, device: Device):
        """Handle device found - GUI updates (main thread)"""
        self.logger.info(f"Adding device to GUI: {device.name}")
        # Aynı IP farklı port: eski elle eklenen kaydı kaldır
        for _, widget in list(self.window.device_list.devices.values()):
            existing = widget.device
            if existing.ip == device.ip and existing.port != device.port:
                self.window.remove_device(existing)
        self.window.add_device(device)  # katılan cihaz listede belirir: ayrıca ileti yok (gürültü olmasın)

    def _handle_device_lost_gui(self, device: Device):
        """Handle device lost - GUI updates (main thread)"""
        self.window.update_device(device)  # kart "Çevrimdışı" olur: ayrıca ileti yok

    def _on_manual_device(self, ip: str, display_name: str, port: int):
        """IP ile eklenen cihazı hemen listele, arka planda yokla."""
        lang = get_active_language(self.config)
        pending = self.discovery.add_manual_device(ip, port, display_name)
        pending.custom_name = display_name if display_name != ip else None
        self.database.save_device(pending.to_dict())
        self.window.add_device(pending)  # kart hemen görünür; ulaşılamazsa "yanıt vermedi" iletisi gelir

        import threading

        def _probe():
            try:
                device = self.discovery.probe_manual_device(
                    ip, port, timeout=4.0, display_name=display_name
                )
            except Exception as e:
                self.logger.error(f"Manual probe error: {e}")
                device = None
            if device is not None:
                if device.is_manual:
                    self.database.save_device(device.to_dict())
                self.device_found_signal.emit(device)
            else:
                offline = self.discovery.get_device(ip, port)
                if offline is not None:
                    self.database.save_device(offline.to_dict())
                    self.device_found_signal.emit(offline)
                self.manual_probe_failed.emit(ip, port)

        threading.Thread(target=_probe, daemon=True).start()

    def _handle_manual_offline_gui(self, device: Device):
        """Ulaşılamayan elle eklenen cihazı listede çevrimdışı göster."""
        self.window.update_device(device)
        lang = get_active_language(self.config)
        self.window.show_status_message(t("device_unreachable", lang).format(ip=device.ip), 6000)

    def _on_remove_device(self, device: Device):
        """Kullanıcı listeden kaldırdı — keşfin geri getirmesini engelle."""
        try:
            self.discovery.forget_device(device.ip, device.port)
        except Exception as e:
            self.logger.error(f"Remove device error: {e}")

    def _on_restore_device(self, device: Device):
        """Kaldırma "Geri Al" ile geri alındı: keşif cihazı yeniden tanısın (engel kalkar)."""
        try:
            self.discovery.restore_device(device)
        except Exception as e:
            self.logger.error(f"Restore device error: {e}")

    def _handle_manual_probe_failed_gui(self, ip: str, port: int):
        """Yoklama başarısız — ana iş parçacığında bilgi ver."""
        lang = get_active_language(self.config)
        self.window.show_status_message(t("device_unreachable", lang).format(ip=ip), 6000)

    # Transfer event handlers
    def _on_send_files(self, files: list, device: Device, folder_path: Optional[str] = None):
        """Tek grup tek cihaza (ör. "Tekrar Dene"): `_on_send_groups` ile aynı yol."""
        self._on_send_groups([{"folder": folder_path or "", "files": list(files)}], [device])

    def _on_send_groups(self, groups: list, devices: list):
        """Kullanıcının tek gönderimi: her cihaza bütün gruplar (klasörler + tek dosyalar) TEK toplu gönderim olarak
        gider (alıcı tek soru görür: dosya listesi ve toplam boyut). Kartlar hemen listede görünür."""
        for device in devices:
            if device is None:
                continue
            transfers = []
            for group in groups:
                created = self._create_send_transfers(group.get("files") or [], device, group.get("folder") or None)
                transfers.extend(created)
            if transfers:
                self.logger.info(f"Sending {len(transfers)} files to {device.name}")
                self.tcp_client.send_batch(transfers)
        # Kartlar hemen listede görünür: ayrıca "gönderiliyor" iletisi gösterilmez
        _refresh_taskbar(self)

    def _create_send_transfers(self, files: list, device: Device, folder_path: Optional[str] = None) -> list:
        """Gönderim aktarımlarını oluşturur, kartlarını ekler, kuyruğa ve geçmişe yazar (göndermeye başlamaz)."""
        # If folder_path is provided, scan folder to get relative paths
        relative_paths_map = {}
        folder_id = None
        folder_key = None
        if folder_path and isdir(folder_path):
            import time
            import uuid
            from src.utils.helpers import folder_relative_paths

            # Göreli yollar kök klasörün adıyla başlar ("Holiday/image.jpg"); komut satırı da aynı yardımcıyı kullanır
            folder_name = basename(folder_path)
            folder_id = f"{folder_name}_{uuid.uuid4().hex[:8]}"
            folder_key = f"send_{folder_id}"
            relative_paths_map = folder_relative_paths(folder_path)

            # Track folder transfer
            self._folder_transfers[folder_key] = {
                'folder_id': folder_id,
                'folder_path': folder_path,
                'folder_name': folder_name,
                'total': len(files),
                'completed': 0,
                'device': device,
                'transfer_ids': [],
                'completed_ids': set(),
                'success_ids': set(),
                'failed_ids': set(),
                'created_at': time.time(),
            }
        else:
            folder_path = None

        created = []
        for filepath in files:
            # Get relative path if this is part of a folder transfer
            relative_path = relative_paths_map.get(filepath)

            transfer = self.transfer_manager.create_transfer(
                filepath=filepath,
                device_ip=device.ip,
                device_name=device.name,
                direction=TransferDirection.SEND,
                relative_path=relative_path,
                device_port=getattr(device, "port", DEFAULT_TRANSFER_PORT),
            )
            if not transfer:
                continue
            if folder_path:
                transfer.folder_name = basename(folder_path)
                transfer.folder_total = len(files)
                transfer.folder_path = folder_path
                transfer.folder_id = folder_id
            self.window.add_transfer(transfer)
            self.transfer_manager.queue_transfer(transfer)
            self.database.add_transfer(transfer)
            if folder_key and folder_key in self._folder_transfers:
                self._folder_transfers[folder_key]['transfer_ids'].append(transfer.transfer_id)
            created.append(transfer)
        return created

    def open_send_picker(self, paths: list):
        """Gezgin'den "TransferTCP ile Gönder" / "Gönder" menüsü: yollar için cihaz seçme penceresi; seçilen
        cihazlara tek gönderim. Pencere açıkken yeni yollar gelirse aynı pencereye eklenir."""
        import os
        from PyQt6.QtWidgets import QDialog
        from src.gui.send_picker_dialog import SendPickerDialog

        lang = get_active_language(self.config)
        unique = []
        for path in paths or []:
            full = os.path.abspath(path)
            if full not in unique and os.path.exists(full):
                unique.append(full)
        try:
            self._show_window()
        except Exception:
            pass
        if not unique:
            self.window.show_status_message(t("send_picker_missing", lang), 6000)
            return
        current = getattr(self, "_send_picker", None)
        if current is not None:
            current.add_paths(unique)
            current.raise_()
            current.activateWindow()
            return
        dialog = SendPickerDialog(self.window, lang, unique, self.window.known_devices,
                                  preselect=self.window._send_targets())
        self._send_picker = dialog
        try:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            targets = dialog.selected_devices()
            chosen = list(dialog.paths)
        finally:
            self._send_picker = None
            dialog.deleteLater()
        if accepted and targets:
            self.window._send_paths(chosen, targets=targets)

    def _on_pause_transfer(self, transfer_id: str):
        """Handle pause transfer request"""
        transfer = self.transfer_manager.get_transfer(transfer_id)
        if transfer:
            self.logger.info(f"Pausing transfer (local): {transfer.filename}")
            self.transfer_manager.pause_transfer(transfer_id)  # kart "Duraklatıldı" gösterir
            _refresh_taskbar(self)

    def _on_resume_transfer(self, transfer_id: str):
        """Handle resume transfer request"""
        transfer = self.transfer_manager.get_transfer(transfer_id)
        if transfer:
            self.logger.info(f"Resuming transfer: {transfer.filename}")
            self.transfer_manager.resume_transfer(transfer_id)
            _refresh_taskbar(self)

    def _cleanup_incomplete_file(self, transfer: Transfer):
        """Clean up the incomplete .part file on failure or cancel.

        transfer.filepath nihai hedef dosyadır ve orada kullanıcının eski, sağlam bir
        dosyası bulunabilir; bu yüzden YALNIZCA .part silinir (eskiden hedef de siliniyordu).
        """
        if not transfer or not hasattr(transfer, 'filepath') or not transfer.filepath:
            return
        from os import remove
        try:
            part_file = transfer.filepath + ".part"
            if exists(part_file):
                remove(part_file)
                self.logger.info(f"Cleaned up incomplete .part file: {part_file}")
            meta_file = part_file + ".meta"  # devam (resume) meta dosyası
            if exists(meta_file):
                remove(meta_file)
        except Exception as e:
            self.logger.error(f"Failed to cleanup file {transfer.filename}: {e}")

    def _on_cancel_transfer(self, transfer_id: str):
        """Handle cancel transfer request"""
        transfer = self.transfer_manager.get_transfer(transfer_id)
        if transfer:
            self.logger.info(f"Cancelling transfer: {transfer.filename}")
            self.transfer_manager.cancel_transfer(transfer_id)

            # Clean up incomplete file and .part file if receiving
            if transfer.direction == TransferDirection.RECEIVE:
                self._cleanup_incomplete_file(transfer)

    # Callback from worker threads (emit signals)
    def _on_transfer_progress_callback(self, transfer: Transfer):
        """Handle transfer progress - from worker thread"""
        self.transfer_progress_signal.emit(transfer)

    def _on_transfer_complete_callback(self, transfer: Transfer):
        """Handle transfer complete - from worker thread"""
        self.transfer_complete_signal.emit(transfer)

    def _send_text(self, device, text: str) -> str:
        """"Metin Gönder" penceresinin arka plan iş parçacığında çağrılır: engelleyen gönderim, ileti kimliğini döner
        (hata olursa `TextSendError`, mesajı kullanıcıya dönük)."""
        return self.tcp_client.send_text(device.ip, device.port, device.name, text)

    def _on_text_received_callback(self, message) -> bool:
        """Gelen metin - sunucu iş parçacığından. Arayüz metni gösterene dek bekler ki gönderene giden onay doğru
        olsun: gösterilemediyse False ("Alıcı cihaz metni gösteremedi"). Süre dolarsa True: metin kuyrukta, birazdan
        görünür (arayüz o an meşgul)."""
        delivery = _TextDelivery(message)
        self.text_received_signal.emit(delivery)
        if not delivery.done.wait(self.TEXT_SHOW_WAIT):
            return True
        return delivery.ok

    def _handle_text_received_gui(self, delivery):
        """Gelen metin (ana iş parçacığı): geçmişe yazılır, kendi penceresinde açılır. Pencere önde değilse sistem
        bildirimi de gelir; bildirimde metnin kendisi yazmaz (bildirim geçmişinde parola/bağlantı kalmasın).
        Sonuç `delivery.ok` ile sunucu iş parçacığına döner (gönderenin "gönderildi" onayı buna bağlı)."""
        try:
            delivery.ok = self._show_incoming_text(delivery.message)
        finally:
            delivery.done.set()

    def _show_incoming_text(self, message) -> bool:
        lang = get_active_language(self.config)
        try:
            self.database.add_text_message(message)
        except Exception as db_error:
            self.logger.error(f"Gelen metin geçmişe yazılamadı: {db_error}")
        is_foreground = bool(self.window and self.window.isVisible() and self.window.isActiveWindow())
        try:
            if self.config.get('general', 'notifications_enabled', True) and not is_foreground:
                SystemToast.show(t("notify_text_received", lang),
                                 t("text_received_toast", lang).format(name=message.device_name))
        except Exception:
            pass
        try:
            if not self.window.show_received_text(message):
                self.window.show_status_message(t("text_received_toast", lang).format(name=message.device_name), 5000)
            return True
        except Exception as view_error:
            self.logger.exception(f"Gelen metin gösterilemedi: {view_error}")
            return False

    def _on_file_received_callback(self, transfer: Transfer):
        """Handle file received - from server thread"""
        self.file_received_signal.emit(transfer)

    # GUI handlers (main thread)
    def _handle_transfer_progress_gui(self, transfer: Transfer):
        """Handle transfer progress update - main thread"""
        # Note: Do NOT write to SQLite DB on every 100ms progress tick;
        # database is updated on start and final completion to avoid disk I/O stalls.

        # Update tray icon only when active transfer count actually changes
        active = self.transfer_manager.get_active_transfers()
        active_count = len(active)
        if getattr(self, '_last_badge_count', -1) != active_count:
            self._last_badge_count = active_count
            self.tray_icon.update_icon_with_badge(active_count)
        _refresh_taskbar(self, active)


    def _cleanup_stale_folder_transfers(self):
        """Clean up folder tracking entries older than 30 minutes"""
        import time
        now = time.time()
        stale_keys = [
            k for k, v in self._folder_transfers.items()
            if now - v.get('created_at', now) > 1800
        ]
        for k in stale_keys:
            try:
                del self._folder_transfers[k]
            except KeyError:
                pass

    def _find_folder_transfer_info(self, transfer: Transfer):
        """Find folder transfer info for a given transfer (both sender and receiver)"""
        import time
        self._cleanup_stale_folder_transfers()
        is_folder_transfer = False
        folder_path = None
        folder_info = None

        # Check if transfer has relative_path (indicates folder transfer)
        has_relative_path = hasattr(transfer, 'relative_path') and transfer.relative_path is not None

        # 1. Check sender-side tracking by folder_id or transfer_id
        if transfer.direction == TransferDirection.SEND:
            transfer_folder_id = getattr(transfer, 'folder_id', None)
            if transfer_folder_id:
                sender_key = f"send_{transfer_folder_id}"
                if sender_key in self._folder_transfers:
                    info = self._folder_transfers[sender_key]
                    if transfer.transfer_id not in info.get('transfer_ids', []):
                        info.setdefault('transfer_ids', []).append(transfer.transfer_id)
                    return True, sender_key, info

            for path, info in self._folder_transfers.items():
                if transfer.transfer_id in info.get('transfer_ids', []):
                    return True, path, info

            # If sender-side not matched by ID, try matching by relative_path
            if has_relative_path:
                relative_path = transfer.relative_path
                for path, info in self._folder_transfers.items():
                    folder_base = info.get('folder_name') or basename(path)
                    if relative_path and folder_base in relative_path:
                        if transfer.transfer_id not in info.get('transfer_ids', []):
                            info.setdefault('transfer_ids', []).append(transfer.transfer_id)
                        return True, path, info

        # 2. Receiver-side tracking
        if transfer.direction == TransferDirection.RECEIVE:
            folder_name = getattr(transfer, 'folder_name', None)
            folder_id = getattr(transfer, 'folder_id', None)
            if not folder_name and has_relative_path:
                norm_rel = transfer.relative_path.replace('\\', '/')
                parts = [p for p in norm_rel.split('/') if p]
                if parts:
                    folder_name = parts[0]

            if folder_id or folder_name:
                key = f"recv_{transfer.device_ip}_{folder_id}" if folder_id else f"recv_{transfer.device_ip}_{folder_name}"
                if key not in self._folder_transfers:
                    folder_total = getattr(transfer, 'folder_total', None) or 1
                    self._folder_transfers[key] = {
                        'total': folder_total,
                        'completed': 0,
                        'device_name': transfer.device_name,
                        'folder_name': folder_name or folder_id,
                        'folder_id': folder_id,
                        'transfer_ids': [],
                        'completed_ids': set(),
                        'success_ids': set(),
                        'failed_ids': set(),
                        'created_at': time.time(),
                    }
                info = self._folder_transfers[key]
                cand_total = getattr(transfer, 'folder_total', None)
                if cand_total and cand_total > info.get('total', 0):
                    info['total'] = cand_total
                if folder_name and (not info.get('folder_name') or info.get('folder_name') == folder_id):
                    info['folder_name'] = folder_name
                if transfer.transfer_id not in info.get('transfer_ids', []):
                    info['transfer_ids'].append(transfer.transfer_id)
                return True, key, info

        return is_folder_transfer, folder_path, folder_info

    def _update_folder_transfer_progress(self, transfer: Transfer, folder_info: dict):
        """Update folder transfer progress safely by tracking completed transfer IDs"""
        completed_ids = folder_info.setdefault('completed_ids', set())
        success_ids = folder_info.setdefault('success_ids', set())
        failed_ids = folder_info.setdefault('failed_ids', set())

        if transfer.is_complete:
            completed_ids.add(transfer.transfer_id)
            success_ids.add(transfer.transfer_id)
        elif transfer.is_failed or getattr(transfer, 'status', None) in [TransferStatus.FAILED, TransferStatus.CANCELLED]:
            completed_ids.add(transfer.transfer_id)
            failed_ids.add(transfer.transfer_id)

        folder_info['completed'] = len(completed_ids)

    def _get_folder_name(self, folder_path: str) -> str:
        """Get folder name from path or key"""
        lang = get_active_language(self.config)
        try:
            if folder_path in self._folder_transfers:
                fname = self._folder_transfers[folder_path].get('folder_name')
                if fname:
                    return fname
            if folder_path.startswith("recv_"):
                parts = folder_path.split("_", 2)
                if len(parts) >= 3:
                    raw_name = parts[2]
                    if "_" in raw_name:
                        name_part, suffix = raw_name.rsplit("_", 1)
                        if len(suffix) == 8:
                            return name_part
                    return raw_name
            if folder_path.startswith("send_"):
                raw_name = folder_path[5:]
                if "_" in raw_name:
                    name_part, suffix = raw_name.rsplit("_", 1)
                    if len(suffix) == 8:
                        return name_part
                return raw_name
            return basename(folder_path) or t("folder_default", lang)
        except Exception:
            return t("folder_default", lang)

    def _show_folder_completion_toast(self, folder_path: str, folder_info: dict, transfer: Transfer) -> bool:
        """Show toast notification when all files in folder are complete. Bildirim gösterildiyse True (ses kararı için)."""
        shown = False
        lang = get_active_language(self.config)
        folder_name = folder_info.get('folder_name') or self._get_folder_name(folder_path)
        total = folder_info.get('total', 0)
        success_ids = folder_info.get('success_ids')
        if success_ids is not None:
            success_count = len(success_ids)
        else:
            success_count = folder_info.get('completed', total)

        direction_text = (
            t("direction_sent", lang)
            if transfer.direction == TransferDirection.SEND
            else t("direction_received", lang)
        )

        is_foreground = bool(self.window and self.window.isVisible() and self.window.isActiveWindow())
        notifications_enabled = self.config.get('general', 'notifications_enabled', True) and not is_foreground

        if 0 < success_count < total:
            toast_body = f"{folder_name} ({success_count}/{total}) {direction_text}"
            if notifications_enabled:
                shown = SystemToast.show(t("folder_transfer_complete_title", lang), toast_body)
            self.window.show_status_message(f"✓ {toast_body}")
        elif success_count == total and total > 0:
            toast_body = t("folder_transfer_complete_toast", lang).format(
                folder=folder_name, count=total, direction=direction_text
            )
            if notifications_enabled:
                shown = SystemToast.show(t("folder_transfer_complete_title", lang), toast_body)
            self.window.show_status_message(f"✓ {toast_body}")
        else:
            # 0 successful files
            toast_body = t("file_failed_folder", lang).format(folder=folder_name)
            if notifications_enabled:
                shown = SystemToast.show(t("notify_folder_failed", lang), toast_body)
            self.window.show_status_message(f"✕ {toast_body}")

        # Clean up folder tracking
        if folder_path in self._folder_transfers:
            del self._folder_transfers[folder_path]
        return bool(shown)

    def _handle_transfer_complete_gui(self, transfer: Transfer):
        """Handle transfer completion - main thread"""
        try:
            # Idempotency guard: prevent duplicate completion processing
            if transfer.transfer_id in self._handled_completion_ids:
                return
            self._handled_completion_ids.add(transfer.transfer_id)
            if len(self._handled_completion_ids) > 2000:
                self._handled_completion_ids.clear()

            lang = get_active_language(self.config)
            toast_shown = False  # bu olay için masaüstü bildirimi gösterildi mi (Windows'ta bildirim kendi sesini çalar)

            # Immediately update the transfer widget in GUI so UI shows 100% / Tamamlandı without timer lag
            self.window.update_transfer(transfer)

            # Update database
            self.database.update_transfer(transfer)

            # Yalnızca iptalde .part/.meta silinir; hatada (ağ kopması vb.) sunucu onları devam (resume) için korur
            if transfer.status == TransferStatus.CANCELLED and transfer.direction == TransferDirection.RECEIVE:
                self._cleanup_incomplete_file(transfer)

            # Find folder transfer info
            is_folder_transfer, folder_path, folder_info = self._find_folder_transfer_info(transfer)

            # Update folder transfer progress
            if is_folder_transfer and folder_info:
                self._update_folder_transfer_progress(transfer, folder_info)

            # Check if all transfers are complete and there's a pending update
            active_transfers = self.transfer_manager.get_active_transfers()
            try:
                self._refresh_update_busy()  # güncelleme penceresi / "aktarımlar bitince kurulacak" baloncuğu
            except Exception as refresh_error:  # gösterge, aktarımın tamamlanma işlemlerini asla yarıda bırakmasın
                self.logger.debug(f"Güncelleme durumu yenilenemedi: {refresh_error}")
            if not active_transfers and hasattr(self, '_pending_update') and self._pending_update:
                # All transfers complete, check if we should auto-start pending update
                update_info = self._pending_update
                if self._resume_requested_install():
                    pass
                elif update_info.get('is_mandatory', False) and update_has_checksum(update_info.get('checksum')):
                    # Auto-start the pending update
                    self.logger.info("All transfers complete, starting pending update")
                    self._start_silent_update()
                    # `_pending_update` SİLİNMEZ: indirme/kurulum hatasında düğme/tepsi öğesi çalışmaya devam etsin
                elif self._auto_update_enabled():
                    self._schedule_auto_update()

            # Show Windows toast / folder completion
            notifications_enabled = self.config.get('general', 'notifications_enabled', True)
            if transfer.is_complete:
                if is_folder_transfer and folder_info and folder_path:
                    # Folder transfer - only show toast when all files are complete
                    try:
                        completed = folder_info.get('completed', 0)
                        total = folder_info.get('total', 0)
                        transfer_ids = folder_info.get('transfer_ids', [])

                        # Verify if any transfer in this folder is still active
                        has_active = any(
                            (t_item := self.transfer_manager.get_transfer(tid)) and t_item.is_active
                            for tid in transfer_ids
                        )

                        if completed >= total and not has_active:
                            # Force update all widgets belonging to this folder to 100% / Tamamlandı
                            for tid in transfer_ids:
                                t_item = self.transfer_manager.get_transfer(tid)
                                if t_item:
                                    self.window.update_transfer(t_item)
                            # Ensure Qt repaints widgets on screen before native toast is presented
                            QApplication.processEvents()
                            toast_shown = bool(self._show_folder_completion_toast(folder_path, folder_info, transfer))
                        # Klasördeki tek tek dosyalar için ileti yok: kartlar gösteriyor, klasör bitince tek ileti gelir
                    except Exception as toast_error:
                        self.logger.error(f"Error showing folder transfer toast: {toast_error}", exc_info=True)
                        filename = getattr(transfer, 'filename', t("file", lang))
                        self.window.show_status_message(
                            t("file_complete", lang).format(filename=filename)
                        )
                else:
                    # Check if transfer has relative_path (folder transfer but not tracked)
                    has_relative_path = hasattr(transfer, 'relative_path') and transfer.relative_path is not None

                    if has_relative_path:
                        pass  # izlenmeyen klasör dosyası: kart gösteriyor, ayrıca ileti yok
                    else:
                        # Single file transfer - show toast immediately
                        try:
                            # Immediate UI update and event flush before toast
                            self.window.update_transfer(transfer)
                            QApplication.processEvents()

                            filename = getattr(transfer, 'filename', t("file", lang))
                            direction_text = (
                                t("direction_sent", lang)
                                if transfer.direction == TransferDirection.SEND
                                else t("direction_received", lang)
                            )
                            is_foreground = bool(self.window and self.window.isVisible() and self.window.isActiveWindow())
                            if notifications_enabled and not is_foreground:
                                toast_shown = SystemToast.show(
                                    t("transfer_complete_title", lang),
                                    t("transfer_complete_toast", lang).format(
                                        filename=filename, direction=direction_text
                                    ),
                                )
                            self.window.show_status_message(f"✓ {filename} {direction_text}")
                        except Exception as toast_error:
                            self.logger.error(f"Error showing single file toast: {toast_error}", exc_info=True)
                            filename = getattr(transfer, 'filename', t("file", lang))
                            self.window.show_status_message(
                                t("file_complete", lang).format(filename=filename)
                            )
            elif transfer.is_failed:
                try:
                    if is_folder_transfer and folder_info and folder_path:
                        completed = folder_info.get('completed', 0)
                        total = folder_info.get('total', 0)
                        transfer_ids = folder_info.get('transfer_ids', [])
                        has_active = any(
                            (t_item := self.transfer_manager.get_transfer(tid)) and t_item.is_active
                            for tid in transfer_ids
                        )
                        if completed >= total and not has_active:
                            for tid in transfer_ids:
                                t_item = self.transfer_manager.get_transfer(tid)
                                if t_item:
                                    self.window.update_transfer(t_item)
                            QApplication.processEvents()
                            toast_shown = bool(self._show_folder_completion_toast(folder_path, folder_info, transfer))
                        else:
                            error_msg = localize_error(getattr(transfer, 'error_message', None) or t("unknown_error", lang), lang)
                            self.window.show_status_message(
                                t("file_failed", lang).format(filename=transfer.filename, error=error_msg)
                            )
                    else:
                        error_msg = localize_error(getattr(transfer, 'error_message', None) or t("unknown_error", lang), lang)
                        self.window.show_status_message(
                            t("file_failed", lang).format(filename=transfer.filename, error=error_msg)
                        )
                except Exception as error_display_error:
                    self.logger.error(f"Error displaying failure message: {error_display_error}", exc_info=True)
                    self.window.show_status_message(
                        f"✕ {transfer.filename} - {t('transfer_failed_generic', lang)}"
                    )

            # Update statistics
            stats = self.transfer_manager.get_statistics()
            self.window.update_statistics(
                stats['total_sent'],
                stats['total_received']
            )

            # Update tray icon
            active = self.transfer_manager.get_active_transfers()
            active_count = len(active)
            self.tray_icon.update_icon_with_badge(active_count)
            _refresh_taskbar(self, active)
            feedback = getattr(self, "_feedback", None)
            if feedback is not None:
                try:  # ses (iş bitince bir kez, bildirim yoksa) ve gelen dosyayı açma; ayarlar içeride okunur
                    feedback.transfer_finished(transfer, bool(toast_shown), not active)
                except Exception as feedback_error:
                    self.logger.warning(f"Aktarım sonu sesi/açma başarısız: {feedback_error}")
            if not active:
                self.window.notify_transfers_finished()  # pencere önde değilse görev çubuğu düğmesi yanıp söner
        except Exception as e:
            self.logger.exception(f"Error in _handle_transfer_complete_gui: {e}")
            # Still show basic status message even if there's an error
            try:
                lang = get_active_language(self.config)
                if transfer.is_complete:
                    self.window.show_status_message(
                        t("file_complete", lang).format(filename=transfer.filename)
                    )
                elif transfer.is_failed:
                    self.window.show_status_message(
                        t("file_failed", lang).format(
                            filename=transfer.filename,
                            error=localize_error(getattr(transfer, 'error_message', None) or t("unknown_error", lang), lang),
                        )
                    )
            except Exception:
                pass


    def _on_transfer_started(self, transfer: Transfer):
        """Handle transfer started"""
        self.logger.info(f"Transfer started: {transfer.filename}")

    def _on_user_refresh_devices(self):
        """Kullanıcı "Yenile"ye bastı: sonuç ("✓ N cihaz bulundu") pencerede bildirilir."""
        self._on_refresh_devices(announce=True)

    def _on_refresh_devices(self, announce: bool = False):
        """Cihaz listesini keşifle eşitle (liste ve seçim korunur). `announce`: sonucu kullanıcıya bildir
        (açılıştaki otomatik yenilemede bildirilmez)."""
        self.logger.info("Refreshing devices...")
        if hasattr(self.discovery, 'broadcast_now'):
            self.discovery.broadcast_now()

        self.window.device_list.begin_refresh()

        def add_devices_async():
            try:
                devices = list(self.discovery.get_devices().values())
                shown = [d for d in devices if d.is_online or d.is_manual]

                active_keys = {f"{d.ip}:{d.port}" for d in shown}
                for key in list(self.window.device_list.devices.keys()):
                    if key not in active_keys:
                        _, widget = self.window.device_list.devices[key]
                        if not getattr(widget.device, 'is_manual', False):
                            self.window.remove_device(widget.device)

                for device in shown:
                    self.window.add_device(device)

                if announce:
                    lang = get_active_language(self.config)
                    self.window.show_status_message(
                        t("devices_found", lang).format(count=len(shown)), 3000
                    )
            except Exception as e:
                self.logger.error(f"Error refreshing devices: {e}")
            finally:
                self.window.device_list.end_refresh()

            import threading
            threading.Thread(
                target=self.discovery.reprobe_manual_devices, daemon=True
            ).start()

        QTimer.singleShot(250, add_devices_async)

    def _on_client_connected(self, ip: str):
        """Handle client connection"""
        self.logger.info(f"Client connected from {ip}")

    def _on_port_changed(self, old_port: int, new_port: int):
        """Preferred port was busy; notify the user of the fallback."""
        from src.utils.locales import get_active_language, t
        lang = get_active_language(self.config)
        self.window.show_status_message(
            t("port_changed", lang).format(old=old_port, new=new_port),
            8000,
        )

    def _on_device_approval_callback(self, request):
        """Forward approval request from the server thread to the UI thread."""
        self.approval_requested.emit(request)

    def _handle_device_approval_gui(self, request):
        """Gelen gönderim / metin sorusu (kabul kapısı, `core.admission.IncomingRequest`): göndericiyi, öğeleri ve
        boyutları gösteren pencere. Pencere yanıtı düğmeye basılınca iletir; süre dolarsa ya da gönderici vazgeçerse
        kendiliğinden kapanır. Ne olursa olsun yanıt verilir ki gönderici takılmasın."""
        from src.gui.incoming_dialog import IncomingDialog, headline

        if request.event.is_set():  # kuyrukta beklerken süresi doldu / gönderici vazgeçti
            return
        lang = get_active_language(self.config)
        try:
            is_foreground = bool(self.window and self.window.isVisible() and self.window.isActiveWindow())
            # Bildirim seyreltilir: soru açtırıp kapatan bir gönderici bildirim yağdıramasın
            now = time.monotonic()
            quiet = now - getattr(self, "_last_incoming_toast", -1e9) < INCOMING_TOAST_GAP
            if self.config.get('general', 'notifications_enabled', True) and not is_foreground and not quiet:
                self._last_incoming_toast = now
                SystemToast.show(t("trust_toast_title", lang), headline(request, lang), duration="long")
        except Exception:
            pass
        try:
            # Ana pencere öne getirilmez ve pencere odağı çalmaz: kullanıcı başka yere yazarken açılan soru tuş
            # vuruşlarını yakalamasın (kabul bilinçli bir tıklama olmalı). Pencere kendi başına en üstte açılır;
            # ana pencere görünür ve simge durumunda değilse onun üstünde ortalanır.
            window = self.window
            visible = bool(window is not None and window.isVisible() and not window.isMinimized())
            dialog = IncomingDialog(window if visible else None, lang, request)
            if QApplication.activeWindow() is None:
                dialog.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            dialog.exec()
            dialog.deleteLater()
        except Exception as error:
            self.logger.error(f"Gelen gönderim sorusu gösterilemedi: {error}")
        finally:
            if not request.event.is_set():
                answer = getattr(request, "answer", None)
                if answer is not None:
                    answer(False)
                else:
                    request.approved = False
                    request.event.set()

    def _on_certificate_changed_callback(self, request):
        """Gönderim iş parçacığından: güvenilen cihazın sertifikası değişti; soru arayüz iş parçacığına iletilir
        (gönderim iş parçacığı yanıtı `request.event` ile bekler)."""
        self.certificate_change_requested.emit(request)

    def _handle_certificate_change_gui(self, request):
        """Güvenilen cihazın sabitlenmiş sertifikası değişti (gönderirken): kullanıcıya uygulamanın kendi soru
        kutusuyla sorulur. Evet: yalnızca o cihazın kaydındaki sertifika yenisiyle değişir ve gönderim sürer.
        Hayır (varsayılan; Enter/Esc): o gönderim iptal edilir. Ne olursa olsun yanıt verilir ki gönderim takılmasın."""
        from src.gui.trust_dialog import ask_confirm

        approved = False
        try:
            lang = get_active_language(self.config)
            try:
                self._show_window()
            except Exception:
                pass
            approved = ask_confirm(
                self.window,
                t("cert_changed_title", lang),
                t("cert_changed_text", lang).format(name=request.device_name),
                t("yes", lang),
                t("no", lang),
            )
        except Exception as error:
            self.logger.error(f"Sertifika değişikliği sorusu gösterilemedi: {error}")
        finally:
            request.answer(bool(approved))

    def _on_update_check_message(self, level: str, title: str, message: str):
        """Manuel denetim sonucu için pop-up açılmaz: ayarlardaki durum satırı gösterir; burada yalnızca günlüğe yazılır."""
        self.logger.info(f"Güncelleme denetimi ({level}): {title} - {message}")

    # ------------------------------------------------------------------ güncelleme akışı
    # Durum: _update_phase "idle" -> "downloading" -> "installing" (-> uygulama TEMİZ çıkar, yeni sürüm açılır).
    # Hata/iptalde "idle"a döner. Aynı anda tek indirme/kurulum vardır (`_update_in_progress`).
    def _main_window_visible(self) -> bool:
        window = getattr(self, "window", None)
        return bool(window is not None and window.isVisible() and not window.isMinimized())

    def _update_in_progress(self) -> bool:
        if getattr(self, "_update_phase", "idle") != "idle":
            return True
        for name in ("download_thread", "install_thread"):
            thread = getattr(self, name, None)
            if thread is not None and thread.isRunning():
                return True
        return False

    def _declined_version(self) -> str:
        """Kullanıcının "Daha sonra" dediği (ya da indirmeyi iptal ettiği) sürüm: otomatik kurulum onu kurmaz."""
        try:
            return str(self.config.get('advanced', 'declined_update_version', None) or '')
        except Exception:
            return ''

    def _install_unsupported_reason(self) -> Optional[str]:
        """Bu çalışma biçiminde (kaynaktan / Windows dışı) kendini güncelleme yok: kullanıcıya gösterilecek metin."""
        reason = unsupported_reason()
        if reason is None:
            return None
        lang = get_active_language(self.config)
        return t("update_unsupported_os" if reason == "os" else "update_unsupported_source", lang)

    def _on_update_available(self, version: str, download_url: str, release_notes: str,
                            is_mandatory: bool, file_size: int, checksum: str):
        """Sessiz denetim yeni sürüm buldu: pop-up AÇILMAZ. Sürüm Ayarlar'daki "Güncelle" düğmesinde ve
        tepsinin en üstünde ("Güncelle · vX") görünür; "otomatik kur" açıksa uygulama kullanılmıyorken kendiliğinden kurulur."""
        ready = getattr(self, '_ready_update', None)
        if ready and ready.get('version') != version:
            # Daha yeni bir sürüm sunuldu: indirilmiş eski paket kurulmasın; eski sürüm için verilen "Şimdi Güncelle"
            # isteği de yenisine geçmez (yenisi aktarım sonrası boşta olmayı bekler)
            self._ready_update = None
            self._install_when_ready = False
            self._install_now = False
            if not self._update_in_progress():
                self.update_installer.cleanup()
        self._pending_update = {
            'version': version,
            'download_url': download_url,
            'file_size': file_size,
            'checksum': checksum,
            'release_notes': release_notes,
            'is_mandatory': is_mandatory
        }
        self.window.set_update_available(version)
        self.tray_icon.set_update_available(True, version)

        # Zorunlu güncelleme kullanıcıya sorulmadan kurulur; ama YALNIZCA sunucu SHA-256 verdiyse. Doğrulanamayan paket
        # kimse görmeden kurulmaz: sürüm düğmede/tepside bekler, kullanıcı pencereden elle kurabilir.
        if is_mandatory and not update_has_checksum(checksum):
            self.logger.warning(
                "Zorunlu güncelleme sağlama toplamı içermiyor: sessizce kurulmayacak (düğmeyle elle kurulabilir)"
            )
        elif is_mandatory:
            active_transfers = self.transfer_manager.get_active_transfers()
            if active_transfers:
                self.logger.info(
                    f"Zorunlu güncelleme var ama {len(active_transfers)} aktarım sürüyor - bitince kurulacak"
                )
                return
            self._start_silent_update()
            return

        self._schedule_auto_update()

    # ------------------------------------------------------------------ otomatik kurulum (kullanılmıyorken)
    AUTO_UPDATE_POLL_MS = 30_000

    @staticmethod
    def update_is_idle(active_transfers: int, window_shown: bool, modal_open: bool) -> bool:
        """Uygulama "kullanılmıyor" mu: aktarım sürerken, bir diyalog açıkken ya da pencere ekrandayken
        (gizli/simge durumunda değilken) değil (kurulum uygulamayı kısa süre yeniden başlatır)."""
        if active_transfers > 0 or modal_open:
            return False
        return not window_shown

    def _is_idle_for_update(self) -> bool:
        from PyQt6.QtWidgets import QApplication
        return self.update_is_idle(
            len(self.transfer_manager.get_active_transfers()),
            self._main_window_visible(),
            QApplication.activeModalWidget() is not None,
        )

    def _auto_update_enabled(self) -> bool:
        return bool(
            self.config.get('advanced', 'auto_update_check', True)
            and self.config.get('advanced', 'auto_update_install', True)
        )

    def _schedule_auto_update(self):
        """"Otomatik kur" açıksa uygun ana kadar yoklar (kapalıysa hiçbir şey yapmaz)."""
        if not self._auto_update_enabled():
            return
        if self._auto_update_timer is None:
            self._auto_update_timer = QTimer()
            self._auto_update_timer.timeout.connect(self._try_auto_update)
        if not self._auto_update_timer.isActive():
            self._auto_update_timer.start(self.AUTO_UPDATE_POLL_MS)
        QTimer.singleShot(3000, self._try_auto_update)

    def _stop_auto_update_timer(self):
        if self._auto_update_timer is not None:
            self._auto_update_timer.stop()

    def _try_auto_update(self):
        info = self._pending_update
        if not info:
            return
        if not self._auto_update_enabled():
            self._stop_auto_update_timer()
            return
        if self._update_in_progress():
            return
        if not info.get('is_mandatory') and self._declined_version() == str(info.get('version')):
            # Kullanıcı bu sürüme "Daha sonra" dedi: kendiliğinden kurulmaz (tepsi/düğme kalır, elle kurulabilir)
            self.logger.info("Kullanıcı bu güncellemeyi erteledi: otomatik kurulmayacak (düğmeyle elle kurulabilir)")
            self._stop_auto_update_timer()
            return
        if self._install_unsupported_reason():
            self.logger.info("Bu çalışma biçiminde otomatik kurulum desteklenmiyor (kaynaktan / Windows dışı)")
            self._stop_auto_update_timer()
            return
        if not update_has_checksum(info.get('checksum')):
            # Onaysız kurulumu kimse görmeden yapma: sunucu sağlama toplamı vermediyse yalnızca düğmeyle kurulur.
            self.logger.info("Güncelleme sağlama toplamı içermiyor: otomatik kurulmayacak (düğmeyle elle kurulabilir)")
            self._stop_auto_update_timer()
            return
        if not self._is_idle_for_update():
            return
        self._stop_auto_update_timer()
        self.logger.info("Uygulama kullanılmıyor: güncelleme sessizce kuruluyor")
        self._start_silent_update()

    def _start_silent_update(self):
        info = self._pending_update
        if not info or self._update_in_progress() or self.update_dialog is not None:
            return
        if self._install_unsupported_reason():
            self.logger.info("Sessiz güncelleme atlandı: bu çalışma biçiminde kurulum desteklenmiyor")
            return
        if not update_has_checksum(info.get('checksum')):
            # Son savunma hattı (zorunlu güncelleme dahil her sessiz yol): SHA-256 yoksa kimse görmeden kurulmaz
            self.logger.warning("Sessiz güncelleme atlandı: sunucu sağlama toplamı vermedi")
            return
        self._silent_update = True
        self._update_requested = False
        self._start_update_download(info['version'], info['download_url'], info['file_size'], info['checksum'])

    def _resume_requested_install(self) -> bool:
        """Aktarımlar bitti: kullanıcının istediği ama aktarım yüzünden ertelenen kurulum şimdi yapılır (hazır paketle)."""
        info = self._pending_update
        ready = getattr(self, '_ready_update', None)
        if not (getattr(self, '_install_when_ready', False) and info and ready
                and ready.get('version') == info.get('version')) or self._update_in_progress():
            return False
        if self._other_window_open():
            # Yeniden başlatma açık bir pencereyi (Ayarlar, Metin Gönder…) kapatırdı: paket bekler, balona tıklayınca kurulur
            self.logger.info("Aktarımlar bitti ama açık bir pencere var: güncelleme bekletildi")
            self._notify_update_ready()
            return True
        self.logger.info("Aktarımlar bitti: ertelenen (istenen) güncelleme kuruluyor")
        self._silent_update = self.update_dialog is None
        self._start_update_download(info['version'], info['download_url'], info['file_size'], info['checksum'])
        return True

    def _notify_silent_failure(self, error_message: str):
        """Arka plan güncellemesi başarısız: pop-up yok; günlük + tepsi balonu (düğme yeniden denemek için durur)."""
        self.logger.error(f"Sessiz güncelleme başarısız: {error_message}")
        lang = get_active_language(self.config)
        text = t("update_auto_failed", lang)
        try:
            from PyQt6.QtWidgets import QSystemTrayIcon
            title = t("notify_update_failed", lang)
            if not self.tray_icon.show_message(title, text, QSystemTrayIcon.MessageIcon.Warning):
                SystemToast.show(title, text)
        except Exception:
            pass

    # ------------------------------------------------------------------ güncelleme penceresi
    def _open_update_dialog(self):
        """Kullanıcı düğmeye/tepsiye tıkladı: sürüm, boyut ve sürüm notlarıyla güncelleme penceresi (doğrudan kurmaz)."""
        from src.gui.update_dialog import UpdateDialog
        info = self._pending_update
        if not info:
            return
        existing = self.update_dialog
        if existing is not None:
            existing.raise_()
            existing.activateWindow()
            return
        # Ana pencere gizliyken (tepsiden) pencere ona bağlanmaz: görev çubuğunda kendi düğmesi olur ve öne gelir
        parent = self.window if self._main_window_visible() else None
        dialog = UpdateDialog(
            version=info['version'],
            release_notes=info.get('release_notes', ''),
            is_mandatory=False,
            parent=parent,
            lang=get_active_language(self.config),
            file_size=info.get('file_size'),
        )
        self.update_dialog = dialog
        dialog.update_accepted.connect(self._on_dialog_update_accepted)
        dialog.update_deferred.connect(self._defer_update)
        dialog.update_cancelled.connect(self._cancel_update_download)
        dialog.update_backgrounded.connect(self._background_update_download)
        dialog.install_now_requested.connect(self._request_install_now)
        # Süren bir (sessiz) indirme/kurulum varsa pencere doğru durumda açılsın
        phase = getattr(self, '_update_phase', 'idle')
        if phase == "downloading":
            # Pencere süren indirmeye katıldı: sonuç (hata, aktarım yüzünden erteleme) artık pencerede görünür
            self._silent_update = False
            dialog.show_downloading_state()
        elif phase == "installing":
            dialog.show_installing_state()
        elif self._install_queued() and self.transfer_manager.get_active_transfers():
            dialog.show_waiting_state()  # paket hazır, aktarımlar bitince kurulacak
        self._refresh_update_busy()  # aktarım sürüyorsa: Aktarım Bitince Güncelle · Şimdi Güncelle

        def _bring_to_front():
            dialog.raise_()
            dialog.activateWindow()

        QTimer.singleShot(0, _bring_to_front)
        try:
            dialog.exec()
        finally:
            if self.update_dialog is dialog:
                self.update_dialog = None
            self._refresh_update_busy()
            self._refresh_update_busy()

    def _on_dialog_update_accepted(self):
        """Pencerede "Şimdi Güncelle" / "Tekrar dene": indirmeyi başlat (aktarım/yazma izni/kaynak denetimleri orada)."""
        info = self._pending_update
        if not info:
            return
        self._silent_update = False
        self._update_requested = True
        # Kullanıcı istedi: aktarım sürüyorsa ("Aktarım Bitince Güncelle") indirilir, kurulum aktarımlar bitince
        self._install_when_ready = True
        self._start_update_download(info['version'], info['download_url'], info['file_size'], info['checksum'])
        self._refresh_update_busy()

    def _blocked_text(self, count: int) -> str:
        return t("update_blocked_inline", get_active_language(self.config)).format(count=count)

    def _start_update_download(self, version: str, download_url: str, file_size: int, checksum: str):
        """Start downloading the update"""
        import os
        lang = get_active_language(self.config)
        silent = bool(getattr(self, '_silent_update', False))
        dialog = self.update_dialog

        if self._update_in_progress():
            # Aynı anda ikinci indirme başlamaz
            self.logger.info("Güncelleme zaten sürüyor: ikinci indirme başlatılmadı")
            phase = getattr(self, '_update_phase', 'idle')
            if dialog is not None:
                if phase == 'downloading':
                    dialog.show_downloading_state()
                elif phase == 'installing':
                    dialog.show_installing_state()
                elif not silent:  # iptal edilen önceki indirmenin iş parçacığı henüz bitmedi
                    dialog.show_notice(t("update_busy_inline", lang))
            return

        # Kaynaktan çalışırken / Windows dışında otomatik kurulum yok: satır içi ileti, hiç indirme yok
        unsupported = self._install_unsupported_reason()
        if unsupported:
            self._update_failed(unsupported, retry=False)
            return

        # Son kez aktarım denetimi: aktarım sürerken indirme/kurulum başlamaz (pencere "indiriliyor"da takılmaz)
        # Kullanıcı kurulumu istediyse ("Aktarım Bitince Güncelle" / onaylı "Şimdi Güncelle") indirme yine başlar; kurulum
        # `_start_installation`da bekler (aktarım kesilmez)
        active_transfers = self.transfer_manager.get_active_transfers()
        if active_transfers and (silent or not getattr(self, '_install_when_ready', False)):
            if silent:
                self._silent_update = False
                self.logger.info("Sessiz güncelleme ertelendi: aktarım sürüyor")
            elif dialog is not None:
                dialog.show_notice(self._blocked_text(len(active_transfers)))
            return

        # Klasör yazılamıyorsa indirme boşa gitmesin
        exe = current_exe()
        try:
            self_update.check_writable(exe)
        except self_update.PackageError as exc:
            self.logger.error(f"Güncelleme için klasör yazılamıyor: {exc}")
            self._update_failed(t("update_no_write", lang).format(folder=os.path.dirname(exe)))
            return

        self.logger.info(f"Starting update download: {version}")
        self._downloading_version = version
        self._update_phase = "downloading"
        if dialog is not None:
            dialog.show_downloading_state()

        # Daha önce indirilip doğrulanmış (ama aktarım yüzünden kurulamamış) paket varsa yeniden indirilmez
        ready = getattr(self, '_ready_update', None)
        if ready and ready.get('version') == version and os.path.exists(ready.get('path') or ''):
            self.update_installer.downloaded_file = ready['path']
            self._on_download_complete(ready['path'])
            return

        # Start download in a separate thread to avoid blocking UI
        self.download_thread = DownloadThread(
            self.update_installer,
            download_url,
            file_size if file_size and file_size > 0 else None,
            checksum if checksum else None,
        )
        self.download_thread.start()

    def _on_download_progress(self, downloaded: int, total: int, speed_mbps: float):
        """Handle download progress update"""
        if self.update_dialog:
            self.update_dialog.update_download_progress(downloaded, total, speed_mbps)

    def _on_download_complete(self, file_path: str):
        """Handle download complete"""
        self.logger.info(f"Download complete: {file_path}")
        if getattr(self, '_update_phase', 'idle') != 'downloading':
            # İndirme biterken kullanıcı iptal etmişti: paket kurulmaz
            self.logger.info("Güncelleme iptal edilmişti: indirilen paket kullanılmıyor")
            self.update_installer.cleanup()
            return
        if not self.update_installer.last_verified:
            self.logger.warning("Güncelleme sunucu sağlama toplamıyla doğrulanamadı (sunucu vermedi)")
        self._ready_update = {'version': getattr(self, '_downloading_version', None), 'path': file_path}

        # Zorunlu güncellemede diyalog yoktur; kurulum yine de başlamalı (eskiden hiç başlamıyordu)
        if self.update_dialog:
            self.update_dialog.show_download_complete()
        QTimer.singleShot(300, self._start_installation)

    def _update_failed(self, message: str, retry: bool = True):
        """Güncelleme hatası (indirme, kurulum, ön denetim): QMessageBox YOK. Pencere açıksa satır içi hata
        ("Tekrar dene" ile) gösterilir; arka plan güncellemesinde günlük + tepsi balonu."""
        silent = bool(getattr(self, '_silent_update', False))
        self._silent_update = False
        self._install_when_ready = False
        self._install_now = False
        dialog = self.update_dialog
        if dialog is not None:
            lang = get_active_language(self.config)
            dialog.show_error(localize_error(message, lang), retry=retry)
        elif silent:
            self._notify_silent_failure(message)

    def _on_download_failed(self, error_message: str):
        """Handle download failure"""
        self._update_phase = "idle"
        if error_message == "cancelled":
            # Kullanıcı iptali hata değildir
            self.logger.info("Update download cancelled by user")
            return
        self.logger.error(f"Download failed: {error_message}")
        self._ready_update = None
        # `_pending_update` SİLİNMEZ: zorunlu güncellemede de tepsi/düğme çalışır kalır, yeniden denenebilir
        self._update_failed(error_message)

    def _postpone_install_for_transfers(self, count: int):
        """Kurulum anında aktarım sürüyor: kurma, (hazır paketle) beklemeye dön. Kullanıcı istediyse aktarımlar bitince
        kendiliğinden kurulur (`_resume_requested_install`); pencere "hazır · aktarımlar bitince kurulacak" gösterir."""
        self._update_phase = "idle"
        self._silent_update = False
        self._install_now = False  # onaylanmamış (yeni başlamış) bir aktarım var: sessizce kesilmez
        dialog = self.update_dialog
        if dialog is not None:
            # (Önce pencere: arka planda başlayıp sonra açılan pencere de "indirme tamam"da takılı kalmasın)
            if getattr(self, '_install_when_ready', False) and hasattr(dialog, "show_waiting_state"):
                dialog.show_waiting_state()
            else:
                dialog.show_notice(self._blocked_text(count))
        else:
            self.logger.info("Güncelleme ertelendi: aktarım sürüyor (paket hazır, aktarımlar bitince kurulacak)")
        self._refresh_update_busy()

    def _start_installation(self):
        """Start installation process"""
        if getattr(self, '_update_phase', 'idle') != 'downloading':
            return  # iptal edildi ya da durum değişti
        # Aktarım sürerken ASLA kurulmaz; tek istisna: kullanıcı tam bu aktarımların kesilmesini onayladı ("Şimdi Güncelle")
        active_transfers = self.transfer_manager.get_active_transfers()
        if active_transfers and not self._may_interrupt(active_transfers):
            self._postpone_install_for_transfers(len(active_transfers))
            return
        info = getattr(self, '_pending_update', None) or {}
        if (not active_transfers and self.update_dialog is None and not info.get('is_mandatory')
                and getattr(self, '_install_when_ready', False) and self._other_window_open()):
            # Kullanıcı başka işe geçti (pencere kapalı, Ayarlar / Metin Gönder açık): yeniden başlatma onu kapatırdı
            self._update_phase = "idle"
            self._silent_update = False
            self._notify_update_ready()
            return

        self.logger.info("Starting installation..." + (f" ({len(active_transfers)} aktarım onayla kesiliyor)"
                                                         if active_transfers else ""))
        self._install_when_ready = False
        self._install_now = False
        self._update_phase = "installing"
        if self.update_dialog:
            self.update_dialog.show_installing_state()

        # Kurulum iş parçacığında (paketi aç, exe'yi değiştir, yeni sürümü başlat); sonuç sinyalle gelir
        self.install_thread = InstallThread(
            self.update_installer, self._main_window_visible(), self.update_checker.current_version
        )
        self.install_thread.start()

    def _quit_for_update(self):
        """Kurulum bitti: yeni sürüm bizi `--wait-pid` ile bekliyor; TEMİZ çık (aboutToQuit -> stop(), zorla öldürme yok)."""
        self.logger.info("Closing application for update restart...")
        self._quitting_for_update = True
        if self.update_dialog:
            self.update_dialog.show_install_complete()
        try:
            self.tray_icon.hide()  # eski tepsi simgesi çıkış sırasında hayalet olarak kalmasın
        except Exception:
            pass
        # Görünür pencereyle çıkış, E2E'de (A3) bazı koşularda Qt kapanışında yerel `access violation` (crash.log) verdi.
        # Yalnızca `hide()` yetmedi (FlexiKey'de 16/100 -> 5/100): `finished` sinyali çıkmaz, pencere Python sonlandırmasına kadar
        # yaşar. `hide()` closeEvent'i çağırmaz ("Kuruluyor" penceresi reddedemez); `deleteLater()` `exec()` sonunda işlenir.
        dialog = self.update_dialog
        if dialog is not None:
            self.update_dialog = None
            dialog.hide()
            dialog.deleteLater()
        QApplication.quit()
        # Kurulum sırasında açık "Güncelleme" penceresi kapanmayı reddeder ve Qt 6'da `quit()` görünür pencereleri kapatmayı dener:
        # reddeden olursa çıkış İPTAL olur (E2E'de eski süreç sonsuza dek yaşadı). `exit(0)` pencerelerden bağımsızdır
        # (aboutToQuit yine çalışır); çıkış yine de takılırsa sert çıkış (yeni sürüm bizi bekliyor).
        QCoreApplication.exit(0)
        from src.utils.update_policy import is_frozen
        if is_frozen():
            self_update.arm_exit_watchdog()

    def _on_install_started(self):
        """Handle installation started"""
        self.logger.info("Installation started")

    def _on_install_complete(self):
        """Handle installation complete"""
        self.logger.info("Installation complete")
        self._quit_for_update()

    def _on_install_failed(self, error_message: str):
        """Handle installation failure"""
        self.logger.error(f"Installation failed: {error_message}")
        self._update_phase = "idle"
        self._ready_update = None
        try:
            self.update_installer.cleanup()
        except Exception:
            pass
        self._update_failed(error_message)

    def _defer_update(self):
        """Handle user deferring update"""
        self.logger.info("User deferred update")
        self._install_when_ready = False
        self._install_now = False
        if hasattr(self, '_pending_update') and self._pending_update:
            self.config.set(
                'advanced',
                'declined_update_version',
                self._pending_update['version']
            )
            self.tray_icon.set_update_available(True, self._pending_update['version'])

    def show_pending_update(self):
        """Ayarlar'daki düğmeden / tepsiden seçilen güncelleme penceresini aç."""
        if not self._pending_update:
            return
        self._open_update_dialog()

    def _background_update_download(self):
        """İndirme sürerken pencere kapatıldı (Esc / X): indirme sürer, bitince kurulur. Pencere olmadığından hata
        artık tepsi balonuyla bildirilir (sessiz güncelleme gibi)."""
        self.logger.info("Update dialog closed: download continues in the background")
        if getattr(self, '_update_phase', 'idle') == 'downloading':
            self._silent_update = True
            # Kullanıcı "Şimdi Güncelle" dediyse aktarım yüzünden ertelenen kurulum aktarımlar bitince yapılır
            self._install_when_ready = bool(getattr(self, '_update_requested', False))

    def _cancel_update_download(self):
        """Handle user cancelling update download (İptal düğmesi)"""
        self.logger.info("User cancelled update download")
        self._update_phase = "idle"
        self._install_when_ready = False
        self._install_now = False
        # İndirme döngüsü bayrağı görüp kendi dosyasını siler (açık dosyayı buradan silmeyi denemeyiz)
        self.update_installer.cancel_download()
        version = getattr(self, '_downloading_version', None)
        if version:
            # İptal de bir "şimdi değil"dir: otomatik kurulum o sürümü arkadan yeniden indirmeye kalkmasın
            self.config.set('advanced', 'declined_update_version', version)

    # ------------------------------------------------------------------ aktarım sürerken güncelleme
    def _other_window_open(self) -> bool:
        """Güncelleme penceresi dışında açık (kalıcı) bir pencere var mı (Ayarlar, onay kutusu…)?"""
        from PyQt6.QtWidgets import QApplication
        try:
            modal = QApplication.activeModalWidget()
        except Exception:
            return False
        return modal is not None and modal is not self.update_dialog

    def _may_interrupt(self, active) -> bool:
        """Kurulum şu aktarımları kesebilir mi: yalnızca kullanıcı "Şimdi Güncelle" ile tam bunları onayladıysa."""
        if not getattr(self, '_install_now', False):
            return False
        confirmed = getattr(self, '_install_now_ids', frozenset())
        return all(getattr(item, 'transfer_id', None) in confirmed for item in active)

    def _install_queued(self) -> bool:
        """Kullanıcının istediği kurulum aktarımların bitmesini bekliyor mu (indiriliyor ya da paket hazır)?"""
        if not getattr(self, '_install_when_ready', False):
            return False
        phase = getattr(self, '_update_phase', 'idle')
        if phase == 'installing':
            return False
        if phase == 'downloading':
            return True
        ready = getattr(self, '_ready_update', None)
        info = getattr(self, '_pending_update', None)
        return bool(ready and info and ready.get('version') == info.get('version'))

    def _refresh_update_busy(self):
        """Aktarım başladı/bitti ya da kurulum durumu değişti: açık güncelleme penceresi (düğmeler, bilgi satırı), ana
        penceredeki "aktarımlar bitince kurulacak" baloncuğu ve başlıktaki ↑ ipucu aynı durumu göstersin. Pencere açıkken
        ya da kurulum beklerken saniyede bir yinelenir (aktarımlar birçok yoldan başlar/biter)."""
        try:
            count = len(self.transfer_manager.get_active_transfers())
        except Exception:
            count = 0
        installing_now = bool(getattr(self, '_install_now', False))
        dialog = getattr(self, 'update_dialog', None)
        if dialog is not None and hasattr(dialog, "set_busy"):
            dialog.set_busy(count, stopping=installing_now)
        queued = self._install_queued()
        text = ""
        if count and queued:
            lang = get_active_language(self.config)
            if installing_now:
                key = "update_wait_stopping"
            elif getattr(self, '_update_phase', 'idle') == 'downloading':
                key = "update_wait_downloading"
            else:
                key = "update_wait_ready"
            text = t(key, lang)
        window = getattr(self, 'window', None)
        setter = getattr(window, "set_update_waiting", None)
        if callable(setter):
            setter(text)
        self._keep_busy_timer(dialog is not None or queued)

    def _keep_busy_timer(self, needed: bool) -> None:
        from PyQt6.QtWidgets import QApplication
        timer = getattr(self, '_busy_timer', None)
        if not needed:
            if timer is not None:
                timer.stop()
            return
        if QApplication.instance() is None:
            return
        if timer is None:
            timer = QTimer()
            timer.setInterval(1000)
            timer.timeout.connect(self._refresh_update_busy)
            self._busy_timer = timer
        if not timer.isActive():
            timer.start()

    def _confirm_interrupt_transfers(self, parent, count: int) -> bool:
        """"Şimdi Güncelle" aktarım sürerken: süren aktarımlar kesilsin mi? (varsayılan ve Esc: Vazgeç)"""
        from src.gui.trust_dialog import ask_confirm
        lang = get_active_language(self.config)
        return ask_confirm(parent, t("update_stop_title", lang), t("update_stop_text", lang).format(count=count),
                           t("update_stop_yes", lang), t("update_stop_no", lang))

    def _request_install_now(self):
        """Pencerenin ikincil "Şimdi Güncelle" / "Şimdi Kur" düğmesi ya da baloncuktaki "Şimdi Kur…". Aktarım sürüyorsa önce
        sorulur; evet denirse güncelleme indirilir (hazırsa hemen) ve kurulum ONAYLANAN aktarımları keser. Kesilen
        aktarımların yarım dosyaları silinmez (devam edebilir); onaydan sonra başlayan aktarım kesilmez, beklenir."""
        import os
        info = self._pending_update
        if not info or getattr(self, '_update_phase', 'idle') == 'installing':
            return
        active = self.transfer_manager.get_active_transfers()
        if not active:
            self._on_dialog_update_accepted()  # aktarım bu arada bitti: soru yok
            return
        unsupported = self._install_unsupported_reason()
        if unsupported:
            self._update_failed(unsupported, retry=False)
            return
        exe = current_exe()
        try:
            self_update.check_writable(exe)  # kurulamayacaksa aktarımlar boşuna kesilmesin
        except self_update.PackageError as exc:
            self.logger.error(f"Güncelleme için klasör yazılamıyor: {exc}")
            lang = get_active_language(self.config)
            self._update_failed(t("update_no_write", lang).format(folder=os.path.dirname(exe)))
            return
        parent = self.update_dialog or self.window
        if not self._confirm_interrupt_transfers(parent, len(active)):
            return  # Vazgeç: aktarımlar sürer, pencere olduğu gibi kalır
        self.logger.info(f"Kullanıcı onayladı: {len(active)} aktarım kesilip güncelleme kurulacak")
        self._install_now = True
        self._install_now_ids = frozenset(getattr(item, 'transfer_id', None) for item in active)
        self._install_when_ready = True
        self._update_requested = True
        self._silent_update = False
        if getattr(self, '_update_phase', 'idle') == 'downloading':
            self._refresh_update_busy()  # indirme bitince kurulur
            return
        self._start_update_download(info['version'], info['download_url'], info['file_size'], info['checksum'])
        self._refresh_update_busy()

    def _show_update_wait_menu(self):
        """Baloncuğa tıklandı: Şimdi Kur… · Kurulumu Ertele · Ayrıntılar…"""
        from PyQt6.QtGui import QCursor
        menu = self._build_update_wait_menu()
        menu.exec(QCursor.pos())
        menu.deleteLater()

    def _build_update_wait_menu(self):
        from PyQt6.QtWidgets import QMenu
        lang = get_active_language(self.config)
        menu = QMenu(self.window)
        if not getattr(self, '_install_now', False):
            menu.addAction(t("update_wait_install_now", lang), self._request_install_now)
        menu.addAction(t("update_wait_postpone", lang), self._postpone_waiting_install)
        menu.addSeparator()
        menu.addAction(t("update_wait_details", lang), self.show_pending_update)
        return menu

    def _postpone_waiting_install(self):
        """Baloncuktaki "Kurulumu Ertele": aktarımlar bitince kurulmaz ("Daha Sonra" ile aynı; ↑ ve tepsi satırı kalır).
        İndirme sürüyorsa durdurulur (İptal ile aynı), inmiş paket saklanır."""
        if getattr(self, '_update_phase', 'idle') == 'downloading':
            self._cancel_update_download()
        else:
            self._defer_update()
        self._refresh_update_busy()

    def _notify_update_ready(self):
        """Paket hazır ama kurulum bekletildi: tepsi balonu; tıklanınca güncelleme penceresi açılır ("Şimdi Güncelle" kurar)."""
        lang = get_active_language(self.config)
        title, text = t("notify_update_ready", lang), t("update_ready_click", lang)
        self._notification_click = ("update", time.time())
        try:
            if not self.tray_icon.show_message(title, text):
                SystemToast.show(title, text)
        except Exception:
            pass
        self._refresh_update_busy()

    def _on_tray_message_clicked(self):
        click, self._notification_click = getattr(self, '_notification_click', None), None
        if click and click[0] == "update" and time.time() - click[1] < 600:
            QTimer.singleShot(0, self.show_pending_update)

    def _handle_file_received_gui(self, transfer: Transfer):
        """Handle file received - main thread"""
        try:
            # Add to UI first (so user sees incoming transfer)
            if transfer and hasattr(transfer, 'filename') and hasattr(transfer, 'device_name'):
                # Gönderici aynı kimlikle yeniden denedi (önceki deneme başarısız bitmişti): yeni denemenin
                # sonucu da işlenmeli, yoksa başarılı tekrar geçmişe/bildirime/klasör sayacına yansımaz
                self._handled_completion_ids.discard(transfer.transfer_id)
                self.window.add_transfer(transfer)
                self._find_folder_transfer_info(transfer)
                _refresh_taskbar(self)  # gelen kart listede belirir: ayrıca ileti yok
        except Exception as e:
            self.logger.exception(f"Error in _handle_file_received_gui: {e}")

    # Window event handlers
    def _show_window(self):
        """Ana pencereyi göster: tepsiden/simge durumundan önceki haline (ekranı kaplıyorsa kaplayarak) döner."""
        self.window.restore_from_tray()

        # Tepsiden dönünce listeyi sıfırlama — boş durum (Cihaz Ekle) anlık görünmesin.
        try:
            if hasattr(self.window, "device_list"):
                self.window.device_list._update_all_widget_styles()
            self.window.update()
            self.window.repaint()
            self.logger.debug("Window restored from tray - UI refreshed")
        except Exception as e:
            self.logger.error(f"Error refreshing UI on window restore: {e}")

    def _quit_application(self):
        """Quit application"""
        self.stop()
        QApplication.quit()
