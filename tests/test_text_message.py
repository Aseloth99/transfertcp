"""Metin Gönder: protokol (yetenek anlaşması, doğrulama), 127.0.0.1 üzerinde gerçek gönderim, geçmiş kaydı ve pencereler.

Ağ yalnızca 127.0.0.1; kayıt defterine dokunulmaz (support sandbox'ı).
"""

import os
import sqlite3
import sys
import threading
import unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (ilk import: sandbox)
from support import FakeReceiver, Loopback, RawPeer, fresh_dir, wait_until  # noqa: E402

from PyQt6.QtCore import QEvent, QMimeData, QPointF, Qt, QUrl  # noqa: E402
from PyQt6.QtGui import QDropEvent  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.core.client import TextSendError  # noqa: E402
from src.core.protocol import MessageType, Protocol  # noqa: E402
from src.models.device import Device  # noqa: E402
from src.models.text_message import TextMessage, single_link, text_preview  # noqa: E402
from src.models.transfer import TransferDirection  # noqa: E402


def _message(text="merhaba", direction=TransferDirection.RECEIVE, mid="m1", when=None):
    return TextMessage(mid, text, "Pixel 8", "192.168.1.37", direction, when or datetime(2026, 12, 6, 21, 5))


class ProtocolTextTest(unittest.TestCase):
    def test_text_is_an_announced_feature(self) -> None:
        self.assertIn(Protocol.FEATURE_TEXT, Protocol.LOCAL_FEATURES)
        got = Protocol.negotiate_features({"proto": 2, "features": ["sha256", "text"]})
        self.assertEqual(got, frozenset({"sha256", "text"}))

    def test_validation(self) -> None:
        ok = {"message_id": "a" * 32, "text": "selam"}
        self.assertIsNone(Protocol.validate_text_message(ok))
        self.assertEqual(Protocol.validate_text_message({"message_id": "a", "text": "  \n "}), "Metin boş.")
        self.assertEqual(Protocol.validate_text_message({"message_id": "a", "text": 5}), "Metin boş.")
        too_long = {"message_id": "a", "text": "x" * (Protocol.TEXT_MAX_CHARS + 1)}
        self.assertEqual(Protocol.validate_text_message(too_long), "Metin çok uzun.")
        self.assertIsNone(Protocol.validate_text_message({"message_id": "a", "text": "x" * Protocol.TEXT_MAX_CHARS}))
        for bad_id in ("", None, 7, "i" * (Protocol.TEXT_ID_MAX + 1)):
            self.assertEqual(Protocol.validate_text_message({"message_id": bad_id, "text": "x"}),
                             "Geçersiz metin iletisi.")
        self.assertEqual(Protocol.validate_text_message("junk"), "Geçersiz metin iletisi.")

    def test_messages_round_trip(self) -> None:
        wire = Protocol.encode_message(Protocol.create_text_message("id1", "çok güzel 👍\nikinci satır"))
        msg_type, data = Protocol.parse_message(Protocol.decode_message(wire[Protocol.HEADER_SIZE:]))
        self.assertEqual(msg_type, MessageType.TEXT_MESSAGE)
        self.assertEqual(data, {"message_id": "id1", "text": "çok güzel 👍\nikinci satır"})
        msg_type, data = Protocol.parse_message(Protocol.create_text_ack("id1", False, "Metin boş."))
        self.assertEqual((msg_type, data), (MessageType.TEXT_ACK,
                                             {"message_id": "id1", "success": False, "error": "Metin boş."}))
        self.assertNotIn("error", Protocol.create_text_ack("id1")["data"])

    def test_a_maximal_text_fits_in_one_message(self) -> None:
        worst = "\U0001F600" * Protocol.TEXT_MAX_CHARS  # JSON'da her biri 12 bayt (\\ud83d\\ude00)
        self.assertLess(len(Protocol.encode_message(Protocol.create_text_message("i" * 128, worst))), 8 * 1024 * 1024)


