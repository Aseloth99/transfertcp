"""Alıcı tarafında gönderici kimliği (karşılıklı TLS) ve gönderim teklifi (dosya listesi onayı).

- Gönderici el sıkışmada sertifikasını bildirir; alıcı şifreli oturumda o sertifikanın özel anahtarla kanıtlanmasını
  ister. Kanıtlanan sertifika güvenilen kayda sabitlenir; başka sertifikayla gelen "aynı kimlik" (taklit ya da yeniden
  kurulum) ve sertifikasını kanıtlamayan "sabitlenmiş kimlik" asla sorulmadan kabul edilmez.
- Teklif: gönderici önce dosya listesini yollar, alıcının kullanıcısı (ya da "sormadan kabul et" açık cihazda
  otomatik) onaylar; sonraki dosyalar teklifin adları ve toplamları içinde kaldıkça sorulmaz, dışındakiler reddedilir.
- "Reddet" o gönderimin hiçbir dosyasını diske yazdırmaz.

Gönderici bu süreçte başka bir cihazmış gibi davranır: kendi sertifikası ve kimliği (`OtherDevice`). Ağ yalnızca
loopback: alıcı 127.0.0.2'de aranır, gönderici 127.0.0.1'den bağlanır (iki cihazın güvenilen kayıtları karışmasın).
"""

from __future__ import annotations

import hashlib
import os
import ssl
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (ilk import: sandbox)
from support import Loopback, RawPeer, make_identity, read_file, wait_until, write_file  # noqa: E402

from src.core import admission, crypto  # noqa: E402
from src.core.client import OfferDeclined, TCPClient  # noqa: E402
from src.core.protocol import MessageType, Protocol  # noqa: E402
from src.models.transfer import TransferDirection, TransferStatus  # noqa: E402

RECEIVER_IP = "127.0.0.2"


class OtherDevice:
    """Bu süreçteki istemciyi başka bir cihaza çevirir: kendi kimlik sertifikası, anahtarı ve parmak izi."""

    def __init__(self, identity=None, fingerprint=None):
        self.cert_path, self.key_path = identity or make_identity()
        with open(self.cert_path, "r", encoding="ascii") as handle:
            self.pem = handle.read()
        self.cert = crypto.cert_sha256_from_pem(self.pem)
        self.fp = fingerprint or hashlib.sha256(os.urandom(16)).hexdigest()

    def tls_context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ctx.maximum_version = ssl.TLSVersion.TLSv1_3
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.load_cert_chain(self.cert_path, self.key_path)
        return ctx

    def wrap(self, sock):
        return crypto._handshake(self.tls_context().wrap_socket(sock, server_side=False, do_handshake_on_connect=False))

    def activate(self, case: unittest.TestCase, announce: bool = True) -> None:
        for patcher in (mock.patch("src.core.client.wrap_client_socket", self.wrap),
                        mock.patch("src.core.client.local_cert_pem", lambda: self.pem if announce else ""),
                        mock.patch("src.core.client.get_local_fingerprint", lambda: self.fp)):
            patcher.start()
            case.addCleanup(patcher.stop)


