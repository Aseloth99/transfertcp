"""Komut satırı (--cli): komut tablosu, hedef çözme (yalnızca güvenilenler), kimlik denetimi (TLS zorunlu, sabitlenmiş
sertifika), kimlik taklidi saldırısı, gerçek gönderim, iptaller, keşif.

Ağ yalnızca 127.0.0.1: gönderimler `support.Loopback` / `FakeReceiver`a, tek seferlik keşif taramaları 127.0.0.1'de
dinleyen sahte yanıtlayıcılara gider (`_LoopbackDiscovery`: yayın yok, gerçek keşif portları 38521-38523 hiç
kullanılmaz). Alt süreç testleri `main.py --cli` girişini borulu stdout ile çalıştırır ve Qt pencere modüllerinin,
QApplication'ın, Katılımsız kurulum / güncelleme / tepsi modüllerinin hiç yüklenmediğini doğrular.
"""

from __future__ import annotations

import glob
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (ilk import: sandbox)
from support import (  # noqa: E402
    FakeReceiver, Loopback, fresh_dir, make_bytes, make_identity, read_file, wait_until, write_file,
)

from src import __version__, cli  # noqa: E402
from src.core import crypto  # noqa: E402
from src.core.discovery import NetworkDiscovery  # noqa: E402
from src.core.protocol import MessageType, Protocol  # noqa: E402
from src.utils import cli_io  # noqa: E402
from src.utils.cli_io import CliUsageError, ListWriter  # noqa: E402

ROOT = support.ROOT
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
OTHER_FP = "ab" * 32
THIRD_FP = "cd" * 32
OTHER_CERT = "11" * 32  # OTHER_FP'nin sabitlenmiş (sahte) sertifikası: kayıt doğrulanabilir hedef olsun


def run_cli(*argv: str) -> tuple[int, list[dict]]:
    writer = ListWriter()
    code = cli.main(list(argv), writer=writer)
    return code, writer.lines


def progress(lines: list[dict], stage: str) -> list[dict]:
    return [line for line in lines if line.get("event") == "progress" and line.get("stage") == stage]


# --------------------------------------------------------------------------------------------- yalnızca 127.0.0.1 keşif
class Responder:
    """127.0.0.1'de dinleyen sahte TransferTCP keşif yanıtlayıcısı: DISCOVER'a DISCOVER_RESPONSE döner."""

    def __init__(self, name: str, fingerprint: str | None, tcp_port: int, hostname: str = "fakehost"):
        self.name, self.fingerprint, self.tcp_port, self.hostname = name, fingerprint, tcp_port, hostname
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.received: list[dict] = []
        self.types: list[str] = []
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while self._running:
            try:
                raw, address = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                msg_type, data = Protocol.parse_message(json.loads(raw.decode("utf-8")))
            except Exception:  # noqa: BLE001
                continue
            self.types.append(msg_type.value)
            if msg_type != MessageType.DISCOVER:
                continue
            self.received.append(data)
            reply = Protocol.create_discover_response(
                self.name, self.hostname, self.tcp_port, instance_id=f"inst-{self.port}",
                fingerprint=self.fingerprint, discovery_port=self.port,
            )
            self.sock.sendto(json.dumps(reply).encode("utf-8"), (address[0], data.get("discovery_port") or address[1]))

    def close(self) -> None:
        self._running = False
        self.sock.close()
        self._thread.join(2)


class _LoopbackDiscovery(NetworkDiscovery):
    """Gerçek `scan` kodu; yalnızca hedefler 127.0.0.1'deki sahte yanıtlayıcılara kısıtlı (gerçek yayın ve LAN yok:
    "bütün ağa yayın" da yalnızca 127.0.0.1'e gider)."""

    responders: list = []
    scans: list = []
    farewells: list = []

    def __init__(self):
        super().__init__()
        self.SCAN_PORTS = tuple(r.port for r in self.responders) or (support.free_port(),)
        self.SCAN_HOST = "127.0.0.1"
        self._local_ips = set()
        self._local_fingerprint = None  # aynı süreçteki "alıcı" bizimle aynı donanım kimliğini taşır

    def _broadcast_targets(self) -> list:
        return ["127.0.0.1"]

    def scan(self, timeout=3.0, unicast=(), found=None, broadcast=True, farewell=False):
        _LoopbackDiscovery.scans.append({"timeout": timeout, "unicast": list(unicast), "broadcast": broadcast})
        _LoopbackDiscovery.farewells.append(farewell)
        return super().scan(timeout, [ip for ip in unicast if ip == "127.0.0.1"], found, broadcast, farewell)


class CliTestCase(unittest.TestCase):
    """Her testte: güven deposu boş, keşif yalnızca 127.0.0.1, gönderimde yeniden deneme beklemesi yok."""

    def setUp(self) -> None:
        crypto.clear_trusted_devices()
        self.addCleanup(crypto.clear_trusted_devices)
        _LoopbackDiscovery.responders = []
        _LoopbackDiscovery.scans = []
        _LoopbackDiscovery.farewells = []
        patches = [
            mock.patch.object(cli, "_new_discovery", _LoopbackDiscovery),
            mock.patch.object(cli, "_new_client", self._client),
            mock.patch.object(cli, "LOCATE_WAIT", 1.0),
            mock.patch.object(cli, "PROGRESS_INTERVAL", 0.0),
            mock.patch.object(cli, "_custom_names", lambda: dict(self.custom_names)),
        ]
        self.custom_names: dict[str, str] = {}
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.local_fp = crypto.get_local_fingerprint()

    @staticmethod
    def _client(manager):
        from src.core.client import TCPClient

        client = TCPClient(manager)
        client._retry_delays = ()
        return client

    def responder(self, name: str, fingerprint: str | None, tcp_port: int) -> Responder:
        responder = Responder(name, fingerprint, tcp_port)
        self.addCleanup(responder.close)
        _LoopbackDiscovery.responders.append(responder)
        return responder

    def trusted_file(self) -> list[dict]:
        return crypto.list_trusted_devices()

    @staticmethod
    def own_cert() -> str:
        """Bu PC'nin (sandbox) TLS sertifikasının özeti: aynı süreçteki alıcı bu sertifikayı sunar."""
        with open(crypto.ensure_identity()[0], "rb") as handle:
            pem = handle.read().decode("ascii")
        import ssl

        return crypto._fingerprint_from_der(ssl.PEM_cert_to_DER_cert(pem))

    @staticmethod
    def encrypt(loop: Loopback) -> None:
        """Loopback şifrelemeyi kapatır; komut satırı yalnızca TLS ile gönderir."""
        loop.config.config["advanced"]["encryption_enabled"] = True

    def trust_pinned_self(self, name: str = "Döngü", ip: str = "127.0.0.1") -> None:
        """Bu PC'nin kimliği (aynı süreçteki alıcı) güvenilen ve sertifikası sabitlenmiş: pencereden bir kez
        gönderilmiş cihaz gibi."""
        crypto.trust_device(self.local_fp, name, ip, cert_sha256=self.own_cert())

    @staticmethod
    def trust_pinned_other(name: str = "Laptop", ip: str = "127.0.0.1") -> None:
        crypto.trust_device(OTHER_FP, name, ip, cert_sha256=OTHER_CERT)


# --------------------------------------------------------------------------------------------- komut tablosu
class CommandTableTests(CliTestCase):
    def test_help_lists_the_commands(self) -> None:
        code, lines = run_cli("help")
        self.assertEqual(code, 0)
        names = [c["name"] for c in lines[-1]["commands"]]
        for name in ("devices", "send", "send-text", "status", "help", "version"):
            self.assertIn(name, names)
        self.assertEqual(len(lines), 1)

    def test_help_for_send_describes_its_options(self) -> None:
        code, lines = run_cli("help", "send")
        self.assertEqual(code, 0)
        self.assertEqual([c["name"] for c in lines[-1]["commands"]], ["send"])
        options = {o["name"] for o in lines[-1]["commands"][0]["options"]}
        self.assertLessEqual({"--to", "--timeout", "--pin"}, options)
        code, lines = run_cli("help", "send-text")
        self.assertEqual(code, 0)
        options = {o["name"]: o for o in lines[-1]["commands"][0]["options"]}
        self.assertIn("--pin", options)
        self.assertIn("identity_not_pinned", options["--pin"]["help"])

    def test_version(self) -> None:
        code, lines = run_cli("version")
        self.assertEqual(code, 0)
        self.assertEqual((lines[-1]["app"], lines[-1]["version"]), ("TransferTCP", __version__))

    def test_usage_errors_exit_two(self) -> None:
        cases = {
            ("send",): "missing_argument",
            ("send", __file__): "missing_option",
            ("send", __file__, "--to"): "missing_value",
            ("send", __file__, "--to", ""): "missing_value",
            ("send", os.path.join(fresh_dir(), "nope.txt"), "--to", "x"): "path_not_found",
            ("send-text", "--to", "x"): "missing_argument",
            ("devices", "--wait", "31"): "invalid_value",
            ("send", __file__, "--to", "x", "--timeout", "-1"): "invalid_value",
            ("bogus",): "unknown_command",
        }
        for argv, expected in cases.items():
            with self.subTest(argv=argv):
                code, lines = run_cli(*argv)
                self.assertEqual((code, lines[-1]["error"]["code"]), (2, expected), lines[-1])
                self.assertFalse(lines[-1]["ok"])

    def test_stray_arguments_are_counted_never_echoed(self) -> None:
        """Fazla argüman yanlış yere yazılmış bir parola olabilir: hata satırında yalnızca sayısı geçer."""
        for argv, count in ((("status", "Gizli!Parola"), 1), (("send-text", "merhaba", "Gizli!Parola", "--to", "x"), 2)):
            with self.subTest(argv=argv):
                code, lines = run_cli(*argv)
                self.assertEqual((code, lines[-1]["error"]["code"]), (2, "too_many_arguments"))
                self.assertIn(f"(got {count})", lines[-1]["error"]["message"])
                self.assertNotIn("Gizli", json.dumps(lines))

    def test_running_flag_only_during_a_command(self) -> None:
        seen = []
        commands = [cli_io.Command(name="probe", summary="s", handler=lambda ctx: seen.append(cli.RUNNING) or {})]
        with mock.patch.object(cli, "build_commands", return_value=commands):
            self.assertEqual(run_cli("probe")[0], 0)
        self.assertEqual(seen, [True])
        self.assertFalse(cli.RUNNING)

    def test_stdout_is_ascii_json(self) -> None:
        writer = ListWriter()
        crypto.trust_device(OTHER_FP, "Çalışma Masası", "127.0.0.1")
        self.assertEqual(cli.main(["devices", "--wait", "0"], writer=writer), 0)
        self.assertTrue(all(line.isascii() for line in writer.raw))
        self.assertEqual(writer.lines[-1]["devices"][0]["name"], "Çalışma Masası")


