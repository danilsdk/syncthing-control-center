"""Regression cases for relocating only SCC's own startup entry."""

import plistlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "deploy/macos"))
from startup import login_entry, relocate_login_item


def payload(root):
    return plistlib.dumps(
        {
            "Label": "local.scc.launcher",
            "ProgramArguments": login_entry(root),
            "RunAtLoad": True,
        }
    )


class RelocateLoginItem(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.plist = self.root / "local.scc.launcher.plist"
        self.new = payload(self.root / "New SCC")
        self.old = payload(self.root / "Старая папка")

    def relocate(self):
        relocate_login_item(self.plist, self.new, Path.write_bytes)

    def test_move_updates_existing_choice(self):
        self.plist.write_bytes(self.old)
        self.relocate()
        self.assertEqual(self.plist.read_bytes(), self.new)
        self.relocate()
        self.assertEqual(self.plist.read_bytes(), self.new)

    def test_disabled_choice_is_not_created(self):
        self.relocate()
        self.assertFalse(self.plist.exists())

    def test_interrupted_xml_write_does_not_block_manual_launch(self):
        broken = self.old[:-5]
        self.plist.write_bytes(broken)
        self.relocate()
        self.assertEqual(self.plist.read_bytes(), broken)

    def test_desktop_registration_is_not_downgraded_to_portable(self):
        record = plistlib.loads(self.old)
        record["ProgramArguments"].append("--desktop")
        desktop = plistlib.dumps(record)
        self.plist.write_bytes(desktop)
        self.relocate()
        self.assertEqual(self.plist.read_bytes(), desktop)

    def test_unrelated_entry_is_preserved(self):
        data = plistlib.loads(self.old)
        data["EnvironmentVariables"] = {"HOME": "other"}
        foreign = plistlib.dumps(data)
        for previous in (b"other", foreign):
            with self.subTest(previous=previous):
                self.plist.write_bytes(previous)
                self.relocate()
                self.assertEqual(self.plist.read_bytes(), previous)

    def test_denied_rewrite_preserves_the_old_entry(self):
        def denied(file, payload):
            raise PermissionError()

        self.plist.write_bytes(self.old)
        relocate_login_item(self.plist, self.new, denied)
        self.assertEqual(self.plist.read_bytes(), self.old)

    def test_symlink_is_preserved(self):
        other = self.root / "other.plist"
        other.write_bytes(self.old)
        self.plist.symlink_to(other)
        self.relocate()
        self.assertTrue(self.plist.is_symlink())
        self.assertEqual(other.read_bytes(), self.old)