class TextModelTest(unittest.TestCase):
    def test_preview_is_one_short_line(self) -> None:
        self.assertEqual(text_preview("  ilk satır\n\n  ikinci\tsatır  "), "ilk satır ikinci satır")
        long = text_preview("a" * 500)
        self.assertEqual(len(long), 120)
        self.assertTrue(long.endswith("…"))

    def test_single_link_only_for_a_lone_web_address(self) -> None:
        self.assertEqual(single_link("  https://macik.com.tr/a?b=1  "), "https://macik.com.tr/a?b=1")
        self.assertEqual(single_link("HTTP://x.y"), "HTTP://x.y")
        for text in ("bak: https://x.y", "https://x.y bak", "ftp://x.y", "javascript:alert(1)", "file:///C:/a", ""):
            self.assertEqual(single_link(text), "", text)

    def test_history_ids_differ_per_direction(self) -> None:
        self.assertNotEqual(_message(direction=TransferDirection.SEND).history_id, _message().history_id)


class TextOverLoopbackTest(unittest.TestCase):
    """Gerçek TCPServer + TCPClient (127.0.0.1)."""

    def test_text_reaches_the_receiver_and_is_acknowledged(self) -> None:
        got = []
        with Loopback().start() as lb:
            lb.server.on_text_received = got.append
            message_id = lb.client.send_text("127.0.0.1", lb.server.port, "LoopbackPeer", "selam 👋\nhttps://x.y")
            lb.settle()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].text, "selam 👋\nhttps://x.y")
        self.assertEqual(got[0].message_id, message_id)
        self.assertEqual(got[0].direction, TransferDirection.RECEIVE)
        self.assertEqual(got[0].device_ip, "127.0.0.1")
        self.assertTrue(got[0].device_name)

    def test_text_over_tls(self) -> None:
        got = []
        with Loopback() as lb:
            lb.config.config["advanced"]["encryption_enabled"] = True
            lb.server.on_text_received = got.append
            lb.client.send_text("127.0.0.1", lb.server.port, "LoopbackPeer", "şifreli")
            lb.settle()
        self.assertEqual([m.text for m in got], ["şifreli"])

    def test_receiver_side_failure_is_reported_to_the_sender(self) -> None:
        def broken(_message):
            raise RuntimeError("arayüz yok")

        with Loopback().start() as lb:
            lb.server.on_text_received = broken
            with self.assertRaises(TextSendError) as caught:
                lb.client.send_text("127.0.0.1", lb.server.port, "LoopbackPeer", "x")
        self.assertEqual(str(caught.exception), "Alıcı cihaz hatası: Alıcı cihaz metni gösteremedi.")

    def test_an_old_receiver_never_gets_the_text(self) -> None:
        """Karşı taraf "text" ilan etmezse (eski sürüm) metin hiç gönderilmez; açık bir 'güncelleyin' hatası."""
        seen = []

        def old_receiver(conn: FakeReceiver.Conn) -> None:
            conn.recv()
            conn.send(Protocol.create_handshake_ack(
                supports_encryption=False, proto=2, features=[Protocol.FEATURE_COMPLETE_ACK, Protocol.FEATURE_SHA256]))
            seen.append(conn.recv())

        with FakeReceiver(old_receiver) as fake:
            lb = Loopback()
            with self.assertRaises(TextSendError) as caught:
                lb.client.send_text("127.0.0.1", fake.port, "Eski", "selam")
            wait_until(lambda: bool(seen), timeout=5)
        self.assertIn("güncelleyin", str(caught.exception))
        self.assertEqual(seen, [(None, {})], "eski alıcıya TEXT_MESSAGE gitmemeli")

    def test_missing_ack_is_an_error(self) -> None:
        def silent(conn: FakeReceiver.Conn) -> None:
            conn.recv()
            conn.send(Protocol.create_handshake_ack(
                supports_encryption=False, proto=2, features=list(Protocol.LOCAL_FEATURES)))
            conn.recv()  # metni al, onay göndermeden kapat
            conn.close()

        with FakeReceiver(silent) as fake:
            with self.assertRaises(TextSendError) as caught:
                Loopback().client.send_text("127.0.0.1", fake.port, "Sessiz", "selam")
        self.assertEqual(str(caught.exception), "Alıcıdan onay gelmedi; metin ulaşmamış olabilir.")

    def test_unreachable_device(self) -> None:
        with self.assertRaises(TextSendError) as caught:
            Loopback().client.send_text("127.0.0.1", support.free_port(), "Yok", "selam")
        self.assertIn("bağlanılamadı", str(caught.exception))

    def test_too_long_text_is_refused_before_connecting(self) -> None:
        lb = Loopback()
        with mock.patch.object(type(lb.client), "_open_session") as session:
            with self.assertRaises(TextSendError) as caught:
                lb.client.send_text("127.0.0.1", 1, "x", "x" * (Protocol.TEXT_MAX_CHARS + 1))
        session.assert_not_called()
        self.assertEqual(str(caught.exception), "Metin çok uzun.")

    def test_server_rejects_invalid_text_with_a_reason(self) -> None:
        got = []
        with Loopback().start() as lb:
            lb.server.on_text_received = got.append
            peer = RawPeer(lb.server.port)
            self.addCleanup(peer.close)
            peer.handshake(proto=2, features=list(Protocol.LOCAL_FEATURES))
            peer.send(Protocol.create_text_message("bad-1", "   "))
            msg_type, data = peer.recv()
        self.assertEqual(msg_type, MessageType.TEXT_ACK)
        self.assertEqual(data, {"message_id": "bad-1", "success": False, "error": "Metin boş."})
        self.assertEqual(got, [])

    def test_text_from_a_peer_that_did_not_announce_it_is_ignored(self) -> None:
        got = []
        with Loopback().start() as lb:
            lb.server.on_text_received = got.append
            peer = RawPeer(lb.server.port)
            self.addCleanup(peer.close)
            peer.handshake(proto=2, features=["sha256"])
            peer.send(Protocol.create_text_message("x-1", "selam"))
            msg_type, _ = peer.recv(timeout=5)
        self.assertIsNone(msg_type, "bağlantı onaysız kapanmalı")
        self.assertEqual(got, [])

    def test_file_sending_still_works_after_the_handshake_refactor(self) -> None:
        payload = support.make_bytes(70000, seed=5)
        with Loopback().start() as lb:
            src = support.write_file(os.path.join(lb.source_dir, "dosya.bin"), payload)
            transfer = lb.send(src)
            self.assertTrue(lb.wait_send(transfer))
            lb.settle()
            self.assertTrue(transfer.is_complete, transfer.error_message)
            self.assertEqual(support.read_file(os.path.join(lb.download_dir, "dosya.bin")), payload)