# --------------------------------------------------------------------------------------------- hedef çözme
class ResolveTargetTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.records = [
            {"fingerprint": OTHER_FP, "device_name": "Laptop", "custom_name": "Ofis", "ip": "127.0.0.1",
             "trusted_at": None, "last_seen": None},
            {"fingerprint": THIRD_FP, "device_name": "Masaüstü", "custom_name": None, "ip": "127.0.0.3",
             "trusted_at": None, "last_seen": None},
        ]

    def resolve(self, text):
        target = cli._resolve_target(text, self.records)
        return [r["fingerprint"] for r in target.records], target.ip, target.port, target.by_address

    def test_by_name_custom_name_id_and_ip(self) -> None:
        self.assertEqual(self.resolve("laptop"), ([OTHER_FP], None, None, False))
        self.assertEqual(self.resolve("masaüstü"), ([THIRD_FP], None, None, False))
        self.assertEqual(self.resolve(THIRD_FP[:6]), ([THIRD_FP], None, None, False))
        self.assertEqual(self.resolve("CD:CD:CD:CD"), ([THIRD_FP], None, None, False))
        self.assertEqual(self.resolve("127.0.0.3"), ([THIRD_FP], "127.0.0.3", None, True))
        self.assertEqual(self.resolve("127.0.0.1:40000"), ([OTHER_FP], "127.0.0.1", 40000, True))

    def test_a_window_name_is_bound_to_its_address(self) -> None:
        """Pencerede verilen ad bir adrese aittir (pencerede olduğu gibi): hedef o adres olur, kimlikle aranmaz."""
        self.assertEqual(self.resolve("OFIS"), ([OTHER_FP], "127.0.0.1", None, True))
        target = cli._resolve_target("ofis", self.records)
        self.assertEqual(target.alias, "ofis")

    def test_an_untrusted_ip_is_returned_without_a_record(self) -> None:
        self.assertEqual(self.resolve("127.0.0.7:38520"), ([], "127.0.0.7", 38520, True))

    def test_an_ip_shared_by_two_records_keeps_both_candidates(self) -> None:
        self.records[1]["ip"] = "127.0.0.1"
        self.assertEqual(self.resolve("127.0.0.1"), ([OTHER_FP, THIRD_FP], "127.0.0.1", None, True))

    def test_unknown_name_or_short_id_is_device_not_found(self) -> None:
        for text in ("Telefon", "abab", "ab" * 2):
            with self.subTest(text=text):
                with self.assertRaises(CliUsageError) as ctx:
                    self.resolve(text)
                self.assertEqual(ctx.exception.code, "device_not_found")
                self.assertEqual(len(ctx.exception.data["trusted"]), 2)

    def test_ambiguous_names_list_the_candidates(self) -> None:
        self.records[1]["device_name"] = "Laptop"
        with self.assertRaises(CliUsageError) as ctx:
            self.resolve("Laptop")
        self.assertEqual(ctx.exception.code, "ambiguous_device")
        self.assertEqual({c["id"] for c in ctx.exception.data["candidates"]}, {OTHER_FP[:12], THIRD_FP[:12]})
        self.records[1]["device_name"] = "Masaüstü"
        self.records[1]["custom_name"] = "Laptop"  # bir cihazın adı, başka bir adresin penceredeki adı
        with self.assertRaises(CliUsageError) as ctx:
            self.resolve("laptop")
        self.assertEqual(ctx.exception.code, "ambiguous_device")

    def test_bad_addresses(self) -> None:
        for text in ("300.1.1.1", "127.0.0.1:0", "127.0.0.1:70000"):
            with self.subTest(text=text):
                with self.assertRaises(CliUsageError) as ctx:
                    self.resolve(text)
                self.assertEqual(ctx.exception.code, "invalid_value")
        with self.assertRaises(CliUsageError) as ctx:
            self.resolve("  ")
        self.assertEqual(ctx.exception.code, "missing_option")

    def test_legacy_records_without_identity_are_not_targets(self) -> None:
        crypto.trust_device("legacy:127.0.0.5", "Eski", "127.0.0.5")
        crypto.trust_device(OTHER_FP, "Yeni", "127.0.0.1")
        names = [r["device_name"] for r in cli._trusted_devices()]
        self.assertEqual(names, ["Yeni"])

    def test_custom_names_from_the_window_are_used(self) -> None:
        crypto.trust_device(OTHER_FP, "DESKTOP-1", "127.0.0.1")
        self.custom_names["127.0.0.1"] = "Salon"
        record = cli._trusted_devices()[0]
        self.assertEqual((record["custom_name"], cli._display(record)), ("Salon", "Salon"))
        self.assertFalse(record["pinned"])


# --------------------------------------------------------------------------------------------- status
class StatusTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.temp = fresh_dir("tmp")
        patcher = mock.patch.object(cli.tempfile, "gettempdir", return_value=self.temp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.lock = os.path.join(self.temp, "TransferTCP.single.lock")

    def test_fields(self) -> None:
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.1")
        code, lines = run_cli("status")
        self.assertEqual(code, 0, lines[-1])
        result = lines[-1]
        for key in ("app", "version", "device_name", "hostname", "fingerprint", "ip_addresses", "app_running",
                    "transfer_port", "download_folder", "encryption", "accept_from_anyone", "trusted_devices"):
            self.assertIn(key, result)
        self.assertEqual(result["fingerprint"], crypto.format_fingerprint(self.local_fp))
        self.assertEqual((result["app_running"], result["trusted_devices"]), (False, 1))
        self.assertEqual(result["download_folder"], os.path.normpath(result["download_folder"]))

    def write_lock(self, pid: int, age: float = 0.0) -> None:
        with open(self.lock, "w", encoding="utf-8") as handle:
            handle.write(f"{pid}\nTransferTCP\nhost\n")
        if age:
            stamp = time.time() - age
            os.utime(self.lock, (stamp, stamp))

    def test_app_running_from_the_single_instance_lock(self) -> None:
        self.assertFalse(cli._window_app_running(), "no lock file")
        self.write_lock(os.getpid())
        self.assertFalse(cli._window_app_running(), "our own pid does not count")
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], creationflags=NO_WINDOW,
                                stdin=subprocess.DEVNULL)
        try:
            wait_until(lambda: False, timeout=0.3)
            self.write_lock(proc.pid)
            self.assertTrue(cli._window_app_running(), "a live process that started before the lock")
            self.write_lock(proc.pid, age=3600)
            self.assertFalse(cli._window_app_running(), "the pid was reused by a process started after the lock")
        finally:
            proc.kill()
            proc.wait(10)
        self.write_lock(proc.pid)
        self.assertFalse(cli._window_app_running(), "dead process")
        with open(self.lock, "w", encoding="utf-8") as handle:
            handle.write("garbage\n")
        self.assertFalse(cli._window_app_running())


# --------------------------------------------------------------------------------------------- devices
class DevicesTests(CliTestCase):
    def test_without_search_lists_trusted_only(self) -> None:
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.1")
        code, lines = run_cli("devices", "--wait", "0")
        self.assertEqual(code, 0)
        self.assertEqual(_LoopbackDiscovery.scans, [], "no network search with --wait 0")
        self.assertEqual(progress(lines, "searching"), [])
        device = lines[-1]["devices"][0]
        self.assertEqual((device["name"], device["id"], device["trusted"], device["can_send"], device["online"]),
                         ("Laptop", OTHER_FP[:12], True, True, None))
        self.assertEqual(device["fingerprint"], crypto.format_fingerprint(OTHER_FP))

    def test_search_marks_online_and_lists_untrusted_devices(self) -> None:
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.1")
        crypto.trust_device(THIRD_FP, "Kapalı PC", "127.0.0.9")
        self.responder("Laptop (yeni ad)", OTHER_FP, 40001)
        self.responder("Yabancı", "ef" * 32, 40002)
        self.responder("Kimliksiz", None, 40003)
        started = time.monotonic()
        code, lines = run_cli("devices", "--wait", "1")
        self.assertEqual(code, 0, lines[-1])
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(progress(lines, "searching")[0]["seconds"], 1.0)
        rows = {row["name"]: row for row in lines[-1]["devices"]}
        self.assertEqual(set(rows), {"Laptop", "Kapalı PC", "Yabancı", "Kimliksiz"})
        laptop = rows["Laptop"]
        self.assertEqual((laptop["online"], laptop["ip"], laptop["port"], laptop["device_name"], laptop["hostname"]),
                         (True, "127.0.0.1", 40001, "Laptop (yeni ad)", "fakehost"))
        self.assertEqual((rows["Kapalı PC"]["online"], rows["Kapalı PC"]["ip"]), (False, "127.0.0.9"))
        stranger = rows["Yabancı"]
        self.assertEqual((stranger["trusted"], stranger["can_send"], stranger["online"], stranger["id"]),
                         (False, False, True, "ef" * 6))
        self.assertIsNone(rows["Kimliksiz"]["id"])
        self.assertEqual([row["trusted"] for row in lines[-1]["devices"]], [True, True, False, False],
                         "trusted devices first")
        self.assertEqual(_LoopbackDiscovery.scans[0]["unicast"], ["127.0.0.1", "127.0.0.9"],
                         "trusted devices are also asked directly")

    def test_scan_sends_a_valid_discover_with_its_reply_port(self) -> None:
        responder = self.responder("A", OTHER_FP, 40001)
        discovery = _LoopbackDiscovery()
        devices = discovery.scan(timeout=1.0, unicast=["127.0.0.1"])
        self.assertEqual([d.fingerprint for d in devices], [OTHER_FP])
        self.assertTrue(responder.received)
        packet = responder.received[0]
        self.assertIn("port", packet)
        self.assertTrue(1 <= packet["discovery_port"] <= 65535)
        self.assertNotIn(packet["discovery_port"], (38521, 38522, 38523), "an ephemeral reply port")

    def test_scan_stops_early_when_the_wanted_device_answers(self) -> None:
        self.responder("A", OTHER_FP, 40001)
        started = time.monotonic()
        devices = _LoopbackDiscovery().scan(timeout=5.0, unicast=["127.0.0.1"],
                                           found=lambda d: d.fingerprint == OTHER_FP)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(len(devices), 1)

    def test_bad_fingerprints_from_the_network_are_not_stored(self) -> None:
        discovery = _LoopbackDiscovery()
        for value, expected in ((OTHER_FP.upper(), OTHER_FP), ("zz" * 32, None), ("a" * 500, None), (5, None)):
            with self.subTest(value=value):
                discovery.devices.clear()
                discovery._handle_discover_response({"device_name": "X", "hostname": "h", "port": 40000,
                                                     "fingerprint": value}, "127.0.0.1")
                self.assertEqual(list(discovery.devices.values())[0].fingerprint, expected)


