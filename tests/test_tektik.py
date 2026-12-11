"""Katılımsız kurulum / kaldırma (ortak modül; dört uygulamada aynı test).

Gerçek: dosya kopyalama, .lnk kısayolu (COM), süreç algılama, kapanınca silme (gizli cmd). Sahte: kayıt defteri
(sözlük) ve programı açma. Sistemde kalıcı hiçbir şey değişmez: her şey geçici klasörlerde.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:  # the app's test support where it has one (FlexiKey: the guard that blocks real registry writes; Lumina: _guard)
    import _support  # noqa: F401
except ImportError:
    try:
        import _guard  # noqa: F401
    except ImportError:
        pass

try:
    from src.utils import tektik
except ImportError:  # Lumina
    from app.core import tektik

WIN = sys.platform == "win32"


def fake_exe(path: Path, tag: bytes) -> Path:
    """Gerçek bir PE (kısayol yalnızca geçerli bir programı gösterebilir) + sürümü ayırt eden ek bayt."""
    path.parent.mkdir(parents=True, exist_ok=True)
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    path.write_bytes((system32 / "PING.EXE").read_bytes() + tag)
    return path


class FakeSystem(tektik.WinSystem):
    def __init__(self, busy_rounds=0):
        self.uninstall_keys, self.run, self.launched, self.deleted = {}, {}, [], []
        self.busy_rounds = busy_rounds
        self.busy_checks = []

    def read_uninstall(self, name):
        return self.uninstall_keys.get(name)

    def write_uninstall(self, name, values):
        self.uninstall_keys.setdefault(name, {}).update(values)

    def delete_uninstall(self, name):
        self.uninstall_keys.pop(name, None)

    def run_values(self):
        return dict(self.run)

    def delete_run(self, name):
        self.run.pop(name, None)

    def running(self, folders):
        self.busy_checks.append(list(folders))
        if self.busy_rounds:
            self.busy_rounds -= 1
            return [1234]
        return []

    def launch(self, exe, args):
        self.launched.append((Path(exe), list(args)))

    def delete_later(self, folders):
        self.deleted.append(list(folders))


class Answers:
    def __init__(self, *answers):
        self.answers, self.asked, self.told = list(answers), [], []

    def ui(self):
        return tektik.Ui(self.ask, self.told.append)

    def ask(self, text, yes, no):
        self.asked.append((text, yes, no))
        return self.answers.pop(0) if self.answers else True


class NameTests(unittest.TestCase):
    def test_install_names(self):
        for name in ("MediaCompressor-Katılımsız.exe", "MediaCompressor-Katılımsız (1).exe", "Lumina katılımsız.exe",
                     "FLEXIKEY-KATILIMSIZ.EXE", "TransferTCP-KATİLİMSİZ.exe", "PulseTray-Katilimsiz.exe",
                     r"C:\İndirilenler\PulseTray-Katılımsız(2).exe",
                     "MediaCompressor-Kat_l_ms_z.exe",  # a server's ASCII fallback name
                     "MediaCompressor-Kat.l.ms.z.exe",  # GitHub's asset name for non-ASCII letters
                     "MediaCompressor-TekTik.exe", "Lumina Tek Tık.exe"):  # the first name keeps working
            self.assertTrue(tektik.is_tektik_name(name), name)
        for name in ("MediaCompressor.exe", "Lumina-1.0.16.exe", "TekTi.exe", "Katılım.exe", "Katalog-msz.exe",
                     "Tektonik.exe"):
            self.assertFalse(tektik.is_tektik_name(name), name)

    def test_versions(self):
        v = tektik.version_tuple
        self.assertGreater(v("1.0.10"), v("1.0.9"))
        self.assertEqual(v("1.0.10"), v("1.0.10.0"))
        self.assertEqual(v(None), (0,))
        self.assertLess(v("1.0.9"), v("1.0.10-beta"))

    def test_inside_with_turkish_capital_i(self):
        d = Path("C:\\Users\\İbrahim\\AppData\\Local\\Programs\\App")
        self.assertTrue(tektik._inside("C:\\Users\\İbrahim\\AppData\\Local\\Programs\\App\\App.exe", d))
        self.assertTrue(tektik._inside("C:\\Users\\İbrahim\\AppData\\Local\\Programs\\App\\App.EXE --x", d))

    def test_odd_version_digits(self):
        self.assertEqual(tektik.version_tuple("1.²"), (1,))

    def test_inside(self):
        d = Path(r"C:\Users\x\AppData\Local\Programs\App")
        self.assertTrue(tektik._inside(r'"C:\Users\x\AppData\Local\Programs\App\App.exe" --tray', d))
        self.assertTrue(tektik._inside(r"c:\users\x\appdata\local\programs\app\App.exe --tray", d))
        self.assertFalse(tektik._inside(r'"C:\Users\x\Downloads\App.exe" --tray', d))
        self.assertFalse(tektik._inside(r'"C:\Users\x\AppData\Local\Programs\App2\App.exe"', d), "kardeş klasör değil")


@unittest.skipUnless(WIN, "Windows")
class FlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tektik-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.download = self.tmp / "Downloads" / "Demo-Katılımsız (1).exe"
        fake_exe(self.download, b"new-version")
        for d in ("Start", "Desktop"):
            (self.tmp / d).mkdir()
        self.s = tektik.Setup("Demo", "1.0.10", self.download, "Demo.App", self.tmp / "Programs" / "Demo",
                              self.tmp / "Start", self.tmp / "Desktop", (self.tmp / "cache",), "tr")

    def test_install_copies_makes_shortcuts_registers_and_opens_the_installed_copy(self):
        system, ans = FakeSystem(), Answers()
        self.assertTrue(tektik.install(self.s, system, ans.ui(), ["a.mp4"]))
        target = self.s.installed_exe
        self.assertEqual(target.read_bytes(), self.download.read_bytes())
        self.assertFalse(target.with_name("Demo.exe.yeni").exists())
        for lnk in self.s.shortcuts:
            self.assertTrue(lnk.is_file(), lnk)
            self.assertTrue(tektik._same(Path(tektik.shortcut_target(lnk)), target))
        entry = system.uninstall_keys["Demo"]
        self.assertEqual(entry["DisplayName"], "Demo")
        self.assertEqual(entry["DisplayVersion"], "1.0.10")
        self.assertEqual(entry["UninstallString"], f'"{target}" --kaldir')
        self.assertEqual(entry["QuietUninstallString"], f'"{target}" --kaldir --sessiz')
        self.assertEqual(entry["DisplayIcon"], f"{target},0")
        self.assertEqual(entry["InstallLocation"], str(self.s.install_dir))
        self.assertEqual((entry["NoModify"], entry["NoRepair"]), (1, 1))
        self.assertGreaterEqual(entry["EstimatedSize"], 1)
        self.assertRegex(entry["InstallDate"], r"^20\d{6}$")
        self.assertEqual(system.launched, [(target, ["a.mp4"])])
        self.assertEqual(ans.asked, [], "katılımsız: soru yok")

    def test_shortcut_carries_the_taskbar_id(self):
        tektik.install(self.s, FakeSystem(), Answers().ui())
        data = self.s.shortcuts[0].read_bytes()
        self.assertIn("Demo.App".encode("utf-16-le"), data, "AppUserModelID kısayolda")

    def test_a_newer_installed_version_is_kept_and_opened(self):
        system = FakeSystem()
        self.s.install_dir.mkdir(parents=True)
        fake_exe(self.s.installed_exe, b"newer")
        system.uninstall_keys["Demo"] = {"DisplayVersion": "1.0.11"}
        tektik.install(self.s, system, Answers().ui())
        self.assertTrue(self.s.installed_exe.read_bytes().endswith(b"newer"))
        self.assertEqual(system.uninstall_keys["Demo"], {"DisplayVersion": "1.0.11"})
        self.assertEqual(system.launched, [(self.s.installed_exe, [])])
        self.assertTrue(self.s.shortcuts[1].is_file(), "eksik kısayol yine yapılır")

    def test_same_or_older_installed_version_is_replaced(self):
        system = FakeSystem()
        self.s.install_dir.mkdir(parents=True)
        fake_exe(self.s.installed_exe, b"old")
        system.uninstall_keys["Demo"] = {"DisplayVersion": "1.0.9"}
        tektik.install(self.s, system, Answers().ui())
        self.assertEqual(self.s.installed_exe.read_bytes(), self.download.read_bytes())
        self.assertEqual(system.uninstall_keys["Demo"]["DisplayVersion"], "1.0.10")

    def test_running_installed_copy_asks_until_closed(self):
        system, ans = FakeSystem(busy_rounds=2), Answers(True, True)
        tektik.install(self.s, system, ans.ui())
        self.assertEqual(len(ans.asked), 2)
        self.assertIn("şu an açık", ans.asked[0][0])
        self.assertEqual(ans.asked[0][1:], ("Yeniden dene", "Vazgeç"))
        self.assertTrue(self.s.installed_exe.is_file())

    def test_running_installed_copy_and_cancel_changes_nothing(self):
        system, ans = FakeSystem(busy_rounds=5), Answers(False)
        self.assertTrue(tektik.install(self.s, system, ans.ui()))
        self.assertFalse(self.s.install_dir.exists())
        self.assertEqual((system.launched, system.uninstall_keys), ([], {}))

    def test_a_missing_desktop_folder_is_skipped(self):
        shutil.rmtree(self.s.desktop)
        system = FakeSystem()
        self.assertTrue(tektik.install(self.s, system, Answers().ui()))
        self.assertTrue(self.s.shortcuts[0].is_file())
        self.assertFalse(self.s.desktop.exists(), "a gone (e.g. OneDrive) desktop is not recreated")

    def test_the_same_exe_already_installed_just_opens_even_while_it_runs(self):
        system, ans = FakeSystem(busy_rounds=5), Answers(False)
        self.s.install_dir.mkdir(parents=True)
        shutil.copyfile(self.download, self.s.installed_exe)
        system.uninstall_keys["Demo"] = {"DisplayVersion": "1.0.10"}
        self.assertTrue(tektik.install(self.s, system, ans.ui()))
        self.assertEqual(ans.asked, [], "no 'close it' question for the very same file")
        self.assertEqual(system.launched, [(self.s.installed_exe, [])])

    def test_a_shortcut_that_cannot_be_made_does_not_break_the_installation(self):
        system = FakeSystem()
        with mock.patch.object(tektik, "make_shortcut", side_effect=OSError("E_FAIL")):
            self.assertTrue(tektik.install(self.s, system, Answers().ui()))
        self.assertTrue(self.s.installed_exe.is_file())
        self.assertIn("Demo", system.uninstall_keys)
        self.assertEqual(len(system.launched), 1)

    def test_a_failed_copy_tells_and_lets_the_program_open_uninstalled(self):
        system, ans = FakeSystem(), Answers()
        self.download.unlink()
        self.assertFalse(tektik.install(self.s, system, ans.ui()))
        self.assertEqual(len(ans.told), 1)
        self.assertIn("kurulamadı", ans.told[0])
        self.assertEqual(system.launched, [])

    def test_refresh_fixes_the_listed_version_after_a_self_update(self):
        system = FakeSystem()
        tektik.install(self.s, system, Answers().ui())
        installed = tektik.Setup(**{**self.s.__dict__, "exe": self.s.installed_exe, "version": "1.0.12"})
        tektik.refresh(installed, system)
        self.assertEqual(system.uninstall_keys["Demo"]["DisplayVersion"], "1.0.12")
        self.assertEqual(system.uninstall_keys["Demo"]["DisplayName"], "Demo", "diğer değerler korunur")
        portable = tektik.Setup(**{**self.s.__dict__, "exe": self.tmp / "Demo.exe", "version": "2.0"})
        tektik.refresh(portable, system)
        self.assertEqual(system.uninstall_keys["Demo"]["DisplayVersion"], "1.0.12", "taşınabilir kopya dokunmaz")
        system.uninstall_keys.clear()
        tektik.refresh(installed, system)
        self.assertEqual(system.uninstall_keys, {}, "kayıt silinmişse yeniden yazılmaz")

    def test_uninstall_removes_only_what_belongs_to_the_installed_copy(self):
        system = FakeSystem()
        tektik.install(self.s, system, Answers().ui())
        target = self.s.installed_exe
        system.run = {"Demo": f'"{target}" --tray', "Other": r'"C:\Other\Other.exe"',
                      "DemoPortable": f'"{self.download}"'}
        foreign = self.s.desktop / "Foreign.lnk"
        tektik.make_shortcut(foreign, self.download, "")
        same_name_portable = self.tmp / "Start2"
        tektik.make_shortcut(same_name_portable / "Demo.lnk", self.download, "")
        s2 = tektik.Setup(**{**self.s.__dict__, "exe": target})
        ans = Answers(True)
        self.assertEqual(tektik.uninstall(s2, system, ans.ui()), 0)
        self.assertEqual(ans.asked[0][1:], ("Kaldır", "Vazgeç"))
        self.assertIn("Ayarlarınız silinmez", ans.asked[0][0])
        self.assertEqual(set(system.run), {"Other", "DemoPortable"})
        for lnk in self.s.shortcuts:
            self.assertFalse(lnk.exists(), lnk)
        self.assertTrue(foreign.is_file())
        self.assertNotIn("Demo", system.uninstall_keys)
        self.assertEqual(system.deleted, [[self.s.install_dir, self.tmp / "cache"]])
        self.assertEqual(ans.told, ["Demo kaldırıldı."])

    def test_uninstall_tells_before_the_delayed_delete_and_runs_the_app_cleanup(self):
        order = []
        system = FakeSystem()
        system.delete_later = lambda folders: order.append("delete")
        ui = tektik.Ui(lambda *a: True, lambda text: order.append("tell"))
        tektik.uninstall(self.s, system, ui, cleanup=lambda: order.append("cleanup"))
        self.assertEqual(order, ["cleanup", "tell", "delete"])
        broken = tektik.uninstall(self.s, FakeSystem(), Answers().ui(), cleanup=lambda: 1 / 0)
        self.assertEqual(broken, 0, "a failing app cleanup does not stop the removal")

    def test_uninstall_keeps_a_same_named_shortcut_of_a_portable_copy(self):
        system = FakeSystem()
        tektik.make_shortcut(self.s.shortcuts[1], self.download, "")
        tektik.uninstall(self.s, system, Answers(True).ui())
        self.assertTrue(self.s.shortcuts[1].is_file())

    def test_uninstall_cancel_and_quiet(self):
        system = FakeSystem()
        tektik.install(self.s, system, Answers().ui())
        ans = Answers(False)
        self.assertEqual(tektik.uninstall(self.s, system, ans.ui()), 0)
        self.assertIn("Demo", system.uninstall_keys)
        self.assertEqual(system.deleted, [])
        quiet = Answers()
        self.assertEqual(tektik.uninstall(self.s, FakeSystem(busy_rounds=1), quiet.ui(), quiet=True), 1)
        self.assertEqual(tektik.uninstall(self.s, system, quiet.ui(), quiet=True), 0)
        self.assertEqual((quiet.asked, quiet.told), ([], []), "sessiz kaldırma soru sormaz")
        self.assertNotIn("Demo", system.uninstall_keys)
        self.assertEqual(system.busy_checks[-1], [self.s.install_dir, self.tmp / "cache"])

    def test_texts_in_english(self):
        s = tektik.Setup(**{**self.s.__dict__, "lang": "en"})
        self.assertEqual(s.text("removed"), "Demo was removed.")
        self.assertEqual(set(tektik.TEXTS["tr"]), set(tektik.TEXTS["en"]))


@unittest.skipUnless(WIN, "Windows")
class RealWindowsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tektik-real-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_processes_in_finds_a_program_running_from_the_folder(self):
        folder = self.tmp / "Programs" / "Demo"
        folder.mkdir(parents=True)
        exe = folder / "Demo.exe"
        shutil.copyfile(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "PING.EXE", exe)
        proc = subprocess.Popen([str(exe), "-n", "6", "127.0.0.1"], stdout=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            time.sleep(0.3)
            self.assertIn(proc.pid, tektik.processes_in([folder]))
            self.assertNotIn(proc.pid, tektik.processes_in([self.tmp / "Programs" / "Dem"]), "ön ek eşleşmesi değil")
        finally:
            proc.kill()
            proc.wait()
        self.assertEqual(tektik.processes_in([folder]), [])

    def test_delete_after_exit_removes_the_folders(self):
        a = self.tmp / "Programs" / "Demo (x) & y"
        b = self.tmp / "cache"
        for d in (a, b):
            (d / "sub").mkdir(parents=True)
            (d / "sub" / "f.bin").write_bytes(b"x")
        tektik.delete_after_exit([a, b])
        deadline = time.time() + 15
        while time.time() < deadline and (a.exists() or b.exists()):
            time.sleep(0.25)
        self.assertFalse(a.exists())
        self.assertFalse(b.exists())

    def test_known_folders(self):
        self.assertTrue(tektik.known_folder(tektik._FOLDER_DESKTOP).is_dir())
        self.assertTrue(str(tektik.known_folder(tektik._FOLDER_PROGRAMS)).endswith(r"Start Menu\Programs"))


@unittest.skipUnless(WIN, "Windows")
class QtUiTests(unittest.TestCase):
    """The real Qt path: without an application of its own the box must not abort the process (it did)."""

    def test_ask_and_tell_work_without_a_running_application(self):
        code = (
            "import os, sys\n"
            "os.environ['QT_QPA_PLATFORM'] = 'offscreen'\n"
            "sys.path.insert(0, os.getcwd())\n"
            "try:\n    from src.utils import tektik\nexcept ImportError:\n    from app.core import tektik\n"
            "from PyQt6.QtWidgets import QApplication, QWidget\n"
            "class Box:\n"
            "    class ButtonRole:\n        AcceptRole = 0\n        RejectRole = 1\n"
            "    def __init__(self, parent):\n"
            "        assert QApplication.instance() is not None\n"
            "        self.w = QWidget(); self.buttons = []\n"
            "    def setWindowTitle(self, t): self.w.setWindowTitle(t)\n"
            "    def setText(self, t): self.text = t\n"
            "    def addButton(self, text, role):\n        b = object(); self.buttons.append(b); return b\n"
            "    def setDefaultButton(self, b): pass\n"
            "    def setEscapeButton(self, b): pass\n"
            "    def exec(self): self.w.show(); QApplication.processEvents(); return 0\n"
            "    def clickedButton(self): return self.buttons[0]\n"
            "    @staticmethod\n"
            "    def information(parent, title, text):\n"
            "        assert QApplication.instance() is not None\n        QWidget().show()\n"
            "ui = tektik.qt_ui(Box, 'Demo')\n"
            "print(ui.ask('soru', 'Evet', 'Hayir'))\n"
            "ui.tell('bitti')\n"
            "print('ok')\n"
        )
        r = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=120,
                           cwd=str(Path(__file__).resolve().parents[1]))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertEqual(r.stdout.split(), ["True", "ok"])


@unittest.skipUnless(WIN, "Windows")
class HandleTests(unittest.TestCase):
    """Giriş noktası, TEKTIK_TEST_KOK ile uçtan uca: kur, aç (kayıtla), güncel sürüm, kaldır."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tektik-handle-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "kok"
        self.download = self.tmp / "Demo-Katılımsız.exe"
        fake_exe(self.download, b"v1")
        env = mock.patch.dict(os.environ, {tektik.TEST_ENV: str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        frozen = mock.patch.object(sys, "frozen", True, create=True)
        frozen.start()
        self.addCleanup(frozen.stop)

    def factory(self):
        raise AssertionError("sınama kökünde gerçek pencere açılmaz")

    def data(self):
        return json.loads((self.root / "kayit.json").read_text(encoding="utf-8"))

    def test_not_frozen_or_plain_name_continues(self):
        with mock.patch.object(sys, "frozen", False, create=True):
            self.assertIsNone(tektik.handle(["x"], "Demo", "1.0", "Demo.App", self.factory, exe=self.download))
        plain = self.tmp / "Demo.exe"
        fake_exe(plain, b"plain")
        self.assertIsNone(tektik.handle(["x"], "Demo", "1.0", "Demo.App", self.factory, exe=plain))
        self.assertFalse((self.root / "Programs").exists())

    def test_install_then_uninstall_end_to_end(self):
        code = tektik.handle(["x", "film.mp4"], "Demo", "1.0.10", "Demo.App", self.factory, exe=self.download,
                             extra_dirs=[self.tmp / "runtime"])
        self.assertEqual(code, 0)
        installed = self.root / "Programs" / "Demo" / "Demo.exe"
        self.assertEqual(installed.read_bytes(), self.download.read_bytes())
        self.assertTrue((self.root / "Baslat" / "Demo.lnk").is_file())
        self.assertTrue((self.root / "Masaustu" / "Demo.lnk").is_file())
        data = self.data()
        self.assertEqual(data["uninstall"]["Demo"]["DisplayVersion"], "1.0.10")
        self.assertEqual(data["log"], [["launch", str(installed), ["film.mp4"]]])

        # kurulu kopya güncellenmiş olarak açılıyor: listedeki sürüm düzelir, akış normal sürer
        self.assertIsNone(tektik.handle(["x"], "Demo", "1.0.11", "Demo.App", self.factory, exe=installed))
        self.assertEqual(self.data()["uninstall"]["Demo"]["DisplayVersion"], "1.0.11")

        extra = self.root / "ek" / "runtime"
        (extra / "k").mkdir(parents=True)
        code = tektik.handle([str(installed), "--kaldir"], "Demo", "1.0.11", "Demo.App", self.factory, exe=installed,
                             extra_dirs=[self.tmp / "runtime"])
        self.assertEqual(code, 0)
        data = self.data()
        self.assertNotIn("Demo", data["uninstall"])
        self.assertEqual([e[0] for e in data["log"]], ["launch", "ask", "tell"])
        self.assertFalse((self.root / "Baslat" / "Demo.lnk").exists())
        deadline = time.time() + 15
        while time.time() < deadline and (installed.parent.exists() or extra.exists()):
            time.sleep(0.25)
        self.assertFalse(installed.parent.exists())
        self.assertFalse(extra.exists())

    def test_a_normal_start_does_not_look_up_the_shell_folders(self):
        env = mock.patch.dict(os.environ, {tektik.TEST_ENV: ""})
        env.start()
        self.addCleanup(env.stop)
        plain = fake_exe(self.tmp / "Demo.exe", b"plain")
        with mock.patch.object(tektik, "known_folder", side_effect=AssertionError("gereksiz kabuk çağrısı")),                 mock.patch.object(tektik.WinSystem, "read_uninstall", return_value=None) as read:
            self.assertIsNone(tektik.handle(["x"], "Demo", "1.0", "Demo.App", self.factory, exe=plain))
        read.assert_not_called()  # taşınabilir kopya: kayıt defterine bile bakılmaz

    def test_errors_never_block_the_program_but_fail_an_uninstall(self):
        with mock.patch.object(tektik, "install", side_effect=RuntimeError("x")):
            self.assertIsNone(tektik.handle(["x"], "Demo", "1.0", "Demo.App", self.factory, exe=self.download))
        with mock.patch.object(tektik, "uninstall", side_effect=RuntimeError("x")):
            self.assertEqual(tektik.handle(["x", "--kaldir"], "Demo", "1.0", "Demo.App", self.factory,
                                           exe=self.download), 1)


if __name__ == "__main__":
    unittest.main()