class _Case(unittest.TestCase):
    """Şifreli loopback, "herkesten kabul" KAPALI; sorular `self.answers` sırasıyla yanıtlanır."""

    encryption = True

    def setUp(self) -> None:
        self.loop = Loopback(accept_anyone=False)
        self.loop.config.config["advanced"]["encryption_enabled"] = self.encryption
        self.loop.start()
        self.addCleanup(self.loop.stop)
        self.addCleanup(crypto.clear_trusted_devices)
        self.questions: list = []
        self.answers: list = []  # (kabul, her_zaman) ya da None (yanıtsız bırak)
        self.loop.server.on_device_approval = self._answer
        self.device = OtherDevice()
        self.device.activate(self)

    def _answer(self, request) -> None:
        self.questions.append(request)
        answer = self.answers.pop(0) if self.answers else (False, False)
        if answer is not None:
            threading.Timer(0.05, request.answer, args=answer).start()

    # -- gönderim yardımcıları
    def make_files(self, *names: str, size: int = 2000) -> list:
        paths = []
        for index, name in enumerate(names):
            paths.append(write_file(os.path.join(self.loop.source_dir, name), support.make_bytes(size, index + 1)))
        return paths

    def create(self, path: str, relative: str | None = None):
        transfer = self.loop.send_mgr.create_transfer(path, RECEIVER_IP, "Alici", TransferDirection.SEND,
                                                      relative_path=relative, device_port=self.loop.server.port)
        self.loop.send_mgr.queue_transfer(transfer)
        return transfer

    def batch(self, paths: list, relatives: list | None = None) -> list:
        transfers = [self.create(p, (relatives or [None] * len(paths))[i]) for i, p in enumerate(paths)]
        self.assertTrue(self.loop.client.send_batch(transfers))
        return transfers

    def wait_all(self, transfers: list, timeout: float = 30.0) -> None:
        for transfer in transfers:
            self.assertTrue(self.loop.wait_send(transfer, timeout), f"{transfer.filename} bitmedi")

    def record(self) -> dict | None:
        return crypto.find_trusted(self.device.fp)