class TextHistoryTest(unittest.TestCase):
    def setUp(self) -> None:
        from src.models.database import get_database

        self.db = get_database()
        self.db.clear_history()
        self.addCleanup(self.db.clear_history)

    def test_text_rows_are_stored_and_searchable_by_content(self) -> None:
        self.db.add_text_message(_message("toplantı linki https://meet.example/abc"))
        self.db.add_text_message(_message("giden not", TransferDirection.SEND, mid="m2"))
        rows = self.db.get_transfer_history()
        self.assertEqual({r["kind"] for r in rows}, {"text"})
        incoming = next(r for r in rows if r["direction"] == "receive")
        self.assertEqual(incoming["body"], "toplantı linki https://meet.example/abc")
        self.assertEqual(incoming["filename"], "toplantı linki https://meet.example/abc")
        self.assertEqual(incoming["status"], "completed")
        self.assertIsNone(incoming["filepath"])
        self.assertEqual([r["body"] for r in self.db.search_transfers("meet.example")],
                         ["toplantı linki https://meet.example/abc"])

    def test_old_database_gains_the_columns_and_keeps_its_rows(self) -> None:
        from src.models.database import Database

        path = os.path.join(fresh_dir("olddb"), "old.db")
        conn = sqlite3.connect(path)
        conn.execute("""CREATE TABLE transfer_history (id INTEGER PRIMARY KEY AUTOINCREMENT,
            transfer_id TEXT UNIQUE NOT NULL, filename TEXT NOT NULL, filepath TEXT, filesize INTEGER NOT NULL,
            device_ip TEXT NOT NULL, device_name TEXT NOT NULL, direction TEXT NOT NULL, status TEXT NOT NULL,
            bytes_transferred INTEGER DEFAULT 0, start_time TEXT, end_time TEXT, speed REAL DEFAULT 0,
            error_message TEXT, checksum TEXT)""")
        conn.execute("INSERT INTO transfer_history (transfer_id, filename, filesize, device_ip, device_name, direction,"
                     " status, start_time) VALUES ('old1', 'eski.pdf', 10, '1.2.3.4', 'Eski', 'receive', 'completed',"
                     " '2026-11-01T10:00:00')")
        conn.commit()
        conn.close()
        db = Database(path)
        self.addCleanup(db.close)
        db.add_text_message(_message("yeni"))
        rows = {r["transfer_id"]: r for r in db.get_transfer_history()}
        self.assertEqual(rows["old1"]["kind"], "file")
        self.assertIsNone(rows["old1"]["body"])
        self.assertEqual(rows[_message().history_id]["kind"], "text")


class TextDialogsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = support.qt_app()

    def _send_dialog(self, send_fn, text=""):
        from src.gui.text_dialogs import SendTextDialog

        dialog = SendTextDialog(None, "tr", "Pixel 8", send_fn, text)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        QApplication.processEvents()
        return dialog

    def test_send_button_follows_the_text(self) -> None:
        dialog = self._send_dialog(lambda text: "id")
        self.assertFalse(dialog.send_button.isEnabled(), "boşken gönderilemez")
        dialog.edit.setPlainText("  \n ")
        self.assertFalse(dialog.send_button.isEnabled())
        dialog.edit.setPlainText("selam")
        self.assertTrue(dialog.send_button.isEnabled())
        dialog.edit.setPlainText("x" * (Protocol.TEXT_MAX_CHARS + 1))
        self.assertFalse(dialog.send_button.isEnabled())
        self.assertFalse(dialog.status_label.isHidden())
        self.assertIn("100.000", dialog.status_label.text())
        dialog.edit.setPlainText("kısa")
        self.assertTrue(dialog.status_label.isHidden(), "kısalınca uyarı kalkmalı")

    def test_ctrl_enter_sends_plain_enter_is_a_new_line(self) -> None:
        sent = []
        done = threading.Event()

        def send(text):
            sent.append(text)
            done.set()
            return "id-1"

        dialog = self._send_dialog(send, "satır 1")
        dialog.edit.moveCursor(dialog.edit.textCursor().MoveOperation.End)
        QTest.keyClick(dialog.edit, Qt.Key.Key_Return)
        self.assertEqual(dialog.edit.toPlainText(), "satır 1\n")
        self.assertEqual(sent, [])
        QTest.keyClick(dialog.edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(done.wait(5))
        self.assertTrue(wait_until(lambda: (QApplication.processEvents(), not dialog.isVisible())[1], timeout=5))
        self.assertEqual(sent, ["satır 1\n"])
        self.assertEqual(dialog.sent_message_id, "id-1")

    def test_a_failure_stays_in_the_window_with_the_text(self) -> None:
        def send(_text):
            raise TextSendError("Karşı cihazdaki TransferTCP metin almayı bilmiyor; önce onu güncelleyin.")

        dialog = self._send_dialog(send, "kaybolmasın")
        dialog.send_button.click()
        self.assertTrue(wait_until(lambda: (QApplication.processEvents(), not dialog.sending)[1], timeout=5))
        QApplication.processEvents()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.edit.toPlainText(), "kaybolmasın")
        self.assertFalse(dialog.edit.isReadOnly())
        self.assertIn("güncelleyin", dialog.status_label.text())
        self.assertTrue(dialog.send_button.isEnabled(), "yeniden denenebilmeli")

    def test_view_copies_and_closes(self) -> None:
        from src.gui.text_dialogs import TextViewDialog

        view = TextViewDialog(None, "tr", _message("panoya gidecek"))
        self.addCleanup(view.deleteLater)
        view.show()
        copied = []
        view.copied.connect(lambda: copied.append(True))
        self.assertIsNone(view.open_button, "bağlantı değilse 'Bağlantıyı Aç' yok")
        self.assertEqual(view.windowTitle(), "Gelen Metin")
        view.copy_button.click()
        self.assertEqual(QApplication.clipboard().text(), "panoya gidecek")
        self.assertEqual(copied, [True])
        self.assertFalse(view.isVisible())

    def test_view_offers_to_open_a_lone_link(self) -> None:
        from src.gui.text_dialogs import TextViewDialog

        view = TextViewDialog(None, "en", _message("https://macik.com.tr", TransferDirection.SEND))
        self.addCleanup(view.deleteLater)
        self.assertEqual(view.windowTitle(), "Sent Text")
        self.assertIsNotNone(view.open_button)
        with mock.patch("src.gui.text_dialogs.QDesktopServices.openUrl") as opened:
            view.open_button.click()
        opened.assert_called_once_with(QUrl("https://macik.com.tr"))


class MainWindowTextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = support.qt_app()

    def setUp(self) -> None:
        from src.models.database import get_database

        get_database().clear_history()
        self.addCleanup(get_database().clear_history)

    def _window(self):
        from src.gui.main_window import MainWindow

        win = MainWindow()
        self.addCleanup(win.deleteLater)
        self.addCleanup(lambda: QApplication.instance().removeEventFilter(win))
        return win

    def _select_device(self, win, online=True):
        device = Device("192.168.1.37", 38520, "Pixel 8", "pixel")
        device.is_online = online
        win.device_list.add_device(device)
        win.device_list.list_widget.setCurrentRow(0)
        QApplication.processEvents()
        return device

    def test_entry_points_follow_the_target(self) -> None:
        win = self._window()
        self.assertFalse(win.drop_zone.send_text_btn.isEnabled())
        self.assertFalse(win.send_text_action.isEnabled())
        self._select_device(win)
        win._refresh_drop_target()
        self.assertTrue(win.drop_zone.send_text_btn.isEnabled())
        self.assertTrue(win.send_text_action.isEnabled())
        self.assertEqual(win.send_text_action.shortcut().toString(), "Ctrl+T")
        self.assertEqual(win.drop_zone.send_text_btn.text(), "Metin Gönder")

    def test_success_is_written_to_history(self) -> None:
        from src.models.database import get_database

        win = self._window()
        device = self._select_device(win)
        win._on_text_send_finished(device, "giden metin", True, "abc", "")
        rows = get_database().get_transfer_history()
        self.assertEqual([(r["kind"], r["direction"], r["body"]) for r in rows], [("text", "send", "giden metin")])

    def test_failure_after_the_window_closed_goes_to_the_status_line(self) -> None:
        win = self._window()
        device = self._select_device(win)
        with mock.patch.object(win, "show_status_message") as status:
            win._on_text_send_finished(device, "x", False, "", "Alıcıdan onay gelmedi; metin ulaşmamış olabilir.")
        self.assertIn("ulaşmamış", status.call_args[0][0])

    def test_open_send_text_needs_a_sender_and_an_online_target(self) -> None:
        win = self._window()
        self.assertIsNone(win.open_send_text())  # hedef yok
        self._select_device(win)
        win._refresh_drop_target()
        self.assertIsNone(win.open_send_text())  # uygulama göndericiyi bağlamadı
        calls = []
        win.text_sender = lambda device, text: calls.append((device.ip, text)) or "id"
        with mock.patch("src.gui.text_dialogs.SendTextDialog.exec") as run:
            dialog = win.open_send_text(initial_text="önceden dolu")
        run.assert_called_once()
        self.assertEqual(dialog.edit.toPlainText(), "önceden dolu")
        dialog._send_fn("selam")
        self.assertEqual(calls, [("192.168.1.37", "selam")])

    def test_received_texts_open_windows_up_to_a_limit(self) -> None:
        win = self._window()
        opened = [win.show_received_text(_message(f"metin {i}", mid=f"m{i}")) for i in range(7)]
        self.addCleanup(lambda: [view.close() for view in win._text_views])
        self.assertEqual(opened, [True] * win.MAX_OPEN_TEXT_VIEWS + [False] * (7 - win.MAX_OPEN_TEXT_VIEWS))

    def test_a_second_text_still_opens_after_the_first_window_closed(self) -> None:
        """Kapanan pencere silinir (WA_DeleteOnClose); listedeki ölü sarmalayıcı yüzünden sonraki her metin sessizce
        düşüyordu (gönderen yine "gönderildi" görüyordu)."""
        from src.gui.text_dialogs import TextViewDialog

        win = self._window()
        self.assertTrue(win.show_received_text(_message("birinci", mid="a1")))
        first = [w for w in QApplication.topLevelWidgets() if isinstance(w, TextViewDialog) and w.isVisible()]
        self.assertEqual(len(first), 1)
        first[0].copy_and_close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()
        self.assertTrue(win.show_received_text(_message("ikinci", mid="a2")))
        shown = [w.message.text for w in QApplication.topLevelWidgets()
                 if isinstance(w, TextViewDialog) and w.isVisible()]
        self.addCleanup(lambda: [view.close() for view in win._text_views])
        self.assertEqual(shown, ["ikinci"])

    def test_dropping_text_or_a_web_link_opens_send_text(self) -> None:
        win = self._window()
        self._select_device(win)
        win._refresh_drop_target()
        zone = win.drop_zone
        got_text, got_files = [], []
        zone.text_dropped.connect(got_text.append)
        zone.files_dropped.connect(got_files.append)

        def drop(mime):
            event = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                               Qt.KeyboardModifier.NoModifier)
            zone.dropEvent(event)

        plain = QMimeData()
        plain.setText("sürüklenen yazı")
        drop(plain)
        link = QMimeData()
        link.setUrls([QUrl("https://macik.com.tr/x")])
        drop(link)
        local = QMimeData()
        local.setUrls([QUrl.fromLocalFile("C:/yok/a.txt")])
        drop(local)
        self.assertEqual(got_text, ["sürüklenen yazı", "https://macik.com.tr/x"])
        self.assertEqual(got_files, [["C:/yok/a.txt"]])