# --------------------------------------------------------------------------------------------- send
class SendTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.loop = Loopback()
        self.encrypt(self.loop)
        self.loop.start()
        self.addCleanup(self.loop.stop)
        self.target = f"127.0.0.1:{self.loop.server.port}"

    def trust_loop(self, name: str = "Döngü") -> None:
        self.trust_pinned_self(name)

    def test_send_a_file_by_address(self) -> None:
        self.trust_loop()
        data = make_bytes(300_000, seed=3)
        path = write_file(os.path.join(self.loop.source_dir, "rapor şğ.bin"), data)
        code, lines = run_cli("send", path, "--to", self.target)
        self.assertEqual(code, 0, lines[-1])
        self.loop.settle()
        result = lines[-1]
        self.assertTrue(result["ok"])
        self.assertEqual(result["command"], "send")
        self.assertEqual(result["device"], {"name": "Döngü", "id": self.local_fp[:12], "ip": "127.0.0.1",
                                            "port": self.loop.server.port})
        self.assertEqual(result["files"][0]["status"], "ok")
        self.assertEqual((result["files"][0]["path"], result["files"][0]["bytes"]), (path, len(data)))
        self.assertEqual((result["totals"]["ok"], result["totals"]["bytes"]), (1, len(data)))
        self.assertEqual(read_file(os.path.join(self.loop.download_dir, "rapor şğ.bin")), data)
        self.assertEqual(_LoopbackDiscovery.scans, [], "IP:PORT connects without searching")
        self.assertFalse(result["identity_pinned_now"], "the certificate was already pinned (by the window)")
        self.assertEqual(self.trusted_file()[0]["cert_sha256"], self.own_cert())
        start = progress(lines, "start")[0]
        self.assertEqual((start["files"], start["total_bytes"]), (1, len(data)))
        done = progress(lines, "file_done")
        self.assertEqual((done[0]["status"], done[0]["index"], done[0]["total"], done[0]["overall_percent"]),
                         ("ok", 1, 1, 100.0))
        for line in progress(lines, "file_progress"):
            self.assertLessEqual(line["bytes"], line["size"])

    def test_send_a_folder_keeps_its_structure(self) -> None:
        self.trust_loop()
        folder = os.path.join(self.loop.source_dir, "Tatil şğ")
        write_file(os.path.join(folder, "a.txt"), b"aaa")
        write_file(os.path.join(folder, "alt", "b.txt"), b"bbbb")
        single = write_file(os.path.join(self.loop.source_dir, "tek.txt"), b"t")
        code, lines = run_cli("send", folder, single, "--to", self.target)
        self.assertEqual(code, 0, lines[-1])
        self.loop.settle()
        self.assertEqual(self.loop.list_downloads(), ["Tatil şğ/a.txt", "Tatil şğ/alt/b.txt", "tek.txt"])
        rel = sorted(f["relative_path"] or "" for f in lines[-1]["files"])
        self.assertEqual(rel, ["", "Tatil şğ/a.txt", "Tatil şğ/alt/b.txt"])
        self.assertEqual(lines[-1]["totals"]["files"], 3)

    def test_send_by_name_finds_the_device_on_the_network(self) -> None:
        self.trust_loop("Laptop")
        self.responder("Laptop", self.local_fp, self.loop.server.port)
        path = write_file(os.path.join(self.loop.source_dir, "x.txt"), b"hello")
        code, lines = run_cli("send", path, "--to", "laptop")
        self.assertEqual(code, 0, lines[-1])
        self.loop.settle()
        self.assertEqual(progress(lines, "locating")[0]["device"], "Laptop")
        self.assertEqual(lines[-1]["device"]["port"], self.loop.server.port)
        self.assertTrue(os.path.isfile(os.path.join(self.loop.download_dir, "x.txt")))
        self.assertEqual(_LoopbackDiscovery.scans, [{"timeout": 1.0, "unicast": ["127.0.0.1"], "broadcast": True}],
                         "by name: the whole network is asked, and the last known address directly")

    def test_an_ip_without_port_asks_only_that_address(self) -> None:
        self.trust_loop("Laptop")
        self.responder("Laptop", self.local_fp, self.loop.server.port)
        path = write_file(os.path.join(self.loop.source_dir, "ip.txt"), b"ip")
        code, lines = run_cli("send", path, "--to", "127.0.0.1")
        self.assertEqual(code, 0, lines[-1])
        self.loop.settle()
        self.assertEqual(_LoopbackDiscovery.scans, [{"timeout": 1.0, "unicast": ["127.0.0.1"], "broadcast": False}])

    def test_another_device_answering_at_the_trusted_address_is_an_identity_mismatch(self) -> None:
        self.trust_pinned_other()
        self.responder("Başkası", THIRD_FP, self.loop.server.port)
        path = write_file(os.path.join(self.loop.source_dir, "x.txt"), b"x")
        code, lines = run_cli("send", path, "--to", "127.0.0.1")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_mismatch"))
        self.loop.settle()
        self.assertEqual(self.loop.list_downloads(), [])

    def test_a_trusted_device_at_a_new_address_is_accepted_after_verification(self) -> None:
        self.trust_pinned_self("Laptop", "127.0.0.8")  # eski adres
        path = write_file(os.path.join(self.loop.source_dir, "yeni.txt"), b"n")
        code, lines = run_cli("send", path, "--to", f"127.0.0.1:{self.loop.server.port}")
        self.assertEqual(code, 0, lines[-1])
        self.loop.settle()
        self.assertEqual(_LoopbackDiscovery.scans, [], "IP:PORT on a new address connects directly")
        self.assertEqual(progress(lines, "start")[0]["device"]["name"], None, "not known before the handshake")
        self.assertEqual(lines[-1]["device"]["name"], "Laptop", "the verified receiver")
        record = next(r for r in self.trusted_file() if r["fingerprint"] == self.local_fp)
        self.assertEqual(record["ip"], "127.0.0.1", "the address is updated after the certificate was verified")

    def test_an_untrusted_device_at_a_new_address_gets_nothing(self) -> None:
        self.trust_pinned_other("Laptop", "127.0.0.8")
        before = self.trusted_file()
        after_ack = []

        def handler(conn):
            conn.recv()
            conn.send(Protocol.create_handshake_ack("ef" * 32, True, Protocol.PROTO_VERSION, Protocol.LOCAL_FEATURES))
            after_ack.append(conn.recv()[0])

        with FakeReceiver(handler) as fake:
            path = write_file(os.path.join(fresh_dir(), "a.txt"), b"a")
            code, lines = run_cli("send", path, "--to", f"127.0.0.1:{fake.port}")
            wait_until(lambda: after_ack, timeout=5)
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "not_trusted"))
        self.assertEqual(after_ack, [None], "the connection is closed right after the handshake")
        self.assertEqual(_LoopbackDiscovery.scans, [])
        self.assertEqual(self.trusted_file(), before)

    def test_an_ip_shared_by_two_trust_records_is_picked_by_fingerprint(self) -> None:
        crypto.trust_device(OTHER_FP, "Eski kayıt", "127.0.0.1")
        self.trust_pinned_self("Laptop")  # "Eski kayıt"ın sertifikası sabit değil: yalnızca bu kabul edilir
        self.responder("Laptop", self.local_fp, self.loop.server.port)
        path = write_file(os.path.join(self.loop.source_dir, "iki.txt"), b"2")
        code, lines = run_cli("send", path, "--to", "127.0.0.1")
        self.assertEqual(code, 0, lines[-1])
        self.assertEqual(lines[-1]["device"]["name"], "Laptop")
        self.assertEqual(_LoopbackDiscovery.scans[0]["broadcast"], False)
        path = write_file(os.path.join(self.loop.source_dir, "iki-port.txt"), b"2")
        code, lines = run_cli("send", path, "--to", self.target)
        self.assertEqual(code, 0, lines[-1])
        self.assertEqual(lines[-1]["device"]["name"], "Laptop", "IP:PORT: the handshake picks the trusted one")
        self.loop.settle()

    def test_a_window_name_only_reaches_the_device_it_was_given_to(self) -> None:
        """Pencerede 127.0.0.1'e verilen ad: o adreste artık başka (güvenilmeyen) bir cihaz yanıt veriyorsa gönderilmez;
        ad kimliğe göre bütün ağda aranmaz."""
        self.trust_pinned_self("DESKTOP-1")
        self.custom_names["127.0.0.1"] = "Ofis"
        self.responder("Başkası", THIRD_FP, self.loop.server.port)
        path = write_file(os.path.join(self.loop.source_dir, "ofis.txt"), b"o")
        code, lines = run_cli("send", path, "--to", "Ofis")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_mismatch"))
        self.assertIn("given in the window", lines[-1]["error"]["message"])
        self.assertEqual(_LoopbackDiscovery.scans, [{"timeout": 1.0, "unicast": ["127.0.0.1"], "broadcast": False}])
        self.loop.settle()
        self.assertEqual(self.loop.list_downloads(), [])

    def test_a_window_name_reaches_its_device(self) -> None:
        self.trust_pinned_self("DESKTOP-1")
        self.custom_names["127.0.0.1"] = "Ofis"
        self.responder("DESKTOP-1", self.local_fp, self.loop.server.port)
        path = write_file(os.path.join(self.loop.source_dir, "ofis.txt"), b"o")
        code, lines = run_cli("send", path, "--to", "ofis")
        self.assertEqual(code, 0, lines[-1])
        self.loop.settle()
        self.assertEqual(lines[-1]["device"]["name"], "Ofis")
        self.assertEqual(self.loop.list_downloads(), ["ofis.txt"])

    def test_identity_mismatch_with_a_real_receiver_sends_nothing(self) -> None:
        self.trust_pinned_other()
        path = write_file(os.path.join(self.loop.source_dir, "gizli.txt"), b"secret")
        code, lines = run_cli("send", path, "--to", self.target)
        self.assertEqual(code, 1)
        self.loop.settle()
        error = lines[-1]["error"]
        self.assertEqual(error["code"], "identity_mismatch")
        self.assertIn("not the trusted 'Laptop'", error["message"])
        self.assertEqual(lines[-1]["files"][0]["error_code"], "identity_mismatch")
        self.assertEqual(self.loop.list_downloads(), [])

    def test_identity_mismatch_stops_before_any_file_data_and_trusts_nobody(self) -> None:
        self.trust_pinned_other()
        before = self.trusted_file()
        after_ack = []

        def handler(conn):
            conn.recv()
            conn.send(Protocol.create_handshake_ack(THIRD_FP, False, Protocol.PROTO_VERSION, Protocol.LOCAL_FEATURES))
            after_ack.append(conn.recv()[0])

        with FakeReceiver(handler) as fake:
            path = write_file(os.path.join(fresh_dir(), "gizli.txt"), b"secret")
            code, lines = run_cli("send", path, "--to", f"127.0.0.1:{fake.port}")
            wait_until(lambda: after_ack, timeout=5)
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_mismatch"))
        self.assertEqual(after_ack, [None], "the connection is closed without FILE_INFO")
        self.assertEqual(fake.connections, 1, "an identity mismatch is not retried")
        self.assertEqual(self.trusted_file(), before, "the receiver is not added to the trusted devices")

    def test_a_receiver_that_hides_its_identity_is_refused(self) -> None:
        self.trust_pinned_other()

        def handler(conn):
            conn.recv()
            conn.send(Protocol.create_handshake_ack(None, False, Protocol.PROTO_VERSION, Protocol.LOCAL_FEATURES))
            conn.recv()

        with FakeReceiver(handler) as fake:
            path = write_file(os.path.join(fresh_dir(), "a.txt"), b"a")
            code, lines = run_cli("send", path, "--to", f"127.0.0.1:{fake.port}")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_mismatch"))

    def test_untrusted_ip_without_a_port_is_refused_before_connecting(self) -> None:
        self.responder("Yabancı", "ef" * 32, 40009)
        path = write_file(os.path.join(fresh_dir(), "a.txt"), b"a")
        code, lines = run_cli("send", path, "--to", "127.0.0.1")
        self.assertEqual((code, lines[-1]["error"]["code"]), (2, "device_not_found"))
        self.assertFalse(_LoopbackDiscovery.scans[0]["broadcast"])

    def test_trusted_device_not_on_the_network(self) -> None:
        self.trust_pinned_other()
        path = write_file(os.path.join(fresh_dir(), "a.txt"), b"a")
        started = time.monotonic()
        code, lines = run_cli("send", path, "--to", "Laptop")
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "device_offline"))
        self.assertEqual(lines[-1]["device"]["id"], OTHER_FP[:12])

    def test_rejected_by_the_receiver(self) -> None:
        self.trust_loop()

        def handler(conn):
            conn.recv()
            conn.send(Protocol.create_handshake_reject("user_declined"))

        with FakeReceiver(handler) as fake:
            path = write_file(os.path.join(fresh_dir(), "a.txt"), b"a")
            code, lines = run_cli("send", path, "--to", f"127.0.0.1:{fake.port}")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "files_failed"))
        failed = lines[-1]["files"][0]
        self.assertEqual((failed["status"], failed["error_code"]), ("failed", "rejected"))
        self.assertEqual(failed["error"], "The transfer was rejected by the receiving device.")

    def test_unreachable_port(self) -> None:
        self.trust_loop()
        path = write_file(os.path.join(fresh_dir(), "a.txt"), b"a")
        code, lines = run_cli("send", path, "--to", f"127.0.0.1:{support.free_port()}")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "files_failed"))
        self.assertEqual(lines[-1]["files"][0]["error_code"], "unreachable")

    def _stalling_receiver(self, accepted: threading.Event, ended: list | None = None):
        def handler(conn):
            conn.accept_tls(self.local_fp)
            msg_type, data = conn.recv()  # FILE_INFO
            conn.send(Protocol.create_file_info_ack(data.get("transfer_id", ""), True))
            accepted.set()
            while True:  # parçaları alır ama hiç onaylamaz
                msg_type, _data = conn.recv()
                if msg_type != MessageType.CHUNK_DATA:
                    if ended is not None:
                        ended.append(msg_type.value if msg_type else None)
                    return
                conn.recv_chunk_payload()
        return handler

    def test_timeout_cancels_unfinished_files_and_tells_a_stalled_receiver(self) -> None:
        self.trust_loop()
        accepted, ended = threading.Event(), []
        with FakeReceiver(self._stalling_receiver(accepted, ended)) as fake:
            path = write_file(os.path.join(fresh_dir(), "big.bin"), make_bytes(2_000_000))
            started = time.monotonic()
            writer = cli_io.ListWriter()
            code = cli.main(["send", path, "--to", f"127.0.0.1:{fake.port}", "--timeout", "1"], writer=writer)
            elapsed = time.monotonic() - started
            lines = writer.lines
            self.assertTrue(wait_until(lambda: ended, timeout=5))
        self.assertLess(elapsed, 1 + cli.ABORT_GRACE + 2, "a stalled link does not wait for the socket timeout")
        self.assertTrue(accepted.is_set())
        self.assertEqual(ended, ["cancel"], "the receiver is told, so it deletes its partial file")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "timeout"))
        self.assertEqual(lines[-1]["files"][0]["status"], "cancelled")
        self.assertEqual(lines[-1]["totals"]["cancelled"], 1)
        count = len(writer.lines)
        time.sleep(0.6)
        self.assertEqual(len(writer.lines), count, "nothing is printed after the result line")
        self.assertTrue(writer.lines[-1].get("ok") is False)

    def test_timeout_with_retries_ends_on_time(self) -> None:
        """Yeniden deneme beklemesi (pencerenin 1-5-10-30 sn'si) --timeout'u aşmaz."""
        self.trust_loop()

        def slow_retries(manager):
            client = self._client(manager)
            client._retry_delays = (5, 10)
            return client

        path = write_file(os.path.join(fresh_dir(), "a.txt"), b"a")
        started = time.monotonic()
        with mock.patch.object(cli, "_new_client", slow_retries):
            code, lines = run_cli("send", path, "--to", f"127.0.0.1:{support.free_port()}", "--timeout", "1.5")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "timeout"))
        self.assertEqual(lines[-1]["files"][0]["status"], "cancelled")

    def test_a_retry_after_a_refused_connection_succeeds_within_the_timeout(self) -> None:
        self.loop.stop()
        loop = Loopback()
        self.encrypt(loop)
        self.addCleanup(loop.stop)
        self.trust_loop()

        def quick_retries(manager):
            client = self._client(manager)
            client._retry_delays = (1, 1)
            return client

        port = loop.server.port
        threading.Timer(0.3, loop.start).start()  # ilk deneme reddedilir, sonraki dener
        path = write_file(os.path.join(loop.source_dir, "sonra.txt"), b"later")
        with mock.patch.object(cli, "_new_client", quick_retries):
            code, lines = run_cli("send", path, "--to", f"127.0.0.1:{port}", "--timeout", "30")
        self.assertEqual(code, 0, lines[-1])
        loop.settle()
        self.assertEqual(loop.list_downloads(), ["sonra.txt"])

    def test_a_receiver_cancel_is_not_a_success(self) -> None:
        self.trust_loop()

        def handler(conn):
            conn.accept_tls(self.local_fp)
            _msg_type, data = conn.recv()
            transfer_id = data.get("transfer_id", "")
            conn.send(Protocol.create_file_info_ack(transfer_id, True))
            conn.recv()
            conn.recv_chunk_payload()
            conn.send(Protocol.create_cancel(transfer_id))
            conn.recv()

        with FakeReceiver(handler) as fake:
            path = write_file(os.path.join(fresh_dir(), "iptal.bin"), make_bytes(500_000))
            code, lines = run_cli("send", path, "--to", f"127.0.0.1:{fake.port}")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "cancelled_by_receiver"))
        file = lines[-1]["files"][0]
        self.assertEqual((file["status"], file["error_code"]), ("cancelled", "cancelled_by_receiver"))
        self.assertEqual(lines[-1]["totals"]["ok"], 0)

    def test_cancel_during_the_handshake_sends_nothing(self) -> None:
        """Alıcı (ör. kullanıcısının onayını beklerken) el sıkışmayı geciktirir; bu sırada süre dolar: dosya bilgisi
        hiç gönderilmez ve bağlantı süre dolunca hemen kapanır (onay beklenmez)."""
        self.trust_loop()
        release, after_ack = threading.Event(), []

        def handler(conn):
            conn.recv()
            release.wait(10)
            try:
                conn.send(Protocol.create_handshake_ack(self.local_fp, True, Protocol.PROTO_VERSION,
                                                        Protocol.LOCAL_FEATURES))
                conn.start_tls()
                after_ack.append(conn.recv()[0])
            except OSError:
                after_ack.append("closed")

        with FakeReceiver(handler) as fake:
            path = write_file(os.path.join(fresh_dir(), "a.txt"), b"a")
            started = time.monotonic()
            code, lines = run_cli("send", path, "--to", f"127.0.0.1:{fake.port}", "--timeout", "1")
            elapsed = time.monotonic() - started
            release.set()
            self.assertTrue(wait_until(lambda: after_ack, timeout=10))
        self.assertLess(elapsed, 1 + cli.ABORT_GRACE + 2)
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "timeout"))
        self.assertIn(after_ack[0], (None, "closed"), "no FILE_INFO after a cancel during the handshake")

    def test_interrupt_cancels_and_still_writes_the_result(self) -> None:
        self.trust_loop()
        accepted = threading.Event()
        import _thread

        def interrupt_later():
            if accepted.wait(10):
                time.sleep(0.2)
                _thread.interrupt_main()

        threading.Thread(target=interrupt_later, daemon=True).start()
        with FakeReceiver(self._stalling_receiver(accepted)) as fake:
            path = write_file(os.path.join(fresh_dir(), "big.bin"), make_bytes(2_000_000))
            code, lines = run_cli("send", path, "--to", f"127.0.0.1:{fake.port}")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "cancelled"))
        self.assertEqual(lines[-1]["files"][0]["status"], "cancelled")
        self.assertIn("totals", lines[-1])

    def test_a_second_interrupt_does_not_cut_the_cancel_wait(self) -> None:
        """İptal beklemesi sırasında gelen ikinci Ctrl+C yutulur; iş parçacıkları bitene kadar beklenir."""
        from src.models.transfer import TransferStatus

        transfer = mock.Mock(is_active=True, status=TransferStatus.TRANSFERRING)
        manager = mock.Mock()
        manager.cancel_transfer.side_effect = lambda _id: setattr(transfer, "is_active", False)
        counts = iter([KeyboardInterrupt(), 1, 1, 0])

        def active_send_count():
            value = next(counts)
            if isinstance(value, BaseException):
                raise value
            return value

        client = mock.Mock(active_send_count=active_send_count)
        tracker = mock.Mock(transfers=lambda: [transfer])
        tracker.done.is_set.return_value = False
        waits = iter([KeyboardInterrupt()])

        def wait(_timeout):
            for exc in waits:
                raise exc
            return False

        tracker.done.wait.side_effect = wait
        ctx = mock.Mock()
        interrupted, timed_out = cli._wait_for_transfers(ctx, manager, client, tracker, None)
        self.assertEqual((interrupted, timed_out), (True, False))
        manager.cancel_transfer.assert_called_once()
        ctx.finishing.assert_called_once()
        self.assertRaises(StopIteration, next, counts)

    def test_empty_folder(self) -> None:
        self.trust_loop()
        code, lines = run_cli("send", fresh_dir("bos"), "--to", self.target)
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "no_files"))

    def test_unreadable_folder_is_a_clear_error(self) -> None:
        self.trust_loop()
        folder = fresh_dir("kilitli")
        write_file(os.path.join(folder, "a.txt"), b"a")
        real_scandir = os.scandir

        def scandir(path="."):
            if os.path.normcase(os.fspath(path)) == os.path.normcase(folder):
                raise PermissionError(13, "Access is denied", folder)
            return real_scandir(path)

        with mock.patch.object(cli.os, "scandir", scandir):
            code, lines = run_cli("send", folder, "--to", self.target)
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "path_unreadable"))
        self.assertIn("cannot be read", lines[-1]["error"]["message"])

    def test_result_file(self) -> None:
        self.trust_loop()
        path = write_file(os.path.join(self.loop.source_dir, "r.txt"), b"r")
        result_path = os.path.join(fresh_dir(), "sonuç.json")
        code, lines = run_cli("send", path, "--to", self.target, "--result", result_path)
        self.assertEqual(code, 0, lines[-1])
        self.loop.settle()
        with open(result_path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["files"][0]["status"], "ok")