# --------------------------------------------------------------------------------------------- teklif ve onay
class OfferFlowTests(_Case):
    def test_first_contact_shows_the_file_list_once_and_trusts_with_auto_accept(self) -> None:
        self.answers = [(True, True)]
        paths = self.make_files("rapor.pdf", "foto.jpg")
        folder = self.make_files("a.txt", "b.txt")
        transfers = self.batch(paths + folder, [None, None, "Tatil/a.txt", "Tatil/b.txt"])
        self.wait_all(transfers)
        self.assertEqual([t.status for t in transfers], [TransferStatus.COMPLETED] * 4)
        self.assertEqual(len(self.questions), 1, "dört dosya için tek soru")
        question = self.questions[0]
        self.assertEqual(question.kind, admission.KIND_OFFER)
        self.assertEqual(question.state, admission.UNKNOWN)
        self.assertFalse(question.always_default, "kalıcı güven hiçbir zaman önceden seçili gelmez")
        self.assertEqual(question.total_files, 4)
        self.assertEqual(question.total_bytes, 8000)
        self.assertEqual([(i["name"], i["files"], i["folder"]) for i in question.items],
                         [("rapor.pdf", 1, False), ("foto.jpg", 1, False), ("Tatil", 2, True)])
        record = self.record()
        self.assertIsNotNone(record)
        self.assertEqual(record["cert_sha256"], self.device.cert, "kanıtlanan sertifika sabitlendi")
        self.assertTrue(record["auto_accept"])
        self.assertEqual(self.loop.list_downloads(), ["Tatil/a.txt", "Tatil/b.txt", "foto.jpg", "rapor.pdf"])

        second = self.batch(self.make_files("ikinci.bin"))
        self.wait_all(second)
        self.assertEqual(second[0].status, TransferStatus.COMPLETED)
        self.assertEqual(len(self.questions), 1, "sormadan kabul eden cihaza yeniden sorulmaz")

    def test_decline_sends_nothing_and_every_file_fails_with_the_reason(self) -> None:
        self.answers = [(False, False)]
        transfers = self.batch(self.make_files("x.bin", "y.bin"))
        self.wait_all(transfers)
        for transfer in transfers:
            self.assertEqual(transfer.status, TransferStatus.FAILED)
            self.assertEqual(transfer.error_message, admission.DECLINED_TEXT)
            self.assertTrue(transfer.failure.is_a(OfferDeclined))
            self.assertEqual(transfer.bytes_transferred, 0)
        self.assertEqual(self.loop.list_downloads(), [])
        self.assertIsNone(self.record(), "reddedilen yeni cihaz güvenilenlere eklenmez")
        self.assertEqual(len(self.questions), 1)

    def test_accept_once_keeps_asking_next_time(self) -> None:
        self.answers = [(True, False), (True, False)]
        first = self.batch(self.make_files("bir.bin"))
        self.wait_all(first)
        self.assertEqual(first[0].status, TransferStatus.COMPLETED)
        record = self.record()
        self.assertIsNotNone(record, "cihaz ve sertifikası kaydedilir")
        self.assertFalse(record["auto_accept"])
        second = self.batch(self.make_files("iki.bin"))
        self.wait_all(second)
        self.assertEqual(second[0].status, TransferStatus.COMPLETED)
        self.assertEqual(len(self.questions), 2, "her gönderimde yeniden sorulur")
        self.assertEqual(self.questions[1].state, admission.VERIFIED)
        self.assertFalse(self.questions[1].always_default, "kutu kaydın ayarıyla gelir")

    def test_ticking_always_on_a_known_device_turns_auto_accept_on(self) -> None:
        crypto.trust_device(self.device.fp, "Masaustu", "127.0.0.1", cert_sha256=self.device.cert, auto_accept=False)
        self.answers = [(True, True)]
        first = self.batch(self.make_files("a.bin"))
        self.wait_all(first)
        self.assertTrue(self.record()["auto_accept"])
        second = self.batch(self.make_files("b.bin"))
        self.wait_all(second)
        self.assertEqual(len(self.questions), 1)

    def test_unanswered_question_times_out_and_is_reported(self) -> None:
        self.answers = [None]
        self.loop.server.admission.ask_timeout = 0.6
        transfers = self.batch(self.make_files("geç.bin"))
        self.wait_all(transfers)
        self.assertEqual(transfers[0].status, TransferStatus.FAILED)
        self.assertEqual(transfers[0].error_message, admission.TIMEOUT_TEXT)
        self.assertTrue(self.questions[0].expired.is_set(), "açık soru kapanır")

    def test_cancelling_while_waiting_closes_the_question_and_sends_nothing(self) -> None:
        self.answers = [None]
        transfers = self.batch(self.make_files("iptal.bin"))
        self.assertTrue(wait_until(lambda: self.questions, 10))
        self.assertTrue(transfers[0].awaiting_acceptance, "kart 'alıcının onayı bekleniyor' der")
        self.loop.send_mgr.cancel_transfer(transfers[0].transfer_id)
        self.assertTrue(wait_until(lambda: self.questions[0].expired.is_set(), 10),
                        "gönderici vazgeçince alıcıdaki soru kapanır")
        self.assertTrue(wait_until(lambda: self.loop.client.active_send_count() == 0, 10))
        self.assertEqual(transfers[0].status, TransferStatus.CANCELLED)
        self.assertEqual(self.loop.list_downloads(), [])

    def test_a_file_outside_the_accepted_offer_is_rejected_without_asking(self) -> None:
        self.answers = [(True, False)]
        paths = self.make_files("izinli.bin")
        offer_id = self.loop.client.send_offer(RECEIVER_IP, self.loop.server.port, "Alici",
                                               *TCPClient.offer_items([self.create(paths[0])]))
        self.assertTrue(offer_id)
        extra = self.make_files("baska.exe")[0]
        transfer = self.create(extra)
        transfer.offer_id = offer_id
        self.loop.client.send_file(transfer)
        self.wait_all([transfer])
        self.assertEqual(transfer.status, TransferStatus.FAILED)
        self.assertEqual(transfer.error_message, admission.OUTSIDE_OFFER_TEXT)
        self.assertEqual(len(self.questions), 1)

        bigger = self.create(write_file(os.path.join(self.loop.source_dir, "izinli.bin"), b"x" * 5000))
        bigger.offer_id = offer_id
        self.loop.client.send_file(bigger)
        self.wait_all([bigger])
        self.assertEqual(bigger.status, TransferStatus.FAILED, "teklifteki boyutu aşan dosya da kapsam dışı")
        self.assertEqual(self.loop.list_downloads(), [])

    def test_the_accepted_offer_budget_allows_exactly_the_offered_files(self) -> None:
        self.answers = [(True, False)]
        paths = self.make_files("a.bin", "b.bin")
        transfers = [self.create(p) for p in paths]
        offer_id = self.loop.client.send_offer(RECEIVER_IP, self.loop.server.port, "Alici",
                                               *TCPClient.offer_items(transfers))
        for transfer in transfers:
            transfer.offer_id = offer_id
            self.loop.client.send_file(transfer)
        self.wait_all(transfers)
        self.assertEqual([t.status for t in transfers], [TransferStatus.COMPLETED] * 2)
        again = self.create(paths[0])
        again.offer_id = offer_id
        self.loop.client.send_file(again)
        self.wait_all([again])
        self.assertEqual(again.status, TransferStatus.FAILED, "teklifteki dosya sayısı doldu")


