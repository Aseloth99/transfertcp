"""Kabul kapısının güvenlik sınırları (bağımsız güvenlik incelemesinin bulduğu atlatmalar, her biri yeniden üretilir).

- B1  kabul edilen teklif kaydedilecek YOLU bağlar: "notes.txt" diye teklif edip `relative_path` ile "setup.exe" ya da
      "sub\\tool.exe" yazılamaz (hedef, sunucunun kaydettiği kuralla kabulden ÖNCE hesaplanır)
- B2  aktarım kimliği tek bir yol + boyuta bağlanır; biten kimlik yeniden kullanılamaz (aynı kimlikle 50 dosya geçmez)
- B4  karşıdan gelen cihaz adı kısa, düz metin: `<img src=...>` / 200 000 karakterlik ad kırpılır
- S1  teklifsiz onay sınırlı: klasörde yalnızca o klasör (bildirilen sayıda), tek dosyada sabit pencere + sayı sınırı
- S2  sabit sertifikası olmayan kayıt başka adresten gelen kanıtla sessizce ele geçirilemez; kanıtsız / sorulmadan
      kabul edilen bağlantı kaydın adını ve adresini değiştirmez
- S3  soru beklenirken vazgeçen gönderici "ret" diye hatırlanmaz
- S4  soru yağmuru ve yuva tüketimi: adres başına tek soru, en çok 3 açık soru, ret / zaman aşımı sonrası bekleme, adres
      başına bekleyen bağlantı sınırı, el sıkışmadan sonra ilk isteğe süre
- S6  gönderirken ilk kez kaydedilen alıcı "sormadan kabul" almaz
- Eski sürüm uyumu: `_yayin/tcp_gonder.py` ile aynı çağrı (TCPClient(tm) + create_transfer + send_file) eski ve yeni
  alıcıya soru çıkmadan gider
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (ilk import: sandbox)
from support import Loopback, RawPeer, wait_until, write_file  # noqa: E402

from src.core import admission, crypto  # noqa: E402
from src.core.admission import Admission, Peer, Request  # noqa: E402
from src.core.protocol import MessageType, Protocol  # noqa: E402
from src.models.transfer import TransferDirection, TransferStatus  # noqa: E402
from src.utils.filenames import clean_display_name, resolve_target, target_components  # noqa: E402
from test_sender_identity_offers import OtherDevice  # noqa: E402


def file_info(tid: str, name: str, size: int, rel: str | None = None, offer: str | None = None, **extra) -> dict:
    data = {"transfer_id": tid, "filename": name, "filesize": size}
    if rel is not None:
        data["relative_path"] = rel
    if offer:
        data["offer_id"] = offer
    data.update(extra)
    return data


def offer(offer_id: str, *items: tuple) -> dict:
    """items: (ad, boyut, dosya, klasör mü)"""
    rows = [{"name": n, "size": s, "files": f, "folder": d} for n, s, f, d in items]
    data = {"offer_id": offer_id, "items": rows, "total_files": sum(r["files"] for r in rows),
            "total_bytes": sum(r["size"] for r in rows)}
    assert Protocol.validate_offer(data) is None, data
    return data


class _AdmissionCase(unittest.TestCase):
    def setUp(self) -> None:
        # "Herkesten kabul" kapalı (önceki bir Loopback ortak ayarı açık bırakmış olabilir)
        patcher = mock.patch.object(crypto, "is_accept_from_anyone", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        crypto.clear_trusted_devices()
        self.addCleanup(crypto.clear_trusted_devices)
        self.asked: list = []

    def approver(self, approved: bool = True, always: bool = False):
        def ask(question):
            self.asked.append(question)
            question.answer(approved, always)
        return ask

    def accepted_offer(self, peer: Peer, data: dict) -> Admission:
        gate = Admission(ask=self.approver(True))
        self.assertTrue(gate.decide(peer, Request.offer(data)))
        gate.ask = None  # bundan sonra soru açılırsa "hayır" döner: izin dışı her şey reddedilmeli
        return gate


# --------------------------------------------------------------------------------------------- B1: yol bağlama
class OfferBindsTheSavedPathTests(_AdmissionCase):
    peer = Peer("Saldirgan", "10.0.0.9", "ab" * 32, "cd" * 32)

    def test_a_single_file_offer_cannot_be_saved_under_another_name(self) -> None:
        gate = self.accepted_offer(self.peer, offer("o2", ("notes.txt", 1000, 1, False)))
        for rel in ("setup.exe", "sub\\tool.exe", "sub/tool.exe", "..\\x\\evil.exe", "Startup\\a.bat",
                    "notes.txt/../setup.exe", "notes.txt\\x.exe"):
            decision = gate.decide(self.peer, Request.file(file_info("N", "notes.txt", 1000, rel, "o2")))
            self.assertFalse(decision, f"relative_path={rel!r} kabul edildi")
            self.assertEqual(decision.reason, admission.OUTSIDE_OFFER_TEXT)
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("N", "notes.txt", 1000, "notes.txt", "o2"))),
                        "dosya adının kendisi olan göreli yol (eski istemciler) geçer")

    def test_a_folder_offer_admits_only_paths_under_that_folder(self) -> None:
        gate = self.accepted_offer(self.peer, offer("o3", ("Tatil", 3000, 3, True)))
        for rel in ("Tatilx/a.jpg", "Diger/a.jpg", "a.jpg", "setup.exe"):
            self.assertFalse(gate.decide(self.peer, Request.file(file_info("t-" + rel, "a.jpg", 10, rel, "o3"))), rel)
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("t1", "a.jpg", 10, "Tatil/a.jpg", "o3"))))
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("t2", "b.jpg", 10, "Tatil\\alt\\b.jpg", "o3"))))

    def test_a_file_item_is_not_a_folder_and_a_folder_item_is_not_a_file(self) -> None:
        gate = self.accepted_offer(self.peer, offer("o4", ("rapor", 100, 1, False), ("Klasor", 100, 1, True)))
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("a", "x.exe", 10, "rapor/x.exe", "o4"))))
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("b", "Klasor", 100, None, "o4"))))

    def test_admission_target_is_exactly_where_the_server_saves(self) -> None:
        """Kabul kapısının karşılaştırdığı yol ile sunucunun yazdığı yol aynı kuralla hesaplanır."""
        base = os.path.abspath(support.fresh_dir("hedef"))
        cases = [(None, "notes.txt"), ("setup.exe", "notes.txt"), ("sub\\tool.exe", "n"), ("..\\x\\evil.exe", "n"),
                 ("Tatil/a.jpg", "a.jpg"), (None, "a/b\\c.txt"), ("./a//b/../c.txt", "c"), ("CON/aux.txt", "aux"),
                 ("Klasör. /dosya .txt", "x"), ("", "boş.txt"), (None, "..")]
        for rel, name in cases:
            saved = os.path.relpath(resolve_target(base, rel, name), base).replace("\\", "/")
            request = Request.file(file_info("t", name, 1, rel))
            self.assertEqual(request.target, saved, (rel, name))
            self.assertEqual(target_components(rel, name), saved.split("/"), (rel, name))

    def test_offer_names_are_shown_as_they_will_be_saved(self) -> None:
        request = Request.offer(offer("o5", ("a\\b.txt", 1, 1, False), ("Tatil.", 2, 1, True)))
        names = [item["name"] for item in request.items]
        self.assertEqual(names[1], "Tatil" if os.name == "nt" else "Tatil.")
        self.assertEqual(names[0], "b.txt", "ters eğik çizgili ad diske son parçasıyla yazılır; pencere de onu gösterir")

    def test_an_offerless_folder_file_shows_its_real_top_folder(self) -> None:
        request = Request.file(file_info("t", "x.exe", 5, "Gercek/x.exe", folder_name="Masum", folder_id="f1",
                                         folder_total=3))
        self.assertEqual(request.items[0]["name"], "Gercek")
        self.assertTrue(request.items[0]["folder"])

    def test_end_to_end_the_receiver_saves_only_the_offered_name(self) -> None:
        """İncelemedeki uçtan uca deneme: aynı teklif kimliğiyle dört farklı yol; yalnızca notes.txt yazılır."""
        loop = Loopback(accept_anyone=False)
        loop.start()
        self.addCleanup(loop.stop)
        questions = []

        def ask(question):
            questions.append(question)
            threading.Timer(0.05, question.answer, args=(True, False)).start()

        loop.server.on_device_approval = ask
        payload = b"MZevil!"
        peer = RawPeer(loop.server.port, name="Stranger", fingerprint="5a" * 32)
        peer.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)
        peer.send(Protocol.create_offer("OID", [{"name": "notes.txt", "size": len(payload), "files": 1,
                                                 "folder": False}], 1, len(payload)))
        msg_type, data = peer.recv()
        peer.close()
        self.assertEqual(msg_type, MessageType.OFFER_ACK)
        self.assertTrue(data["accepted"])
        results = {}
        for index, rel in enumerate(["setup.exe", "sub\\tool.exe", "third.exe", "notes.txt"]):
            peer = RawPeer(loop.server.port, name="Stranger", fingerprint="5a" * 32)
            peer.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)
            msg_type, _ = peer.file_info(f"T{index}", "notes.txt", len(payload), relative_path=rel,
                                         extra={"offer_id": "OID"})
            if msg_type == MessageType.FILE_INFO_ACK:
                peer.chunk(f"T{index}", 0, 1, payload)
                peer.complete(f"T{index}", support.sha256_hex(payload))
            peer.close()
            results[rel] = msg_type
        loop.settle()
        self.assertEqual(results["setup.exe"], MessageType.FILE_INFO_REJECT)
        self.assertEqual(results["sub\\tool.exe"], MessageType.FILE_INFO_REJECT)
        self.assertEqual(results["third.exe"], MessageType.FILE_INFO_REJECT)
        self.assertEqual(results["notes.txt"], MessageType.FILE_INFO_ACK)
        self.assertEqual(loop.list_downloads(), ["notes.txt"])
        self.assertEqual(len(questions), 1)


# --------------------------------------------------------------------------------------------- B2: aktarım kimliği
class TransferIdBindingTests(_AdmissionCase):
    peer = Peer("Saldirgan", "10.0.0.9", "aa" * 32, "cc" * 32)

    def test_one_transfer_id_cannot_carry_many_files(self) -> None:
        gate = self.accepted_offer(self.peer, offer("o1", ("Dir", 1000, 1, True)))
        admitted = sum(bool(gate.decide(self.peer, Request.file(file_info("T", f"f{i}.bin", 1000, f"Dir/f{i}.bin",
                                                                          "o1"))))
                       for i in range(50))
        self.assertEqual(admitted, 1, "bütçe 1 dosya / 1000 bayt")
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("T2", "g.bin", 1000, "Dir/g.bin", "o1"))))

    def test_a_retry_of_the_same_file_passes_but_a_changed_size_or_path_does_not(self) -> None:
        gate = self.accepted_offer(self.peer, offer("o2", ("Dir", 2000, 2, True)))
        first = file_info("T", "a.bin", 1000, "Dir/a.bin", "o2")
        self.assertTrue(gate.decide(self.peer, Request.file(first)))
        self.assertTrue(gate.decide(self.peer, Request.file(first)), "aynı dosyanın yeniden denemesi / devamı")
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("T", "a.bin", 1500, "Dir/a.bin", "o2"))))
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("T", "b.bin", 1000, "Dir/b.bin", "o2"))))
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("U", "b.bin", 1000, "Dir/b.bin", "o2"))))
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("V", "c.bin", 1, "Dir/c.bin", "o2"))),
                         "dosya sayısı doldu")

    def test_a_finished_transfer_id_is_never_reused(self) -> None:
        gate = self.accepted_offer(self.peer, offer("o3", ("Dir", 3000, 3, True)))
        first = file_info("T", "a.bin", 1000, "Dir/a.bin", "o3")
        self.assertTrue(gate.decide(self.peer, Request.file(first)))
        gate.finish(self.peer.identity, "o3", "T")
        self.assertFalse(gate.decide(self.peer, Request.file(first)))

    def test_another_identity_cannot_use_the_offer(self) -> None:
        gate = self.accepted_offer(self.peer, offer("o4", ("a.bin", 10, 1, False)))
        other = Peer("Saldirgan", "10.0.0.10", "aa" * 32, "dd" * 32)
        decision = gate.decide(other, Request.file(file_info("T", "a.bin", 10, None, "o4")))
        self.assertFalse(decision)
        self.assertEqual(decision.reason, admission.OUTSIDE_OFFER_TEXT)

    def test_end_to_end_a_completed_transfer_id_is_refused(self) -> None:
        loop = Loopback(accept_anyone=False)
        loop.start()
        self.addCleanup(loop.stop)
        loop.server.on_device_approval = lambda q: threading.Timer(0.05, q.answer, args=(True, False)).start()
        payload = b"ilk"

        def connect():
            raw = RawPeer(loop.server.port, name="Eski", fingerprint="6b" * 32)
            raw.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)
            return raw

        raw = connect()
        raw.send(Protocol.create_offer("OID", [{"name": "Dir", "size": 3 * len(payload), "files": 3,
                                                "folder": True}], 3, 3 * len(payload)))
        self.assertTrue(raw.recv()[1]["accepted"])
        raw.close()
        raw = connect()
        self.assertEqual(raw.file_info("SAME", "a.txt", len(payload), relative_path="Dir/a.txt",
                                       extra={"offer_id": "OID"})[0], MessageType.FILE_INFO_ACK)
        raw.chunk("SAME", 0, 1, payload)
        self.assertEqual(raw.complete("SAME", support.sha256_hex(payload))[0], MessageType.TRANSFER_COMPLETE_ACK)
        raw.close()
        loop.settle()
        raw = connect()
        msg_type, data = raw.file_info("SAME", "a.txt", len(payload), relative_path="Dir/a.txt",
                                       extra={"offer_id": "OID"})
        raw.close()
        self.assertEqual(msg_type, MessageType.FILE_INFO_REJECT)
        self.assertEqual(data["reason"], admission.OUTSIDE_OFFER_TEXT)


# --------------------------------------------------------------------------------------------- S1: teklifsiz izin
class OfferlessGrantTests(_AdmissionCase):
    peer = Peer("Eski", "10.0.0.7", "ee" * 32, None)

    def test_an_offerless_folder_approval_covers_only_that_folder_and_its_count(self) -> None:
        gate = Admission(ask=self.approver(True))
        meta = {"folder_id": "K_1", "folder_total": 3}
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("1", "1.bin", 5, "K/1.bin", **meta))))
        gate.ask = None
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("2", "2.bin", 5, "K/2.bin", **meta))))
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("x", "x.exe", 5, "Baska/x.exe", **meta))),
                         "aynı klasör kimliğiyle başka üst klasör")
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("y", "y.exe", 5))),
                         "klasör onayı tek dosyaları kapsamaz")
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("3", "3.bin", 5, "K/3.bin", **meta))))
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("4", "4.bin", 5, "K/4.bin", **meta))),
                         "bildirilen dosya sayısı doldu")
        self.assertEqual(len(self.asked), 1)

    def test_an_offerless_single_file_approval_is_a_fixed_window_with_a_count_cap(self) -> None:
        gate = Admission(ask=self.approver(True))
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("0", "0.bin", 5))))
        gate.ask = None
        allowed = sum(bool(gate.decide(self.peer, Request.file(file_info(str(i), f"{i}.bin", 5))))
                      for i in range(1, admission.LEGACY_GRANT_FILES + 5))
        self.assertEqual(allowed, admission.LEGACY_GRANT_FILES - 1)
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("k", "k.bin", 5, "K/k.bin", folder_id="K",
                                                                       folder_total=2))),
                         "tek dosya onayı klasör gönderimini kapsamaz")

    def test_the_single_file_window_does_not_cover_paths_into_folders(self) -> None:
        gate = Admission(ask=self.approver(True))
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("0", "cat.jpg", 1024))))
        gate.ask = None
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("1", "a.dll", 10, "Any/sub/a.dll"))),
                         "klasör kimliksiz klasör yolu da pencereye girmez")

    def test_the_window_does_not_renew_while_it_is_used(self) -> None:
        clock = [1000.0]
        with mock.patch.object(admission.time, "monotonic", lambda: clock[0]):
            gate = Admission(ask=self.approver(True))
            self.assertTrue(gate.decide(self.peer, Request.file(file_info("0", "0.bin", 5))))
            gate.ask = None
            for index in range(1, 4):
                clock[0] += admission.LEGACY_GRANT_WINDOW / 4
                self.assertTrue(gate.decide(self.peer, Request.file(file_info(str(index), f"{index}.bin", 5))))
            clock[0] += admission.LEGACY_GRANT_WINDOW / 4 + 1
            self.assertFalse(gate.decide(self.peer, Request.file(file_info("9", "9.bin", 5))),
                             "kullanıldıkça uzayan izin yok: süre ilk onaydan sayılır")

    def test_the_dialog_is_told_what_the_approval_lets_through(self) -> None:
        folder = admission.IncomingRequest(self.peer, admission.UNKNOWN, Request.file(
            file_info("1", "1.bin", 5, "K/1.bin", folder_id="K", folder_total=12)), None)
        self.assertEqual(folder.grant_note, ("folder", 11))
        single = admission.IncomingRequest(self.peer, admission.UNKNOWN, Request.file(file_info("1", "1.bin", 5)),
                                           None)
        self.assertEqual(single.grant_note, ("window", admission.LEGACY_GRANT_MORE_FILES,
                                             int(admission.LEGACY_GRANT_WINDOW), admission.LEGACY_GRANT_BYTES))
        offered = admission.IncomingRequest(self.peer, admission.UNKNOWN,
                                            Request.offer(offer("o", ("a", 1, 1, False))), None)
        self.assertIsNone(offered.grant_note)

    def test_turning_auto_accept_off_forgets_the_grants(self) -> None:
        gate = Admission(ask=self.approver(True))
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("0", "0.bin", 5))))
        gate.forget(self.peer.fingerprint)
        gate.ask = None
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("1", "1.bin", 5))))


# --------------------------------------------------------------------------------------------- S2: kimlik kayıtları
class UnpinnedRecordTests(_AdmissionCase):
    fp = "11" * 32

    def setUp(self) -> None:
        super().setUp()
        crypto.trust_device(self.fp, "HP", "192.168.1.50")  # eski sürümden: sertifika sabit değil, alan yok

    def record(self) -> dict:
        return crypto.find_trusted(self.fp)

    def test_a_certificate_from_another_address_is_asked_with_a_warning_and_not_pinned(self) -> None:
        gate = Admission(ask=self.approver(False))
        attacker = Peer("HP", "192.168.1.66", self.fp, "99" * 32)
        self.assertEqual(Admission.identify(attacker)[0], admission.MOVED)
        self.assertFalse(gate.decide(attacker, Request.file(file_info("X", "x.exe", 10 ** 9))))
        self.assertEqual(len(self.asked), 1)
        self.assertTrue(self.asked[0].warning)
        self.assertIsNone(self.record().get("cert_sha256"))
        self.assertEqual(self.record()["ip"], "192.168.1.50")
        real = Peer("HP", "192.168.1.50", self.fp, "77" * 32)
        self.assertEqual(Admission.identify(real)[0], admission.LEGACY, "gerçek cihaz hâlâ ilk kanıtını getirebilir")

    def test_accepting_a_moved_device_once_changes_nothing(self) -> None:
        """İkinci inceleme: tek seferlik onay sertifikayı sabitlemez, adı / adresi değiştirmez."""
        gate = Admission(ask=self.approver(True))
        moved = Peer("Evil-HP", "192.168.1.66", self.fp, "99" * 32)
        self.assertTrue(gate.decide(moved, Request.file(file_info("X", "x.bin", 5))))
        record = self.record()
        self.assertIsNone(record.get("cert_sha256"))
        self.assertEqual((record["device_name"], record["ip"]), ("HP", "192.168.1.50"))
        self.assertEqual(Admission.identify(Peer("HP", "192.168.1.50", self.fp, "bb" * 32))[0], admission.LEGACY,
                         "gerçek cihaz kendi adresinden yine kendi kimliğini kanıtlayabilir")

    def test_accepting_a_moved_device_with_always_pins_it_and_follows_the_address(self) -> None:
        gate = Admission(ask=self.approver(True, always=True))
        moved = Peer("HP", "192.168.1.66", self.fp, "99" * 32)
        self.assertTrue(gate.decide(moved, Request.file(file_info("X", "x.bin", 5))))
        self.assertEqual(self.record()["cert_sha256"], "99" * 32)
        self.assertEqual(self.record()["ip"], "192.168.1.66")
        self.assertTrue(self.record()["auto_accept"])

    def test_an_unpinned_record_is_not_trusted_by_address_alone(self) -> None:
        """İkinci inceleme: sertifikası sabit olmayan "sormadan kabul" kaydı, kayıtlı adresten gelse de bir kez sorulur."""
        gate = Admission(ask=None)
        real = Peer("HP", "192.168.1.50", self.fp, "77" * 32)
        self.assertFalse(gate.decide(real, Request.file(file_info("A", "a.bin", 5))), "soracak arayüz yok: ret")
        self.assertIsNone(self.record().get("cert_sha256"), "sessizce sabitlenmez")
        gate.ask = self.approver(True)
        self.assertTrue(gate.decide(real, Request.file(file_info("B", "b.bin", 5))))
        question = self.asked[-1]
        self.assertEqual((question.state, question.note), (admission.LEGACY, "first_proof"))
        self.assertTrue(question.offers_always)
        self.assertEqual(self.record()["cert_sha256"], "77" * 32, "onaylanınca ilk kanıt sabitlenir")
        self.assertFalse(self.record()["auto_accept"], "kutu işaretlenmediyse sormadan kabul kapanır")
        self.assertEqual(Admission.identify(real)[0], admission.VERIFIED)

    def test_an_unproven_connection_from_another_address_changes_nothing_even_when_accepted(self) -> None:
        gate = Admission(ask=self.approver(True, always=True))
        spoof = Peer("Ele Gecirildi", "192.168.1.66", self.fp, None)
        self.assertEqual(Admission.identify(spoof)[0], admission.MOVED)
        self.assertTrue(gate.decide(spoof, Request.file(file_info("A", "a.bin", 5))))
        self.assertFalse(self.asked[0].offers_always, "kanıtsız yeni adrese 'her zaman' sunulmaz")
        self.assertEqual((self.record()["device_name"], self.record()["ip"]), ("HP", "192.168.1.50"))
        self.assertIsNone(self.record().get("cert_sha256"))

    def test_an_unproven_legacy_connection_is_asked_every_time_and_changes_nothing(self) -> None:
        gate = Admission(ask=self.approver(True, always=True))
        legacy = Peer("Baska Ad", "192.168.1.50", self.fp, None)
        self.assertEqual(Admission.identify(legacy)[0], admission.LEGACY)
        self.assertTrue(gate.decide(legacy, Request.file(file_info("A", "a.bin", 5))))
        self.assertTrue(gate.decide(legacy, Request.offer(offer("o", ("b", 1, 1, False)))))
        self.assertEqual(len(self.asked), 2, "kanıtsız bağlantı her seferinde sorulur")
        self.assertFalse(self.asked[0].offers_always)
        self.assertEqual(self.asked[0].note, "no_proof")
        self.assertEqual(self.record()["device_name"], "HP")
        self.assertIsNone(self.record().get("cert_sha256"))

    def test_a_pinned_device_proving_itself_from_a_new_address_updates_only_the_address(self) -> None:
        crypto.trust_device("22" * 32, "Masaustu", "192.168.1.51", cert_sha256="33" * 32)
        gate = Admission(ask=None)
        moved = Peer("Yeni Ad", "192.168.1.70", "22" * 32, "33" * 32)
        self.assertTrue(gate.decide(moved, Request.file(file_info("A", "a.bin", 5))))
        record = crypto.find_trusted("22" * 32)
        self.assertEqual((record["device_name"], record["ip"]), ("Masaustu", "192.168.1.70"))

    def test_accept_from_anyone_does_not_rename_or_repin_existing_records(self) -> None:
        gate = Admission(ask=None)
        with mock.patch.object(crypto, "is_accept_from_anyone", return_value=True):
            self.assertTrue(gate.decide(Peer("Taklit", "192.168.1.66", self.fp, "99" * 32),
                                        Request.file(file_info("A", "a.bin", 5))))
        record = self.record()
        self.assertEqual((record["device_name"], record["ip"]), ("HP", "192.168.1.50"))
        self.assertIsNone(record.get("cert_sha256"))


# --------------------------------------------------------------------------------------------- S3 / S4: soru yağmuru
class QuestionFloodTests(_AdmissionCase):
    def test_a_sender_that_leaves_during_the_question_is_not_remembered_as_a_decline(self) -> None:
        gate = Admission(ask=lambda q: self.asked.append(q))
        peer = Peer("Eski", "10.0.0.7", "ee" * 32, None)
        states = iter([True, False])
        decision = gate.decide(peer, Request.file(file_info("A", "a.txt", 5)), alive=lambda: next(states, False))
        self.assertFalse(decision)
        self.assertTrue(self.asked[0].expired.is_set())
        gate.ask = self.approver(True)
        self.assertTrue(gate.decide(peer, Request.file(file_info("A", "a.txt", 5)), alive=lambda: True),
                        "yeniden deneme yeniden sorulur (ret hatırlanmadı, adres beklemeye alınmadı)")
        self.assertEqual(len(self.asked), 2)

    def test_a_sender_already_gone_is_not_asked(self) -> None:
        gate = Admission(ask=lambda q: self.asked.append(q))
        peer = Peer("Eski", "10.0.0.7", "ee" * 32, None)
        self.assertFalse(gate.decide(peer, Request.file(file_info("A", "a.txt", 5)), alive=lambda: False))
        self.assertEqual(self.asked, [])

    def test_a_timeout_is_remembered_for_the_rest_of_the_batch(self) -> None:
        gate = Admission(ask=lambda q: self.asked.append(q))
        peer = Peer("Eski", "10.0.0.7", "ee" * 32, None)
        meta = {"folder_id": "K", "folder_total": 5}
        decision = gate.decide(peer, Request.file(file_info("1", "1.bin", 5, "K/1.bin", **meta)), timeout=0.3)
        self.assertEqual(decision.reason, admission.TIMEOUT_TEXT)
        decision = gate.decide(peer, Request.file(file_info("2", "2.bin", 5, "K/2.bin", **meta)), timeout=0.3)
        self.assertFalse(decision)
        self.assertEqual(len(self.asked), 1, "klasörün paralel dosyaları art arda pencere açmaz")

    def test_after_a_decline_the_address_is_not_asked_again_for_a_while(self) -> None:
        gate = Admission(ask=self.approver(False))
        first = Peer("A", "10.0.0.7", "e1" * 32, None)
        self.assertFalse(gate.decide(first, Request.offer(offer("o1", ("a", 1, 1, False)))))
        other_identity_same_ip = Peer("B", "10.0.0.7", "e2" * 32, None)
        self.assertFalse(gate.decide(other_identity_same_ip, Request.offer(offer("o2", ("b", 1, 1, False)))))
        self.assertFalse(gate.decide(first, Request.offer(offer("o3", ("c", 1, 1, False)))))
        self.assertEqual(len(self.asked), 1, "yeni teklif kimlikleriyle soru yağmuru yok")
        gate.ask = self.approver(True)
        self.assertTrue(gate.decide(Peer("C", "10.0.0.8", "e3" * 32, None),
                                    Request.offer(offer("o4", ("d", 1, 1, False)))), "başka adres sorulur")

    def test_only_one_question_per_address_and_at_most_three_open(self) -> None:
        release = threading.Event()
        opened: list = []

        def ask(question):
            opened.append(question)
            threading.Thread(target=lambda: (release.wait(10), question.answer(False, False)), daemon=True).start()

        gate = Admission(ask=ask)
        results: dict = {}

        def run(key, peer, request):
            results[key] = gate.decide(peer, request, timeout=10)

        threads = []
        for index in range(4):  # dört farklı adres: dördüncüsü sorulmadan reddedilir
            peer = Peer(f"P{index}", f"10.0.1.{index}", f"{index:02d}" * 32, None)
            threads.append(threading.Thread(target=run, args=(index, peer, Request.offer(
                offer(f"o{index}", ("a", 1, 1, False))))))
        same_ip = Peer("Ayni", "10.0.1.0", "ff" * 32, None)  # 1. adresten ikinci istek: sırada bekler
        threads.append(threading.Thread(target=run, args=("same", same_ip, Request.offer(
            offer("o-same", ("b", 1, 1, False))))))
        for thread in threads[:3]:
            thread.start()
        self.assertTrue(wait_until(lambda: len(opened) == 3, 5))
        threads[3].start()
        threads[3].join(5)
        self.assertFalse(results[3], "açık soru sınırı dolu: sorulmadan reddedildi")
        threads[4].start()
        time.sleep(0.4)
        self.assertEqual(len(opened), 3, "aynı adresten ikinci pencere açılmaz")
        release.set()
        for thread in threads:
            thread.join(10)
        self.assertEqual(len(opened), 3, "ret sonrası aynı adresin sıradaki isteği sorulmaz")
        self.assertFalse(results["same"])

    def test_too_many_waiting_requests_from_one_address_are_refused_at_once(self) -> None:
        release = threading.Event()
        gate = Admission(ask=lambda q: threading.Thread(
            target=lambda: (release.wait(10), q.answer(True, False)), daemon=True).start())
        results = []
        threads = [threading.Thread(target=lambda i=i: results.append(gate.decide(
            Peer("P", "10.0.2.1", f"{i:02x}" * 32, None), Request.offer(offer(f"o{i}", ("a", 1, 1, False))),
            timeout=10))) for i in range(admission.MAX_WAITING_PER_IP + 3)]
        for thread in threads:
            thread.start()
        self.assertTrue(wait_until(lambda: len(results) >= 3, 5), "fazlası beklemeden reddedilmeli")
        self.assertTrue(all(not r for r in results))
        release.set()
        for thread in threads:
            thread.join(10)


class ServerSlotTests(unittest.TestCase):
    def test_an_idle_connection_after_the_handshake_is_closed_quickly(self) -> None:
        with Loopback(accept_anyone=False).start() as loop:
            loop.server.FIRST_REQUEST_TIMEOUT = 0.5
            peer = RawPeer(loop.server.port, name="Bos", fingerprint="7c" * 32)
            self.addCleanup(peer.close)
            peer.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)
            self.assertTrue(wait_until(lambda: loop.server._active_clients == 0, 5),
                            "istek göndermeyen bağlantı yuvayı tutmaya devam etti")

    def test_one_address_cannot_hold_every_slot_before_admission(self) -> None:
        with Loopback(accept_anyone=False).start() as loop:
            loop.server.MAX_PENDING_PER_IP = 2
            held = [socket.create_connection(("127.0.0.1", loop.server.port), timeout=5) for _ in range(2)]
            for sock in held:
                self.addCleanup(sock.close)
            self.assertTrue(wait_until(lambda: loop.server._active_clients == 2, 5))
            extra = socket.create_connection(("127.0.0.1", loop.server.port), timeout=5)
            self.addCleanup(extra.close)
            extra.settimeout(3)
            try:
                dropped = extra.recv(1) == b""
            except (ConnectionError, OSError):
                dropped = True
            self.assertTrue(dropped, "adres başına bekleyen bağlantı sınırı aşıldı")
            other = RawPeer(loop.server.port, source="127.0.0.3")
            self.addCleanup(other.close)
            self.assertEqual(other.handshake()[0], MessageType.HANDSHAKE_ACK, "başka adres etkilenmez")

    def test_admitted_transfers_do_not_count_against_the_address(self) -> None:
        with Loopback().start() as loop:  # herkesten kabul: hemen kabul kapısından geçer
            loop.server.MAX_PENDING_PER_IP = 1
            busy = RawPeer(loop.server.port, name="Gonderen", fingerprint="9e" * 32)
            self.addCleanup(busy.close)
            busy.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)
            self.assertEqual(busy.file_info("t1", "a.bin", 10)[0], MessageType.FILE_INFO_ACK)  # aktarım sürüyor
            self.assertTrue(wait_until(lambda: loop.server._pending_by_ip == {}, 5))
            self.assertEqual(loop.server._active_clients, 1)
            second = RawPeer(loop.server.port, name="Gonderen", fingerprint="9e" * 32)
            self.addCleanup(second.close)
            self.assertEqual(second.handshake()[0], MessageType.HANDSHAKE_ACK,
                             "kabul edilmiş aktarım adresin bekleyen sayısına girmez")


# --------------------------------------------------------------------------------------------- B4: adlar
class PeerNameTests(_AdmissionCase):
    def test_names_are_short_plain_text(self) -> None:
        self.assertEqual(clean_display_name('<img src="\\\\evil\\share\\x.png">HP'), 'img src="\\\\evil\\share\\x.png"HP')
        self.assertEqual(len(clean_display_name("x" * 200_000)), 64)
        self.assertEqual(clean_display_name("A\u202eB\u200fC\x00D\nE"), "ABCD E")
        self.assertEqual(clean_display_name(None, default="Unknown"), "Unknown")
        peer = Peer("<b>" + "x" * 200_000, "10.0.0.1", "aa" * 32)
        self.assertNotIn("<", peer.name)
        self.assertLessEqual(len(peer.name), 64)

    def test_the_server_cleans_the_announced_name_before_anything_sees_it(self) -> None:
        with Loopback(accept_anyone=False).start() as loop:
            questions = []
            loop.server.on_device_approval = lambda q: (questions.append(q), q.answer(False, False))
            peer = RawPeer(loop.server.port, name='<img src="x">' + "A" * 5000, fingerprint="8d" * 32)
            self.addCleanup(peer.close)
            peer.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)
            peer.file_info("t", "a.txt", 3)
            self.assertTrue(wait_until(lambda: questions, 5))
            self.assertNotIn("<", questions[0].device_name)
            self.assertLessEqual(len(questions[0].device_name), 64)

    def test_names_in_the_trust_file_are_cleaned_on_load(self) -> None:
        crypto.trust_device("44" * 32, "temp", "10.0.0.4")
        path = crypto._trust_path()
        import json
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        data["devices"][0]["device_name"] = "<img src=x>" + "Y" * 500
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        name = crypto.find_trusted("44" * 32)["device_name"]
        self.assertNotIn("<", name)
        self.assertLessEqual(len(name), 64)

    def test_discovery_names_are_cleaned_the_same_way(self) -> None:
        from src.core.discovery import NetworkDiscovery
        cleaned = NetworkDiscovery._clean_text(mock.Mock(MAX_TEXT_LENGTH=64), "<b>Ofis\u202e PC</b>" + "z" * 100)
        self.assertNotIn("<", cleaned)
        self.assertNotIn("\u202e", cleaned)
        self.assertLessEqual(len(cleaned), 64)


# --------------------------------------------------------------------------------------------- dialog varsayılanı
class QuestionDefaultsTests(_AdmissionCase):
    def test_permanent_trust_is_never_preselected(self) -> None:
        record = {"device_name": "HP", "fingerprint": "ab" * 32, "cert_sha256": "cd" * 32, "auto_accept": False}
        request = Request.offer(offer("o", ("a", 1, 1, False)))
        for state, rec in ((admission.UNKNOWN, None), (admission.MISMATCH, None), (admission.CERT_CHANGED, record),
                           (admission.VERIFIED, record), (admission.LEGACY, record), (admission.MOVED, record)):
            question = admission.IncomingRequest(Peer("HP", "10.0.0.9", "ab" * 32, "cd" * 32), state, request, rec)
            self.assertFalse(question.always_default, state)

    def test_text_from_a_trusted_device_follows_its_auto_accept_setting(self) -> None:
        crypto.trust_device("55" * 32, "HP", "10.0.0.5", cert_sha256="66" * 32, auto_accept=False)
        gate = Admission(ask=self.approver(False))
        peer = Peer("HP", "10.0.0.5", "55" * 32, "66" * 32)
        self.assertFalse(gate.decide(peer, Request.text("m1", 5)))
        self.assertEqual([q.kind for q in self.asked], [admission.KIND_TEXT])
        crypto.set_auto_accept("55" * 32, True)
        self.assertTrue(gate.decide(peer, Request.text("m2", 5)))
        self.assertEqual(len(self.asked), 1)


# --------------------------------------------------------------------------------------------- ikinci inceleme
class TrustOnlyWhatWasChosenTests(_AdmissionCase):
    """İkinci inceleme, madde 7: güven, kullanıcının seçtiğinden geniş olmaz."""

    def test_records_made_while_accepting_from_anyone_do_not_get_auto_accept(self) -> None:
        gate = Admission(ask=None)
        stranger = Peer("Stranger", "10.0.0.44", "4a" * 32, None)
        with mock.patch.object(crypto, "is_accept_from_anyone", return_value=True):
            self.assertTrue(gate.decide(stranger, Request.file(file_info("a", "a.txt", 1))))
        self.assertFalse(crypto.find_trusted("4a" * 32)["auto_accept"])
        gate = Admission(ask=None)
        self.assertFalse(gate.decide(stranger, Request.file(file_info("b", "b.exe", 10 ** 9))),
                         "ayar kapanınca bu cihaz sorulur")

    def test_always_is_never_offered_without_a_certificate(self) -> None:
        gate = Admission(ask=self.approver(True, always=True))
        unproven = Peer("NoCert", "10.0.0.45", "4b" * 32, None)
        self.assertTrue(gate.decide(unproven, Request.file(file_info("c", "c.txt", 1))))
        self.assertFalse(self.asked[0].offers_always)
        self.assertFalse(self.asked[0].always)
        record = crypto.find_trusted("4b" * 32)
        self.assertEqual((record.get("cert_sha256"), record["auto_accept"]), (None, False))
        gate = Admission(ask=None)
        self.assertFalse(gate.decide(Peer("Other", "10.0.0.45", "4b" * 32, None),
                                     Request.file(file_info("d", "d.exe", 10 ** 9))),
                         "aynı adresten aynı kimliği iddia eden kanıtsız bağlantı sorulur")
        self.assertFalse(gate.decide(Peer("Other", "10.0.0.45", "4b" * 32, "ee" * 32),
                                     Request.file(file_info("e", "e.exe", 10 ** 9))),
                         "o adresten herhangi bir sertifika getiren de sorulur")
        self.assertIsNone(crypto.find_trusted("4b" * 32).get("cert_sha256"), "sessizce sabitlenmedi")

    def test_a_changed_certificate_accepted_once_is_not_repinned(self) -> None:
        crypto.trust_device("4d" * 32, "HP", "10.0.0.46", cert_sha256="aa" * 32)
        gate = Admission(ask=self.approver(True))
        self.assertTrue(gate.decide(Peer("HP", "10.0.0.46", "4d" * 32, "bb" * 32), Request.file(file_info("f", "f", 1))))
        self.assertEqual(crypto.find_trusted("4d" * 32)["cert_sha256"], "aa" * 32)
        gate.ask = self.approver(True, always=True)
        self.assertTrue(gate.decide(Peer("HP", "10.0.0.46", "4d" * 32, "bb" * 32),
                                    Request.offer(offer("g", ("g", 1, 1, False)))))
        self.assertEqual(len(self.asked), 2)
        self.assertEqual(crypto.find_trusted("4d" * 32)["cert_sha256"], "bb" * 32, "kutu işaretliyse yeni kimlik")


class OfferlessWindowLimitsTests(_AdmissionCase):
    peer = Peer("Eski", "10.0.0.6", "e2" * 32, None)

    def approved_window(self) -> Admission:
        gate = Admission(ask=self.approver(True))
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("s0", "cat.jpg", 1024))))
        gate.ask = None
        return gate

    def test_at_most_five_more_files(self) -> None:
        gate = self.approved_window()
        allowed = sum(bool(gate.decide(self.peer, Request.file(file_info(f"s{i}", f"p{i}.jpg", 10))))
                      for i in range(1, 40))
        self.assertEqual(allowed, admission.LEGACY_GRANT_MORE_FILES)

    def test_at_most_two_gigabytes_more(self) -> None:
        gate = self.approved_window()
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("big", "film.mkv", 3 * 1024 ** 3))))
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("a", "a.mkv", 1024 ** 3))))
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("b", "b.mkv", 1024 ** 3))))
        self.assertFalse(gate.decide(self.peer, Request.file(file_info("c", "c.mkv", 1))), "2 GB doldu")

    def test_programs_never_pass_through_the_window(self) -> None:
        gate = self.approved_window()
        for name in ("setup.exe", "a.MSI", "run.bat", "x.cmd", "s.ps1", "saver.scr", "kisayol.lnk", "v.vbs", "j.js"):
            self.assertFalse(gate.decide(self.peer, Request.file(file_info("x-" + name, name, 10))), name)
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("ok", "photo.png", 10))))
        gate.ask = self.approver(True)
        self.assertTrue(gate.decide(self.peer, Request.file(file_info("own", "setup.exe", 10))),
                        "program kendi sorusuyla gelebilir")
        self.assertEqual(self.asked[-1].items[0]["name"], "setup.exe")


class IdentityScopedFinishTests(_AdmissionCase):
    def test_another_connection_cannot_finish_my_transfer_id(self) -> None:
        gate = Admission(ask=self.approver(True))
        mine = Peer("a", "10.0.0.1", "a1" * 32, None)
        self.assertTrue(gate.decide(mine, Request.file(file_info("W0", "a", 5, "Fo/a", folder_id="X", folder_total=5))))
        gate.ask = None
        self.assertTrue(gate.decide(mine, Request.file(file_info("W1", "b", 5, "Fo/b", folder_id="X"))))
        other = Peer("b", "10.0.0.2", "b2" * 32, None)
        gate.finish(other.identity, None, "W1")
        self.assertTrue(gate.decide(mine, Request.file(file_info("W1", "b", 5, "Fo/b", folder_id="X"))),
                        "başkasının bitirdiği aynı kimlik benim devamımı engellemez")
        gate.finish(mine.identity, None, "W1")
        self.assertFalse(gate.decide(mine, Request.file(file_info("W1", "b", 5, "Fo/b", folder_id="X"))))


class ExactNameMatchTests(_AdmissionCase):
    """Teklifte gösterilen ad ile kaydedilen ad birebir aynı olmalı (casefold eşleşmesi yok)."""

    def test_lookalike_and_case_variants_do_not_match_the_offer(self) -> None:
        peer = Peer("x", "10.0.0.9", "ab" * 32, "cc" * 32)
        for shown, sent in (("STRASSE.txt", "straße.txt"), ("a.lnK".replace("K", "\u212a"), "a.lnk"),
                            ("file.\u017fcr", "file.scr"), ("\ufb01le.exe", "file.exe"), ("NOTES.TXT", "notes.txt")):
            gate = self.accepted_offer(peer, offer(f"o-{sent}", (shown, 10, 1, False)))
            self.assertFalse(gate.decide(peer, Request.file(file_info("N", sent, 10, None, f"o-{sent}"))),
                             f"gösterilen {shown!r}, gönderilen {sent!r}")

    def test_normalization_only_differences_still_match(self) -> None:
        import unicodedata
        peer = Peer("x", "10.0.0.9", "ab" * 32, "cc" * 32)
        gate = self.accepted_offer(peer, offer("o-nfd", (unicodedata.normalize("NFD", "é.txt"), 10, 1, False)))
        self.assertTrue(gate.decide(peer, Request.file(file_info("N", unicodedata.normalize("NFC", "é.txt"), 10,
                                                                 None, "o-nfd"))))


class AbandonCooldownTests(_AdmissionCase):
    def test_opening_and_dropping_questions_soon_stops_opening_them(self) -> None:
        clock = [5000.0]
        with mock.patch.object(admission.time, "monotonic", lambda: clock[0]):
            gate = Admission(ask=lambda q: self.asked.append(q))
            peer = Peer("spam", "10.0.0.5", "55" * 32, "66" * 32)
            for index in range(10):
                states = iter([True, False])
                decision = gate.decide(peer, Request.offer(offer(f"sp{index}", ("a.txt", 1, 1, False))),
                                       alive=lambda: next(states, False))
                self.assertFalse(decision)
                clock[0] += 0.3
            self.assertEqual(len(self.asked), admission.ABANDON_LIMIT)
            self.assertEqual(gate._declined, {}, "vazgeçme ret olarak hatırlanmaz")
            clock[0] += admission.ABANDON_COOLDOWN + 1
            gate.ask = self.approver(True)
            self.assertTrue(gate.decide(peer, Request.offer(offer("later", ("a.txt", 1, 1, False))),
                                        alive=lambda: True), "bekleme bitince yine sorulur")

    def test_end_to_end_one_host_dropping_cannot_flood_dialogs(self) -> None:
        loop = Loopback(accept_anyone=False)
        loop.start()
        self.addCleanup(loop.stop)
        held = []
        loop.server.on_device_approval = held.append
        for index in range(8):
            peer = RawPeer(loop.server.port, name="Spam", fingerprint="6b" * 32)
            peer.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)
            peer.send(Protocol.create_offer(f"C{index}", [{"name": "a.txt", "size": 1, "files": 1, "folder": False}],
                                            1, 1))
            wait_until(lambda: len(held) > index or not loop.server._active_clients, 1.0)
            peer.close()
            wait_until(lambda: all(q.event.is_set() for q in held), 3.0)
        self.assertLessEqual(len(held), admission.ABANDON_LIMIT)


class KnownDeviceQuestionTests(_AdmissionCase):
    def test_strangers_holding_every_question_do_not_block_a_trusted_device(self) -> None:
        gate = Admission(ask=lambda q: None)
        hold = [threading.Thread(target=lambda i=i: gate.decide(
            Peer("h", f"10.0.1.{i}", f"7{i}" * 32, None), Request.file(file_info("h", "h", 1)), alive=lambda: True,
            timeout=2)) for i in range(admission.MAX_OPEN_QUESTIONS)]
        for thread in hold:
            thread.start()
        self.assertTrue(wait_until(lambda: gate._open_questions == admission.MAX_OPEN_QUESTIONS, 3))
        stranger = gate.decide(Peer("new", "10.0.2.2", "99" * 32, "98" * 32),
                               Request.offer(offer("L", ("a.txt", 1, 1, False))), alive=lambda: True, timeout=0.5)
        self.assertFalse(stranger)
        crypto.trust_device("97" * 32, "Friend", "10.0.2.3", cert_sha256="96" * 32, auto_accept=False)
        gate.ask = self.approver(True)
        friend = gate.decide(Peer("Friend", "10.0.2.3", "97" * 32, "96" * 32), Request.file(file_info("k", "k", 1)),
                             alive=lambda: True)
        self.assertTrue(friend, "her seferinde sorulan güvenilen cihazın kendi soru yeri var")
        for thread in hold:
            thread.join(5)


class SlotLimitTests(unittest.TestCase):
    def idle(self, loop, source):
        sock = socket.socket()
        sock.bind((source, 0))
        sock.settimeout(5)
        sock.connect(("127.0.0.1", loop.server.port))
        self.addCleanup(sock.close)
        return sock

    @staticmethod
    def dropped(sock) -> bool:
        sock.settimeout(3)
        try:
            return sock.recv(1) == b""
        except (ConnectionError, OSError):
            return True

    def test_a_silent_connection_is_closed_after_the_handshake_wait(self) -> None:
        with Loopback(accept_anyone=False).start() as loop:
            loop.server.HANDSHAKE_WAIT = 0.5
            sock = self.idle(loop, "127.0.0.1")
            self.assertTrue(self.dropped(sock))
            self.assertTrue(wait_until(lambda: loop.server._active_clients == 0, 5))

    def test_a_stranger_address_holds_at_most_four_and_strangers_together_a_bounded_share(self) -> None:
        with Loopback(accept_anyone=False).start() as loop:
            loop.server.STRANGER_SLOTS = 6
            held = [self.idle(loop, "127.0.0.2") for _ in range(4)]
            self.assertTrue(wait_until(lambda: loop.server._active_clients == 4, 5))
            self.assertTrue(self.dropped(self.idle(loop, "127.0.0.2")), "5. bağlantı")
            held += [self.idle(loop, "127.0.0.3") for _ in range(2)]
            self.assertTrue(wait_until(lambda: loop.server._active_clients == 6, 5))
            self.assertTrue(self.dropped(self.idle(loop, "127.0.0.4")), "yabancı yuvaları doldu")
            # Az önce kabul kapısından geçmiş bir adres yabancı yuvalarına takılmaz
            loop.server._recent_ips["127.0.0.5"] = time.monotonic() + 60
            friend = RawPeer(loop.server.port, source="127.0.0.5")
            self.addCleanup(friend.close)
            self.assertEqual(friend.handshake()[0], MessageType.HANDSHAKE_ACK)

    def test_three_addresses_with_many_idle_connections_do_not_block_a_trusted_sender(self) -> None:
        """İkinci incelemenin `slots.py` denemesi: 3 adres x 12 boş bağlantı."""
        with Loopback().start() as loop:
            for source in ("127.0.0.2", "127.0.0.3", "127.0.0.4"):
                for _ in range(12):
                    try:
                        self.idle(loop, source)
                    except OSError:
                        pass
            time.sleep(0.3)
            legit = RawPeer(loop.server.port, name="Friend", fingerprint="77" * 32, source="127.0.0.9")
            self.addCleanup(legit.close)
            self.assertEqual(legit.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)[0],
                             MessageType.HANDSHAKE_ACK)
            self.assertEqual(legit.file_info("L1", "ok.txt", 3)[0], MessageType.FILE_INFO_ACK)

    def test_a_recently_admitted_sender_may_open_parallel_connections(self) -> None:
        with Loopback().start() as loop:
            first = RawPeer(loop.server.port, name="Friend", fingerprint="78" * 32, source="127.0.0.6")
            self.addCleanup(first.close)
            first.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)
            self.assertEqual(first.file_info("p0", "a.bin", 3)[0], MessageType.FILE_INFO_ACK)
            more = [self.idle(loop, "127.0.0.6") for _ in range(8)]
            self.assertTrue(wait_until(lambda: loop.server._active_clients == 9, 5),
                            "kabul edilmiş gönderici 4'ten fazla paralel bağlantı açabilir")
            self.assertEqual(len(more), 8)


class OutboundPinningTests(unittest.TestCase):
    """İkinci inceleme, madde 2 (`hijack.py`): gönderirken alıcının İDDİA ettiği kimlik güven kaydını ele geçiremez."""

    def setUp(self) -> None:
        crypto.clear_trusted_devices()
        self.addCleanup(crypto.clear_trusted_devices)
        self.loop = Loopback()
        self.loop.config.config["advanced"]["encryption_enabled"] = True
        self.addCleanup(self.loop.stop)
        self.loop.start()
        self.sender = OtherDevice()
        self.sender.activate(self)
        self.receiver_fp = crypto.get_local_fingerprint()
        self.receiver_cert = crypto.cert_sha256_from_pem(crypto.local_cert_pem())

    def send(self):
        path = write_file(os.path.join(self.loop.source_dir, "hello.txt"), b"merhaba")
        transfer = self.loop.send_mgr.create_transfer(path, "127.0.0.2", "HP", TransferDirection.SEND,
                                                      device_port=self.loop.server.port)
        self.loop.send_mgr.queue_transfer(transfer)
        self.loop.client.send_file(transfer)
        self.assertTrue(self.loop.wait_send(transfer))
        return transfer

    def test_a_receiver_claiming_a_record_from_another_address_does_not_pin_it(self) -> None:
        crypto.trust_device(self.receiver_fp, "HP", "192.168.1.50")
        self.assertEqual(self.send().status, TransferStatus.COMPLETED)
        record = crypto.find_trusted(self.receiver_fp)
        self.assertIsNone(record.get("cert_sha256"), "başka adresten cevap veren sertifikası sabitlenmez")
        self.assertEqual((record["device_name"], record["ip"]), ("HP", "192.168.1.50"))
        state, _ = Admission.identify(Peer("HP", "127.0.0.1", self.receiver_fp, self.receiver_cert))
        self.assertEqual(state, admission.MOVED, "taklitçi geri gönderirse uyarıyla sorulur")

    def test_a_receiver_answering_from_the_recorded_address_gets_pinned(self) -> None:
        crypto.trust_device(self.receiver_fp, "HP", "127.0.0.2")
        self.assertEqual(self.send().status, TransferStatus.COMPLETED)
        record = crypto.find_trusted(self.receiver_fp)
        self.assertEqual(record["cert_sha256"], self.receiver_cert)
        self.assertFalse(record["auto_accept"], "gönderirken ilk kanıt 'sormadan kabul' vermez (alıcı tarafıyla aynı)")

    def test_an_impostor_at_the_recorded_address_cannot_push_files_after_we_send_to_it(self) -> None:
        """Üçüncü inceleme (`hijack_same.py`, REC_IP = kayıtlı adres): eski sürümden kalan kayıt (sertifika yok,
        "sormadan kabul" alanı yok = açık). Kullanıcı o adresteki cihaza gönderir; cevap veren taklitçiyse sertifikası
        sabitlenir ama SORMADAN KABUL KAPANIR: geri gönderdiği program bir kez, "her zaman" kutusuyla sorulur."""
        import json

        crypto.trust_device(self.receiver_fp, "HP", "127.0.0.2")
        path = crypto._trust_path()
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        for device in data["devices"]:
            device.pop("auto_accept", None)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        self.assertTrue(crypto.auto_accepts(crypto.find_trusted(self.receiver_fp)), "eski kayıt: alan yok = açık")
        self.assertEqual(self.send().status, TransferStatus.COMPLETED)
        asked = []
        gate = Admission(ask=lambda q: (asked.append(q), q.answer(False, False)))
        impostor = Peer("HP", "127.0.0.2", self.receiver_fp, self.receiver_cert)
        with mock.patch.object(crypto, "is_accept_from_anyone", return_value=False):
            self.assertFalse(gate.decide(impostor, Request.file({"transfer_id": "p", "filename": "payload.exe",
                                                                 "filesize": 2000})))
        self.assertEqual([(q.state, q.offers_always) for q in asked], [(admission.VERIFIED, True)])

    def test_approving_a_changed_certificate_while_sending_turns_accept_without_asking_off(self) -> None:
        """Gönderirken "sertifika değişti, yine de gönder" onayı yalnızca göndermeye onaydır."""
        crypto.trust_device(self.receiver_fp, "HP", "127.0.0.2", cert_sha256="ab" * 32, auto_accept=True)
        self.loop.client.on_certificate_changed = lambda request: request.answer(True)
        self.assertEqual(self.send().status, TransferStatus.COMPLETED)
        record = crypto.find_trusted(self.receiver_fp)
        self.assertEqual((record["cert_sha256"], record["auto_accept"]), (self.receiver_cert, False))

    def test_pinning_from_the_command_line_does_not_turn_on_accept_without_asking(self) -> None:
        crypto.trust_device("5e" * 32, "Laptop", "10.0.0.5")  # eski kayıt: sormadan kabul açık sayılır
        self.assertEqual(crypto.confirm_trusted_peer("5e" * 32, "5f" * 32, "10.0.0.5", allow_pin=True), "pinned")
        record = crypto.find_trusted("5e" * 32)
        self.assertEqual((record["cert_sha256"], record["auto_accept"]), ("5f" * 32, False))
        self.assertEqual(crypto.confirm_trusted_peer("5e" * 32, "5f" * 32, "10.0.0.5", allow_pin=True), "verified")


class CertificateQuestionTests(unittest.TestCase):
    """Üçüncü inceleme (`certwait.py`): gönderici değişen sertifikayı kullanıcıya sorarken alıcının bağlantısını tutmaz
    (alıcı ilk isteği birkaç sn bekler); kapatır, sorar, onaylanınca yeniden bağlanır."""

    def setUp(self) -> None:
        crypto.clear_trusted_devices()
        self.addCleanup(crypto.clear_trusted_devices)
        self.loop = Loopback(accept_anyone=True)
        self.loop.config.config["advanced"]["encryption_enabled"] = True
        self.addCleanup(self.loop.stop)
        self.loop.start()
        self.loop.server.FIRST_REQUEST_TIMEOUT = 1.0  # kullanıcı bundan uzun düşünür
        self.fp = crypto.get_local_fingerprint()
        crypto.trust_device(self.fp, "HP", "127.0.0.1", cert_sha256="ab" * 32, auto_accept=True)
        self.asked = []
        self.loop.client.on_certificate_changed = lambda request: (
            self.asked.append(request), threading.Timer(2.5, request.answer, args=(True,)).start())

    def test_send_text_survives_a_slow_answer(self) -> None:
        message_id = self.loop.client.send_text("127.0.0.1", self.loop.server.port, "HP", "merhaba")
        self.assertTrue(message_id)
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(crypto.find_trusted(self.fp)["auto_accept"], False)

    def test_a_batch_survives_a_slow_answer(self) -> None:
        path = write_file(os.path.join(self.loop.source_dir, "a.bin"), b"veri" * 100)
        transfer = self.loop.send_mgr.create_transfer(path, "127.0.0.1", "HP", TransferDirection.SEND,
                                                      device_port=self.loop.server.port)
        self.loop.send_mgr.queue_transfer(transfer)
        self.loop.client.send_batch([transfer])
        self.assertTrue(self.loop.wait_send(transfer, 30))
        self.assertEqual(transfer.status, TransferStatus.COMPLETED, transfer.error_message)
        self.assertEqual(len(self.asked), 1, "tek soru")

    def test_a_declined_change_still_cancels_without_sending(self) -> None:
        self.loop.client.on_certificate_changed = lambda request: request.answer(False)
        with self.assertRaises(Exception):
            self.loop.client.send_text("127.0.0.1", self.loop.server.port, "HP", "merhaba")
        self.assertEqual(crypto.find_trusted(self.fp)["cert_sha256"], "ab" * 32)


class SlowAnswerTests(unittest.TestCase):
    """Üçüncü inceleme (`flows.py`): kabul edilen teklif adresi "yakında kabul edilmiş" yapar; teklifsiz (eski sürüm)
    göndericinin paralel bağlantıları, kullanıcı yavaş yanıtlasa da soruyu bekleyebilir."""

    def test_an_accepted_offer_lets_the_parallel_burst_in(self) -> None:
        with Loopback(accept_anyone=False).start() as loop:
            loop.server.on_device_approval = lambda q: q.answer(True, False)
            peer = RawPeer(loop.server.port, name="Yeni", fingerprint="8a" * 32, source="127.0.0.8")
            self.addCleanup(peer.close)
            peer.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)
            peer.send(Protocol.create_offer("B", [{"name": "Dir", "size": 10, "files": 10, "folder": True}], 10, 10))
            self.assertTrue(peer.recv()[1]["accepted"])
            self.assertIn("127.0.0.8", loop.server._recent_ips)
            held = []
            for _ in range(10):
                sock = socket.socket()
                sock.bind(("127.0.0.8", 0))
                sock.connect(("127.0.0.1", loop.server.port))
                self.addCleanup(sock.close)
                held.append(sock)
            self.assertTrue(wait_until(lambda: loop.server._active_clients == 10, 5),
                            "kabul edilen teklifin 10 paralel dosyası yabancı sınırına (4) takılmaz")

    def test_offerless_parallel_requests_wait_for_a_slow_answer(self) -> None:
        with Loopback(accept_anyone=False).start() as loop:
            held = []
            loop.server.on_device_approval = held.append
            peers = []
            for index in range(10):
                peer = RawPeer(loop.server.port, name="Eski", fingerprint="8b" * 32, source="127.0.0.7")
                self.addCleanup(peer.close)
                peer.handshake()
                peer.send(Protocol.create_file_info(f"f{index}", f"f{index}.bin", 3, "", relative_path=f"Dir/f{index}.bin",
                                                    folder_name="Dir", folder_total=10, folder_id="F"))
                self.assertTrue(wait_until(
                    lambda: loop.server.admission._waiting.get("127.0.0.7", 0) == index + 1, 5), index)
                peers.append(peer)
            self.assertEqual(len(held), 1, "tek soru")
            self.assertNotIn("127.0.0.7", loop.server._pending_by_ip, "soruyu bekleyenler el sıkışma yuvası tutmaz")
            self.assertEqual(loop.server._active_clients, 0)
            stranger = RawPeer(loop.server.port, name="Baska", fingerprint="8c" * 32, source="127.0.0.9")
            self.addCleanup(stranger.close)
            self.assertEqual(stranger.handshake()[0], MessageType.HANDSHAKE_ACK)
            held[0].answer(True, False)
            answers = [peer.recv()[0] for peer in peers]
            self.assertEqual(answers, [MessageType.FILE_INFO_ACK] * 10)


class StrangerPoolTests(unittest.TestCase):
    """Üçüncü inceleme (`slots4.py`): boşta bekleyen yabancı bağlantılar havuzu doldurunca yeni gelen için en çok yuva
    tutan adresin en eski bağlantısı çıkarılır; havuz kalabalıkken el sıkışma süresi kısalır; güvenilen kaydın sabit
    sertifikasını kanıtlayan bağlantı havuzdan çıkar."""

    def idle(self, port, source):
        sock = socket.socket()
        sock.bind((source, 0))
        sock.settimeout(10)
        sock.connect(("127.0.0.1", port))
        self.addCleanup(sock.close)
        return sock

    def test_a_full_pool_makes_room_for_a_device_that_has_not_sent_lately(self) -> None:
        with Loopback(accept_anyone=False).start() as loop:
            crypto.trust_device("77" * 32, "Friend", "127.0.0.9")
            for source in ("127.0.0.20", "127.0.0.21", "127.0.0.22", "127.0.0.23"):
                for _ in range(4):
                    self.idle(loop.server.port, source)
            self.assertTrue(wait_until(lambda: len(loop.server._stranger_conns) == loop.server.STRANGER_SLOTS, 5))
            friend = RawPeer(loop.server.port, name="Friend", fingerprint="77" * 32, source="127.0.0.9")
            self.addCleanup(friend.close)
            self.assertEqual(friend.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)[0],
                             MessageType.HANDSHAKE_ACK)
            self.assertLessEqual(len(loop.server._stranger_conns), loop.server.STRANGER_SLOTS)

    def test_an_equal_address_cannot_evict_a_fresh_connection(self) -> None:
        from src.core.server import _Slot, TCPServer

        server = TCPServer.__new__(TCPServer)
        server._stranger_conns = {}
        fresh = _Slot(("10.0.0.1", 1), None, 10.0)
        server._stranger_conns[fresh.address] = fresh
        now = time.monotonic()
        self.assertIsNone(server._pick_victim(1, now), "el sıkışması süren tek bağlantı çıkarılmaz")
        self.assertIs(server._pick_victim(1, now + 2.0), fresh, "1 sn'den uzun boşta bekleyen çıkarılabilir")
        heavy = [_Slot(("10.0.0.2", port), None, 10.0) for port in range(4)]
        for slot in heavy:
            server._stranger_conns[slot.address] = slot
        self.assertEqual(server._pick_victim(1, now).ip, "10.0.0.2", "önce en çok yuva tutan adres")

    def test_a_crowded_pool_shortens_the_handshake_wait(self) -> None:
        with Loopback(accept_anyone=False).start() as loop:
            loop.server.STRANGER_SLOTS = 4
            loop.server.HANDSHAKE_WAIT = 30.0
            loop.server.CONTENDED_HANDSHAKE_WAIT = 0.5
            early = [self.idle(loop.server.port, "127.0.0.30"), self.idle(loop.server.port, "127.0.0.31")]
            self.assertTrue(wait_until(lambda: len(loop.server._stranger_conns) == 2, 5))
            late = self.idle(loop.server.port, "127.0.0.32")
            late.settimeout(5)
            started = time.monotonic()
            try:
                self.assertEqual(late.recv(1), b"")
            except OSError:
                pass
            self.assertLess(time.monotonic() - started, 3.0, "kalabalıkta el sıkışma süresi kısa")
            self.assertEqual(len(loop.server._stranger_conns), 2, "erken gelenler hâlâ bekliyor")
            self.assertEqual(len(early), 2)

    def test_a_proven_trusted_device_leaves_the_pool(self) -> None:
        crypto.clear_trusted_devices()
        self.addCleanup(crypto.clear_trusted_devices)
        with Loopback(accept_anyone=False).start() as loop:
            loop.config.config["advanced"]["encryption_enabled"] = True
            sender = OtherDevice()
            sender.activate(self)
            crypto.trust_device(sender.fp, "Ev", "127.0.0.1", cert_sha256=sender.cert, auto_accept=False)
            seen = []
            real = loop.server._serve_request

            def observe(sock, address, peer, features):
                with loop.server._clients_lock:
                    seen.append((address in loop.server._stranger_conns, address[0] in loop.server._recent_ips))
                return real(sock, address, peer, features)

            loop.server._serve_request = observe
            path = write_file(os.path.join(loop.source_dir, "a.bin"), b"veri")
            transfer = loop.send(path)
            self.assertTrue(loop.wait_send(transfer))
            self.assertEqual(transfer.status, TransferStatus.FAILED, "soracak arayüz yok: ret")
            self.assertTrue(seen)
            self.assertEqual(seen[0], (False, True), "kanıtlayan güvenilen cihaz yabancı havuzunda kalmaz")




# --------------------------------------------------------------------------------------------- S6 ve eski sürüm uyumu
class SenderSideRecordTests(unittest.TestCase):
    def test_a_receiver_first_recorded_by_sending_does_not_get_auto_accept(self) -> None:
        crypto.clear_trusted_devices()
        self.addCleanup(crypto.clear_trusted_devices)
        with Loopback().start() as loop:
            path = write_file(os.path.join(loop.source_dir, "a.bin"), b"veri")
            transfer = loop.send(path)
            self.assertTrue(loop.wait_send(transfer))
            self.assertEqual(transfer.status, TransferStatus.COMPLETED)
        record = crypto.find_trusted(crypto.get_local_fingerprint())
        self.assertIsNotNone(record, "gönderici alıcıyı kaydeder")
        self.assertFalse(crypto.auto_accepts(record), "gönderirken kaydedilen cihaz sormadan kabul ALMAZ")


class TcpGonderCompatibilityTests(unittest.TestCase):
    """`_yayin/tcp_gonder.py` ile birebir aynı çağrı: TCPClient(tm), create_transfer(relative_path=klasör/ad),
    register_transfer, send_file. Eski alıcıya da yeni alıcıya da soru çıkmadan gider."""

    def setUp(self) -> None:
        crypto.clear_trusted_devices()
        self.addCleanup(crypto.clear_trusted_devices)

    def send_like_tcp_gonder(self, port: int, source_dir: str, ip: str = "127.0.0.1"):
        from src.core.client import TCPClient
        from src.core.transfer import TransferManager
        dosya = write_file(os.path.join(source_dir, "TransferTCP.exe"), support.make_bytes(300_000, 9))
        tm = TransferManager()
        client = TCPClient(tm)
        client._retry_delays = ()
        transfer = tm.create_transfer(dosya, ip, "HP", TransferDirection.SEND,
                                      relative_path=f"programs/{os.path.basename(dosya)}", device_port=port)
        self.assertIsNotNone(transfer)
        tm.register_transfer(transfer)
        self.assertTrue(client.send_file(transfer))
        self.assertTrue(wait_until(lambda: transfer.status in (TransferStatus.COMPLETED, TransferStatus.FAILED,
                                                               TransferStatus.CANCELLED), 40))
        return transfer

    def test_to_an_older_receiver_without_offers(self) -> None:
        loop = Loopback()  # eski alıcı: teklifi bilmez, güvenilen göndericiyi sormadan kabul eder
        self.addCleanup(loop.stop)
        loop.start()
        questions = []
        loop.server.on_device_approval = questions.append
        old = tuple(f for f in Protocol.LOCAL_FEATURES if f != Protocol.FEATURE_OFFER)
        with mock.patch.object(Protocol, "LOCAL_FEATURES", old):
            transfer = self.send_like_tcp_gonder(loop.server.port, loop.source_dir)
        self.assertEqual(transfer.status, TransferStatus.COMPLETED, transfer.error_message)
        self.assertEqual(questions, [])
        self.assertIn("programs/TransferTCP.exe", loop.list_downloads())

    def test_to_a_new_receiver_that_trusts_this_pc_from_an_older_version(self) -> None:
        loop = Loopback(accept_anyone=False)
        loop.config.config["advanced"]["encryption_enabled"] = True
        self.addCleanup(loop.stop)
        loop.start()
        questions = []
        loop.server.on_device_approval = lambda q: (questions.append(q), q.answer(True, True))
        sender = OtherDevice()  # gönderen bilgisayar: kendi kimliği (aynı süreçte alıcıyla karışmasın)
        sender.activate(self)
        # Alıcının eski sürümden kalan kaydı: gönderen, sertifika sabit değil, "sormadan kabul" alanı yok
        crypto.trust_device(sender.fp, "MSI", "127.0.0.1")
        transfer = self.send_like_tcp_gonder(loop.server.port, loop.source_dir, ip="127.0.0.2")
        self.assertEqual(transfer.status, TransferStatus.COMPLETED, transfer.error_message)
        self.assertEqual([(q.state, q.note) for q in questions], [(admission.LEGACY, "first_proof")],
                         "yeni alıcı eski kaydı yalnızca adresine güvenerek kabul etmez: bir kez sorar")
        record = crypto.find_trusted(sender.fp)
        self.assertEqual(record["cert_sha256"], sender.cert, "onaylanan ilk kanıt sabitlendi")
        self.assertEqual(record["device_name"], "MSI")
        again = self.send_like_tcp_gonder(loop.server.port, loop.source_dir, ip="127.0.0.2")
        self.assertEqual(again.status, TransferStatus.COMPLETED, again.error_message)
        self.assertEqual(len(questions), 1, "kutu işaretlendi: sonraki gönderimler sorulmaz")


if __name__ == "__main__":
    unittest.main()
