"""TransferTCP"""

from sys import argv, exit
import sys
import os

# Başlatıldığı klasör (main() kendi klasörüne geçmeden önce): "--send" ile verilen göreli yollar buna göre çözülür
_LAUNCH_CWD = os.getcwd()
from os.path import exists

# Komut satırı (--cli; betikler ve yapay zekâ ajanları için): pencere, tepsi, tek kopya kilidi, Katılımsız kurulum ve
# güncelleme yok; Qt pencere modülleri hiç yüklenmez (bkz. src/cli.py). Bu yüzden PyQt içe aktarımlarından ÖNCE.
if __name__ == "__main__" and len(argv) > 1 and argv[1] == "--cli":
    from src import cli as _cli

    exit(_cli.main(argv[2:]))

from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.app import Application
from src.utils.helpers import get_application_path, get_asset_path


def _install_shutdown_hook(app, transfer_app) -> None:
    """Normal çıkışta (tepsi menüsü -> QApplication.quit()) kapanış adımlarını çalıştırır.

    Önceden yalnızca güncelleme yeniden başlatması stop() çağırıyordu; tepsiden çıkışta
    GOODBYE yayını, TCP sunucusunu kapatma ve veritabanı kapatma hiç çalışmıyordu.
    """
    app.aboutToQuit.connect(transfer_app.stop)


def _setup_dpi():
    if sys.platform == "win32":
        try:
            import ctypes
            try:
                ctypes.windll.user32.SetProcessDpiAwarenessContext(-4)
            except Exception:
                try:
                    ctypes.windll.shcore.SetProcessDpiAwareness(2)
                except Exception:
                    ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _set_app_id():
    if sys.platform == "win32":
        try:
            import ctypes
            set_app_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
            set_app_id.argtypes = [ctypes.c_wchar_p]
            set_app_id.restype = ctypes.HRESULT
            set_app_id("TransferTCP.App")
        except Exception:
            pass


def _try_raise_existing(socket_name: str, message: bytes = b"raise") -> bool:
    """Çalışan kopyaya ileti (bkz. utils/instance_ipc): pencereyi öne getir ya da Gezgin'den gelen yolları gönder."""
    from PyQt6.QtNetwork import QLocalSocket
    from src.utils import instance_ipc
    sock = QLocalSocket()
    sock.connectToServer(socket_name)
    if sock.waitForConnected(300):
        # Kanalı dinleyen süreç bu kullanıcının değilse (ad başka bir kullanıcı tarafından önceden alınmış) hiçbir şey
        # gönderilmez: Gezgin'den gelen yollar ona gitmesin
        if not instance_ipc.pipe_server_is_ours(int(sock.socketDescriptor())):
            sock.abort()
            try:
                from src.utils.logger import get_logger
                get_logger().warning("Tek kopya kanalı başka bir kullanıcıya ait; iletilmedi")
            except Exception:  # noqa: BLE001
                pass
            return False
        # Yollar taşıyan ileti çalışan kopya okuyana kadar yazılmış sayılmaz: kapatmadan önce yeterince beklenir
        patience = 5000 if message != b"raise" else 300
        sock.write(message)
        sock.waitForBytesWritten(patience)
        sock.disconnectFromServer()
        if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
            sock.waitForDisconnected(patience)
        return True
    return False


def serve_instance_connection(conn, transfer_app) -> None:
    """Çalışan kopyaya gelen yerel bağlantı: pencere hemen öne gelir; ileti bağlantı kapanınca okunur ve "send"
    ise cihaz seçme penceresi açılır (bkz. utils/instance_ipc)."""
    from src.utils import instance_ipc
    buffer = bytearray()

    def _read():
        buffer.extend(bytes(conn.readAll()))
        if len(buffer) > instance_ipc.MAX_MESSAGE:
            conn.abort()

    done = []

    def _finished():
        if done:
            return
        done.append(True)
        _read()
        kind, paths = instance_ipc.parse(bytes(buffer))
        conn.deleteLater()
        if kind == "send":
            transfer_app.open_send_picker(paths)

    conn.readyRead.connect(_read)
    conn.disconnected.connect(_finished)
    transfer_app._show_window()
    from PyQt6.QtNetwork import QLocalSocket
    if conn.state() == QLocalSocket.LocalSocketState.UnconnectedState:
        _finished()  # gönderen iletisini yazıp bağlantıyı biz bağlanmadan kapattı