# --------------------------------------------------------------------------------------------- send-text
class SendTextTests(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.loop = Loopback()
        self.encrypt(self.loop)
        self.received = []
        self.loop.server.on_text_received = lambda message: self.received.append(message.text)
        self.loop.start()
        self.addCleanup(self.loop.stop)
        self.target = f"127.0.0.1:{self.loop.server.port}"
        self.trust_pinned_self()

    def test_send_text(self) -> None:
        text = "Merhaba şğüİ 👍\nhttps://example.com"
        code, lines = run_cli("send-text", text, "--to", self.target)
        self.assertEqual(code, 0, lines[-1])
        self.assertEqual(self.received, [text])
        result = lines[-1]
        self.assertEqual((result["characters"], len(result["message_id"])), (len(text), 32))
        self.assertEqual(progress(lines, "sending")[0]["characters"], len(text))

    def test_stdin(self) -> None:
        for raw, expected in ((b"sat\xc4\xb1r 1\r\n", "satır 1"), ("ç".encode("utf-16"), "ç"),
                              (b"\xef\xbb\xbfbom\n", "bom"), (b"iki\n\n", "iki\n"), (b"tek", "tek"),
                              (b"son\r\n\r\n", "son\r\n")):
            with self.subTest(raw=raw), mock.patch.object(cli, "_read_stdin_bytes", return_value=raw):
                code, lines = run_cli("send-text", "--stdin", "--to", self.target)
                self.assertEqual(code, 0, lines[-1])
                self.assertEqual(self.received[-1], expected)
                self.assertEqual(lines[0], {"event": "progress", "stage": "reading_stdin"})

    def test_ctrl_c_while_waiting_for_stdin_cancels_and_sends_nothing(self) -> None:
        import _thread

        release = threading.Event()
        self.addCleanup(release.set)

        def blocked(limit):
            _thread.interrupt_main()
            release.wait(30)  # iptal edilemeyen bir bekleme: komut yine de hemen biter
            return b"late"

        with mock.patch.object(cli, "_read_stdin_bytes", side_effect=blocked), \
                mock.patch.object(cli, "_STDIN_READS", []):
            started = time.monotonic()
            code, lines = run_cli("send-text", "--stdin", "--to", self.target)
            self.assertEqual((code, lines[-1]["error"]["code"]), (1, "cancelled"))
            self.assertLess(time.monotonic() - started, 5)
            self.assertTrue(cli._unfinished_stdin_read(), "the stuck read is remembered for the hard exit")
        self.assertEqual(progress(lines, "sending"), [])
        self.assertEqual(self.received, [])

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_a_real_blocked_read_is_cancelled_before_the_command_ends(self) -> None:
        import _thread

        read_end, write_end = os.pipe()  # yazan ucu açık kalan boru: okuma gerçekten takılır
        self.addCleanup(os.close, read_end)
        self.addCleanup(os.close, write_end)  # önce bu kapanır: takılı okuma EOF alır

        def blocking(limit):
            threading.Timer(0.3, _thread.interrupt_main).start()
            return os.read(read_end, limit)

        with mock.patch.object(cli, "_read_stdin_bytes", side_effect=blocking), \
                mock.patch.object(cli, "_STDIN_READS", []) as reads:
            started = time.monotonic()
            code, lines = run_cli("send-text", "--stdin", "--to", self.target)
            self.assertEqual(len(reads), 1)
            self.assertFalse(cli._unfinished_stdin_read(), "the pending read was cancelled")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "cancelled"))
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual([t.name for t in threading.enumerate() if t.name == "cli-stdin"], [], "the reader ended")
        self.assertEqual(self.received, [])

    def test_a_read_that_cannot_be_cancelled_ends_the_process_without_teardown(self) -> None:
        script = r"""
import os, sys, threading, _thread
sys.path.insert(0, os.environ["TT_CLI_ROOT"])
from src import cli
read_end, write_end = os.pipe()
def blocking(limit):
    threading.Timer(0.3, _thread.interrupt_main).start()
    return os.read(read_end, limit)
cli._read_stdin_bytes = blocking
cli._stop_reader = lambda box, done, wait=2.0: None  # iptal edilemedi
code = cli.main(["send-text", "--stdin", "--to", "127.0.0.1"])
print("not reached", flush=True)
"""
        env = dict(os.environ, TT_CLI_ROOT=str(ROOT))  # APPDATA vb. zaten sandbox (support)
        started = time.monotonic()
        proc = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, env=env, timeout=60,
                              cwd=fresh_dir("stdin"), stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        lines = [json.loads(line) for line in proc.stdout.decode("ascii").splitlines()]
        self.assertEqual((proc.returncode, lines[-1]["error"]["code"]), (1, "cancelled"), proc.stderr)
        self.assertEqual(lines[0], {"event": "progress", "stage": "reading_stdin"})
        self.assertLess(time.monotonic() - started, 30)
        self.assertNotIn(b"not reached", proc.stdout)

    def test_in_process_callers_are_never_ended(self) -> None:
        with mock.patch.object(cli, "_STDIN_READS", [threading.Event()]), mock.patch("os._exit") as hard_exit:
            self.assertTrue(cli._unfinished_stdin_read())
            self.assertEqual(run_cli("version")[0], 0)
        hard_exit.assert_not_called()

    def test_an_interrupt_while_the_reader_starts_is_still_handled(self) -> None:
        """Kesme, okuma iş parçacığı başlatılırken gelse bile okuma kaydedilir ve iptal edilir."""
        import _thread

        read_end, write_end = os.pipe()
        self.addCleanup(os.close, read_end)
        self.addCleanup(os.close, write_end)  # önce bu kapanır: takılı okuma EOF alır
        real_start = threading.Thread.start

        def start_then_interrupt(thread):
            real_start(thread)
            if thread.name == "cli-stdin":
                _thread.interrupt_main()

        with mock.patch.object(cli, "_read_stdin_bytes", side_effect=lambda limit: os.read(read_end, limit)), \
                mock.patch.object(threading.Thread, "start", start_then_interrupt), \
                mock.patch.object(cli, "_STDIN_READS", []) as reads:
            code, lines = run_cli("send-text", "--stdin", "--to", self.target)
            self.assertEqual(len(reads), 1)
            self.assertFalse(cli._unfinished_stdin_read(), "the read was cancelled")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "cancelled"))
        self.assertEqual(self.received, [])

    def test_a_reader_that_never_ends_triggers_the_hard_exit_check(self) -> None:
        with mock.patch.object(cli, "_STDIN_READS", []):
            self.assertFalse(cli._unfinished_stdin_read())
            finished, pending = threading.Event(), threading.Event()
            finished.set()
            cli._STDIN_READS.extend([finished, pending])
            self.assertTrue(cli._unfinished_stdin_read())
            pending.set()
            self.assertFalse(cli._unfinished_stdin_read())

    def test_text_errors(self) -> None:
        with mock.patch.object(cli, "_read_stdin_bytes", return_value=b""):
            self.assertEqual(run_cli("send-text", "--stdin", "--to", self.target)[1][-1]["error"]["code"],
                             "empty_text")
        self.assertEqual(run_cli("send-text", "a", "--stdin", "--to", self.target)[1][-1]["error"]["code"],
                         "invalid_value")
        self.assertEqual(run_cli("send-text", "   ", "--to", self.target)[1][-1]["error"]["code"], "empty_text")
        long = "x" * (Protocol.TEXT_MAX_CHARS + 1)
        code, lines = run_cli("send-text", long, "--to", self.target)
        self.assertEqual((code, lines[-1]["error"]["code"]), (2, "text_too_long"))
        self.assertEqual(self.received, [])

    def test_identity_mismatch(self) -> None:
        crypto.clear_trusted_devices()
        self.trust_pinned_other()
        code, lines = run_cli("send-text", "gizli", "--to", self.target)
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_mismatch"))
        self.assertEqual(self.received, [])
        crypto.clear_trusted_devices()  # aynı süreçteki alıcı, göndereni (bu PC'yi) güvenilenlere ekledi
        self.trust_pinned_other()
        after_ack = []

        def handler(conn):
            conn.recv()
            conn.send(Protocol.create_handshake_ack(THIRD_FP, False, Protocol.PROTO_VERSION, Protocol.LOCAL_FEATURES))
            after_ack.append(conn.recv()[0])

        with FakeReceiver(handler) as fake:
            code, lines = run_cli("send-text", "gizli", "--to", f"127.0.0.1:{fake.port}")
            wait_until(lambda: after_ack, timeout=5)
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_mismatch"))
        self.assertEqual(after_ack, [None], "the text is never sent")
        self.assertNotIn(THIRD_FP, [d["fingerprint"] for d in crypto.list_trusted_devices()])

    def test_receiver_without_text_support(self) -> None:
        def handler(conn):
            conn.accept_tls(self.local_fp, ["sha256"])

        with FakeReceiver(handler) as fake:
            code, lines = run_cli("send-text", "selam", "--to", f"127.0.0.1:{fake.port}")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "text_not_supported"))
        self.assertTrue(lines[-1]["error"]["message"].isascii(), lines[-1]["error"]["message"])

    def test_receiver_that_does_not_confirm(self) -> None:
        def handler(conn):
            conn.accept_tls(self.local_fp)
            conn.recv()

        with FakeReceiver(handler) as fake:
            code, lines = run_cli("send-text", "selam", "--to", f"127.0.0.1:{fake.port}")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "not_confirmed"))


