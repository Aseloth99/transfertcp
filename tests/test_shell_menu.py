"""Dosya Gezgini tümleşimi: sağ tık "TransferTCP ile Gönder" + "Gönder" menüsü kısayolu ve ``--send`` yolları.

Gerçek kayıt defterine ve Gezgin'e dokunulmaz: `winreg` yerine bellekteki sahte ağaç, SendTo yerine geçici klasör ve
kayıt tutan sahte kısayol yazıcısı kullanılır (support.py gerçek kayıt defterine yazmayı zaten engeller).
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (ilk import: sandbox)
from support import fresh_dir  # noqa: E402

from src.utils import shell_menu  # noqa: E402
from src.utils.shell_menu import ShellMenu, send_paths, verb_command  # noqa: E402

EXE = r"C:\Users\Test\Downloads\TransferTCP.exe"


class FakeReg:
    """winreg benzeri bellek ağacı: anahtar yolu -> {değer adı: değer}."""

    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 0x20019
    KEY_SET_VALUE = 0x0002
    REG_SZ = 1

    def __init__(self, fail_writes: bool = False):
        self.keys: dict[str, dict] = {}
        self.fail_writes = fail_writes

    @staticmethod
    def _norm(path: str) -> str:
        return path.lower()

    def OpenKey(self, root, path, reserved=0, access=0):
        assert root == "HKCU"
        if self._norm(path) not in self.keys:
            raise FileNotFoundError(path)
        return self._norm(path)

    def CreateKeyEx(self, root, path, reserved=0, access=0):
        assert root == "HKCU"
        if self.fail_writes:
            raise PermissionError("salt okunur")
        parts = path.split("\\")
        for i in range(1, len(parts) + 1):
            self.keys.setdefault(self._norm("\\".join(parts[:i])), {})
        return self._norm(path)

    def SetValueEx(self, key, name, reserved, kind, value):
        assert kind == self.REG_SZ
        self.keys[key][name] = value

    def QueryValueEx(self, key, name):
        values = self.keys[key]
        if name not in values:
            raise FileNotFoundError(name)
        return values[name], self.REG_SZ

    def DeleteKey(self, root, path):
        norm = self._norm(path)
        if norm not in self.keys:
            raise FileNotFoundError(path)
        if any(k.startswith(norm + "\\") for k in self.keys):
            raise PermissionError("alt anahtarı olan anahtar silinemez")
        del self.keys[norm]

    def CloseKey(self, key):
        pass

    def value(self, path: str, name: str = ""):
        return self.keys.get(self._norm(path), {}).get(name)


class ShellMenuTests(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = FakeReg()
        self.sendto = fresh_dir("sendto")
        self.shortcuts: list = []

        def writer(lnk, target, args, desc):
            self.shortcuts.append((lnk, target, args, desc))
            with open(lnk, "w", encoding="utf-8") as handle:
                handle.write("lnk")

        self.writer = writer
        self.menu = self.make()

    def make(self, target=(EXE, []), reg=None) -> ShellMenu:
        return ShellMenu(winreg_module=reg or self.reg, sendto_dir=self.sendto, shortcut_writer=self.writer,
                         target=target)

    def test_enable_writes_both_verbs_and_the_send_to_shortcut(self) -> None:
        self.assertFalse(self.menu.is_enabled())
        self.assertTrue(self.menu.enable("TransferTCP ile Gönder"))
        self.assertTrue(self.menu.is_enabled())
        for cls in ("*", "Directory"):
            base = rf"Software\Classes\{cls}\shell\TransferTCP.Send"
            self.assertEqual(self.reg.value(base, "MUIVerb"), "TransferTCP ile Gönder")
            self.assertEqual(self.reg.value(base, "MultiSelectModel"), "Single")
            self.assertEqual(self.reg.value(base, "Icon"), f"{EXE},0")
            self.assertEqual(self.reg.value(base + r"\command"), f'"{EXE}" --send "%1"')
        self.assertEqual(self.shortcuts, [(os.path.join(self.sendto, "TransferTCP.lnk"), EXE, "--send", "TransferTCP")])
        self.assertTrue(self.menu.is_current("TransferTCP ile Gönder"))

    def test_only_the_current_user_classes_are_touched(self) -> None:
        self.menu.enable("X")
        allowed = ("software", "software\\classes")
        self.assertTrue(all(k in allowed or k.startswith("software\\classes\\") for k in self.reg.keys),
                        self.reg.keys)

    def test_disable_removes_keys_and_shortcut_and_is_idempotent(self) -> None:
        self.menu.enable("X")
        self.assertTrue(self.menu.disable())
        self.assertFalse(self.menu.is_enabled())
        self.assertNotIn(r"software\classes\*\shell\transfertcp.send", self.reg.keys)
        self.assertNotIn(r"software\classes\directory\shell\transfertcp.send\command", self.reg.keys)
        self.assertFalse(os.path.exists(os.path.join(self.sendto, "TransferTCP.lnk")))
        self.assertTrue(self.menu.disable(), "zaten kapalıyken de başarılı")

    def test_refresh_rewrites_after_a_move_or_language_change_only_when_enabled(self) -> None:
        self.assertFalse(self.menu.refresh("X"), "kapalıyken hiçbir şey yazılmaz")
        self.assertEqual(self.reg.keys, {})
        self.menu.enable("TransferTCP ile Gönder")
        self.assertFalse(self.menu.refresh("TransferTCP ile Gönder"), "güncel: yeniden yazılmaz")
        moved = self.make(target=(r"D:\Apps\TransferTCP.exe", []))
        self.assertTrue(moved.refresh("TransferTCP ile Gönder"))
        self.assertEqual(self.reg.value(r"Software\Classes\*\shell\TransferTCP.Send\command"),
                         r'"D:\Apps\TransferTCP.exe" --send "%1"')
        self.assertTrue(moved.refresh("Send with TransferTCP"))
        self.assertEqual(self.reg.value(r"Software\Classes\Directory\shell\TransferTCP.Send", "MUIVerb"),
                         "Send with TransferTCP")
        os.remove(os.path.join(self.sendto, "TransferTCP.lnk"))
        self.assertTrue(moved.refresh("Send with TransferTCP"), "silinen kısayol geri yazılır")

    def test_source_runs_use_pythonw_and_main_py(self) -> None:
        menu = self.make(target=(r"C:\Py\pythonw.exe", [r"C:\src\TransferTCP\main.py"]))
        menu.enable("X")
        self.assertEqual(self.reg.value(r"Software\Classes\*\shell\TransferTCP.Send\command"),
                         r'"C:\Py\pythonw.exe" "C:\src\TransferTCP\main.py" --send "%1"')
        self.assertEqual(self.shortcuts[-1][2], r'"C:\src\TransferTCP\main.py" --send')

    def test_write_errors_return_false_and_leave_no_half_entry(self) -> None:
        menu = self.make(reg=FakeReg(fail_writes=True))
        self.assertFalse(menu.enable("X"))
        self.assertFalse(menu.is_enabled())

    def test_a_shortcut_failure_does_not_undo_the_menu(self) -> None:
        def broken(*_args):
            raise OSError("COM yok")
        menu = ShellMenu(winreg_module=self.reg, sendto_dir=self.sendto, shortcut_writer=broken, target=(EXE, []))
        self.assertTrue(menu.enable("X"))
        self.assertTrue(menu.is_enabled())


class SendPathsTests(unittest.TestCase):
    def test_paths_after_the_flag(self) -> None:
        self.assertIsNone(send_paths(["main.py"]))
        self.assertEqual(send_paths(["x.exe", "--send", r"C:\a b\c.txt", r"D:\Klasör"]), [r"C:\a b\c.txt", r"D:\Klasör"])
        self.assertEqual(send_paths(["x.exe", "--send"]), [])
        self.assertEqual(send_paths(["x.exe", "--send", "a", "--minimized", "", "b"]), ["a", "b"])

    def test_verb_command_quotes_everything(self) -> None:
        self.assertEqual(verb_command(EXE, []), f'"{EXE}" --send "%1"')

    def test_launch_target(self) -> None:
        self.assertEqual(shell_menu.launch_target(frozen=True, executable=EXE), (EXE, []))
        target, args = shell_menu.launch_target(frozen=False, executable=r"C:\Py\pythonw.exe", entry=r"C:\s\main.py")
        self.assertEqual((target, args), (r"C:\Py\pythonw.exe", [r"C:\s\main.py"]))

    def test_supported_only_on_windows(self) -> None:
        self.assertTrue(shell_menu.supported("win32"))
        self.assertFalse(shell_menu.supported("darwin"))
        self.assertFalse(shell_menu.supported("linux"))


@unittest.skipUnless(sys.platform == "win32", "IShellLinkW yalnızca Windows'ta")
class RealShortcutTests(unittest.TestCase):
    """Kısayol yazıcısı gerçek COM ile, yalnızca geçici klasöre yazar (SendTo'ya değil)."""

    def test_write_and_read_back_arguments(self) -> None:
        folder = fresh_dir("lnk")
        lnk = os.path.join(folder, "TransferTCP.lnk")
        shell_menu.write_shortcut(lnk, sys.executable, '"C:\\s\\main.py" --send', "TransferTCP")
        self.assertTrue(os.path.isfile(lnk))
        self.assertEqual(shell_menu.shortcut_arguments(lnk), '"C:\\s\\main.py" --send')
        from src.utils.tektik import shortcut_target
        self.assertEqual(os.path.normcase(shortcut_target(__import__("pathlib").Path(lnk))),
                         os.path.normcase(sys.executable))


if __name__ == "__main__":
    unittest.main()
