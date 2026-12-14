"""Pencere: sabitlenmiş TLS sertifikası.

- Sertifikası sabitlenmiş cihaza şifresiz gönderilmez (şifreleme bu PC'de kapalı ya da alıcı/taklitçi şifrelemeyi
  reddetti); yeniden denenmez.
- Sertifika değişirse (yeniden kurulum, aynı PC'de başka Windows hesabı ya da taklitçi) kullanıcıya uygulamanın kendi
  soru kutusuyla sorulur: Evet yalnızca o kaydın sertifikasını değiştirir ve gönderim sürer, Hayır o gönderimi iptal
  eder. Soru gönderim iş parçacığından sinyalle arayüz iş parçacığına gider.

Ağ yalnızca 127.0.0.1 (support.Loopback / FakeReceiver); soru kutusu taklit edilir, pencere açılmaz (offscreen).
"""

from __future__ import annotations

import os
import ssl
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (ilk import: sandbox)
from support import FakeReceiver, Loopback, fresh_dir, make_identity, wait_until, write_file  # noqa: E402

from src.core import crypto  # noqa: E402
from src.core.client import (  # noqa: E402
    CertificateChangeDeclined, PinnedPeerNotEncrypted, TextSendError,
)
from src.core.protocol import Protocol  # noqa: E402
from src.models.transfer import TransferDirection, TransferStatus  # noqa: E402

OLD_CERT = "00" * 32  # cihazın eskiden sabitlenen sertifikası (ör. yeniden kurulumdan önce)
OTHER_FP = "ab" * 32
OTHER_CERT = "11" * 32


def own_cert() -> str:
    """Sandbox'taki bu PC'nin sertifikası: aynı süreçteki alıcı bunu sunar."""
    with open(crypto.ensure_identity()[0], "rb") as handle:
        return crypto._fingerprint_from_der(ssl.PEM_cert_to_DER_cert(handle.read().decode("ascii")))


class _WindowCase(unittest.TestCase):
    def setUp(self) -> None:
        self.loop = Loopback()  # güven deposunu boşaltır
        self.loop.config.config["advanced"]["encryption_enabled"] = True
        self.loop.start()
        self.addCleanup(self.loop.stop)
        self.addCleanup(crypto.clear_trusted_devices)
        self.local_fp = crypto.get_local_fingerprint()
        self.cert = own_cert()

    def pin(self, cert: str) -> None:
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.1", cert_sha256=cert)

    def pinned(self) -> str:
        return crypto.find_trusted(self.local_fp)["cert_sha256"]

    def send(self, name: str, port: int | None = None):
        path = write_file(os.path.join(self.loop.source_dir, name), name.encode("utf-8"))
        if port is None:
            return self.loop.send(path)
        transfer = self.loop.send_mgr.create_transfer(path, "127.0.0.1", "LoopbackPeer", TransferDirection.SEND,
                                                      device_port=port)
        self.loop.send_mgr.queue_transfer(transfer)
        self.loop.client.send_file(transfer)
        return transfer