class ReceiveAckTest(unittest.TestCase):
    """Gönderene giden onay, alıcının metni gerçekten gösterip göstermediğine bağlıdır."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = support.qt_app()

    def test_receiver_that_cannot_show_reports_it_to_the_sender(self) -> None:
        with Loopback().start() as lb:
            lb.server.on_text_received = lambda _message: False
            with self.assertRaises(TextSendError) as caught:
                lb.client.send_text("127.0.0.1", lb.server.port, "LoopbackPeer", "x")
        self.assertEqual(str(caught.exception), "Alıcı cihaz hatası: Alıcı cihaz metni gösteremedi.")

    def _app(self, window):
        import types

        from src.app import Application

        fake = types.SimpleNamespace(
            config=support.FakeConfig(notifications_enabled=False, language="tr"),
            database=mock.Mock(), window=window, logger=mock.Mock(), TEXT_SHOW_WAIT=0.2)
        fake._show_incoming_text = lambda message: Application._show_incoming_text(fake, message)
        return fake, Application

    def test_gui_result_reaches_the_server_thread(self) -> None:
        window = mock.Mock()
        window.show_received_text.return_value = True
        fake, Application = self._app(window)
        fake.text_received_signal = mock.Mock()
        fake.text_received_signal.emit = lambda delivery: Application._handle_text_received_gui(fake, delivery)
        self.assertTrue(Application._on_text_received_callback(fake, _message()))
        window.show_received_text.side_effect = RuntimeError("gösterilemedi")
        self.assertFalse(Application._on_text_received_callback(fake, _message()))
        fake.logger.exception.assert_called_once()

    def test_a_busy_interface_does_not_fail_the_sender(self) -> None:
        fake, Application = self._app(mock.Mock())
        fake.text_received_signal = mock.Mock()  # arayüz henüz işlemedi (kuyrukta)
        self.assertTrue(Application._on_text_received_callback(fake, _message()))


class HistoryTextRowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = support.qt_app()

    def setUp(self) -> None:
        from src.models.database import get_database

        self.db = get_database()
        self.db.clear_history()
        self.addCleanup(self.db.clear_history)
        self.db.add_text_message(_message("satır bir\nsatır iki"))

    def test_text_row_shows_a_preview_and_offers_copy_and_show(self) -> None:
        from src.gui.history_dialog import COL_FILE, COL_SIZE, HistoryDialog

        dialog = HistoryDialog(None, "tr")
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.table.item(0, COL_FILE).text(), "satır bir satır iki")
        self.assertEqual(dialog.table.item(0, COL_SIZE).text(), "Metin")
        actions = dialog.context_actions(0)
        self.assertEqual([a.text() for a in actions], ["Metni Kopyala", "Metni Göster"])
        self.assertTrue(all(a.isEnabled() for a in actions))
        actions[0].trigger()
        self.assertEqual(QApplication.clipboard().text(), "satır bir\nsatır iki")
        with mock.patch("src.gui.text_dialogs.TextViewDialog.exec") as run:
            dialog._open_row(0)  # çift tık
        run.assert_called_once()
        message = dialog._row_message(0)
        self.assertEqual((message.text, message.direction, message.device_name),
                         ("satır bir\nsatır iki", TransferDirection.RECEIVE, "Pixel 8"))
        self.assertEqual(message.time, datetime(2026, 12, 6, 21, 5))


if __name__ == "__main__":
    unittest.main()