# --------------------------------------------------------------------------------------------- kimlik: TLS + sabitleme
class IdentityPinningTests(CliTestCase):
    """Kimlik taklidi: keşifte herkesin duyurduğu donanım kimliğini kopyalayan bir LAN cihazı dosyaları alamamalı."""

    def setUp(self) -> None:
        super().setUp()
        self.loop = Loopback()
        self.encrypt(self.loop)
        self.loop.start()
        self.addCleanup(self.loop.stop)
        self.target = f"127.0.0.1:{self.loop.server.port}"
        self.attacker_identity = make_identity()

    def trust_pinned(self, name: str = "Laptop") -> None:
        """Güvenilen ve sertifikası sabitlenmiş cihaz (bu PC'nin kendi sertifikası: aynı süreçteki alıcı)."""
        crypto.trust_device(self.local_fp, name, "127.0.0.1", cert_sha256=self.own_cert())

    def impostor(self, log: list, *, encrypt: bool = True, ack_text: bool = False):
        """Güvenilen cihazın kimliğini (keşiften kopyalanmış) iddia eden, kendi sertifikasını sunan sahte alıcı."""
        def handler(conn):
            conn.recv()
            conn.send(Protocol.create_handshake_ack(self.local_fp, encrypt, Protocol.PROTO_VERSION,
                                                    Protocol.LOCAL_FEATURES))
            if encrypt:
                try:
                    conn.start_tls(self.attacker_identity)
                except OSError as exc:
                    log.append(f"tls:{type(exc).__name__}")
                    return
            msg_type, data = conn.recv()
            log.append(msg_type.value if msg_type else None)
            if msg_type is not None:
                log.append(data)  # sızan içerik (olmamalı)
        return handler

    def test_a_copied_identity_with_another_certificate_receives_nothing(self) -> None:
        self.trust_pinned()
        before = self.trusted_file()
        log: list = []
        with FakeReceiver(self.impostor(log)) as fake:
            path = write_file(os.path.join(fresh_dir(), "gizli.txt"), b"secret")
            code, lines = run_cli("send", path, "--to", f"127.0.0.1:{fake.port}")
            self.assertTrue(wait_until(lambda: log, timeout=5))
            connections = fake.connections
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_mismatch"))
        self.assertIn("certificate differs", lines[-1]["error"]["message"])
        self.assertIn(log[0], (None, "tls:ConnectionResetError", "tls:SSLEOFError", "tls:SSLError"),
                      "the connection is closed before FILE_INFO")
        self.assertEqual(len(log), 1, "no file information or data reached the impostor")
        self.assertEqual(connections, 1, "an identity mismatch is not retried")
        self.assertEqual(self.trusted_file(), before, "the pin, address and name stay as they were")

    def test_an_impostor_that_answers_the_scan_first_receives_nothing(self) -> None:
        """Saldırı: güvenilen 'Laptop'un kimliğini duyuran sahte cihaz taramaya yanıt verir; ad ile gönderim ona gider
        ama sertifikası sabitlenen sertifika değildir."""
        self.trust_pinned()
        log: list = []
        with FakeReceiver(self.impostor(log)) as fake:
            self.responder("Laptop", self.local_fp, fake.port)
            path = write_file(os.path.join(fresh_dir(), "gizli.txt"), b"secret")
            code, lines = run_cli("send", path, "--to", "Laptop")
            self.assertTrue(wait_until(lambda: log, timeout=5))
            self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_mismatch"))
            self.assertEqual(len(log), 1)
            code, lines = run_cli("send-text", "gizli metin", "--to", "Laptop")
            self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_mismatch"))
            self.assertTrue(wait_until(lambda: len(log) >= 2, timeout=5))
        self.assertEqual(len(log), 2, "two connections, nothing received on either")
        self.assertNotIn("gizli metin", json.dumps(log, ensure_ascii=False))

    def test_an_impostor_that_declines_encryption_receives_nothing(self) -> None:
        self.trust_pinned()
        log: list = []
        with FakeReceiver(self.impostor(log, encrypt=False)) as fake:
            path = write_file(os.path.join(fresh_dir(), "gizli.txt"), b"secret")
            code, lines = run_cli("send", path, "--to", f"127.0.0.1:{fake.port}")
            self.assertTrue(wait_until(lambda: log, timeout=5))
            code_text, lines_text = run_cli("send-text", "gizli", "--to", f"127.0.0.1:{fake.port}")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "encryption_required"))
        self.assertEqual((code_text, lines_text[-1]["error"]["code"]), (1, "encryption_required"))
        self.assertEqual(log[0], None, "plain text is never sent")

    def test_a_real_receiver_with_encryption_off_is_refused(self) -> None:
        self.trust_pinned()
        self.loop.config.config["advanced"]["encryption_enabled"] = False
        path = write_file(os.path.join(self.loop.source_dir, "a.txt"), b"a")
        code, lines = run_cli("send", path, "--to", self.target)
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "encryption_required"))
        self.assertIn("encryption", lines[-1]["error"]["message"])
        self.loop.settle()
        self.assertEqual(self.loop.list_downloads(), [])

    def test_first_send_pins_the_certificate_only_with_pin_and_says_so(self) -> None:
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.1")  # eski kayıt: sertifika sabitlenmemiş
        code, lines = run_cli("send-text", "ilk", "--to", self.target)
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_not_pinned"), "never pins by default")
        self.assertNotIn("cert_sha256", self.trusted_file()[0])
        code, lines = run_cli("send-text", "ilk", "--to", self.target, "--pin")
        self.assertEqual(code, 0, lines[-1])
        self.assertTrue(lines[-1]["identity_pinned_now"])
        self.assertEqual(self.trusted_file()[0]["cert_sha256"], self.own_cert())
        code, lines = run_cli("send-text", "ikinci", "--to", self.target)
        self.assertEqual(code, 0, lines[-1])
        self.assertFalse(lines[-1]["identity_pinned_now"])
        log: list = []
        with FakeReceiver(self.impostor(log)) as fake:
            code, lines = run_cli("send-text", "üçüncü", "--to", f"127.0.0.1:{fake.port}")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_mismatch"), "pinned from now on")

    def test_a_cli_send_never_adds_or_renames_trusted_devices(self) -> None:
        self.trust_pinned_self("Laptop", "127.0.0.8")
        self.responder("Laptop (keşif adı)", self.local_fp, self.loop.server.port)
        code, lines = run_cli("send-text", "selam", "--to", "laptop")
        self.assertEqual(code, 0, lines[-1])
        records = self.trusted_file()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["device_name"], "Laptop", "the name is never taken from discovery")
        self.assertEqual(records[0]["ip"], "127.0.0.1", "the address is updated after verification")

    def test_a_device_removed_meanwhile_is_not_added_back(self) -> None:
        from src.core.client import PeerIdentityMismatch, TCPClient
        from src.core.transfer import TransferManager

        def handler(conn):
            conn.accept_tls(THIRD_FP)
            conn.recv()

        crypto.clear_trusted_devices()  # kullanıcı cihazı az önce sildi
        with FakeReceiver(handler) as fake:
            with self.assertRaises(PeerIdentityMismatch) as caught:
                TCPClient(TransferManager()).verify_identity("127.0.0.1", fake.port, frozenset({THIRD_FP}))
        self.assertEqual(caught.exception.reason, "not_trusted")
        self.assertEqual(self.trusted_file(), [])

    def test_the_window_pins_on_first_tls_session_and_refuses_a_changed_certificate(self) -> None:
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.1")
        path = write_file(os.path.join(self.loop.source_dir, "pencere.txt"), b"w")
        transfer = self.loop.send(path)
        self.assertTrue(self.loop.wait_send(transfer))
        self.loop.settle()
        self.assertTrue(transfer.is_complete, transfer.error_message)
        self.assertEqual(self.trusted_file()[0]["cert_sha256"], self.own_cert(), "pinned by the window (TOFU)")

        crypto.clear_trusted_devices()
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.1", cert_sha256="00" * 32)
        path = write_file(os.path.join(self.loop.source_dir, "degisti.txt"), b"x")
        transfer = self.loop.send(path)
        self.assertTrue(self.loop.wait_send(transfer))
        self.loop.settle()
        self.assertFalse(transfer.is_complete)
        self.assertIn("kimliği değişti", transfer.error_message)
        self.assertNotIn("degisti.txt", self.loop.list_downloads())
        self.assertEqual(self.trusted_file()[0]["cert_sha256"], "00" * 32, "an existing pin is never replaced")

    def test_window_transfers_without_encryption_keep_working_for_unpinned_devices(self) -> None:
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.1")  # sertifikası hiç sabitlenmemiş
        self.loop.config.config["advanced"]["encryption_enabled"] = False
        path = write_file(os.path.join(self.loop.source_dir, "duz.txt"), b"plain")
        transfer = self.loop.send(path)
        self.assertTrue(self.loop.wait_send(transfer))
        self.loop.settle()
        self.assertTrue(transfer.is_complete, transfer.error_message)

    def test_a_failure_keeps_no_traceback(self) -> None:
        from src.core.client import SendFailure
        from src.models.transfer import TransferDirection

        path = write_file(os.path.join(self.loop.source_dir, "x.txt"), b"x")
        failed = self.loop.send_mgr.create_transfer(path, "127.0.0.1", "Yok", TransferDirection.SEND,
                                                    device_port=support.free_port())
        self.loop.send_mgr.queue_transfer(failed)
        self.loop.client.send_file(failed)
        self.assertTrue(self.loop.wait_send(failed))
        self.assertIsInstance(failed.failure, SendFailure)
        self.assertFalse(hasattr(failed.failure, "__traceback__"), "no exception (and its frames) is kept")
        self.assertEqual(cli._failure_code(failed.failure), "unreachable")