# --------------------------------------------------------------------------------------------- kimlik
class SenderIdentityTests(_Case):
    def test_a_known_auto_accept_device_proving_its_certificate_is_not_asked(self) -> None:
        crypto.trust_device(self.device.fp, "Masaustu", "127.0.0.1", cert_sha256=self.device.cert)
        transfers = self.batch(self.make_files("sessiz.bin"))
        self.wait_all(transfers)
        self.assertEqual(transfers[0].status, TransferStatus.COMPLETED)
        self.assertEqual(self.questions, [])

    def test_a_legacy_record_is_asked_once_and_pinned_on_first_proof(self) -> None:
        crypto.trust_device(self.device.fp, "Masaustu", "127.0.0.1")  # eski sürümden kalma: sertifika yok
        self.answers = [(True, True)]
        transfers = self.batch(self.make_files("pin.bin"))
        self.wait_all(transfers)
        self.assertEqual(transfers[0].status, TransferStatus.COMPLETED)
        self.assertEqual([q.state for q in self.questions], [admission.LEGACY], "yalnızca adrese güvenilmez")
        self.assertEqual(self.record()["cert_sha256"], self.device.cert)
        second = self.batch(self.make_files("ikinci.bin"))
        self.wait_all(second)
        self.assertEqual(len(self.questions), 1, "sabitlendi + sormadan kabul: bir daha sorulmaz")

    def test_an_impostor_with_the_same_fingerprint_but_another_certificate_is_asked_with_a_warning(self) -> None:
        crypto.trust_device(self.device.fp, "Masaustu", "127.0.0.1", cert_sha256="00" * 32)
        self.answers = [(False, False)]
        transfers = self.batch(self.make_files("taklit.bin"))
        self.wait_all(transfers)
        self.assertEqual(transfers[0].status, TransferStatus.FAILED)
        question = self.questions[0]
        self.assertEqual(question.state, admission.CERT_CHANGED)
        self.assertTrue(question.warning)
        self.assertEqual(self.record()["cert_sha256"], "00" * 32, "ret sabit sertifikayı değiştirmez")
        self.assertEqual(self.loop.list_downloads(), [])

    def test_accepting_a_changed_certificate_repins_it(self) -> None:
        crypto.trust_device(self.device.fp, "Masaustu", "127.0.0.1", cert_sha256="00" * 32)
        self.answers = [(True, True)]
        transfers = self.batch(self.make_files("yeni.bin"))
        self.wait_all(transfers)
        self.assertEqual(transfers[0].status, TransferStatus.COMPLETED)
        self.assertEqual(self.record()["cert_sha256"], self.device.cert)

    def test_a_pinned_identity_that_does_not_prove_its_certificate_is_never_auto_accepted(self) -> None:
        """Kimliği yayından öğrenen taklitçi (sertifika bildirmez): eskiden sorulmadan kabul ediliyordu."""
        crypto.trust_device(self.device.fp, "Masaustu", "127.0.0.1", cert_sha256=self.device.cert)
        peer = RawPeer(self.loop.server.port, name="Masaustu", fingerprint=self.device.fp)
        self.addCleanup(peer.close)
        self.answers = [(False, False)]
        msg_type, _ = peer.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)
        self.assertEqual(msg_type, MessageType.HANDSHAKE_ACK)
        payload = b"zararli"
        msg_type, data = peer.file_info("t1", "kurulum.exe", len(payload))
        self.assertEqual(msg_type, MessageType.FILE_INFO_REJECT)
        self.assertEqual(data["reason"], admission.DECLINED_TEXT)
        self.assertEqual(self.questions[0].state, admission.UNVERIFIED)
        self.assertFalse(self.questions[0].offers_always, "kanıtsız bağlantıya 'her zaman' sunulmaz")
        self.assertEqual(self.loop.list_downloads(), [])

    def test_accepting_an_unverified_connection_once_changes_nothing(self) -> None:
        crypto.trust_device(self.device.fp, "Masaustu", "127.0.0.1", cert_sha256=self.device.cert, auto_accept=True)
        peer = RawPeer(self.loop.server.port, name="Masaustu", fingerprint=self.device.fp)
        self.addCleanup(peer.close)
        self.answers = [(True, True)]
        peer.handshake(proto=Protocol.PROTO_VERSION, features=Protocol.LOCAL_FEATURES)
        payload = b"merhaba"
        msg_type, _ = peer.file_info("t2", "not.txt", len(payload))
        self.assertEqual(msg_type, MessageType.FILE_INFO_ACK)
        self.assertEqual(peer.chunk("t2", 0, 1, payload)[0], MessageType.CHUNK_ACK)
        self.assertEqual(peer.complete("t2", support.sha256_hex(payload))[0], MessageType.TRANSFER_COMPLETE_ACK)
        self.assertEqual(self.record()["cert_sha256"], self.device.cert, "sabit sertifika aynen kalır")

    def test_announcing_a_certificate_without_its_key_fails_the_handshake(self) -> None:
        victim = OtherDevice()
        thief = OtherDevice(fingerprint=victim.fp)
        crypto.trust_device(victim.fp, "Masaustu", "127.0.0.1", cert_sha256=victim.cert)
        thief.pem = victim.pem  # kurbanın sertifikasını bildirir, kendi anahtarıyla bağlanır
        thief.activate(self)
        transfers = self.batch(self.make_files("sahte.bin"))
        self.wait_all(transfers)
        self.assertEqual(transfers[0].status, TransferStatus.FAILED)
        self.assertEqual(self.questions, [], "kanıt başarısız: soru bile sorulmaz")
        self.assertEqual(self.loop.list_downloads(), [])

    def test_text_from_a_trusted_device_follows_its_auto_accept_setting(self) -> None:
        """Metin de dosya gibi: "sormadan kabul et" kapalı güvenilen cihazın metni sorulur."""
        crypto.trust_device(self.device.fp, "Masaustu", "127.0.0.1", cert_sha256=self.device.cert, auto_accept=False)
        received = []
        self.loop.server.on_text_received = lambda message: received.append(message.text) or True
        self.answers = [(True, False)]
        self.loop.client.send_text(RECEIVER_IP, self.loop.server.port, "Alici", "merhaba")
        self.assertEqual(received, ["merhaba"])
        self.assertEqual([q.kind for q in self.questions], [admission.KIND_TEXT])
        crypto.set_auto_accept(self.device.fp, True)
        self.loop.client.send_text(RECEIVER_IP, self.loop.server.port, "Alici", "ikinci")
        self.assertEqual(received, ["merhaba", "ikinci"])
        self.assertEqual(len(self.questions), 1, "sormadan kabul açıkken metin sorulmaz")

    def test_text_from_an_unknown_device_is_asked_and_declined(self) -> None:
        received = []
        self.loop.server.on_text_received = lambda message: received.append(message.text) or True
        self.answers = [(False, False)]
        from src.core.client import TextSendError
        with self.assertRaises(TextSendError) as caught:
            self.loop.client.send_text(RECEIVER_IP, self.loop.server.port, "Alici", "selam")
        self.assertIn(admission.DECLINED_TEXT, str(caught.exception))
        self.assertEqual(received, [])
        self.assertEqual(self.questions[0].kind, admission.KIND_TEXT)


