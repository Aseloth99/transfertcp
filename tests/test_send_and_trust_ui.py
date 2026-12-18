"""Yeni arayüz parçaları: gelen gönderim penceresi, güvenilen cihazlar, birden çok cihaza gönderim, Gezgin'den
gönderim (cihaz seçme penceresi + tek kopya iletisi), SHA-256 doğrulandı kartı ve Ayarlar satırları.

Kayıt defteri ve "Gönder" klasörü gerçek değildir (support.py engeller / yönlendirir); ağa çıkılmaz.
"""

from __future__ import annotations

import copy
import os
import sys
import threading
import time
import types
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (ilk import: sandbox)
from support import fresh_dir, write_file  # noqa: E402

from PyQt6.QtCore import QEvent, Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication, QDialog  # noqa: E402

from src.core import admission, crypto  # noqa: E402
from src.models.device import Device  # noqa: E402
from src.models.transfer import Transfer, TransferDirection, TransferStatus  # noqa: E402
from src.utils import instance_ipc  # noqa: E402

FP_A = "a1" * 32
FP_B = "b2" * 32


def _device(ip="192.168.1.20", name="Ofis PC", online=True, port=38520) -> Device:
    device = Device(ip, port, name, name)
    device.is_online = online
    return device


def _pump(seconds: float = 0.0) -> None:
    deadline = time.monotonic() + seconds
    while True:
        QApplication.processEvents()
        if time.monotonic() >= deadline:
            break
        time.sleep(0.02)


def _request(state=admission.UNKNOWN, record=None, kind="offer", items=None, cert="cd" * 32):
    peer = admission.Peer("Ali PC", "192.168.1.20", FP_A, cert)
    if kind == "text":
        req = admission.Request.text("m1", 12)
    else:
        data = {"offer_id": "o1", "items": items or [
            {"name": "rapor.pdf", "size": 2048, "files": 1, "folder": False},
            {"name": "Tatil", "size": 30, "files": 2, "folder": True},
        ]}
        data["total_files"] = sum(i["files"] for i in data["items"])
        data["total_bytes"] = sum(i["size"] for i in data["items"])
        req = admission.Request.offer(data)
    return admission.IncomingRequest(peer, state, req, record)


class _QtCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = support.qt_app()

    def setUp(self) -> None:
        from src.gui import message_box
        from src.utils.config import get_config

        self.addCleanup(lambda: QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete))
        config = get_config()
        snapshot = copy.deepcopy(config.config)

        def restore() -> None:
            config.config = snapshot
            config.save()
            message_box.reset_configuration()
            self.app.setProperty("tt_dark", None)

        self.addCleanup(restore)
        self.addCleanup(crypto.clear_trusted_devices)

    def keep(self, widget):
        self.addCleanup(widget.deleteLater)
        return widget


# --------------------------------------------------------------------------------------------- gelen gönderim
class IncomingDialogTests(_QtCase):
    def dialog(self, request, lang="tr"):
        from src.gui.incoming_dialog import IncomingDialog

        dialog = self.keep(IncomingDialog(None, lang, request))
        dialog.prepare_content()
        return dialog

    def test_a_new_device_shows_who_what_and_how_much(self) -> None:
        request = _request()
        dialog = self.dialog(request)
        self.assertEqual(dialog.headline.text(), "Ali PC size 3 dosya göndermek istiyor")
        self.assertIn("192.168.1.20", dialog.who.text())
        self.assertIn(crypto.format_fingerprint(FP_A)[:11], dialog.who.text(), "yeni cihazda kimlik görünür")
        self.assertIsNone(dialog.warning)
        rows = dialog.items_group.rows
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1].control.text(), "2 dosya · 30 B", "klasör: dosya sayısı ve boyut")
        self.assertEqual(rows[0].control.text(), "2.0 KB")
        self.assertEqual(dialog.total_label.text(), "Toplam: 3 dosya · 2.0 KB")
        self.assertIsNotNone(dialog.always_check)
        self.assertFalse(dialog.always_check.isChecked(), "kalıcı güven kullanıcının bilinçli seçimi")
        self.assertEqual(dialog.always_check.text(), "Bu cihaza güven ve bundan sonra sormadan kabul et")
        self.assertTrue(dialog.decline_button.isDefault(), "Enter her durumda Reddet")
        self.assertFalse(dialog.accept_button.isDefault())
        dialog.always_check.setChecked(True)
        dialog.accept_button.click()
        self.assertTrue(request.event.is_set())
        self.assertTrue(request.approved)
        self.assertTrue(request.always)
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_unchecking_always_still_accepts_this_once(self) -> None:
        request = _request(admission.VERIFIED, record={"fingerprint": FP_A, "auto_accept": False})
        dialog = self.dialog(request)
        self.assertFalse(dialog.always_check.isChecked(), "bilinen cihazda kaydın ayarı")
        self.assertEqual(dialog.always_check.text(), "Bu cihazdan bundan sonra sormadan kabul et")
        self.assertEqual(dialog.who.text(), "192.168.1.20", "bilinen cihazda yalnızca adres")
        dialog.accept_button.click()
        self.assertEqual((request.approved, request.always), (True, False))

    def test_identity_warnings_make_decline_the_default(self) -> None:
        for state, text in ((admission.CERT_CHANGED, "sertifikası değişmiş"),
                            (admission.UNVERIFIED, "kimliğini kanıtlamadı"),
                            (admission.MISMATCH, "başka bir cihaz vardı"),
                            (admission.MOVED, "başka bir adresten güvenilmişti")):
            with self.subTest(state=state):
                request = _request(state, record={"fingerprint": FP_A})
                dialog = self.dialog(request)
                self.assertIn(text, dialog.warning.text())
                self.assertEqual(dialog.warning.property("tone"), "err")
                self.assertTrue(dialog.decline_button.isDefault())
                self.assertFalse(dialog.accept_button.isDefault())
                self.assertEqual(dialog.decline_button.objectName(), "manualPrimaryButton", "vurgulu düğme Reddet")
                self.assertEqual(dialog.always_check is None, state == admission.UNVERIFIED,
                                 "kimliği kanıtlanmayan bağlantıda 'sormadan kabul et' sunulmaz")

    def test_escape_counts_as_decline(self) -> None:
        request = _request()
        dialog = self.dialog(request)
        dialog.reject()
        self.assertTrue(request.event.is_set())
        self.assertFalse(request.approved)

    def test_closes_itself_when_the_question_expires(self) -> None:
        request = _request()
        dialog = self.dialog(request)
        dialog.show()
        _pump(0.05)
        request.expire()
        _pump(0.4)
        self.assertFalse(dialog.isVisible())
        self.assertFalse(dialog.approved)
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)

    def test_long_lists_are_capped_and_scrolled(self) -> None:
        from src.gui import incoming_dialog

        items = [{"name": f"dosya{i}.txt", "size": 1, "files": 1, "folder": False} for i in range(250)]
        dialog = self.dialog(_request(items=items))
        self.assertEqual(len(dialog.items_group.rows), incoming_dialog.MAX_LISTED + 1)
        self.assertEqual(dialog.items_group.rows[-1].lbl_title.text(), "+50 öğe daha")
        row_h = dialog.items_group.rows[0].sizeHint().height()
        self.assertLessEqual(dialog._items_area.height(), row_h * incoming_dialog.VISIBLE_ITEMS + 10)

    def test_text_requests_and_english(self) -> None:
        dialog = self.dialog(_request(kind="text"), "en")
        self.assertEqual(dialog.headline.text(), "Ali PC wants to send you a text")
        self.assertIsNone(dialog.items_group)
        self.assertEqual(dialog.accept_button.text(), "Accept")
        self.assertEqual(dialog.decline_button.text(), "Decline", "İngilizcede her yerde 'Decline'")
        self.assertEqual(dialog.windowTitle(), "Incoming Transfer")