def _instance_message(args) -> bytes:
    """`--send <yol>...` ile başlatıldıysa yolları taşıyan ileti, değilse "raise"."""
    from src.utils.instance_ipc import RAISE, encode_send
    from src.utils.shell_menu import send_paths
    paths = send_paths(list(args), base=_LAUNCH_CWD)
    return encode_send(paths) if paths else RAISE


def _wait_for_previous_instance() -> None:
    """Güncelleme sonrası açılış (kilit alınmadan ÖNCE): `--wait-pid N` verildiyse güncellemeyi başlatan eski süreç
    çıkana dek (en çok 15 sn) bekler; tek kopya kilidi ve tepsi simgesi çakışmasın. Hata açılışı engellemez."""
    try:
        from src.utils import self_update as su
        su.wait_for_previous_instance(argv)
    except Exception:
        pass


def _startup_guard(lock) -> bool:
    """Paketlenmişse sürüm koruması: güncellemeden sonraki ilk açılışlar "deneme"dir; yeni sürüm iki kez açılışta
    ölürse eski exe geri gelir (ROLLED_BACK) ve bu süreç hemen çıkmalıdır (False döner); geri gelen sürüm tepside
    başlatılır. Tek kopya kilidi alındıktan SONRA çağrılır: kilide takılıp çıkan ikinci başlatmalar (çift tıklama)
    "açılış" sayılıp ÇALIŞAN yeni sürümü geri aldırmasın. Hiçbir hata uygulamanın açılmasını engellemez."""
    try:
        if not getattr(sys, "frozen", False):
            return True
        from src.utils import self_update as su
        from src.utils.updater import UpdateChecker
        # Eski sürüm ve açılış sayacı exe'nin yanında değil, %LOCALAPPDATA%\TransferTCP\update içinde bekler
        if su.startup_guard(sys.executable, UpdateChecker.CURRENT_VERSION, su.keep_dir()) == su.Guard.ROLLED_BACK:
            try:
                lock.unlock()  # geri gelen sürüm kilidi alabilsin
            except Exception:
                pass
            try:
                su.spawn(sys.executable, ["--minimized"])
            except Exception:
                pass
            return False
    except Exception:
        pass
    return True


def _acquire_lock(lock, patient: bool) -> bool:
    """Tek kopya kilidini al. `patient` (güncelleme yeniden başlatması): eski süreç kapanışını bitirirken kilit kısa
    süre daha tutulabilir; "zaten çalışıyor" deyip çıkmadan önce birkaç saniye yeniden denenir."""
    if lock.tryLock(100):
        return True
    if patient:
        import time
        for _ in range(40):  # en çok ~10 sn
            time.sleep(0.25)
            if lock.tryLock(100):
                return True
    return False


def _suppress_startup_console():
    """Otomatik başlatmada python.exe ile açılan CMD penceresini gizle."""
    if sys.platform != "win32" or "--minimized" not in argv:
        return
    try:
        import ctypes
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


def _tektik():
    from src import __version__
    from src.utils import tektik

    def ui():
        from src.gui.message_box import MessageBox
        from src.utils.paths import get_asset_path
        return tektik.qt_ui(MessageBox, "TransferTCP", get_asset_path("icons", "app_icon.png"))

    def cleanup():
        # "--kaldir": Gezgin'deki "TransferTCP ile Gönder" öğesi ve Gönder menüsü kısayolu da silinir
        from src.utils.shell_menu import ShellMenu
        ShellMenu().disable()

    return tektik.handle(sys.argv, "TransferTCP", __version__, "TransferTCP.App", ui, cleanup=cleanup)