class LegacySenderTests(_Case):
    """Teklif göndermeyen (eski sürüm) gönderici: klasörün dosyaları tek soruyla geçer."""

    def test_a_legacy_folder_is_asked_once(self) -> None:
        self.answers = [(True, True)]
        paths = self.make_files("1.bin", "2.bin", "3.bin")
        transfers = []
        for index, path in enumerate(paths):
            transfer = self.create(path, f"Klasor/{index + 1}.bin")
            transfer.folder_id = "Klasor_abc"
            transfer.folder_name = "Klasor"
            transfer.folder_total = 3
            transfers.append(transfer)
            self.loop.client.send_file(transfer)  # teklifsiz (eski API, ör. komut dosyaları)
        self.wait_all(transfers)
        self.assertEqual([t.status for t in transfers], [TransferStatus.COMPLETED] * 3)
        self.assertEqual(len(self.questions), 1)
        self.assertEqual(self.questions[0].kind, admission.KIND_FILE)
        self.assertEqual(self.questions[0].items[0]["name"], "Klasor")
        self.assertTrue(self.questions[0].items[0]["folder"])

    def test_a_declined_legacy_folder_declines_its_remaining_files_without_asking_again(self) -> None:
        self.answers = [(False, False)]
        paths = self.make_files("1.bin", "2.bin")
        transfers = []
        for index, path in enumerate(paths):
            transfer = self.create(path, f"K/{index}.bin")
            transfer.folder_id = "K_1"
            transfers.append(transfer)
            self.loop.client.send_file(transfer)
        self.wait_all(transfers)
        self.assertEqual([t.status for t in transfers], [TransferStatus.FAILED] * 2)
        self.assertEqual(len(self.questions), 1)
        self.assertEqual(self.loop.list_downloads(), [])


