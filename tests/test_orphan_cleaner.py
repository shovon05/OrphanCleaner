import json
import os
import plistlib
import pty
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import orphan_cleaner as oc


class TestOrphanCleaner(unittest.TestCase):
    def test_clean_name(self):
        self.assertEqual(oc.clean_name("group.com.foo.App.plist"), "com.foo.app")
        self.assertEqual(oc.clean_name("UBF8T346G9.com.microsoft.Word"), "com.microsoft.word")
        self.assertEqual(oc.clean_name("UBF8T346G9.Office"), "ubf8t346g9.office")
        self.assertEqual(oc.clean_name("com.example.App.savedState"), "com.example.app")

    def test_is_protected(self):
        self.assertTrue(oc.is_protected(".DS_Store"))
        self.assertTrue(oc.is_protected("com.apple.Safari"))
        self.assertTrue(oc.is_protected("group.com.apple.notes"))
        self.assertTrue(oc.is_protected("12345678-1234-1234-1234-1234567890ab"))
        self.assertTrue(oc.is_protected("Homebrew"))
        self.assertTrue(oc.is_protected("kotlin"))
        self.assertFalse(oc.is_protected("com.uninstalled.RandomApp"))

    def test_installed_add_id_does_not_pollute_com(self):
        installed = oc.Installed()
        installed.add_id("group.com.foo.Bar")
        installed.add_id("AB12CD34EF.com.baz.Qux")
        self.assertNotIn("com", installed.names)
        self.assertNotIn("group.com", installed.vendors)
        self.assertIn("com.foo", installed.vendors)
        self.assertIn("com.baz", installed.vendors)
        self.assertIn("bar", installed.names)
        self.assertIn("qux", installed.names)

    def test_is_in_use_by_installed(self):
        installed = oc.Installed()
        installed.add_id("com.acme.Widget")
        installed.teams.add("ubf8t346g9")

        self.assertTrue(oc.is_in_use_by_installed("com.acme.Widget.plist", installed))
        self.assertTrue(oc.is_in_use_by_installed("com.acme.Helper", installed))
        self.assertTrue(oc.is_in_use_by_installed("UBF8T346G9.Office", installed))
        self.assertFalse(oc.is_in_use_by_installed("com.deleted.OldApp", installed))

    def test_size_and_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "sub"
            sub.mkdir()
            f1 = root / "a.bin"
            f2 = sub / "b.bin"
            f1.write_bytes(b"12345")
            f2.write_bytes(b"1234567890")
            size, newest = oc.size_and_time(root)
            self.assertEqual(size, 15)
            self.assertGreater(newest, 0)

    def test_is_broken_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            plist_missing = Path(tmp) / "missing.plist"
            plist_missing.write_bytes(plistlib.dumps({"Program": "/Applications/DoesNotExist12345.app/bin"}))
            self.assertTrue(oc.is_broken_agent(plist_missing))

            plist_ok = Path(tmp) / "ok.plist"
            plist_ok.write_bytes(plistlib.dumps({"Program": "/bin/sh"}))
            self.assertFalse(oc.is_broken_agent(plist_ok))

            plist_volume = Path(tmp) / "vol.plist"
            plist_volume.write_bytes(plistlib.dumps({"Program": "/Volumes/External/app"}))
            self.assertFalse(oc.is_broken_agent(plist_volume))

    def test_scan_quarantine_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / "Library"
            caches = lib / "Caches"
            prefs = lib / "Preferences"
            caches.mkdir(parents=True)
            prefs.mkdir(parents=True)
            quarantine_root = base / ".orphan-cleaner"

            old_cache = caches / "com.oldapp.Deleted"
            old_cache.mkdir()
            (old_cache / "data.bin").write_bytes(b"x" * 2048)

            recent_cache = caches / "com.recent.App"
            recent_cache.mkdir()
            (recent_cache / "recent.bin").write_bytes(b"y" * 1024)

            old_pref = prefs / "com.oldapp.Deleted.plist"
            old_pref.write_bytes(b"plistdata")

            # Make old items 30 days old
            old_time = time.time() - 30 * 86400
            for p in (old_cache, old_cache / "data.bin", old_pref):
                os.utime(p, (old_time, old_time))

            installed = oc.Installed()
            installed.add_id("com.installed.KeepMe")

            with mock.patch.object(oc, "open_files", return_value=[]), \
                 mock.patch.object(oc, "run", return_value=""):
                results = oc.scan(installed, lib, min_age_days=14)
                paths = {Path(r["path"]).name: r["tier"] for r in results}
                self.assertEqual(paths.get("com.oldapp.Deleted"), "safe")
                self.assertEqual(paths.get("com.oldapp.Deleted.plist"), "review")
                self.assertNotIn("com.recent.App", paths)

                session, moved, moved_bytes = oc.quarantine(results, quarantine_root)
                self.assertIsNotNone(session)
                self.assertEqual(moved, 2)
                self.assertEqual(moved_bytes, 2048 + len(b"plistdata"))
                self.assertFalse(old_cache.exists())
                self.assertFalse(old_pref.exists())
                self.assertTrue((session / "manifest.json").is_file())

                restored = oc.restore(session)
                self.assertEqual(restored, 2)
                self.assertTrue(old_cache.exists())
                self.assertTrue(old_pref.exists())
                self.assertFalse(session.exists())

    def test_parse_brew_size_and_inspect_homebrew(self):
        self.assertEqual(oc._parse_brew_size("foo (12.5MB)"), int(12.5 * 1024 * 1024))
        self.assertEqual(oc._parse_brew_size("bar (0B)"), 0)
        self.assertEqual(oc._parse_brew_size("baz (2KB)"), 2048)

        def fake_run_split(cmd, timeout=30):
            if "autoremove" in cmd:
                return 0, "==> Would autoremove 1 unneeded formulae:\nunused-pkg\n", ""
            if "cleanup" in cmd:
                return 0, "Would remove: /tmp/fake-cache.tar.gz (1.5MB)\n", ""
            return 1, "", ""

        with mock.patch.object(oc, "find_brew", return_value="/opt/homebrew/bin/brew"), \
             mock.patch.object(oc, "run_split", side_effect=fake_run_split):
            info = oc.inspect_homebrew()
            self.assertTrue(info["available"])
            self.assertEqual(info["autoremove"], ["unused-pkg"])
            self.assertEqual(len(info["cleanup_items"]), 1)
            self.assertEqual(info["cleanup_bytes"], int(1.5 * 1024 * 1024))

    def test_remove_zshrc_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            zshrc = Path(tmp) / ".zshrc"
            zshrc.write_text(
                "export FOO=bar\n\n"
                "# >>> Mac Orphan Cleaner >>>\n"
                'export PATH="$HOME/.local/bin:$PATH"\n'
                "# <<< Mac Orphan Cleaner <<<\n"
                "export BAZ=1\n",
                encoding="utf-8",
            )
            self.assertTrue(oc.remove_zshrc_block(zshrc))
            content = zshrc.read_text(encoding="utf-8")
            self.assertIn("export FOO=bar", content)
            self.assertIn("export BAZ=1", content)
            self.assertNotIn("Mac Orphan Cleaner", content)
            self.assertFalse(oc.remove_zshrc_block(zshrc))

    def test_read_key_arrow_keys_over_pty(self):
        master, slave = pty.openpty()
        old_stdin = os.dup(0)
        try:
            os.dup2(slave, 0)
            os.close(slave)
            with oc._cbreak_terminal() as fd:
                for payload, expected in (
                    (b"\x1b[A", "UP"),
                    (b"\x1b[B", "DOWN"),
                    (b"\x1bOA", "UP"),
                    (b"\x1bOB", "DOWN"),
                    (b"\x1b[1;2A", "UP"),
                    (b"\r", "ENTER"),
                    (b" ", " "),
                ):
                    os.write(master, payload)
                    self.assertEqual(oc._read_key(fd), expected)
        finally:
            os.dup2(old_stdin, 0)
            os.close(old_stdin)
            os.close(master)


if __name__ == "__main__":
    unittest.main()