# --------------------------------------------------------------------------------------------- iptal ve çıktı sırası
class CancelTests(CliTestCase):
    def test_a_cancel_during_the_handshake_is_not_overwritten(self) -> None:
        """Pencere de: el sıkışma sürerken iptal edilen gönderim, onay gelince yine de gitmez."""
        from src.core.client import TCPClient
        from src.core.transfer import TransferManager
        from src.models.transfer import TransferDirection, TransferStatus

        got_handshake, release, after_ack = threading.Event(), threading.Event(), []

        def handler(conn):
            conn.recv()
            got_handshake.set()
            release.wait(10)
            conn.send(Protocol.create_handshake_ack(self.local_fp, False, Protocol.PROTO_VERSION,
                                                    Protocol.LOCAL_FEATURES))
            after_ack.append(conn.recv()[0])

        manager = TransferManager()
        client = TCPClient(manager)
        client._retry_delays = ()
        path = write_file(os.path.join(fresh_dir(), "a.txt"), b"a")
        with FakeReceiver(handler) as fake:
            transfer = manager.create_transfer(path, "127.0.0.1", "X", TransferDirection.SEND, device_port=fake.port)
            manager.queue_transfer(transfer)
            client.send_file(transfer)
            self.assertTrue(got_handshake.wait(5))
            manager.cancel_transfer(transfer.transfer_id)
            release.set()
            self.assertTrue(wait_until(lambda: after_ack, timeout=10))
            self.assertTrue(wait_until(lambda: client.active_send_count() == 0, timeout=5))
        self.assertEqual(after_ack, [None], "no FILE_INFO after the cancel")
        self.assertEqual(transfer.status, TransferStatus.CANCELLED)

    def test_cancelled_transfers_never_go_back_to_connecting(self) -> None:
        from src.models.transfer import Transfer, TransferDirection, TransferStatus

        transfer = Transfer("t1", __file__, "f.py", 10, "127.0.0.1", "X", TransferDirection.SEND)
        transfer.cancel()
        self.assertFalse(transfer.advance(TransferStatus.CONNECTING))
        transfer.start()
        self.assertEqual(transfer.status, TransferStatus.CANCELLED)

    def test_no_line_after_the_tracker_is_closed(self) -> None:
        writer = cli_io.ListWriter()
        ctx = mock.Mock()
        ctx.progress.side_effect = lambda **fields: writer.lines.append(fields)
        item = {"index": 1, "path": "a", "relative_path": None, "size": 10}
        plan = cli._Plan("127.0.0.1", 1, frozenset(), None, True, [])
        tracker = cli._SendTracker(ctx, [item], plan)
        transfer = mock.Mock(transfer_id="t", bytes_transferred=5, filesize=10, progress=50.0, speed=1,
                             estimated_time_remaining=1, is_complete=False)
        tracker.register(transfer, item)
        tracker.on_progress(transfer)
        self.assertEqual(len(writer.lines), 1)
        tracker.close()
        tracker.on_progress(transfer)
        tracker.on_complete(transfer)
        self.assertEqual(len(writer.lines), 1)
        self.assertEqual(tracker.records, {})

    def test_the_cancel_wait_aborts_a_stuck_send(self) -> None:
        from src.models.transfer import TransferStatus

        transfer = mock.Mock(is_active=True, status=TransferStatus.TRANSFERRING, transfer_id="t")
        manager = mock.Mock()
        manager.cancel_transfer.side_effect = lambda _id: setattr(transfer, "is_active", False)
        aborted = []
        client = mock.Mock()
        client.active_send_count.side_effect = lambda: 0 if aborted else 1
        client.is_sending.return_value = True
        client.abort.side_effect = lambda t: aborted.append(t)
        tracker = mock.Mock(transfers=lambda: [transfer])
        tracker.done.is_set.return_value = False
        tracker.done.wait.side_effect = lambda _t: time.sleep(0.05)
        started = time.monotonic()
        with mock.patch.object(cli, "ABORT_GRACE", 0.3):
            interrupted, timed_out = cli._wait_for_transfers(mock.Mock(), manager, client, tracker, 0.2)
        self.assertEqual((interrupted, timed_out), (False, True))
        self.assertEqual(aborted, [transfer])
        self.assertLess(time.monotonic() - started, 3)
        tracker.close.assert_called_once()


# --------------------------------------------------------------------------------------------- güven deposu
class TrustStoreSafetyTests(CliTestCase):
    def write_store(self) -> bytes:
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.1")
        with open(crypto._trust_path(), "rb") as handle:
            return handle.read()

    def test_an_unreadable_store_is_never_saved_over(self) -> None:
        before = self.write_store()
        with mock.patch.object(crypto.json, "load", side_effect=PermissionError(13, "locked")), \
                mock.patch.object(crypto, "STRICT_READ_RETRIES", (0.0, 0.0)):
            self.assertFalse(crypto.trust_device(THIRD_FP, "Yeni", "127.0.0.3"))
            with self.assertRaises(crypto.TrustStoreUnavailable):
                crypto.confirm_trusted_peer(OTHER_FP, "11" * 32, "127.0.0.1")
            with self.assertRaises(crypto.TrustStoreUnavailable):
                crypto.list_trusted_devices(strict=True)
            self.assertEqual(crypto.list_trusted_devices(), [], "plain readers still get an empty list")
            code, lines = run_cli("devices", "--wait", "0")
            self.assertEqual((code, lines[-1]["error"]["code"]), (1, "trust_store_unreadable"))
            code, lines = run_cli("status")
            self.assertEqual((code, lines[-1]["trusted_devices"]), (0, None))
        with open(crypto._trust_path(), "rb") as handle:
            self.assertEqual(handle.read(), before, "the trusted devices are not wiped")

    def test_a_corrupt_store_that_cannot_be_backed_up_is_not_saved_over(self) -> None:
        path = crypto._trust_path()
        with open(path, "wb") as handle:
            handle.write(b'{"devices": [')
        self.addCleanup(lambda: [os.remove(p) for p in glob.glob(path + "*") if os.path.isfile(p)])
        with mock.patch.object(crypto, "backup_corrupt_file", return_value=None):
            self.assertFalse(crypto.trust_device(THIRD_FP, "Yeni", "127.0.0.3"))
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), b'{"devices": [')

    def test_replace_retries_a_sharing_violation(self) -> None:
        from src.utils import fileio

        calls = []
        real = os.replace

        def flaky(src, dst):
            calls.append(src)
            if len(calls) < 3:
                raise PermissionError(13, "in use", dst, 32)
            return real(src, dst)

        target = os.path.join(fresh_dir(), "x.json")
        with mock.patch.object(fileio.os, "replace", flaky), mock.patch.object(fileio, "is_windows",
                                                                               return_value=True):
            fileio.atomic_write_json(target, {"a": 1})
        self.assertEqual(len(calls), 3)
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"a": 1})
        with mock.patch.object(fileio.os, "replace", side_effect=PermissionError(13, "denied", target, 5)), \
                mock.patch.object(fileio, "is_windows", return_value=True), \
                mock.patch.object(fileio.time, "sleep") as sleep:
            with self.assertRaises(PermissionError):
                fileio.atomic_write_json(target, {"a": 2})
        self.assertEqual(sleep.call_count, 9)

    def test_pin_helpers(self) -> None:
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.1")
        self.assertFalse(crypto.pin_conflicts(OTHER_FP, "11" * 32), "nothing pinned yet")
        self.assertEqual(crypto.confirm_trusted_peer(OTHER_FP, "11" * 32, "127.0.0.4"), "not_pinned")
        self.assertNotIn("cert_sha256", crypto.find_trusted(OTHER_FP), "nothing is pinned without allow_pin")
        self.assertEqual(crypto.find_trusted(OTHER_FP)["ip"], "127.0.0.1", "and nothing is written")
        self.assertEqual(crypto.confirm_trusted_peer(OTHER_FP, "11" * 32, "127.0.0.4", allow_pin=True), "pinned")
        self.assertEqual(crypto.confirm_trusted_peer(OTHER_FP, "11" * 32, "127.0.0.5"), "verified")
        self.assertEqual(crypto.confirm_trusted_peer(OTHER_FP, "22" * 32, "127.0.0.6"), "mismatch")
        self.assertEqual(crypto.confirm_trusted_peer(THIRD_FP, "11" * 32, "127.0.0.6"), "missing")
        record = crypto.find_trusted(OTHER_FP)
        self.assertEqual((record["ip"], record["device_name"], record["cert_sha256"]),
                         ("127.0.0.5", "Laptop", "11" * 32))
        self.assertTrue(crypto.pin_conflicts(OTHER_FP, "22" * 32))
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.1", cert_sha256="33" * 32)
        self.assertEqual(crypto.find_trusted(OTHER_FP)["cert_sha256"], "11" * 32, "a pin is never replaced")
        self.assertEqual(len(self.trusted_file()), 1)