def main():
    """Main entry point"""
    _suppress_startup_console()
    from src.utils.crashlog import install_crash_log
    install_crash_log()

    # Kaynak dosyalar (assets) göreli yoldan bulunsun; ayarlar kullanıcı dizinine yazılır.
    # Startup'tan gelince CWD System32 olabiliyor.
    app_path = get_application_path()
    os.chdir(app_path)

    _wait_for_previous_instance()

    _setup_dpi()
    _set_app_id()
    # Katılımsız kurulum: adında "Katılımsız" geçen exe kendini kurup kurulu kopyayı açar; "--kaldir" kurulu kopyayı kaldırır.
    tektik_code = _tektik()
    if tektik_code is not None:
        return tektik_code

    from PyQt6.QtCore import Qt, QLockFile, QTimer
    from PyQt6.QtNetwork import QLocalServer
    import tempfile

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    from src.utils.instance_ipc import socket_name
    SOCKET_NAME = socket_name()  # kullanıcıya / oturuma özgü (başka kullanıcı aynı adı dinleyip yolları alamasın)
    LOCK_NAME = "TransferTCP.single.lock"
    lock_path = os.path.join(tempfile.gettempdir(), LOCK_NAME)
    lock = QLockFile(lock_path)
    lock.setStaleLockTime(10000)
    if not _acquire_lock(lock, Application._is_update_restart(argv)):
        if _try_raise_existing(SOCKET_NAME, _instance_message(argv)):
            return 0
        try:
            if os.path.exists(lock_path):
                os.remove(lock_path)
        except Exception:
            pass
        lock = QLockFile(lock_path)
        if not lock.tryLock(100):
            lock.removeStaleLockFile()
            if not lock.tryLock(100):
                # Başka bir kopya çalışıyor ama öne alınamadı: "zaten çalışıyor" kutusu AÇILMAZ, sessizce çıkılır
                # (FlexiKey/MediaCompressor ile aynı); tepsideki kopya kullanıcının tek kopyasıdır.
                return 0

    # Kilit bizde: güncellemeden sonra yeni sürüm açılışta ölüyorsa eski sürümü geri getir (bu süreç çıkar)
    if not _startup_guard(lock):
        return 0

    # Create QApplication
    app = QApplication(argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("TransferTCP")
    app.setOrganizationName("TransferTCP")
    for effect in (
        Qt.UIEffect.UI_AnimateCombo,
        Qt.UIEffect.UI_AnimateMenu,
        Qt.UIEffect.UI_FadeMenu,
        Qt.UIEffect.UI_AnimateTooltip,
    ):
        app.setEffectEnabled(effect, False)

    # Set application icon
    from PyQt6.QtGui import QIcon
    icon_path = get_asset_path("icons", "app_icon.png")
    if exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    # Single instance local server
    QLocalServer.removeServer(SOCKET_NAME)
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)  # yalnızca bu kullanıcı bağlanabilir
    if not server.listen(SOCKET_NAME):
        from src.utils.logger import get_logger
        get_logger().warning(f"Tek kopya soketi dinlenemedi ({server.errorString()}); ikinci başlatma iletileri alınmaz")

    # Create and start application
    transfer_app = Application()

    def _on_incoming_connection():
        conn = server.nextPendingConnection()
        if conn:
            serve_instance_connection(conn, transfer_app)

    server.newConnection.connect(_on_incoming_connection)

    _install_shutdown_hook(app, transfer_app)
    transfer_app.start()
    # Gezgin'den "TransferTCP ile Gönder" ile açıldı (çalışan kopya yoktu): pencere hazır olunca cihaz seçimi
    from src.utils.shell_menu import send_paths
    launch_paths = send_paths(list(argv), base=_LAUNCH_CWD)
    if launch_paths:
        QTimer.singleShot(600, lambda: transfer_app.open_send_picker(launch_paths))

    # Run event loop
    try:
        code = app.exec()
    finally:
        transfer_app.stop()  # idempotent: aboutToQuit zaten çağırdıysa bir şey yapmaz
    lock.unlock()
    server.close()
    transfer_app.teardown_qt_objects()  # GUI nesneleri Python sonlandırmasından ÖNCE, sabit sırayla (rastgele yıkım sırası çökertiyordu)
    return code


if __name__ == "__main__":
    exit(main())
