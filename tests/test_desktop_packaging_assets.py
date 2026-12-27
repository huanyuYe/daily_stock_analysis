# -*- coding: utf-8 -*-
"""Static contracts for third-party data bundled in desktop backends."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from scripts.check_akshare_calendar import verify_calendar


class DesktopPackagingAssetsTestCase(unittest.TestCase):
    """Keep Windows and macOS PyInstaller package-data rules aligned."""

    repo_root = Path(__file__).resolve().parent.parent

    def test_orjson_is_declared_bundled_and_probed(self) -> None:
        requirements = (self.repo_root / "requirements.txt").read_text(encoding="utf-8")
        main = (self.repo_root / "main.py").read_text(encoding="utf-8")
        macos_script = (self.repo_root / "scripts" / "build-backend-macos.sh").read_text(
            encoding="utf-8"
        )
        windows_script = (self.repo_root / "scripts" / "build-backend.ps1").read_text(
            encoding="utf-8"
        )

        self.assertIn("orjson>=3.10,<4", requirements)
        self.assertIn('"orjson"', macos_script)
        self.assertIn("'orjson'", windows_script)
        self.assertIn('DSA_PACKAGED_IMPORT_PROBE="${module}"', macos_script)
        self.assertIn("$env:DSA_PACKAGED_IMPORT_PROBE = $module", windows_script)
        self.assertIn('importlib.import_module(_packaged_import_probe)', main)

    def test_scripts_collect_and_verify_akshare_calendar_data(self) -> None:
        macos_script = (self.repo_root / "scripts" / "build-backend-macos.sh").read_text(
            encoding="utf-8"
        )
        windows_script = (self.repo_root / "scripts" / "build-backend.ps1").read_text(
            encoding="utf-8"
        )

        self.assertIn("--collect-data akshare", macos_script)
        self.assertIn("'--collect-data', 'akshare'", windows_script)
        for script in (macos_script, windows_script):
            self.assertGreaterEqual(script.count("akshare.data"), 2)
        self.assertIn("check_akshare_calendar.py", macos_script)
        self.assertIn("check_akshare_calendar.py", windows_script)

    def test_calendar_matches_installed_layout_and_content(self):
        for layout in ("file_fold", "data"):
            for prefix in ("", "_internal"):
                with self.subTest(layout=layout, prefix=prefix), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    installed = root / "installed.json"
                    installed.write_bytes(b"[]")
                    rel = Path("akshare", layout, "calendar.json")
                    package = Mock(files=[rel])
                    package.locate_file.return_value = installed
                    with self.assertRaises(FileNotFoundError):
                        verify_calendar(root, package)
                    target = root / prefix / rel
                    target.parent.mkdir(parents=True)
                    target.write_bytes(b"incomplete")
                    with self.assertRaises(ValueError):
                        verify_calendar(root, package)
                    target.write_bytes(installed.read_bytes())
                    self.assertEqual(verify_calendar(root, package), target)


if __name__ == "__main__":
    unittest.main()