# --------------------------------------------------------------------------------------------- sabit sertifika zorunlu
class PinRequiredTests(CliTestCase):
    """Komut satırı sabitlenmemiş bir kimliği varsayılan olarak doğrulamaz ve SABİTLEMEZ (kimlik keşifte herkese
    duyurulur): ilk gönderimde bir taklitçi kabul edilip sertifikası sabitlenseydi gerçek cihaz sonra reddedilirdi."""

    def setUp(self) -> None:
        super().setUp()
        self.loop = Loopback()
        self.encrypt(self.loop)
        self.received: list = []
        self.loop.server.on_text_received = lambda message: self.received.append(message.text)
        self.loop.start()
        self.addCleanup(self.loop.stop)
        self.target = f"127.0.0.1:{self.loop.server.port}"
        self.attacker_identity = make_identity()

    def counting_receiver(self, log: list, identity=None) -> FakeReceiver:
        """Güvenilen 'Laptop'un (bu PC'nin kimliği) kimliğini iddia eden alıcı; `identity` verilirse kendi sertifikası."""
        def handler(conn):
            conn.accept_tls(self.local_fp, identity=identity)
            msg_type, data = conn.recv()
            log.append(msg_type.value if msg_type else None)
        fake = FakeReceiver(handler)
        self.addCleanup(fake.stop)
        return fake

    def test_an_unpinned_device_is_refused_before_connecting(self) -> None:
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.1")
        before = self.trusted_file()
        log: list = []
        fake = self.counting_receiver(log)
        self.responder("Laptop", self.local_fp, fake.port)
        path = write_file(os.path.join(fresh_dir(), "gizli.txt"), b"secret")
        for argv in (("send", path, "--to", f"127.0.0.1:{fake.port}"), ("send", path, "--to", "Laptop"),
                     ("send", path, "--to", "127.0.0.1"), ("send-text", "gizli", "--to", f"127.0.0.1:{fake.port}"),
                     ("send-text", "gizli", "--to", "laptop")):
            with self.subTest(argv=argv):
                code, lines = run_cli(*argv)
                self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_not_pinned"), lines[-1])
                message = lines[-1]["error"]["message"]
                self.assertIn("--pin", message)
                self.assertIn("window", message)
                self.assertEqual(lines[-1]["device"]["id"], self.local_fp[:12])
        self.assertEqual(fake.connections, 0, "nothing connects, so nothing can be sent")
        self.assertEqual(_LoopbackDiscovery.scans, [], "refused before searching the network too")
        self.assertEqual(self.trusted_file(), before, "nothing is pinned or rewritten")

    def test_pin_trusts_on_first_use_and_reports_it(self) -> None:
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.1")
        path = write_file(os.path.join(self.loop.source_dir, "ilk.txt"), b"first")
        code, lines = run_cli("send", path, "--to", self.target, "--pin")
        self.assertEqual(code, 0, lines[-1])
        self.assertTrue(lines[-1]["identity_pinned_now"])
        self.assertEqual(self.trusted_file()[0]["cert_sha256"], self.own_cert())
        path = write_file(os.path.join(self.loop.source_dir, "ikinci.txt"), b"second")
        code, lines = run_cli("send", path, "--to", "127.0.0.1:%d" % self.loop.server.port)
        self.assertEqual(code, 0, lines[-1])
        self.assertFalse(lines[-1]["identity_pinned_now"], "pinned before: verified, not pinned again")
        code, lines = run_cli("send-text", "selam", "--to", self.target, "--pin")
        self.assertEqual(code, 0, lines[-1])
        self.assertFalse(lines[-1]["identity_pinned_now"], "--pin on a pinned device only verifies")
        self.loop.settle()
        self.assertEqual(self.loop.list_downloads(), ["ikinci.txt", "ilk.txt"])
        self.assertEqual(self.received, ["selam"])

    def test_an_impostor_cannot_get_an_unpinned_device_pinned(self) -> None:
        """Saldırı: güvenilen ama sabitlenmemiş 'Laptop'un kimliğini kopyalayan cihaz. Varsayılan gönderim ona hiçbir şey
        göndermez ve sertifikasını sabitlemez; gerçek cihaz sonra --pin ile (ya da pencereden) sabitlenebilir."""
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.8")
        log: list = []
        impostor = self.counting_receiver(log, identity=self.attacker_identity)
        path = write_file(os.path.join(fresh_dir(), "gizli.txt"), b"secret")
        code, lines = run_cli("send", path, "--to", f"127.0.0.1:{impostor.port}")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_not_pinned"))
        code, lines = run_cli("send-text", "gizli", "--to", f"127.0.0.1:{impostor.port}")
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_not_pinned"))
        self.assertEqual((impostor.connections, log), (0, []))
        self.assertNotIn("cert_sha256", self.trusted_file()[0])
        path = write_file(os.path.join(self.loop.source_dir, "gercek.txt"), b"real")
        code, lines = run_cli("send", path, "--to", self.target, "--pin")
        self.assertEqual(code, 0, lines[-1])
        self.assertEqual(self.trusted_file()[0]["cert_sha256"], self.own_cert(), "the real device's certificate")

    def test_ip_port_without_a_record_accepts_only_pinned_devices(self) -> None:
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.8")  # sabitlenmemiş, başka adreste
        self.trust_pinned_other("Masaüstü", "127.0.0.9")
        path = write_file(os.path.join(self.loop.source_dir, "a.txt"), b"a")
        code, lines = run_cli("send", path, "--to", self.target)
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_not_pinned"), lines[-1])
        self.assertIn("'Laptop'", lines[-1]["error"]["message"], "the device that answered is named")
        self.assertEqual(lines[-1]["files"][0]["error_code"], "identity_not_pinned")
        self.loop.settle()
        self.assertEqual(self.loop.list_downloads(), [])
        self.assertNotIn("cert_sha256", crypto.find_trusted(self.local_fp))
        code, lines = run_cli("send", path, "--to", self.target, "--pin")
        self.assertEqual(code, 0, lines[-1])
        self.assertTrue(lines[-1]["identity_pinned_now"])
        self.assertEqual(lines[-1]["device"]["id"], self.local_fp[:12])
        self.assertEqual(crypto.find_trusted(self.local_fp)["cert_sha256"], self.own_cert())
        self.assertEqual(crypto.find_trusted(OTHER_FP)["cert_sha256"], OTHER_CERT, "the other pin is untouched")
        self.loop.settle()
        self.assertEqual(self.loop.list_downloads(), ["a.txt"])

    def test_pin_needs_an_unambiguous_target(self) -> None:
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.8")
        crypto.trust_device(OTHER_FP, "Masaüstü", "127.0.0.9")
        before = self.trusted_file()
        log: list = []
        fake = self.counting_receiver(log)
        path = write_file(os.path.join(fresh_dir(), "a.txt"), b"a")
        for flags in ((), ("--pin",)):
            with self.subTest(flags=flags):
                code, lines = run_cli("send", path, "--to", f"127.0.0.1:{fake.port}", *flags)
                self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_not_pinned"))
                self.assertEqual({c["id"] for c in lines[-1]["candidates"]}, {self.local_fp[:12], OTHER_FP[:12]})
                self.assertIn("name or id", lines[-1]["error"]["message"])
        self.assertEqual(fake.connections, 0)
        self.assertEqual(self.trusted_file(), before)
        code, lines = run_cli("send", path, "--to", "Laptop", "--pin")  # adıyla belirsiz değil: ağda aranır
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "device_offline"))

    def test_identity_pinned_now_survives_a_retry(self) -> None:
        """İlk deneme sertifikayı sabitler ve bağlantı kopar; yeniden deneme yalnızca doğrular: sonuç yine true."""
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.1")
        attempts: list = []

        def handler(conn):
            attempts.append(1)
            conn.accept_tls(self.local_fp)
            _msg_type, info = conn.recv()  # FILE_INFO
            if len(attempts) == 1:
                return  # sabitlendi; bağlantı kopar (yeniden denenir)
            transfer_id = info.get("transfer_id", "")
            conn.send(Protocol.create_file_info_ack(transfer_id, True))
            while True:
                msg_type, data = conn.recv()
                if msg_type == MessageType.CHUNK_DATA:
                    conn.recv_chunk_payload()
                    conn.send(Protocol.create_chunk_ack(transfer_id, data.get("chunk_index", 0)))
                elif msg_type == MessageType.TRANSFER_COMPLETE:
                    conn.send(Protocol.create_transfer_complete_ack(transfer_id, True))
                    return
                else:
                    return

        def one_retry(manager):
            client = self._client(manager)
            client._retry_delays = (0.2,)
            return client

        with FakeReceiver(handler) as fake, mock.patch.object(cli, "_new_client", one_retry):
            path = write_file(os.path.join(fresh_dir(), "a.bin"), make_bytes(50_000))
            code, lines = run_cli("send", path, "--to", f"127.0.0.1:{fake.port}", "--pin")
        self.assertEqual(code, 0, lines[-1])
        self.assertEqual(len(attempts), 2, "the first attempt dropped and was retried")
        self.assertTrue(lines[-1]["identity_pinned_now"], "the pin made by the first attempt is still reported")

    def test_an_unreadable_store_while_verifying_is_retried(self) -> None:
        from src.core import client as client_module

        self.trust_pinned_self("Laptop")
        real = client_module.confirm_trusted_peer
        calls: list = []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise crypto.TrustStoreUnavailable("kilitli")
            return real(*args, **kwargs)

        def one_retry(manager):
            client = self._client(manager)
            client._retry_delays = (0.2,)
            return client

        path = write_file(os.path.join(self.loop.source_dir, "kilit.txt"), b"k")
        with mock.patch.object(client_module, "confirm_trusted_peer", flaky), \
                mock.patch.object(cli, "_new_client", one_retry):
            code, lines = run_cli("send", path, "--to", self.target)
        self.assertEqual(code, 0, lines[-1])
        # teklif oturumu (kilitli liste: yeniden denendi) + yeniden denemesi + dosya oturumu: her biri doğrulanır
        self.assertEqual(len(calls), 3)
        self.loop.settle()
        self.assertEqual(self.loop.list_downloads(), ["kilit.txt"])

    def test_retry_policy(self) -> None:
        from src.core.client import (
            CertificateChangeDeclined, PeerIdentityMismatch, PinnedPeerNotEncrypted, TCPClient,
        )
        from src.core.transfer import TransferManager
        from src.models.transfer import Transfer, TransferDirection

        client = TCPClient(TransferManager())
        transfer = Transfer("t1", __file__, "f.py", 10, "127.0.0.1", "X", TransferDirection.SEND)
        self.assertTrue(client._is_retryable(crypto.TrustStoreUnavailable("kilitli"), transfer))
        for error in (PinnedPeerNotEncrypted(), CertificateChangeDeclined(), PeerIdentityMismatch(None, "not_pinned")):
            with self.subTest(error=type(error).__name__):
                self.assertFalse(client._is_retryable(error, transfer))


# --------------------------------------------------------------------------------------------- güven deposu: dayanıklılık
class TrustStoreRobustnessTests(CliTestCase):
    def test_a_strict_read_retries_a_locked_file(self) -> None:
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.1")
        real = crypto._read_trust_file
        calls: list = []

        def locked_twice(path):
            calls.append(path)
            if len(calls) == 1:
                raise PermissionError(13, "locked", path)
            if len(calls) == 2:
                raise OSError(0, "sharing violation", path, 32)
            return real(path)

        with mock.patch.object(crypto, "_read_trust_file", locked_twice), \
                mock.patch.object(crypto, "STRICT_READ_RETRIES", (0.01, 0.01, 0.01)):
            devices = crypto.list_trusted_devices(strict=True)
        self.assertEqual([d["fingerprint"] for d in devices], [OTHER_FP])
        self.assertEqual(len(calls), 3)

    def test_only_transient_errors_are_retried_and_only_by_strict_readers(self) -> None:
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.1")
        for strict, error, expected_calls in ((True, OSError(5, "I/O error"), 1),
                                              (False, PermissionError(13, "locked"), 1),
                                              (True, PermissionError(13, "locked"), 4)):
            with self.subTest(strict=strict, error=error):
                calls: list = []

                def failing(path, error=error):
                    calls.append(path)
                    raise error

                with mock.patch.object(crypto, "_read_trust_file", failing), \
                        mock.patch.object(crypto, "STRICT_READ_RETRIES", (0.0, 0.0, 0.0)):
                    if strict:
                        with self.assertRaises(crypto.TrustStoreUnavailable):
                            crypto.list_trusted_devices(strict=True)
                    else:
                        self.assertEqual(crypto.list_trusted_devices(), [])
                self.assertEqual(len(calls), expected_calls)

    def test_confirming_a_peer_writes_only_when_something_changed(self) -> None:
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.4", cert_sha256=OTHER_CERT)
        crypto.trust_device(THIRD_FP, "Masaüstü", "127.0.0.6")
        real = crypto._save_trust
        saves: list = []

        def counting(data):
            saves.append(1)
            return real(data)

        with mock.patch.object(crypto, "_save_trust", counting):
            for _ in range(5):  # aynı adresten ardışık bağlantılar (ör. klasördeki her dosya)
                self.assertEqual(crypto.confirm_trusted_peer(OTHER_FP, OTHER_CERT, "127.0.0.4"), "verified")
            self.assertEqual(len(saves), 0, "nothing changed, nothing written")
            self.assertEqual(crypto.confirm_trusted_peer(OTHER_FP, OTHER_CERT, "127.0.0.5"), "verified")
            self.assertEqual(len(saves), 1, "the address changed")
            self.assertEqual(crypto.confirm_trusted_peer(OTHER_FP, "22" * 32, "127.0.0.7"), "mismatch")
            self.assertEqual(crypto.confirm_trusted_peer(THIRD_FP, "33" * 32, "127.0.0.6"), "not_pinned")
            self.assertEqual(len(saves), 1, "a refusal writes nothing")
            self.assertEqual(crypto.confirm_trusted_peer(THIRD_FP, "33" * 32, "127.0.0.6", allow_pin=True), "pinned")
            self.assertEqual(len(saves), 2, "a new pin is written")
        self.assertEqual(crypto.find_trusted(OTHER_FP)["ip"], "127.0.0.5")
        self.assertEqual(crypto.find_trusted(THIRD_FP)["cert_sha256"], "33" * 32)

    def test_a_new_pin_that_cannot_be_saved_is_not_reported_as_pinned(self) -> None:
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.4")
        with mock.patch.object(crypto, "_save_trust", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(crypto.TrustStoreUnavailable):
                crypto.confirm_trusted_peer(OTHER_FP, OTHER_CERT, "127.0.0.4", allow_pin=True)
        self.assertNotIn("cert_sha256", crypto.find_trusted(OTHER_FP))

    def test_repin_changes_only_that_record(self) -> None:
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.4", cert_sha256=OTHER_CERT)
        crypto.trust_device(THIRD_FP, "Masaüstü", "127.0.0.6", cert_sha256="33" * 32)
        self.assertTrue(crypto.repin_device(OTHER_FP.upper(), "44" * 32))
        self.assertEqual(crypto.find_trusted(OTHER_FP)["cert_sha256"], "44" * 32)
        self.assertEqual(crypto.find_trusted(THIRD_FP)["cert_sha256"], "33" * 32)
        self.assertFalse(crypto.repin_device("ef" * 32, "44" * 32), "no record is added")
        self.assertEqual(len(self.trusted_file()), 2)


# --------------------------------------------------------------------------------------------- keşif: veda ve iki adres
class DiscoveryExtrasTests(CliTestCase):
    def test_a_scan_says_goodbye_when_the_window_is_not_running(self) -> None:
        responder = self.responder("A", OTHER_FP, 40001)
        _LoopbackDiscovery().scan(timeout=0.5, unicast=["127.0.0.1"], farewell=True)
        self.assertTrue(wait_until(lambda: "goodbye" in responder.types, timeout=2), responder.types)
        responder.types.clear()
        _LoopbackDiscovery().scan(timeout=0.5, unicast=["127.0.0.1"], farewell=False)
        time.sleep(0.3)
        self.assertNotIn("goodbye", responder.types)

    def test_the_command_line_says_goodbye_only_without_the_window(self) -> None:
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.1")
        with mock.patch.object(cli, "_window_app_running", return_value=False):
            run_cli("devices", "--wait", "0.3")
        with mock.patch.object(cli, "_window_app_running", return_value=True):
            run_cli("devices", "--wait", "0.3")
        self.assertEqual(_LoopbackDiscovery.farewells, [True, False])

    def test_a_trusted_device_seen_at_two_addresses_is_trusted_at_both(self) -> None:
        crypto.trust_device(OTHER_FP, "Laptop", "127.0.0.1")
        self.responder("Laptop", OTHER_FP, 40001)
        self.responder("Laptop", OTHER_FP, 40002)
        code, lines = run_cli("devices", "--wait", "1")
        self.assertEqual(code, 0, lines[-1])
        rows = lines[-1]["devices"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["trusted"] and row["can_send"] and row["online"] for row in rows))
        self.assertEqual(sorted(row["port"] for row in rows), [40001, 40002])
        self.assertEqual({row["id"] for row in rows}, {OTHER_FP[:12]})


