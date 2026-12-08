"""exe'nin sürüm kaynağı (file_version_info.txt) uygulamanın sürümüyle aynı kalsın; spec dosyası onu kullansın."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class PackagingVersionTest(unittest.TestCase):
    def test_version_resource_matches_the_app_version(self):
        from src.utils.updater import UpdateChecker
        text = (ROOT / "file_version_info.txt").read_text(encoding="utf-8")
        version = UpdateChecker.CURRENT_VERSION
        four = ".".join((version.split(".") + ["0"] * 4)[:4])
        self.assertIn(f"StringStruct('FileVersion', '{four}')", text)
        self.assertIn(f"StringStruct('ProductVersion', '{four}')", text)
        nums = ", ".join((version.split(".") + ["0"] * 4)[:4])
        self.assertIn(f"filevers=({nums})", text)
        self.assertIn(f"prodvers=({nums})", text)
        self.assertIn("StringStruct('OriginalFilename', 'TransferTCP.exe')", text)

    def test_there_is_one_version_constant(self):
        """Sürüm yalnızca `src/__init__.py::__version__` içinde yazar; güncelleme denetimi onu okur (elle eşlenmez)."""
        import src
        from src.utils.updater import UpdateChecker
        self.assertIs(UpdateChecker.CURRENT_VERSION, src.__version__)
        self.assertRegex(src.__version__, r"^\d+\.\d+\.\d+$")
        literal = re.compile(r"""["']\d+\.\d+\.\d+["']""")
        init_text = (ROOT / "src" / "__init__.py").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r'^__version__ = "[^"]+"$', init_text, flags=re.M)), 1)
        for rel in ("src/utils/updater.py", "src/app.py", "main.py", "src/gui/about_dialog.py"):
            path = ROOT / rel
            if not path.exists():
                continue
            code = "\n".join(line.split("#", 1)[0] for line in path.read_text(encoding="utf-8").split("\n"))
            assigned = [line for line in code.split("\n") if "VERSION" in line.upper() and literal.search(line)]
            self.assertEqual(assigned, [], f"{rel}: sürüm sabiti ikinci kez yazılmış")

    def test_spec_embeds_the_version_resource(self):
        spec = (ROOT / "TransferTCP.spec").read_text(encoding="utf-8")
        self.assertTrue(re.search(r"version\s*=\s*'file_version_info\.txt'", spec))

    def test_pyinstaller_can_parse_the_resource(self):
        try:
            from PyInstaller.utils.win32 import versioninfo
        except ImportError:
            self.skipTest("PyInstaller yok")
        from src.utils.updater import UpdateChecker
        info = versioninfo.load_version_info_from_text_file(str(ROOT / "file_version_info.txt"))
        major, minor, patch = (int(p) for p in UpdateChecker.CURRENT_VERSION.split("."))
        self.assertEqual((info.ffi.fileVersionMS, info.ffi.fileVersionLS), ((major << 16) | minor, patch << 16))
        strings = {s.name: s.val for s in info.kids[0].kids[0].kids}
        self.assertEqual(strings["FileVersion"], f"{major}.{minor}.{patch}.0")
        # Windows bildirimlerde uygulama adı olarak açıklamayı gösterir: dile bağlı alt başlık olmasın
        self.assertEqual(strings["FileDescription"], "TransferTCP")


if __name__ == "__main__":
    unittest.main()