class OldReceiverTests(unittest.TestCase):
    """Teklifi bilmeyen alıcı (eski sürüm): dosyalar teklifsiz gider, gönderim bozulmaz."""

    def test_batch_falls_back_to_direct_sends(self) -> None:
        loop = Loopback()
        self.addCleanup(loop.stop)
        loop.start()
        old = tuple(f for f in Protocol.LOCAL_FEATURES if f != Protocol.FEATURE_OFFER)
        with mock.patch.object(Protocol, "LOCAL_FEATURES", old):
            paths = [write_file(os.path.join(loop.source_dir, n), b"veri-" + n.encode()) for n in ("a", "b")]
            transfers = []
            for path in paths:
                transfer = loop.send_mgr.create_transfer(path, "127.0.0.1", "Eski", TransferDirection.SEND,
                                                         device_port=loop.server.port)
                loop.send_mgr.queue_transfer(transfer)
                transfers.append(transfer)
            loop.client.send_batch(transfers)
            for transfer in transfers:
                self.assertTrue(loop.wait_send(transfer))
        self.assertEqual([t.status for t in transfers], [TransferStatus.COMPLETED] * 2)
        self.assertEqual([getattr(t, "offer_id", None) for t in transfers], [None, None])
        self.assertEqual(read_file(os.path.join(loop.download_dir, "a")), b"veri-a")


# --------------------------------------------------------------------------------------------- birim
class OfferValidationTests(unittest.TestCase):
    def good(self, **changes):
        data = {"offer_id": "o1", "items": [{"name": "a.txt", "size": 3, "files": 1, "folder": False},
                                            {"name": "Klasor", "size": 10, "files": 4, "folder": True}],
                "total_files": 5, "total_bytes": 13}
        data.update(changes)
        return data

    def test_valid_offer(self) -> None:
        self.assertIsNone(Protocol.validate_offer(self.good()))

    def test_bad_offers(self) -> None:
        bad = [
            None, [], self.good(offer_id=""), self.good(offer_id="x" * 200), self.good(items=[]),
            self.good(total_files=4), self.good(total_bytes=12), self.good(total_files=True),
            self.good(items=[{"name": "../a", "size": 1}], total_files=1, total_bytes=1),
            self.good(items=[{"name": "..", "size": 1}], total_files=1, total_bytes=1),
            self.good(items=[{"name": "a", "size": -1}], total_files=1, total_bytes=-1),
            self.good(items=[{"name": "a", "size": 1, "files": 0}], total_files=0, total_bytes=1),
            self.good(items=[{"name": "a", "size": 1, "folder": "yes"}], total_files=1, total_bytes=1),
            self.good(items=[{"name": "a" * 300, "size": 1}], total_files=1, total_bytes=1),
            self.good(items=[{"name": "a", "size": 1}] * (Protocol.OFFER_MAX_ITEMS + 1),
                      total_files=Protocol.OFFER_MAX_ITEMS + 1, total_bytes=Protocol.OFFER_MAX_ITEMS + 1),
        ]
        for data in bad:
            self.assertIsNotNone(Protocol.validate_offer(data), data if not isinstance(data, dict) else "")

    def test_offer_items_group_folders_and_keep_order(self) -> None:
        class T:
            def __init__(self, name, size, rel=None):
                self.filename, self.filesize, self.relative_path, self.transfer_id = name, size, rel, name + rel if rel else name
        items, files, size = TCPClient.offer_items([T("b.txt", 5), T("x", 1, "Dir/x"), T("y", 2, "Dir/sub/y"),
                                                    T("a.txt", 3)])
        self.assertEqual(items, [{"name": "b.txt", "size": 5, "files": 1, "folder": False},
                                 {"name": "Dir", "size": 3, "files": 2, "folder": True},
                                 {"name": "a.txt", "size": 3, "files": 1, "folder": False}])
        self.assertEqual((files, size), (4, 11))
        self.assertIsNone(Protocol.validate_offer({"offer_id": "o", "items": items, "total_files": files,
                                                   "total_bytes": size}))