# --------------------------------------------------------------------------------------------- şifresiz oturum
class PlaintextTests(_WindowCase):
    def test_plaintext_is_refused_for_a_pinned_device(self) -> None:
        self.pin(self.cert)
        self.loop.config.config["advanced"]["encryption_enabled"] = False  # bu PC'de (ve alıcıda) şifreleme kapalı
        transfer = self.send("duz.txt")
        self.assertTrue(self.loop.wait_send(transfer))
        self.loop.settle()
        self.assertEqual(transfer.status, TransferStatus.FAILED)
        self.assertEqual(transfer.error_message,
                         "Bu cihaz şifreli bağlantıyla doğrulanmıştı; şifreleme kapalı olduğu için gönderilmedi.")
        self.assertEqual(self.loop.list_downloads(), [])
        self.assertEqual(self.pinned(), self.cert)
        with self.assertRaises(TextSendError) as caught:
            self.loop.client.send_text("127.0.0.1", self.loop.server.port, "Laptop", "gizli")
        self.assertEqual(str(caught.exception), PinnedPeerNotEncrypted.MESSAGE)

    def test_an_impostor_that_declines_encryption_gets_nothing_and_is_not_retried(self) -> None:
        self.pin(self.cert)
        log: list = []

        def impostor(conn):
            conn.recv()
            conn.send(Protocol.create_handshake_ack(self.local_fp, False, Protocol.PROTO_VERSION,
                                                    Protocol.LOCAL_FEATURES))
            msg_type, data = conn.recv()
            log.append(msg_type.value if msg_type else None)

        self.loop.client._retry_delays = (0.1, 0.1)
        with FakeReceiver(impostor) as fake:
            transfer = self.send("gizli.txt", port=fake.port)
            self.assertTrue(self.loop.wait_send(transfer))
            self.assertTrue(wait_until(lambda: log, timeout=5))
            time.sleep(0.4)  # yeniden deneme olsaydı bu sürede gelirdi
            connections = fake.connections
        self.assertEqual(connections, 1, "a refused plaintext session is not retried")
        self.assertEqual(log, [None], "no file information reached the impostor")
        self.assertEqual(transfer.status, TransferStatus.FAILED)
        self.assertEqual(transfer.error_message, PinnedPeerNotEncrypted.MESSAGE)

    def test_an_unpinned_device_still_works_without_encryption(self) -> None:
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.1")
        self.loop.config.config["advanced"]["encryption_enabled"] = False
        transfer = self.send("duz.txt")
        self.assertTrue(self.loop.wait_send(transfer))
        self.loop.settle()
        self.assertTrue(transfer.is_complete, transfer.error_message)
        self.assertNotIn("cert_sha256", crypto.find_trusted(self.local_fp), "plain sessions pin nothing")