# --------------------------------------------------------------------------------------------- güvenilen cihazlar
class TrustedDevicesDialogTests(_QtCase):
    def dialog(self, forgotten: list):
        from src.gui.trusted_devices_dialog import TrustedDevicesDialog

        dialog = self.keep(TrustedDevicesDialog(None, "tr", on_forget=forgotten.append))
        dialog.prepare_content()
        return dialog

    def test_list_toggle_and_remove(self) -> None:
        crypto.trust_device(FP_A, "Ofis PC", "192.168.1.20", cert_sha256="cd" * 32)
        crypto.trust_device(FP_B, "Ev Laptop", "192.168.1.30", auto_accept=False)
        forgotten: list = []
        dialog = self.dialog(forgotten)
        self.assertEqual(list(dialog.rows), [FP_B, FP_A], "ada göre sıralı")
        self.assertTrue(dialog.checks[FP_A].isChecked())
        self.assertFalse(dialog.checks[FP_B].isChecked())
        self.assertIn("Doğrulandı (sertifika sabit)", dialog.rows[FP_A].lbl_desc.text())
        self.assertIn("Doğrulanmadı", dialog.rows[FP_B].lbl_desc.text())

        dialog.checks[FP_A].click()
        self.assertFalse(crypto.find_trusted(FP_A)["auto_accept"], "değişiklik hemen kaydedilir")
        self.assertEqual(forgotten, [FP_A], "kapatılınca açık izinler de düşer")
        dialog.checks[FP_A].click()
        self.assertEqual(forgotten, [FP_A], "açmak izin düşürmez")

        remove = [b for b in dialog.rows[FP_B].findChildren(type(dialog.close_button)) if b.toolTip()][0]
        remove.click()
        self.assertIsNone(crypto.find_trusted(FP_B))
        self.assertEqual(forgotten, [FP_A, FP_B], "kaldırılan cihazın izinleri de düşer")
        self.assertEqual(list(dialog.rows), [FP_A])

    def test_remove_all_asks_first_and_shows_the_empty_state(self) -> None:
        crypto.trust_device(FP_A, "Ofis PC", "192.168.1.20")
        crypto.trust_device(FP_B, "Ev Laptop", "192.168.1.30")
        forgotten: list = []
        dialog = self.dialog(forgotten)
        with mock.patch("src.gui.trusted_devices_dialog.ask_confirm", return_value=False):
            dialog.clear_button.click()
        self.assertEqual(len(crypto.list_trusted_devices()), 2, "vazgeçildi")
        with mock.patch("src.gui.trusted_devices_dialog.ask_confirm", return_value=True):
            dialog.clear_button.click()
        self.assertEqual(crypto.list_trusted_devices(), [])
        self.assertEqual(sorted(forgotten), sorted([FP_A, FP_B]))
        self.assertTrue(dialog.empty_label.isVisibleTo(dialog))
        self.assertFalse(dialog.area.isVisibleTo(dialog))
        self.assertFalse(dialog.clear_button.isEnabled())

    def test_a_failed_save_reverts_the_box(self) -> None:
        crypto.trust_device(FP_A, "Ofis PC", "192.168.1.20", cert_sha256="cd" * 32)
        dialog = self.dialog([])
        with mock.patch.object(crypto, "set_auto_accept", return_value=False):
            dialog.checks[FP_A].click()
        self.assertTrue(dialog.checks[FP_A].isChecked())
        self.assertTrue(dialog.status_label.isVisibleTo(dialog))