# --------------------------------------------------------------------------------------------- yardımcılar
class OfferTests(CliTestCase):
    """Gönderim teklifi: alıcı dosya listesini görür; kullanıcısı reddederse ya da yanıt vermezse hiçbir dosya gitmez."""

    def setUp(self) -> None:
        super().setUp()
        self.trust_pinned_self("Laptop")

    def offering_receiver(self, answer: tuple, log: list, delay: float = 0.0):
        """Teklifi bilen sahte alıcı: teklifi `log`a yazar, `delay` sn sonra `answer` = (kabul, gerekçe) döner."""
        def handler(conn):
            conn.accept_tls(self.local_fp, features=list(Protocol.LOCAL_FEATURES))
            msg_type, data = conn.recv()
            log.append((msg_type, data))
            if msg_type != MessageType.OFFER:
                return
            time.sleep(delay)
            conn.send(Protocol.create_offer_ack(data["offer_id"], answer[0], answer[1]))
        return handler

    def test_a_declined_offer_sends_nothing_and_says_so(self) -> None:
        from src.core import admission

        log: list = []
        folder = fresh_dir("teklif")
        write_file(os.path.join(folder, "Tatil", "a.jpg"), b"a" * 10)
        write_file(os.path.join(folder, "Tatil", "b.jpg"), b"b" * 20)
        loose = write_file(os.path.join(folder, "not.txt"), b"n" * 5)
        with FakeReceiver(self.offering_receiver((False, admission.DECLINED_TEXT), log, delay=1.4)) as fake:
            code, lines = run_cli("send", os.path.join(folder, "Tatil"), loose, "--to", f"127.0.0.1:{fake.port}")
            connections = fake.connections
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "declined_by_receiver"), lines[-1])
        self.assertEqual(lines[-1]["error"]["message"], "The receiver declined the transfer.")
        self.assertEqual(connections, 1, "only the offer: no file connection")
        self.assertEqual([f["status"] for f in lines[-1]["files"]], ["failed"] * 3)
        self.assertEqual({f["error_code"] for f in lines[-1]["files"]}, {"declined_by_receiver"})
        offer = log[0][1]
        self.assertEqual(log[0][0], MessageType.OFFER)
        self.assertEqual((offer["total_files"], offer["total_bytes"]), (3, 35), "one question for the whole send")
        self.assertEqual(sorted((i["name"], i["files"], i["folder"]) for i in offer["items"]),
                         [("Tatil", 2, True), ("not.txt", 1, False)])
        waiting = progress(lines, "waiting_for_receiver")
        self.assertEqual(len(waiting), 1, "the wait for the receiver's user is reported once")
        self.assertEqual(waiting[0]["files"], 3)

    def test_no_answer_and_unknown_reasons(self) -> None:
        from src.core import admission

        for reason, expected in ((admission.TIMEOUT_TEXT, "no_answer_from_receiver"),
                                 ("<b>Kendi metnim</b>", "declined_by_receiver")):
            with self.subTest(reason=reason):
                log: list = []
                path = write_file(os.path.join(fresh_dir(), "a.txt"), b"a")
                with FakeReceiver(self.offering_receiver((False, reason), log)) as fake:
                    code, lines = run_cli("send", path, "--to", f"127.0.0.1:{fake.port}")
                self.assertEqual((code, lines[-1]["error"]["code"]), (1, expected))
                self.assertNotIn("Kendi metnim", json.dumps(lines[-1], ensure_ascii=False),
                                 "the receiver's own words never reach the result")
                self.assertEqual(progress(lines, "waiting_for_receiver"), [], "a quick answer is not a wait")

    def test_an_accepted_offer_carries_its_id_to_every_file(self) -> None:
        loop = Loopback(accept_anyone=False)
        self.encrypt(loop)
        loop.start()
        self.addCleanup(loop.stop)
        crypto.trust_device(self.local_fp, "Laptop", "127.0.0.1", cert_sha256=self.own_cert(), auto_accept=True)
        asked: list = []
        loop.server.on_device_approval = asked.append
        seen: list = []
        real = Protocol.create_file_info

        def spy(*args, **kwargs):
            seen.append(kwargs.get("offer_id"))
            return real(*args, **kwargs)

        folder = fresh_dir("kabul")
        write_file(os.path.join(folder, "K", "1.txt"), b"1")
        write_file(os.path.join(folder, "K", "2.txt"), b"22")
        with mock.patch.object(Protocol, "create_file_info", side_effect=spy):
            code, lines = run_cli("send", os.path.join(folder, "K"), "--to", f"127.0.0.1:{loop.server.port}")
        self.assertEqual(code, 0, lines[-1])
        self.assertEqual(asked, [], "a trusted device with auto-accept is not asked")
        self.assertEqual(len(seen), 2)
        self.assertTrue(seen[0] and seen[0] == seen[1], "both files belong to the accepted offer")
        loop.settle()
        self.assertEqual(loop.list_downloads(), ["K/1.txt", "K/2.txt"])

    def test_devices_shows_auto_accept(self) -> None:
        crypto.trust_device(OTHER_FP, "Sorar", "127.0.0.5", auto_accept=False)
        code, lines = run_cli("devices", "--wait", "0")
        self.assertEqual(code, 0)
        rows = {row["name"]: row for row in lines[-1]["devices"]}
        self.assertIs(rows["Laptop"]["auto_accept"], True, "old and new records accept without asking by default")
        self.assertIs(rows["Sorar"]["auto_accept"], False)


class FolderPathsTests(unittest.TestCase):
    def test_folder_relative_paths_start_with_the_folder_name(self) -> None:
        from src.utils.helpers import folder_relative_paths

        root = os.path.join(fresh_dir(), "Kök")
        a = write_file(os.path.join(root, "a.txt"), b"a")
        b = write_file(os.path.join(root, "x", "y", "b.txt"), b"b")
        self.assertEqual(folder_relative_paths(root), {a: "Kök/a.txt", b: "Kök/x/y/b.txt"})


# --------------------------------------------------------------------------------------------- alt süreç: main.py --cli
_PROBE_SCRIPT = r"""
import json, os, runpy, sys
root = os.environ["TT_CLI_ROOT"]
sys.path.insert(0, root)
sys.argv = [os.path.join(root, "main.py"), "--cli"] + json.loads(os.environ["TT_CLI_ARGS"])
code = None
try:
    runpy.run_path(os.path.join(root, "main.py"), run_name="__main__")
except SystemExit as exc:
    code = exc.code
mods = sys.modules
report = {
    "code": code,
    "widgets": "PyQt6.QtWidgets" in mods, "gui": "PyQt6.QtGui" in mods, "core": "PyQt6.QtCore" in mods,
    "app": None,
    "forbidden": sorted(m for m in ("src.app", "src.gui", "src.gui.main_window", "src.gui.tray_icon",
                                    "src.utils.tektik", "src.utils.self_update", "src.utils.updater",
                                    "src.utils.update_installer", "src.utils.startup", "src.utils.notify",
                                    "src.utils.crashlog", "src.utils.theme", "src.core.server") if m in mods),
}
if report["core"]:
    from PyQt6.QtCore import QCoreApplication
    report["app"] = QCoreApplication.instance() is not None
with open(os.environ["TT_CLI_REPORT"], "w", encoding="utf-8") as fh:
    json.dump(report, fh)
sys.exit(code)
"""


class MainEntryTests(unittest.TestCase):
    """Gerçek giriş noktası alt süreçte, borulu stdout ile (bir ajanın çağırdığı gibi); kullanıcı dizinleri ayrı."""

    def _run(self, *argv: str) -> tuple[int, list[dict], dict, bytes]:
        base = fresh_dir("entry")
        report = os.path.join(base, "report.json")
        env = dict(os.environ, TT_CLI_ROOT=str(ROOT), TT_CLI_ARGS=json.dumps(list(argv)), TT_CLI_REPORT=report,
                   APPDATA=os.path.join(base, "roaming"), LOCALAPPDATA=os.path.join(base, "local"),
                   TEMP=os.path.join(base, "temp"), TMP=os.path.join(base, "temp"))
        for key in ("APPDATA", "LOCALAPPDATA", "TEMP"):
            os.makedirs(env[key], exist_ok=True)
        proc = subprocess.run([sys.executable, "-B", "-c", _PROBE_SCRIPT], capture_output=True, env=env, timeout=180,
                              cwd=base, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        lines = [json.loads(line) for line in proc.stdout.decode("ascii").splitlines()]
        with open(report, encoding="utf-8") as handle:
            return proc.returncode, lines, json.load(handle), proc.stdout

    def assertNoWindowStack(self, report: dict) -> None:
        self.assertFalse(report["widgets"], "PyQt6.QtWidgets must not be imported in the CLI branch")
        self.assertFalse(report["gui"], "PyQt6.QtGui must not be imported in the CLI branch")
        self.assertIn(report["app"], (None, False), "no Q(Core)Application is created")
        self.assertEqual(report["forbidden"], [], "no window/tray/Katılımsız/update/autostart/receiver module")

    def test_version_help_status_devices(self) -> None:
        for argv, core_expected in ((("version",), False), (("help", "send"), False), (("status",), None),
                                    (("devices", "--wait", "0"), None)):
            with self.subTest(argv=argv):
                code, lines, report, raw = self._run(*argv)
                self.assertEqual(code, 0, lines)
                self.assertEqual(len(lines), 1)
                self.assertTrue(lines[0]["ok"])
                self.assertNotIn(b"\r\n", raw, "JSON Lines end with LF")
                self.assertNoWindowStack(report)
                if core_expected is not None:
                    self.assertEqual(report["core"], core_expected)

    def test_exit_codes(self) -> None:
        code, lines, report, _ = self._run("bogus")
        self.assertEqual((code, lines[-1]["error"]["code"]), (2, "unknown_command"))
        code, lines, report, _ = self._run("send", __file__, "--to", "Nobody")
        self.assertEqual((code, lines[-1]["error"]["code"]), (2, "device_not_found"))
        self.assertNoWindowStack(report)

    def test_main_script_without_cli_still_imports_the_window(self) -> None:
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        guard = source.index('argv[1] == "--cli"')
        self.assertLess(guard, source.index("from PyQt6.QtWidgets import QApplication"))
        self.assertLess(guard, source.index("from src.app import Application"))


if __name__ == "__main__":
    unittest.main()