# --------------------------------------------------------------------------------------------- değişen sertifika
class CertificateChangeTests(_WindowCase):
    def answering(self, value: bool, asked: list):
        """Arayüzü taklit eder: soruyu kaydeder ve başka bir iş parçacığından yanıtlar."""
        def callback(request):
            asked.append(request)
            threading.Thread(target=request.answer, args=(value,), daemon=True).start()
        return callback

    def test_yes_repins_only_that_device_and_the_send_continues(self) -> None:
        self.pin(OLD_CERT)
        crypto.trust_device(OTHER_FP, "Masaüstü", "127.0.0.9", cert_sha256=OTHER_CERT)
        asked: list = []
        self.loop.client.on_certificate_changed = self.answering(True, asked)
        transfer = self.send("yeni.txt")
        self.assertTrue(self.loop.wait_send(transfer))
        self.loop.settle()
        self.assertTrue(transfer.is_complete, transfer.error_message)
        self.assertEqual(len(asked), 1)
        request = asked[0]
        self.assertEqual((request.device_name, request.ip, request.fingerprint, request.cert_sha256),
                         ("LoopbackPeer", "127.0.0.1", self.local_fp, self.cert))
        self.assertEqual(self.pinned(), self.cert, "re-pinned to the new certificate")
        self.assertEqual(crypto.find_trusted(OTHER_FP)["cert_sha256"], OTHER_CERT, "other devices untouched")
        self.assertEqual(self.loop.list_downloads(), ["yeni.txt"])
        again = self.send("sonra.txt")
        self.assertTrue(self.loop.wait_send(again))
        self.assertTrue(again.is_complete, again.error_message)
        self.assertEqual(len(asked), 1, "the new certificate is pinned now: no second question")

    def test_no_cancels_the_send_and_is_remembered_for_a_while(self) -> None:
        self.pin(OLD_CERT)
        asked: list = []
        self.loop.client.on_certificate_changed = self.answering(False, asked)
        first = self.send("bir.txt")
        self.assertTrue(self.loop.wait_send(first))
        self.assertEqual(first.status, TransferStatus.CANCELLED)
        second = self.send("iki.txt")
        self.assertTrue(self.loop.wait_send(second))
        self.assertEqual(second.status, TransferStatus.CANCELLED)
        with self.assertRaises(TextSendError) as caught:
            self.loop.client.send_text("127.0.0.1", self.loop.server.port, "Laptop", "gizli")
        self.assertEqual(str(caught.exception), CertificateChangeDeclined.MESSAGE)
        self.assertEqual(len(asked), 1, "a folder's other files are not asked again")
        self.loop.settle()
        self.assertEqual(self.loop.list_downloads(), [])
        self.assertEqual(self.pinned(), OLD_CERT, "the pin is unchanged")

        for key in list(self.loop.client._cert_declined):  # "hayır" kararının süresi doldu
            self.loop.client._cert_declined[key] = time.monotonic() - 1
        self.loop.client.on_certificate_changed = self.answering(True, asked)
        third = self.send("uc.txt")
        self.assertTrue(self.loop.wait_send(third))
        self.assertTrue(third.is_complete, third.error_message)
        self.assertEqual(len(asked), 2, "asked again after the memory expired")
        self.assertEqual(self.pinned(), self.cert)

    def test_parallel_sends_share_one_question(self) -> None:
        self.pin(OLD_CERT)
        asked: list = []
        self.loop.client.on_certificate_changed = asked.append  # yanıtı test verir
        transfers = [self.send(f"dosya{i}.txt") for i in range(3)]
        self.assertTrue(wait_until(lambda: asked, timeout=10))
        time.sleep(0.5)  # diğer gönderimler de bu sırada sertifikaya ulaşır
        self.assertEqual(len(asked), 1)
        asked[0].answer(True)
        for transfer in transfers:
            self.assertTrue(self.loop.wait_send(transfer))
            self.assertTrue(transfer.is_complete, transfer.error_message)
        self.loop.settle()
        self.assertEqual(self.loop.list_downloads(), ["dosya0.txt", "dosya1.txt", "dosya2.txt"])
        self.assertEqual(len(asked), 1)

    def test_cancelling_while_the_question_is_open_sends_nothing(self) -> None:
        self.pin(OLD_CERT)
        asked: list = []
        self.loop.client.on_certificate_changed = asked.append  # hiç yanıtlanmaz
        transfer = self.send("bekle.txt")
        self.assertTrue(wait_until(lambda: asked, timeout=10))
        self.loop.send_mgr.cancel_transfer(transfer.transfer_id)
        self.assertTrue(wait_until(lambda: self.loop.client.active_send_count() == 0, timeout=5))
        self.assertEqual(transfer.status, TransferStatus.CANCELLED)
        self.loop.settle()
        self.assertEqual(self.loop.list_downloads(), [])
        asked[0].answer(True)  # geç gelen yanıt yine yalnızca o cihaza uygulanır
        self.assertEqual(self.pinned(), self.cert)

    def test_an_impostor_with_another_certificate_gets_nothing_when_the_user_says_no(self) -> None:
        self.pin(self.cert)
        identity = make_identity(fresh_dir("impostor"))
        log: list = []

        def impostor(conn):
            conn.accept_tls(self.local_fp, identity=identity)
            msg_type, data = conn.recv()
            log.append(msg_type.value if msg_type else None)

        asked: list = []
        self.loop.client.on_certificate_changed = self.answering(False, asked)
        with FakeReceiver(impostor) as fake:
            transfer = self.send("gizli.txt", port=fake.port)
            self.assertTrue(self.loop.wait_send(transfer))
            self.assertTrue(wait_until(lambda: log, timeout=5))
        self.assertEqual(transfer.status, TransferStatus.CANCELLED)
        self.assertEqual(log, [None], "no file information reached the impostor")
        self.assertEqual(len(asked), 1)
        self.assertEqual(self.pinned(), self.cert)

    def test_without_a_window_a_changed_certificate_is_refused(self) -> None:
        self.pin(OLD_CERT)
        transfer = self.send("x.txt")  # on_certificate_changed yok (ör. arayüzsüz kullanım)
        self.assertTrue(self.loop.wait_send(transfer))
        self.assertEqual(transfer.status, TransferStatus.FAILED)
        self.assertIn("kimliği değişti", transfer.error_message)
        self.assertEqual(self.pinned(), OLD_CERT)