class CertificateHelpersTests(unittest.TestCase):
    def test_cert_sha256_from_pem(self) -> None:
        cert_path, _key = make_identity()
        with open(cert_path, encoding="ascii") as handle:
            pem = handle.read()
        der = ssl.PEM_cert_to_DER_cert(pem)
        self.assertEqual(crypto.cert_sha256_from_pem(pem), hashlib.sha256(der).hexdigest())
        for bad in (None, "", "garbage", pem + pem, "x" * (crypto.CERT_PEM_MAX + 1), 42):
            self.assertIsNone(crypto.cert_sha256_from_pem(bad))

    def test_trust_touch_skips_needless_writes(self) -> None:
        self.addCleanup(crypto.clear_trusted_devices)
        crypto.trust_device("cd" * 32, "PC", "10.0.0.5")
        with mock.patch.object(crypto, "_save_trust", wraps=crypto._save_trust) as save:
            crypto.trust_device("cd" * 32, "PC", "10.0.0.5", min_touch_seconds=600)
            self.assertEqual(save.call_count, 0, "değişiklik yok ve yeni görüldü: yazılmaz")
            crypto.trust_device("cd" * 32, "PC", "10.0.0.6", min_touch_seconds=600)
            self.assertEqual(save.call_count, 1, "IP değişti: yazılır")
            crypto.trust_device("cd" * 32, "PC", "10.0.0.6", cert_sha256="ef" * 32, min_touch_seconds=600)
            self.assertEqual(save.call_count, 2, "sertifika ilk kez sabitlendi: yazılır")

    def test_auto_accept_helpers(self) -> None:
        self.addCleanup(crypto.clear_trusted_devices)
        self.assertTrue(crypto.auto_accepts({"fingerprint": "x"}), "eski kayıt: açık")
        self.assertFalse(crypto.auto_accepts(None))
        crypto.trust_device("ab" * 32, "PC", "10.0.0.7")
        self.assertTrue(crypto.find_trusted("ab" * 32)["auto_accept"])
        self.assertTrue(crypto.set_auto_accept("AB" * 32, False))
        self.assertFalse(crypto.find_trusted("ab" * 32)["auto_accept"])
        self.assertFalse(crypto.set_auto_accept("99" * 32, True), "kayıt yok")
        self.assertTrue(crypto.remove_trusted_device("ab" * 32))
        self.assertIsNone(crypto.find_trusted("ab" * 32))
        self.assertFalse(crypto.remove_trusted_device("ab" * 32))


