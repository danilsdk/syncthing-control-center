"""Verify the post-link architecture gate without invoking Apple tools on other hosts."""

import importlib.util
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[5]
SPEC = importlib.util.spec_from_file_location("window_build", ROOT / "deploy/macos/window/build.py")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


class CompileTests(unittest.TestCase):
    def test_system_hooks_and_probe_are_compiled_only_with_the_extension(self):
        for lab in (False, True):
            with (
                self.subTest(lab=lab),
                patch.object(Path, "glob", return_value=[builder.HERE / "DesktopSystem.swift"]),
                patch.object(subprocess, "run") as swift,
                patch.object(subprocess, "check_output", return_value="arm64"),
            ):
                builder.compile_host(Path("SCC"), lab)
                flags = swift.call_args.args[0]
                self.assertIn("SCC_SYSTEM", flags)
                self.assertEqual(builder.LAB.parent.parent / "system/SystemLab.swift" in flags, lab)

    def test_exact_native_architecture_in_both_builds(self):
        destination = Path("test directory/SCC")
        for lab in (False, True):
            with (
                self.subTest(lab=lab),
                patch.object(subprocess, "run") as swift,
                patch.object(subprocess, "check_output", return_value="arm64\n") as lipo,
            ):
                builder.compile_host(destination, lab)
                self.assertEqual("SCC_LAB" in swift.call_args.args[0], lab)
                self.assertEqual(swift.call_args.args[0][-1], destination)
                self.assertTrue(swift.call_args.kwargs["check"])
                lipo.assert_called_once_with(["/usr/bin/lipo", "-archs", destination], text=True)

    def test_unexpected_or_missing_architecture_is_fatal(self):
        for value in ("", "x86_64", "arm64 x86_64", "arm64e"):
            with (
                self.subTest(value=value),
                patch.object(subprocess, "run"),
                patch.object(subprocess, "check_output", return_value=value),
                self.assertRaises(ValueError),
            ):
                builder.compile_host(Path("SCC"))

    def test_lipo_error_is_fatal(self):
        with (
            patch.object(subprocess, "run"),
            patch.object(
                subprocess, "check_output", side_effect=subprocess.CalledProcessError(1, [])
            ),
            self.assertRaises(subprocess.CalledProcessError),
        ):
            builder.compile_host(Path("SCC"))