# --------------------------------------------------------------------------------------------- arayüz: soru kutusu
class WindowPromptTests(_WindowCase):
    """Gerçek `Application._setup_connections` bağlantıları + gerçek gönderim; yalnızca soru kutusu taklit edilir."""

    def setUp(self) -> None:
        super().setUp()
        from PyQt6.QtCore import QCoreApplication, QEvent, QObject
        from src.app import Application
        from src.utils.logger import get_logger

        self.qt = support.qt_app()
        ui = self.loop.config.config.setdefault("ui", {})
        saved_language = ui.get("language")
        ui["language"] = "tr"
        self.addCleanup(lambda: ui.__setitem__("language", saved_language) if saved_language is not None
                        else ui.pop("language", None))

        app = Application.__new__(Application)  # pencere, tepsi ve ağ bileşenleri olmadan
        QObject.__init__(app)
        for name in ("window", "tray_icon", "discovery", "transfer_manager", "tcp_server"):
            setattr(app, name, mock.Mock())
        app.tcp_client = self.loop.client
        app.config = self.loop.config
        app.logger = get_logger()
        app._show_window = mock.Mock()
        app._setup_connections()
        self.loop.client.on_transfer_started = None
        self.app = app

        def dispose():
            app.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        self.addCleanup(dispose)

    def run_until(self, predicate, timeout: float = 20.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.qt.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        return bool(predicate())

    def sent(self, transfer) -> bool:
        return self.loop._event("send", transfer.transfer_id).is_set()

    def test_the_client_is_wired_to_the_gui_handler(self) -> None:
        self.assertEqual(self.loop.client.on_certificate_changed, self.app._on_certificate_changed_callback)

    def test_the_question_runs_on_the_gui_thread_and_yes_repins(self) -> None:
        self.pin(OLD_CERT)
        crypto.trust_device(OTHER_FP, "Masaüstü", "127.0.0.9", cert_sha256=OTHER_CERT)
        calls: list = []

        def ask(parent, title, text, yes_text, no_text):
            calls.append((threading.current_thread() is threading.main_thread(), parent, title, text, yes_text,
                          no_text))
            return True

        with mock.patch("src.gui.trust_dialog.ask_confirm", side_effect=ask):
            transfer = self.send("onay.txt")
            self.assertTrue(self.run_until(lambda: self.sent(transfer)))
        self.loop.settle()
        self.assertEqual(len(calls), 1)
        on_gui_thread, parent, title, text, yes_text, no_text = calls[0]
        self.assertTrue(on_gui_thread, "the dialog is shown on the GUI thread")
        self.assertIs(parent, self.app.window)
        self.assertEqual((title, yes_text, no_text), ("Sertifika Değişti", "Evet", "Hayır"))
        self.assertEqual(text, "LoopbackPeer cihazının sertifikası değişti. Bu, cihazda yeniden kurulum veya farklı "
                               "bir Windows hesabı olabilir; ya da başka bir cihaz onun gibi davranıyor olabilir. Yeni "
                               "sertifikaya güvenip göndermeye devam edilsin mi?")
        self.app._show_window.assert_called_once()
        self.assertTrue(transfer.is_complete, transfer.error_message)
        self.assertEqual(self.pinned(), self.cert)
        self.assertEqual(crypto.find_trusted(OTHER_FP)["cert_sha256"], OTHER_CERT)
        self.assertEqual(self.loop.list_downloads(), ["onay.txt"])

    def test_no_cancels_that_send(self) -> None:
        self.pin(OLD_CERT)
        with mock.patch("src.gui.trust_dialog.ask_confirm", return_value=False) as ask:
            transfer = self.send("red.txt")
            self.assertTrue(self.run_until(lambda: self.sent(transfer)))
        ask.assert_called_once()
        self.assertEqual(transfer.status, TransferStatus.CANCELLED)
        self.loop.settle()
        self.assertEqual(self.loop.list_downloads(), [])
        self.assertEqual(self.pinned(), OLD_CERT)

    def test_a_dialog_failure_answers_no_instead_of_hanging(self) -> None:
        self.pin(OLD_CERT)
        with mock.patch("src.gui.trust_dialog.ask_confirm", side_effect=RuntimeError("kutu açılamadı")):
            transfer = self.send("hata.txt")
            self.assertTrue(self.run_until(lambda: self.sent(transfer), timeout=10))
        self.assertEqual(transfer.status, TransferStatus.CANCELLED)
        self.assertEqual(self.pinned(), OLD_CERT)


if __name__ == "__main__":
    unittest.main()