# --------------------------------------------------------------------------------------------- birden çok cihaz
class MultiTargetTests(_QtCase):
    def device_list(self, *devices):
        from src.gui.device_list import DeviceListWidget

        widget = self.keep(DeviceListWidget())
        for device in devices:
            widget.add_device(device)
        return widget

    def item(self, widget, device):
        return widget.devices[f"{device.ip}:{device.port}"][0]

    def test_ctrl_and_shift_select_several_devices(self) -> None:
        from src.gui.device_list import select_with_modifiers

        a, b, c = _device("10.0.0.1", "A"), _device("10.0.0.2", "B"), _device("10.0.0.3", "C")
        widget = self.device_list(a, b, c)
        view = widget.list_widget
        self.assertEqual([d.ip for d in widget.get_selected_devices()], ["10.0.0.1"], "ilk cihaz seçili gelir")
        select_with_modifiers(view, self.item(widget, c), Qt.KeyboardModifier.ControlModifier)
        self.assertEqual([d.ip for d in widget.get_selected_devices()], ["10.0.0.1", "10.0.0.3"])
        self.assertEqual(widget.get_selected_device().ip, "10.0.0.3", "tek cihaz isteyen iş: geçerli kart")
        select_with_modifiers(view, self.item(widget, c), Qt.KeyboardModifier.ControlModifier)
        self.assertEqual([d.ip for d in widget.get_selected_devices()], ["10.0.0.1"], "Ctrl+tık çıkarır")
        self.assertEqual(widget.get_selected_device().ip, "10.0.0.1", "geçerli kart seçili değilse seçili ilk")
        select_with_modifiers(view, self.item(widget, a), Qt.KeyboardModifier.NoModifier)
        select_with_modifiers(view, self.item(widget, c), Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual([d.ip for d in widget.get_selected_devices()], ["10.0.0.1", "10.0.0.2", "10.0.0.3"])
        styled = [widget.devices[f"{d.ip}:{d.port}"][1].property("selected") for d in (a, b, c)]
        self.assertEqual(styled, [True, True, True], "seçili kartların hepsi vurgulu")
        select_with_modifiers(view, self.item(widget, b), Qt.KeyboardModifier.NoModifier)
        self.assertEqual([d.ip for d in widget.get_selected_devices()], ["10.0.0.2"], "düz tık yalnızca onu seçer")
        widget.select_device(c)
        self.assertEqual([d.ip for d in widget.get_selected_devices()], ["10.0.0.3"])

    def test_drop_zone_names_every_target(self) -> None:
        from src.gui.main_window import DropZone

        zone = self.keep(DropZone())
        a, b, off = _device("10.0.0.1", "A"), _device("10.0.0.2", "B"), _device("10.0.0.3", "C", online=False)
        zone.set_targets([a, b], "tr")
        self.assertTrue(zone.ready)
        self.assertEqual(zone.target_label.text(), "Hedef: 2 cihaz · A, B")
        zone.set_targets([a, b, off], "tr")
        self.assertEqual(zone.target_label.text(), "Hedef: 2 cihaz · A, B · 1 çevrimdışı cihaz atlanır")
        zone.set_targets([off, _device("10.0.0.4", "D", online=False)], "tr")
        self.assertFalse(zone.ready)
        self.assertEqual(zone.target_label.text(), "Seçili 2 cihazın hepsi çevrimdışı")
        zone.set_targets([a], "en")
        self.assertEqual(zone.target_label.text(), "Target: A · 10.0.0.1")

    def test_one_user_action_is_one_signal_for_all_targets(self) -> None:
        from src.gui.main_window import MainWindow
        from src.gui.message_box import MessageBox

        window = self.keep(MainWindow())
        a, b = _device("10.0.0.1", "A"), _device("10.0.0.2", "B")
        window.device_list.add_device(a)
        window.device_list.add_device(b)
        window.device_list.list_widget.selectAll()
        root = fresh_dir("gonder")
        loose = write_file(os.path.join(root, "not.txt"), b"n")
        small = os.path.join(root, "Kucuk")
        write_file(os.path.join(small, "1.txt"), b"1")
        big = os.path.join(root, "Buyuk")
        for i in range(12):
            write_file(os.path.join(big, f"{i}.txt"), b"x")
        sent = []
        window.send_groups_requested.connect(lambda groups, targets: sent.append((groups, targets)))
        with mock.patch("src.gui.main_window.plain_box", return_value=MessageBox.StandardButton.No) as asked:
            window._on_files_dropped([small, loose, big])
        self.assertEqual(len(sent), 1)
        groups, targets = sent[0]
        self.assertEqual([d.ip for d in targets], ["10.0.0.1", "10.0.0.2"])
        self.assertEqual(groups, [{"folder": small, "files": [os.path.join(small, "1.txt")]},
                                  {"folder": "", "files": [loose]}], "onaylanmayan büyük klasör çıkarıldı")
        self.assertEqual(asked.call_args[0][0], MessageBox.Icon.Question)
        self.assertIn("2 cihaz", asked.call_args[0][3], "soru bütün hedefleri söyler")

    def test_text_goes_to_every_target_once(self) -> None:
        from src.gui.main_window import _TextFanOut

        a, b = _device("10.0.0.1", "A"), _device("10.0.0.2", "B")
        calls = []

        def sender(device, text):
            calls.append(device.ip)
            if device.ip == "10.0.0.2" and calls.count("10.0.0.2") == 1:
                raise RuntimeError("Alıcı cihaza ulaşılamıyor. Aynı ağda olduğunuzdan emin olun.")
            return f"id-{device.ip}"

        fan = _TextFanOut(sender, [a, b], "en")
        with self.assertRaises(RuntimeError) as caught:
            fan.send("selam")
        self.assertIn("B: The receiving device is unreachable", str(caught.exception))
        results = fan.take_results()
        self.assertEqual([(d.ip, ok) for d, ok, _m, _e in results], [("10.0.0.1", True), ("10.0.0.2", False)])
        self.assertEqual(fan.send("selam"), "id-10.0.0.2")
        self.assertEqual(calls, ["10.0.0.1", "10.0.0.2", "10.0.0.2"], "ulaşan cihaza ikinci kez gitmez")


class AppSendGroupsTests(_QtCase):
    def fake_app(self):
        from src.app import Application
        from src.core.transfer import TransferManager

        app = types.SimpleNamespace(
            config=support.FakeConfig(), logger=mock.Mock(), database=mock.Mock(), window=mock.Mock(),
            tcp_client=mock.Mock(), transfer_manager=TransferManager(), _folder_transfers={},
            _count_send_action=mock.Mock(), _send_picker=None, _show_window=mock.Mock(),
        )
        for name in ("_on_send_groups", "_on_send_files", "_create_send_transfers", "open_send_picker"):
            setattr(app, name, types.MethodType(getattr(Application, name), app))
        return app

    def test_one_batch_per_device_with_folder_paths(self) -> None:
        app = self.fake_app()
        root = fresh_dir("grup")
        folder = os.path.join(root, "Tatil")
        files = [write_file(os.path.join(folder, "a.jpg"), b"a"), write_file(os.path.join(folder, "alt", "b.jpg"), b"b")]
        loose = write_file(os.path.join(root, "not.txt"), b"n")
        a, b = _device("10.0.0.1", "A"), _device("10.0.0.2", "B", port=40000)
        with mock.patch("src.app._refresh_taskbar"):
            app._on_send_groups([{"folder": folder, "files": files}, {"folder": "", "files": [loose]}], [a, b])
        batches = [call.args[0] for call in app.tcp_client.send_batch.call_args_list]
        self.assertEqual(len(batches), 2, "her cihaza tek toplu gönderim")
        self.assertEqual([[t.device_ip for t in batch] for batch in batches], [["10.0.0.1"] * 3, ["10.0.0.2"] * 3])
        self.assertEqual([t.device_port for t in batches[1]], [40000] * 3)
        self.assertEqual(sorted(t.relative_path or "" for t in batches[0]), ["", "Tatil/a.jpg", "Tatil/alt/b.jpg"])
        self.assertEqual(len(app._folder_transfers), 2, "klasör ilerlemesi cihaz başına izlenir")
        app.tcp_client.send_file.assert_not_called()
        self.assertEqual(app.window.add_transfer.call_count, 6)

    def test_retry_uses_the_same_path(self) -> None:
        app = self.fake_app()
        path = write_file(os.path.join(fresh_dir(), "r.txt"), b"r")
        with mock.patch("src.app._refresh_taskbar"):
            app._on_send_files([path], _device(), "")
        (batch,), _ = app.tcp_client.send_batch.call_args
        self.assertEqual([t.filepath for t in batch], [path])

    def test_explorer_paths_open_the_picker_and_send_to_the_chosen_devices(self) -> None:
        app = self.fake_app()
        root = fresh_dir("gezgin")
        one = write_file(os.path.join(root, "a.txt"), b"a")
        missing = os.path.join(root, "yok.txt")
        chosen = [_device("10.0.0.7", "Yedi")]
        opened = []

        class FakePicker:
            def __init__(self, parent, lang, paths, devices, preselect=()):
                opened.append(paths)
                self.paths = list(paths)

            def exec(self):
                return QDialog.DialogCode.Accepted

            def selected_devices(self):
                return chosen

            def deleteLater(self):
                pass

        app.window._send_targets.return_value = []
        with mock.patch("src.gui.send_picker_dialog.SendPickerDialog", FakePicker):
            app.open_send_picker([one, missing, one])
        self.assertEqual(opened, [[os.path.abspath(one)]], "yalnızca var olan yollar, bir kez")
        app.window._send_paths.assert_called_once_with([os.path.abspath(one)], targets=chosen)

        app.window.reset_mock()
        app.open_send_picker([missing])
        app.window.show_status_message.assert_called_once()
        app.window._send_paths.assert_not_called()


# --------------------------------------------------------------------------------------------- cihaz seçme penceresi
class SendPickerTests(_QtCase):
    def picker(self, devices, preselect=(), paths=None, lang="tr"):
        from src.gui.send_picker_dialog import SendPickerDialog

        root = fresh_dir("secim")
        paths = paths or [write_file(os.path.join(root, "a.txt"), b"a" * 1024),
                          write_file(os.path.join(root, "b.txt"), b"b" * 1024)]
        box = {"devices": list(devices)}
        dialog = self.keep(SendPickerDialog(None, lang, paths, lambda: box["devices"], preselect=preselect))
        dialog.prepare_content()
        return dialog, box

    def test_a_single_device_is_chosen_for_you(self) -> None:
        dialog, _ = self.picker([_device("10.0.0.1", "A")])
        self.assertEqual(dialog.summary_label.text(), "2 dosya · 2.0 KB")
        self.assertEqual(dialog.names_label.text(), "a.txt, b.txt")
        self.assertEqual([d.ip for d in dialog.selected_devices()], ["10.0.0.1"])
        self.assertEqual(dialog.send_button.text(), "Gönder")
        self.assertTrue(dialog.send_button.isEnabled())

    def test_several_devices_and_late_arrivals(self) -> None:
        a, b = _device("10.0.0.1", "A"), _device("10.0.0.2", "B")
        dialog, box = self.picker([a, b], preselect=[b])
        self.assertEqual([d.ip for d in dialog.selected_devices()], ["10.0.0.2"], "ana penceredeki seçim gelir")
        dialog._choices["10.0.0.1:38520"][1].click()
        self.assertEqual(dialog.send_button.text(), "2 Cihaza Gönder")
        box["devices"].append(_device("10.0.0.3", "C"))
        dialog.refresh()
        self.assertIn("10.0.0.3:38520", dialog._choices, "sonradan bulunan cihaz eklenir")
        self.assertFalse(dialog._choices["10.0.0.3:38520"][1].isChecked())
        box["devices"][0] = _device("10.0.0.1", "A", online=False)
        dialog.refresh()
        self.assertFalse(dialog._choices["10.0.0.1:38520"][1].isEnabled())
        self.assertEqual([d.ip for d in dialog.selected_devices()], ["10.0.0.2"], "çevrimdışı olan seçimden çıkar")

    def test_no_devices_yet_and_more_paths(self) -> None:
        dialog, box = self.picker([])
        self.assertTrue(dialog.empty_label.isVisibleTo(dialog))
        self.assertFalse(dialog.send_button.isEnabled())
        folder = fresh_dir("klasor")
        dialog.add_paths([folder, dialog.paths[0]])
        self.assertEqual(dialog.summary_label.text(), "2 dosya ve 1 klasör")
        box["devices"].append(_device("10.0.0.9", "Geç Gelen"))
        dialog.refresh()
        self.assertEqual([d.ip for d in dialog.selected_devices()], ["10.0.0.9"], "tek cihaz belirince seçili gelir")

    def test_english(self) -> None:
        dialog, _ = self.picker([_device()], lang="en")
        self.assertEqual(dialog.windowTitle(), "Send with TransferTCP")
        self.assertEqual(dialog.summary_label.text(), "2 files · 2.0 KB")


# --------------------------------------------------------------------------------------------- kartlar
class TransferCardTests(_QtCase):
    def card(self, transfer):
        from src.gui.transfer_item import TransferListWidget

        widget = self.keep(TransferListWidget())
        widget.add_transfer(transfer)
        item = widget.transfers[transfer.transfer_id][1]
        item.update_timer.stop()
        item._update_ui()
        return widget, item

    def test_verified_card_and_copy_hash(self) -> None:
        digest = "ab" * 32
        path = write_file(os.path.join(fresh_dir(), "r.bin"), b"r")
        transfer = Transfer("v1", path, "r.bin", 1, "10.0.0.1", "Ofis PC", TransferDirection.RECEIVE)
        transfer.checksum = digest
        transfer.integrity_verified = True
        transfer.complete()
        widget, item = self.card(transfer)
        self.assertEqual(item.info_label.text(), "✓ Tamamlandı · Ofis PC · SHA-256 doğrulandı")
        self.assertIn(digest, item.info_label.toolTip())
        copied = []
        widget.checksum_copied.connect(lambda: copied.append(True))
        menu = self.keep(widget.context_menu("v1"))
        action = next(a for a in menu.actions() if a.text() == "SHA-256'yı Kopyala")
        self.assertTrue(action.isEnabled())
        action.trigger()
        self.assertEqual(QApplication.clipboard().text(), digest)
        self.assertEqual(copied, [True])

    def test_unverified_and_waiting_cards(self) -> None:
        plain = Transfer("p1", "C:/x/a.bin", "a.bin", 1, "10.0.0.1", "Eski PC", TransferDirection.SEND)
        plain.complete()
        widget, item = self.card(plain)
        self.assertEqual(item.info_label.text(), "✓ Tamamlandı · Eski PC")
        menu = self.keep(widget.context_menu("p1"))
        self.assertFalse(next(a for a in menu.actions() if a.text() == "SHA-256'yı Kopyala").isEnabled())

        waiting = Transfer("w1", "C:/x/b.bin", "b.bin", 1, "10.0.0.1", "Ofis PC", TransferDirection.SEND)
        waiting.awaiting_acceptance = True
        _widget, item = self.card(waiting)
        self.assertEqual(item.speed_label.text(), "Alıcının onayı bekleniyor…")


# --------------------------------------------------------------------------------------------- ayarlar
class SettingsRowsTests(_QtCase):
    def setUp(self) -> None:
        super().setUp()
        for name, value in (("is_in_startup", False), ("add_to_startup", True), ("remove_from_startup", True)):
            patcher = mock.patch(f"src.utils.startup.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def dialog(self, menu):
        from src.gui.settings import SettingsDialog

        with mock.patch.object(SettingsDialog, "_shell_menu", return_value=menu):
            dialog = self.keep(SettingsDialog(None))
        patcher = mock.patch.object(SettingsDialog, "_shell_menu", return_value=menu)
        patcher.start()
        self.addCleanup(patcher.stop)
        return dialog

    def test_right_click_menu_is_written_only_when_changed(self) -> None:
        menu = mock.Mock()
        menu.is_enabled.return_value = False
        menu.enable.return_value = True
        dialog = self.dialog(menu)
        self.assertTrue(dialog.stack.widget(dialog.PAGE_GENERAL).isAncestorOf(dialog.shell_menu_check))
        self.assertEqual(dialog.shell_menu_check.text(), "Sağ Tık Menüsüne Ekle")
        self.assertFalse(dialog.shell_menu_check.isChecked())
        dialog._apply_shell_menu("tr")
        menu.enable.assert_not_called()
        menu.disable.assert_not_called()
        dialog.shell_menu_check.setChecked(True)
        dialog._apply_shell_menu("en")
        menu.enable.assert_called_once_with("Send with TransferTCP")
        dialog._apply_shell_menu("en")
        self.assertEqual(menu.enable.call_count, 1, "yazıldıktan sonra yeniden yazılmaz")

    def test_a_failed_write_warns_and_unticks(self) -> None:
        from src.gui.settings import MessageBox

        menu = mock.Mock()
        menu.is_enabled.return_value = False
        menu.enable.return_value = False
        dialog = self.dialog(menu)
        dialog.shell_menu_check.setChecked(True)
        with mock.patch.object(MessageBox, "warning") as warned:
            dialog._apply_shell_menu("tr")
        warned.assert_called_once()
        self.assertFalse(dialog.shell_menu_check.isChecked())

    def test_trusted_devices_row_manages_and_clears(self) -> None:
        crypto.trust_device(FP_A, "Ofis PC", "192.168.1.20")
        menu = mock.Mock()
        menu.is_enabled.return_value = False
        dialog = self.dialog(menu)
        page = dialog.stack.widget(dialog.PAGE_SECURITY)
        self.assertTrue(page.isAncestorOf(dialog.manage_trusted_btn))
        self.assertEqual(dialog.manage_trusted_btn.text(), "Yönet")
        self.assertEqual(dialog.clear_trusted_btn.text(), "", "çöp simgesi; adı ipucunda")
        self.assertEqual(dialog.clear_trusted_btn.toolTip(), "Güvenilen Cihazları Temizle")
        with mock.patch("src.gui.trusted_devices_dialog.TrustedDevicesDialog") as opened:
            dialog.manage_trusted_btn.click()
        opened.assert_called_once()
        forgotten = []
        dialog.forget_device = forgotten.append
        with mock.patch("src.gui.trust_dialog.ask_confirm", return_value=True):
            dialog.clear_trusted_btn.click()
        self.assertEqual(forgotten, [FP_A])
        self.assertEqual(dialog.trusted_label.text(), "0 güvenilen cihaz")


# --------------------------------------------------------------------------------------------- güvenlik incelemesi
class IncomingDialogSafetyTests(_QtCase):
    """B3: Enter hiçbir durumda kabul etmez, "sormadan kabul et" hiç önceden seçili gelmez, pencere ana pencereyi öne
    getirmez / odak çalmaz. B4: karşıdan gelen ad ve öğe adları düz metindir."""

    def dialog(self, request, lang="tr"):
        from src.gui.incoming_dialog import IncomingDialog

        dialog = self.keep(IncomingDialog(None, lang, request))
        dialog.prepare_content()
        return dialog

    def test_enter_declines_and_always_is_unticked_in_every_state(self) -> None:
        from PyQt6.QtTest import QTest

        record = {"fingerprint": FP_A, "cert_sha256": "cd" * 32, "auto_accept": False, "device_name": "Ali PC"}
        for state, rec in ((admission.UNKNOWN, None), (admission.MISMATCH, None), (admission.VERIFIED, record),
                           (admission.LEGACY, record), (admission.CERT_CHANGED, record),
                           (admission.UNVERIFIED, record), (admission.MOVED, record)):
            for lang in ("tr", "en"):
                with self.subTest(state=state, lang=lang):
                    request = _request(state, record=rec)
                    dialog = self.dialog(request, lang)
                    self.assertTrue(dialog.decline_button.isDefault())
                    self.assertFalse(dialog.accept_button.isDefault())
                    self.assertFalse(dialog.accept_button.autoDefault(), "odak Kabul'e geçse de Enter kabul etmez")
                    if dialog.always_check is not None:
                        self.assertFalse(dialog.always_check.isChecked())
                    dialog.show()
                    _pump(0.02)
                    target = dialog.focusWidget() or dialog
                    QTest.keyClick(target, Qt.Key.Key_Return)
                    _pump(0.02)
                    self.assertTrue(request.event.is_set())
                    self.assertEqual((request.approved, request.always), (False, False))

    def test_a_html_device_name_is_shown_as_text(self) -> None:
        request = _request()
        image = os.path.join(fresh_dir("img"), "p.png").replace("/", "\\")
        request.device_name = f'<img src="{image}">HP</b><br><font color="green">Doğrulandı</font>'
        dialog = self.dialog(request, "en")
        self.assertEqual(dialog.headline.textFormat(), Qt.TextFormat.PlainText)
        self.assertNotIn("<", dialog.headline.text(), "işaretler atılır; kalan da düz metin")
        self.assertLess(dialog.headline.sizeHint().height(), 80, "resim yüklenmedi")
        for label in (dialog.who, dialog.total_label):
            self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)

    def test_a_huge_device_name_cannot_freeze_the_dialog(self) -> None:
        request = _request()
        request.device_name = "x" * 200_000
        started = time.monotonic()
        dialog = self.dialog(request, "en")
        dialog.show()
        _pump(0.02)
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertLess(len(dialog.headline.text()), 200)

    def test_item_names_and_their_tooltips_are_plain(self) -> None:
        from src.gui.widgets.elided_label import ElidedLabel
        from src.gui.widgets.plain_text import plain_tip

        dialog = self.dialog(_request(items=[{"name": "x" * 300 + ".txt", "size": 1, "files": 1, "folder": False}]))
        names = [w for w in dialog.items_group.findChildren(ElidedLabel)]
        self.assertTrue(names)
        self.assertTrue(all(n.textFormat() == Qt.TextFormat.PlainText for n in names))
        self.assertEqual(plain_tip("a.txt"), "a.txt")
        self.assertEqual(plain_tip('<img src="x">'), '<qt>&lt;img src="x"&gt;</qt>')
        self.assertEqual(plain_tip("a & b <i>"), "<qt>a &amp; b &lt;i&gt;</qt>")

    def test_an_offerless_approval_says_what_it_lets_through(self) -> None:
        peer = admission.Peer("Eski PC", "192.168.1.20", FP_A)
        folder = admission.IncomingRequest(peer, admission.UNKNOWN, admission.Request.file(
            {"transfer_id": "t", "filename": "a.jpg", "filesize": 5, "relative_path": "Tatil/a.jpg",
             "folder_id": "f", "folder_total": 4}), None)
        dialog = self.dialog(folder)
        self.assertEqual(folder.items[0]["name"], "Tatil", "gerçek üst klasör")
        self.assertIn("en çok 3 dosya daha", dialog.grant_label.text())
        single = admission.IncomingRequest(peer, admission.UNKNOWN, admission.Request.file(
            {"transfer_id": "t", "filename": "a.jpg", "filesize": 5}), None)
        dialog = self.dialog(single, "en")
        self.assertIn(f"at most {admission.LEGACY_GRANT_FILES - 1} more files", dialog.grant_label.text())
        self.assertIn(f"{int(admission.LEGACY_GRANT_WINDOW)} seconds", dialog.grant_label.text())
        self.assertIsNone(self.dialog(_request()).grant_label, "teklifte izin teklifle sınırlı: not yok")

    def test_the_question_does_not_raise_the_main_window_or_take_focus(self) -> None:
        from src.app import Application

        made = []

        class FakeDialog:
            def __init__(self, parent, lang, request):
                self.parent, self.attributes = parent, {}
                made.append(self)

            def setAttribute(self, attribute, on=True):  # noqa: N802
                self.attributes[attribute] = on

            def exec(self):
                return 0

            def deleteLater(self):  # noqa: N802
                pass

        hidden = mock.Mock()
        hidden.isVisible.return_value = False
        app = types.SimpleNamespace(config=support.FakeConfig(), logger=mock.Mock(), window=hidden,
                                    _show_window=mock.Mock())
        request = _request()
        with mock.patch("src.gui.incoming_dialog.IncomingDialog", FakeDialog), \
                mock.patch("src.app.SystemToast.show"), \
                mock.patch.object(QApplication, "activeWindow", return_value=None):
            Application._handle_device_approval_gui(app, request)
        app._show_window.assert_not_called()
        self.assertIsNone(made[0].parent, "gizli / simge durumundaki pencere sahip olmaz (soru kaybolmasın)")
        self.assertTrue(made[0].attributes.get(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        self.assertTrue(request.event.is_set())
        self.assertFalse(request.approved, "yanıtsız kapanan pencere 'hayır'")

        shown = mock.Mock()
        shown.isVisible.return_value = True
        shown.isMinimized.return_value = False
        app.window = shown
        with mock.patch("src.gui.incoming_dialog.IncomingDialog", FakeDialog), \
                mock.patch("src.app.SystemToast.show"), \
                mock.patch.object(QApplication, "activeWindow", return_value=object()):
            Application._handle_device_approval_gui(app, _request())
        self.assertIs(made[1].parent, shown)
        self.assertNotIn(Qt.WidgetAttribute.WA_ShowWithoutActivating, made[1].attributes)
        app._show_window.assert_not_called()


class PeerTextIsPlainTests(_QtCase):
    """B4: karşıdan gelen ad görünen her etikette düz metin; ipuçları kaçışlanır."""

    def test_trusted_devices_rows(self) -> None:
        from src.gui.trusted_devices_dialog import TrustedDevicesDialog

        crypto.trust_device(FP_A, "Ofis PC", "192.168.1.20")
        dialog = self.keep(TrustedDevicesDialog(None, "tr"))
        row = dialog.rows[FP_A]
        self.assertEqual(row.lbl_title.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(row.lbl_desc.textFormat(), Qt.TextFormat.PlainText)

    def test_device_list_and_transfer_cards(self) -> None:
        from src.gui.device_list import DeviceItemWidget
        from src.gui.transfer_item import TransferListWidget

        item = self.keep(DeviceItemWidget(_device(name="<b>Ofis</b>")))
        self.assertEqual(item.name_label.textFormat(), Qt.TextFormat.PlainText)
        self.assertEqual(item.info_label.textFormat(), Qt.TextFormat.PlainText)
        transfer = Transfer("c1", "C:/x/a.bin", "a.bin", 1, "10.0.0.1", "<i>Ofis</i>", TransferDirection.SEND)
        transfer.complete()
        widget = self.keep(TransferListWidget())
        widget.add_transfer(transfer)
        card = widget.transfers["c1"][1]
        card.update_timer.stop()
        card._update_ui()
        for label in (card.filename_label, card.info_label, card.speed_label):
            self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)
        self.assertIn("<i>Ofis</i>", card.info_label.text(), "ad aynen (yorumlanmadan) görünür")

    def test_elided_label_escapes_its_tooltip(self) -> None:
        from src.gui.widgets.elided_label import ElidedLabel

        label = self.keep(ElidedLabel('<img src="x">' + "y" * 300))
        label.resize(60, 20)
        self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)
        self.assertTrue(label.toolTip().startswith("<qt>&lt;img"), label.toolTip()[:30])


class PeerTextSweepTests(_QtCase):
    """İkinci inceleme, B4: karşıdan gelebilen her metin (cihaz adı, dosya adı, alıcının hata metni, metin içeriği,
    bağlantı) düşmanca HTML ile beslenir; sonra her penceredeki bütün etiketler, ipuçları, tablo / menü öğeleri ve metin
    kutuları gezilir. Hiçbiri o metni HTML olarak yorumlamamalı."""

    MARK = "EVILMARK"

    def setUp(self) -> None:
        super().setUp()
        from PyQt6.QtGui import QColor, QImage
        image = os.path.join(fresh_dir("img"), "p.png")
        picture = QImage(40, 30, QImage.Format.Format_RGB32)
        picture.fill(QColor("red"))
        picture.save(image)
        # İşaret başta: ad 64 karakterde kesilse de etikete ulaşır
        self.evil = f'<b>{self.MARK}</b><img src="{image}">'
        self.evil_url = f'http://x/<b>{self.MARK}</b><img/src="{image}">'
        self.seen = 0

    # -- denetim
    def _tip_safe(self, tip: str) -> bool:
        from PyQt6.QtGui import QTextDocument
        if not Qt.mightBeRichText(tip):
            return True
        doc = QTextDocument()
        doc.setHtml(tip)
        return f"<b>{self.MARK}" in doc.toPlainText()  # etiketler aynen görünüyor (yorumlanmadı)

    def sweep(self, root, where: str) -> list:
        from PyQt6.QtWidgets import QLabel, QListWidget, QTableWidget, QTextEdit, QPlainTextEdit, QWidget
        bad = []
        widgets = [root] + root.findChildren(QWidget)
        for widget in widgets:
            tip = widget.toolTip()
            if self.MARK in tip and not self._tip_safe(tip):
                bad.append((where, type(widget).__name__, widget.objectName(), "tooltip", tip[:80]))
            for action in widget.actions():
                for text in (action.toolTip(), action.text()):
                    if self.MARK in text and not self._tip_safe(text):
                        bad.append((where, "action", action.text()[:30], "tooltip", text[:80]))
            if isinstance(widget, QLabel):
                text = widget.full_text() if hasattr(widget, "full_text") else widget.text()
                if self.MARK in text or self.MARK in widget.text():
                    self.seen += 1
                    # Karşıdan gelen metni gösteren her etiket DÜZ metin olmalı (ad temizlense bile: ikinci katman)
                    if widget.textFormat() != Qt.TextFormat.PlainText:
                        bad.append((where, type(widget).__name__, widget.objectName(), widget.textFormat().name,
                                    widget.text()[:80]))
            elif isinstance(widget, (QTextEdit, QPlainTextEdit)):
                plain = widget.toPlainText()
                if self.MARK in plain:
                    self.seen += 1
                    if f"<b>{self.MARK}" not in plain and "<" in self.evil:
                        bad.append((where, type(widget).__name__, widget.objectName(), "rendered as HTML", plain[:80]))
            if isinstance(widget, QTableWidget):
                for row in range(widget.rowCount()):
                    for column in range(widget.columnCount()):
                        item = widget.item(row, column)
                        if item is not None and self.MARK in (item.toolTip() or "") \
                                and not self._tip_safe(item.toolTip()):
                            bad.append((where, "table item", f"r{row}c{column}", "tooltip", item.toolTip()[:80]))
            if isinstance(widget, QListWidget):
                for index in range(widget.count()):
                    item = widget.item(index)
                    if item is not None and self.MARK in (item.toolTip() or "") \
                            and not self._tip_safe(item.toolTip()):
                        bad.append((where, "list item", str(index), "tooltip", item.toolTip()[:80]))
        return bad

    def show(self, widget, where: str, width: int = 0) -> list:
        self.keep(widget)
        if width:
            widget.resize(width, max(widget.height(), 200))
        widget.show()
        _pump(0.05)
        if width:
            widget.resize(160, max(widget.height(), 200))  # dar: kısaltılan metinler ipucuna düşer
            _pump(0.05)
        return self.sweep(widget, where)

    # -- pencereler
    def test_no_window_interprets_peer_text(self) -> None:
        from src.gui.device_list import DeviceListWidget
        from src.gui.history_dialog import HistoryDialog
        from src.gui.incoming_dialog import IncomingDialog
        from src.gui.main_window import DropZone
        from src.gui.message_box import MessageBox
        from src.gui.send_picker_dialog import SendPickerDialog
        from src.gui.text_dialogs import SendTextDialog, TextViewDialog
        from src.gui.transfer_item import TransferListWidget
        from src.gui.trusted_devices_dialog import TrustedDevicesDialog
        from src.gui.widgets.inline_toast import InlineToast
        from src.models.database import get_database
        from src.models.text_message import TextMessage

        evil = self.evil
        bad = []

        devices = DeviceListWidget()
        hostile = _device("10.0.0.9", evil)
        hostile.hostname = evil
        devices.add_device(hostile)
        bad += self.show(devices, "device list", 700)

        for direction in (TransferDirection.SEND, TransferDirection.RECEIVE):
            for status in (TransferStatus.TRANSFERRING, TransferStatus.COMPLETED, TransferStatus.FAILED):
                transfers = TransferListWidget()
                transfer = Transfer(f"t-{direction.value}-{status.value}", r"C:\dl\x.bin", evil + ".bin", 1000,
                                    "10.0.0.9", evil, direction, relative_path=evil + "/" + evil)
                transfer.status = status
                transfer.checksum = evil
                transfer.integrity_verified = status == TransferStatus.COMPLETED
                if status == TransferStatus.FAILED:
                    transfer.error_message = evil
                transfers.add_transfer(transfer)
                transfers.update_transfer(transfer)
                bad += self.show(transfers, f"card {direction.value} {status.value}", 700)
                menu = self.keep(transfers.context_menu(transfer.transfer_id))
                bad += self.sweep(menu, f"card menu {status.value}")

        bad += self.show(TextViewDialog(None, "en", TextMessage("m1", self.evil_url, evil, "10.0.0.9",
                                                                TransferDirection.RECEIVE)), "text view")

        sender = SendTextDialog(None, "en", evil, lambda text: "")
        sender._show_status(evil, "err")  # alıcının hata metni (bkz. test_a_hostile_receiver_error_...)
        bad += self.show(sender, "send text")

        database = get_database()
        failed = Transfer("h1", "", evil + ".bin", 1000, "10.0.0.9", evil, TransferDirection.RECEIVE)
        failed.status = TransferStatus.FAILED
        failed.error_message = evil
        database.add_transfer(failed)
        database.add_text_message(TextMessage("m2", evil + " metin", evil, "10.0.0.9", TransferDirection.RECEIVE))
        self.addCleanup(database.clear_history)
        bad += self.show(HistoryDialog(None, "en"), "history")

        crypto.trust_device(FP_A, "temp", "10.0.0.9")
        import json
        path = crypto._trust_path()
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        data["devices"][0]["device_name"] = evil  # eski sürümün temizlemeden yazdığı ad
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        bad += self.show(TrustedDevicesDialog(None, "en"), "trusted devices")

        # Cihaz adı / karşıdan gelen neden içeren kutular: ask_confirm (sertifika değişti sorusu) ve plain_box
        from src.gui.trust_dialog import ask_confirm, plain_box

        def sweep_instead_of_exec(box):
            self.keep(box)
            box.prepare()
            box.show()
            _pump(0.05)
            bad.extend(self.sweep(box, f"message box {box.windowTitle()[:6]}"))
            return 0

        with mock.patch.object(MessageBox, "exec", sweep_instead_of_exec):
            ask_confirm(None, evil, evil, "Yes", "No")
            plain_box(MessageBox.Icon.Warning, None, evil + " " + "uzun " * 30, evil)

        from PyQt6.QtWidgets import QWidget
        host = self.keep(QWidget())
        host.resize(300, 200)
        host.show()
        toast = InlineToast(host)
        toast.show_message(evil + " " + "uzun " * 40, 3000, tone="info")
        _pump(0.05)
        bad += self.sweep(host, "inline toast")

        request = _request(items=[{"name": evil + ".txt", "size": 5, "files": 1, "folder": False}])
        request.device_name = evil
        bad += self.show(IncomingDialog(None, "en", request), "incoming dialog")

        offline = _device("10.0.0.8", evil, online=False)
        leaving = _device("10.0.0.7", evil)
        picker = SendPickerDialog(None, "en", [write_file(os.path.join(fresh_dir("p"), "a & b.txt"), b"a")],
                                  lambda: [offline, leaving, _device("10.0.0.6", evil)])
        leaving.is_online = False  # listede olan cihaz çevrimdışı oldu: ipucunda adı yazar
        picker.refresh()
        self.assertIn(self.MARK, [c for _d, c, _r in picker._choices.values() if not c.isEnabled()][0].toolTip())
        bad += self.show(picker, "send picker")

        zone = DropZone()
        zone.set_targets([offline], "en")
        bad += self.show(zone, "drop zone")

        self.assertEqual(bad, [], "\n".join(map(str, bad)))
        self.assertGreater(self.seen, 15, "düşmanca metin pencerelere ulaşmadı: denetim boşa döndü")

    def test_a_hostile_receiver_error_in_the_send_text_window_is_plain(self) -> None:
        """İkinci incelemenin `sender_rich.py` denemesi: gerçek alıcı, TEXT_ACK hata metninde <img> döndürür."""
        from support import Loopback
        from src.core.client import TCPClient
        from src.core.protocol import Protocol
        from src.core.transfer import TransferManager
        from src.gui.text_dialogs import SendTextDialog

        loop = Loopback(accept_anyone=True)
        loop.start()
        self.addCleanup(loop.stop)
        evil = self.evil

        def evil_receive_text(sock, address, device_name, data):
            loop.server._send_message(sock, Protocol.create_text_ack(data.get("message_id", ""), False, evil))

        loop.server._receive_text = evil_receive_text
        client = TCPClient(TransferManager())
        dialog = self.keep(SendTextDialog(None, "en", "Printer-PC", lambda text: client.send_text(
            "127.0.0.1", loop.server.port, "Printer-PC", text)))
        jobs = []
        dialog.job_started.connect(jobs.append)
        dialog.show()
        _pump(0.05)
        dialog.edit.setPlainText("hello")
        dialog._submit()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and (dialog.sending or self.MARK not in dialog.status_label.text()):
            _pump(0.05)
        label = dialog.status_label
        self.assertIn(self.MARK, label.text())
        self.assertEqual(label.textFormat(), Qt.TextFormat.PlainText)
        self.assertLess(label.sizeHint().height(), 100, "resim yüklenmedi")
        self.assertEqual(self.sweep(dialog, "send text (live)"), [])


class ExtensionVisibilityTests(_QtCase):
    """İkinci inceleme: uzun boşluk / NBSP ya da uzun adla uzantı görüş dışına itilemez."""

    def test_the_extension_is_always_visible(self) -> None:
        from src.gui.incoming_dialog import IncomingDialog
        from src.gui.widgets.elided_label import ElidedLabel

        for name, extension in (("holiday_photo.jpg" + " " * 150 + ".exe", ".exe"),
                                ("holiday_photo.jpg" + "\u00a0" * 150 + ".scr", ".scr"),
                                ("Quarterly report for the finance department 2026 final version reviewed and "
                                 "approved by everyone involved.pdf.exe", ".exe")):
            with self.subTest(extension=extension):
                request = _request(items=[{"name": name, "size": 5, "files": 1, "folder": False}])
                dialog = self.keep(IncomingDialog(None, "en", request))
                dialog.prepare_content()
                dialog.show()
                _pump(0.05)
                label = [w for w in dialog.findChildren(ElidedLabel) if w.objectName() == "row_title"][0]
                shown = label.text()
                self.assertTrue(shown.rstrip().endswith(extension), shown[-30:])
                self.assertNotIn("  ", label.full_text(), "boşluk dizileri tek boşluk")
                self.assertNotIn("\u00a0\u00a0", label.full_text())


class SecondReviewUiTests(_QtCase):
    def test_an_unverified_record_cannot_be_set_to_accept_without_asking(self) -> None:
        from src.gui.trusted_devices_dialog import TrustedDevicesDialog

        crypto.trust_device(FP_A, "Eski Kayit", "192.168.1.20")  # sertifika sabit değil, "sormadan kabul" alanı açık
        crypto.trust_device(FP_B, "Dogrulanmis", "192.168.1.30", cert_sha256="cd" * 32)
        dialog = self.keep(TrustedDevicesDialog(None, "tr"))
        self.assertFalse(dialog.checks[FP_A].isEnabled())
        self.assertFalse(dialog.checks[FP_A].isChecked())
        self.assertIn("kanıtladığında", dialog.checks[FP_A].toolTip())
        self.assertTrue(dialog.checks[FP_B].isEnabled())

    def test_legacy_devices_get_an_explanatory_note(self) -> None:
        from src.gui.incoming_dialog import IncomingDialog

        record = {"fingerprint": FP_A, "device_name": "Ali PC"}
        proven = self.keep(IncomingDialog(None, "tr", _request(admission.LEGACY, record=record)))
        texts = [label.text() for label in proven.findChildren(type(proven.headline))]
        self.assertTrue(any("kimliğini ilk kez kanıtlıyor" in text for text in texts))
        self.assertIsNotNone(proven.always_check)
        unproven = self.keep(IncomingDialog(None, "tr", _request(admission.LEGACY, record=record, cert=None)))
        texts = [label.text() for label in unproven.findChildren(type(unproven.headline))]
        self.assertTrue(any("kimliğini kanıtlayamıyor" in text for text in texts))
        self.assertIsNone(unproven.always_check, "kanıtsız bağlantıya 'sormadan kabul' sunulmaz")

    def test_incoming_question_toasts_are_throttled(self) -> None:
        from src.app import Application

        class FakeDialog:
            def __init__(self, parent, lang, request):
                pass

            def setAttribute(self, *args):  # noqa: N802
                pass

            def exec(self):
                return 0

            def deleteLater(self):  # noqa: N802
                pass

        hidden = mock.Mock()
        hidden.isVisible.return_value = False
        app = types.SimpleNamespace(config=support.FakeConfig(), logger=mock.Mock(), window=hidden)
        with mock.patch("src.gui.incoming_dialog.IncomingDialog", FakeDialog), \
                mock.patch("src.app.SystemToast.show") as toast, \
                mock.patch.object(QApplication, "activeWindow", return_value=None):
            for _ in range(5):
                Application._handle_device_approval_gui(app, _request())
        self.assertEqual(toast.call_count, 1, "soru açtırıp kapatan gönderici bildirim yağdıramaz")


class UninstallAndPipeTests(unittest.TestCase):
    def test_uninstall_also_removes_the_explorer_entries(self) -> None:
        """S5: "--kaldir" Gezgin'deki "TransferTCP ile Gönder" öğesini ve Gönder menüsü kısayolunu da siler."""
        import main

        with mock.patch("src.utils.tektik.handle", return_value=None) as handle, \
                mock.patch("src.utils.shell_menu.ShellMenu") as menu:
            main._tektik()
            cleanup = handle.call_args.kwargs.get("cleanup")
            self.assertIsNotNone(cleanup)
            cleanup()
        menu.return_value.disable.assert_called_once_with()

    def test_the_single_instance_pipe_is_per_user(self) -> None:
        name = instance_ipc.socket_name()
        self.assertTrue(name.startswith(instance_ipc.BASE_NAME + "."), name)
        if sys.platform == "win32":
            self.assertRegex(name, r"\.S-1-5-[0-9-]+\.\d+$", "kullanıcı SID'i + oturum")
        self.assertEqual(name, instance_ipc.socket_name(), "her başlatmada aynı ad")

    def test_a_pipe_owned_by_this_user_is_trusted(self) -> None:
        from PyQt6.QtNetwork import QLocalServer, QLocalSocket

        support.qt_app()
        name = f"TransferTCP.Test.{uuid.uuid4().hex[:8]}"
        server = QLocalServer()
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.assertTrue(server.listen(name))
        self.addCleanup(server.close)
        client = QLocalSocket()
        client.connectToServer(name)
        self.assertTrue(client.waitForConnected(1000))
        self.addCleanup(client.abort)
        self.assertTrue(instance_ipc.pipe_server_is_ours(int(client.socketDescriptor())))
        if sys.platform == "win32":
            self.assertEqual(instance_ipc.pid_user_sid(4), "", "başka kullanıcının (System) süreci okunamaz")
            self.assertFalse(instance_ipc.pipe_server_is_ours(0), "geçersiz kanal: güvenilmez")

    def test_nothing_is_sent_to_a_pipe_owned_by_someone_else(self) -> None:
        """Ad başka bir kullanıcı tarafından önceden alınmışsa Gezgin'den gelen yollar ona gönderilmez."""
        import main
        from PyQt6.QtNetwork import QLocalServer

        support.qt_app()
        name = f"TransferTCP.Test.{uuid.uuid4().hex[:8]}"
        server = QLocalServer()
        self.assertTrue(server.listen(name))
        self.addCleanup(server.close)
        received = []

        def take():
            conn = server.nextPendingConnection()
            conn.readyRead.connect(lambda: received.append(bytes(conn.readAll())))

        server.newConnection.connect(take)
        with mock.patch.object(instance_ipc, "pipe_server_is_ours", return_value=False):
            result = []
            thread = threading.Thread(target=lambda: result.append(main._try_raise_existing(
                name, instance_ipc.encode_send([r"C:\gizli\rapor.pdf"]))))
            thread.start()
            deadline = time.monotonic() + 5
            while thread.is_alive() and time.monotonic() < deadline:
                _pump(0.02)
            thread.join(1)
            _pump(0.2)
        self.assertEqual(result, [False])
        self.assertEqual(b"".join(received), b"", "hiçbir bayt gönderilmedi")

    def test_relative_send_paths_are_resolved_where_the_second_copy_started(self) -> None:
        import main
        from src.utils.shell_menu import send_paths

        base = os.path.abspath(fresh_dir("baslatma"))
        self.assertEqual(send_paths(["x.exe", "--send", "a.txt", "alt/b.txt"], base=base),
                         [os.path.join(base, "a.txt"), os.path.join(base, "alt", "b.txt")])
        absolute = os.path.abspath(os.path.join(fresh_dir("baska"), "c.txt"))
        self.assertEqual(send_paths(["x.exe", "--send", absolute], base=base), [absolute])
        with mock.patch.object(main, "_LAUNCH_CWD", base):
            kind, paths = instance_ipc.parse(main._instance_message(["x.exe", "--send", "rapor.pdf"]))
        self.assertEqual((kind, paths), ("send", [os.path.join(base, "rapor.pdf")]))


# --------------------------------------------------------------------------------------------- tek kopya iletisi
class InstanceMessageTests(_QtCase):
    def test_send_message_reaches_the_running_copy(self) -> None:
        import main
        from PyQt6.QtNetwork import QLocalServer

        name = f"TransferTCP.Test.{uuid.uuid4().hex[:8]}"
        server = QLocalServer()
        self.assertTrue(server.listen(name))
        self.addCleanup(server.close)
        fake = types.SimpleNamespace(open_send_picker=mock.Mock(), _show_window=mock.Mock())
        server.newConnection.connect(lambda: main.serve_instance_connection(server.nextPendingConnection(), fake))
        paths = [r"C:\Belgeler\rapor şğ.pdf", r"D:\Fotoğraflar"]

        def second_copy(args) -> list:
            """İkinci başlatma ayrı süreçtir: istemci kendi iş parçacığında, bu iş parçacığı olayları işler."""
            result: list = []
            thread = threading.Thread(target=lambda: result.append(
                main._try_raise_existing(name, main._instance_message(args))))
            thread.start()
            deadline = time.monotonic() + 10
            while thread.is_alive() and time.monotonic() < deadline:
                _pump(0.02)
            thread.join(1)
            _pump(0.2)
            return result

        self.assertEqual(second_copy(["x.exe", "--send", *paths]), [True])
        fake.open_send_picker.assert_called_once_with(paths)
        fake._show_window.assert_called()

        self.assertEqual(second_copy(["x.exe"]), [True])
        self.assertEqual(fake.open_send_picker.call_count, 1, "raise yalnızca pencereyi öne getirir")
        self.assertGreaterEqual(fake._show_window.call_count, 2)

    def test_nobody_listening(self) -> None:
        import main

        self.assertFalse(main._try_raise_existing(f"TransferTCP.Test.{uuid.uuid4().hex[:8]}", b"raise"))


class InstanceIpcParseTests(unittest.TestCase):
    def test_round_trip_and_garbage(self) -> None:
        paths = [r"C:\a b\ç.txt", "/home/x/y"]
        self.assertEqual(instance_ipc.parse(instance_ipc.encode_send(paths)), ("send", paths))
        for data in (b"", b"raise", b"send\n{bozuk", b"send\n[]", b"send\n{\"paths\": 5}",
                     b"send\n{\"paths\": [1, null, \"\"]}", b"x" * 10, b"send\n" + b" " * (instance_ipc.MAX_MESSAGE + 1)):
            with self.subTest(data=data[:20]):
                self.assertEqual(instance_ipc.parse(data), ("raise", None))
        self.assertEqual(instance_ipc.parse(b"send\n{\"paths\": [\"a\\u0000b\", \"ok\"]}"), ("send", ["ok"]))
        many = instance_ipc.encode_send([f"p{i}" for i in range(instance_ipc.MAX_PATHS + 50)])
        self.assertEqual(len(instance_ipc.parse(many)[1]), instance_ipc.MAX_PATHS)


class WaitLabelTests(unittest.TestCase):
    def test_awaiting_acceptance_comes_first(self) -> None:
        from src.utils import transfer_labels

        transfer = Transfer("t", "C:/a", "a", 1, "10.0.0.1", "X", TransferDirection.SEND)
        transfer.awaiting_acceptance = True
        self.assertEqual(transfer_labels.wait_state(transfer), transfer_labels.AWAITING)
        self.assertEqual(transfer_labels.wait_labels(transfer, "en")[1], "Waiting for the receiver…")
        transfer.status = TransferStatus.CONNECTING
        transfer.retry_attempt = 1
        transfer.awaiting_acceptance = False
        self.assertEqual(transfer_labels.wait_state(transfer), transfer_labels.RETRYING)
        transfer.awaiting_acceptance = True
        transfer.status = TransferStatus.TRANSFERRING
        self.assertEqual(transfer_labels.wait_state(transfer), transfer_labels.OTHER)


if __name__ == "__main__":
    unittest.main()