# --------------------------------------------------------------------------------------------- teklif denemeleri
class OfferRetryTests(_Case):
    """Teklif iletilemezse dosya gönderimi gibi yeniden denenir; olmazsa dosyalar teklifsiz GİTMEZ (soru atlanmaz)."""

    def setUp(self) -> None:
        super().setUp()
        crypto.trust_device(self.device.fp, "Gonderen", "127.0.0.1", cert_sha256=self.device.cert)

    def test_a_dropped_offer_is_retried_and_the_files_follow(self) -> None:
        real = TCPClient.send_offer
        calls: list = []
        labels: list = []

        def flaky(client, *args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise ConnectionResetError(10054, "koptu")
            labels.extend((t.status, t.retry_attempt) for t in transfers)
            return real(client, *args, **kwargs)

        self.loop.client._retry_delays = (0.3,)
        with mock.patch.object(TCPClient, "send_offer", flaky):
            transfers = self.batch(self.make_files("a.bin", "b.bin"))
            self.wait_all(transfers)
        self.assertEqual(len(calls), 2)
        self.assertEqual([t.status for t in transfers], [TransferStatus.COMPLETED] * 2)
        self.assertEqual(labels, [(TransferStatus.CONNECTING, 1)] * 2, "cards said 'retrying (1)' meanwhile")
        self.assertEqual(self.questions, [], "trusted + auto-accept: no question")

    def test_an_unreachable_receiver_fails_every_file_without_skipping_the_question(self) -> None:
        sent_files: list = []
        self.loop.client._retry_delays = (0.1, 0.1)
        with mock.patch.object(TCPClient, "send_offer", side_effect=ConnectionRefusedError(10061, "kapalı")), \
                mock.patch.object(TCPClient, "_start_send_thread", side_effect=sent_files.append):
            transfers = self.batch(self.make_files("a.bin", "b.bin"))
            self.assertTrue(wait_until(lambda: all(t.status == TransferStatus.FAILED for t in transfers), 10))
        self.assertEqual(sent_files, [], "no file is sent without the offer")
        self.assertTrue(all("bağlanılamadı" in (t.error_message or "") for t in transfers),
                        [t.error_message for t in transfers])
        self.assertTrue(wait_until(lambda: self.loop.client.active_send_count() == 0, 5))

    def test_cancelling_during_the_retry_wait_ends_the_batch(self) -> None:
        self.loop.client._retry_delays = (30,)
        with mock.patch.object(TCPClient, "send_offer", side_effect=ConnectionResetError(10054, "koptu")):
            transfers = self.batch(self.make_files("a.bin"))
            self.assertTrue(wait_until(lambda: transfers[0].retry_attempt == 1, 5))
            started = time.monotonic()
            self.loop.send_mgr.cancel_transfer(transfers[0].transfer_id)
            self.assertTrue(wait_until(lambda: self.loop.client.active_send_count() == 0, 5))
        self.assertLess(time.monotonic() - started, 2.0, "the 30 s wait is not sat out")
        self.assertEqual(transfers[0].status, TransferStatus.CANCELLED)

    def test_a_receivers_own_decline_text_is_never_shown(self) -> None:
        from support import FakeReceiver

        def handler(conn):
            conn.accept_tls("ab" * 32, features=list(Protocol.LOCAL_FEATURES))
            _msg_type, data = conn.recv()
            conn.send(Protocol.create_offer_ack(data["offer_id"], False, "Şifrenizi şu adrese yazın: ..."))

        crypto.clear_trusted_devices()  # bu sahte alıcı 127.0.0.1'de: göndericinin kendi (sınama) kaydı karışmasın
        with FakeReceiver(handler) as fake:
            transfer = self.loop.send_mgr.create_transfer(self.make_files("a.bin")[0], "127.0.0.1", "Sahte",
                                                          TransferDirection.SEND, device_port=fake.port)
            self.loop.send_mgr.queue_transfer(transfer)
            self.loop.client.send_batch([transfer])
            self.assertTrue(wait_until(lambda: transfer.status == TransferStatus.FAILED, 10))
        self.assertEqual(transfer.error_message, admission.DECLINED_TEXT)
        self.assertIsInstance(OfferDeclined("başka").reason_text, str)
        self.assertEqual(OfferDeclined("başka").reason_text, admission.DECLINED_TEXT)
        self.assertEqual(OfferDeclined(admission.TIMEOUT_TEXT).reason_text, admission.TIMEOUT_TEXT)


if __name__ == "__main__":
    unittest.main()
