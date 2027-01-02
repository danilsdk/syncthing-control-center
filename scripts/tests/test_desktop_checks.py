"""The native jobs must prove the expected events, not just exit successfully."""

import contextlib
import hashlib
import importlib.util
import io
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "native_checks", ROOT / "tests/e2e/ui/desktop/native/check_native.py"
)
native = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(native)


def stream(events):
    rows = [f"{event} {index}ms" for index, event in enumerate(events)]
    if "activated" in events:
        rows.append("Focus ms: [12, 14, 16, 18, 19, 20, 33, 40, 42, 45]")
    return "\n".join(rows)


class NativeTests(unittest.TestCase):
    def test_paired_transfer_requires_both_windows_and_byte_comparison(self):
        center = ("login folder source choose preview request written done list "
                  "version fetch directory accept saved restored passed").split()
        device = "offer allow written read receipt passed".split()
        rows = [f"peer-center {event}" for event in center]
        rows.extend(f"peer-device {event}" for event in device)
        rows.append("peer-readback 756000")
        native.check_peer_evidence("\n".join(rows))
        for index in range(len(rows)):
            with self.subTest(index=index), self.assertRaises(native.CheckFailed):
                native.check_peer_evidence("\n".join(rows[:index] + rows[index + 1:]))
        for extra in ("peer-center request", "peer-device allow", "peer-readback 0"):
            with self.assertRaises(native.CheckFailed):
                native.check_peer_evidence("\n".join([*rows, extra]))

    def test_peer_diagnostics_never_replay_arbitrary_child_output(self):
        output = ("peer-center login\npeer-device timeout-receipt\n"
                  "peer-center password\npeer-device written /private/tmp\n"
                  "peer-center ::set-output name=window::passed\n")
        self.assertEqual(native.diagnostic(output), "center login, device timeout-receipt")

    def test_source_checks_are_bounded_and_not_transfer_attempts(self):
        valid = "lookup source 2\npeer-center source\nlookup list 1"
        self.assertEqual(native.source_counts(valid), ("2", "1"))
        for invalid in ("", "lookup list 1", valid + "\nlookup list 2",
                        valid.replace("2", "0"), valid.replace("1", "5"),
                        valid.replace("source 2", "request 2"), valid + " private"):
            with self.subTest(invalid=invalid), self.assertRaises(native.CheckFailed):
                native.source_counts(invalid)

    def test_peer_build_cannot_use_an_unrelated_local_checkout(self):
        with patch.dict(native.os.environ, {"RUNNER_ENVIRONMENT": "self-hosted"}):
            for engine in ("WebView2", "WKWebView"):
                for host in (ROOT / "other", ROOT / ".scc-mac"):
                    with (
                        self.subTest(engine=engine, host=host),
                        self.assertRaises(native.CheckFailed),
                    ):
                        native.paired_files(engine, ROOT, ROOT, "", host, None)

    def test_paired_kit_must_match_the_original_manifest(self):
        with native.tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            (work / "manifest.json").write_bytes(b"changed")
            for engine in ("WebView2", "WKWebView"):
                with self.subTest(engine=engine), self.assertRaises(native.CheckFailed):
                    native.paired_files(engine, work, work, "0" * 64, ROOT, None)
            self.assertFalse((work / "peer").exists())

    def test_windows_dialogs_require_consent_and_readback_once_in_order(self):
        events = native.WINDOWS_PAIR
        with patch.object(native, "build_windows_lab"), patch.object(native, "run") as run, \
                patch.object(native, "report") as log:
            for invalid in [events[1:], events[::2], events[:-1], events[::-1], events * 2]:
                run.return_value = "\n".join(invalid)
                with self.assertRaises(native.CheckFailed):
                    native.windows_files(ROOT, Path("kit"), Path("sdk"))
            log.assert_not_called()
            run.return_value = "private path\n" + "\n".join(events)
            native.windows_files(ROOT, Path("kit"), Path("sdk"))
            log.assert_called_once()
            self.assertNotIn("private", log.call_args.args[0])

    def test_webview_sdk_matches_the_checked_in_windows_build(self):
        build = (ROOT / "deploy/windows/build-app.ps1").read_text("utf-8")
        with patch.object(native, "download") as fetch:
            sdk = native.windows_sdk(ROOT)
        url, destination, algorithm, expected = fetch.call_args.args
        self.assertIn(f"$version = '{url.split('/')[-2]}'", build)
        self.assertIn(f"$sha256 = '{expected.hex().upper()}'", build)
        self.assertEqual((destination, algorithm), (sdk, "sha256"))

    def test_windows_kit_staging_never_reuses_an_existing_directory(self):
        with native.tempfile.TemporaryDirectory() as lab, \
                patch.object(native, "os", SimpleNamespace(name="nt")), \
                patch.object(native.tempfile, "gettempdir", return_value=lab), \
                patch.object(native.secrets, "token_hex", return_value="a" * 32):
            with native.native_workspace("WebView2", windows_kit=True) as stage:
                self.assertEqual(stage.parent, Path(lab).resolve())
                self.assertTrue(stage.is_dir())
            self.assertFalse(stage.exists())
            stage.mkdir()
            sentinel = stage / "existing"
            sentinel.write_bytes(b"untouched")
            with self.assertRaises(FileExistsError):
                with native.native_workspace("WebView2", windows_kit=True):
                    self.fail("adopted existing directory")
            self.assertEqual(sentinel.read_bytes(), b"untouched")
            with self.assertRaises(native.CheckFailed):
                with native.native_workspace("WKWebView", windows_kit=True):
                    self.fail("Mac kits must stay in the private workspace")

    def test_cleanup_retries_only_windows_permission_errors(self):
        for engine, error, calls in (("WebView2", PermissionError(), 2),
                                     ("WKWebView", PermissionError(), 1),
                                     ("WebView2", OSError(), 1)):
            with self.subTest(engine=engine), patch.object(native.tempfile, "TemporaryDirectory") as ctor, \
                    patch.object(native.time, "sleep") as sleep:
                stage = ctor.return_value
                stage.name = str(ROOT)
                stage.cleanup.side_effect = [error, None]
                expected = contextlib.nullcontext() if calls == 2 else self.assertRaises(native.CheckFailed)
                with expected, native.native_workspace(engine) as work:
                    self.assertEqual(work, ROOT)
                self.assertEqual(stage.cleanup.call_count, calls)
                self.assertEqual(sleep.call_count, calls - 1)

    def test_cleanup_retains_the_original_failure_without_paths(self):
        with patch.object(native.tempfile, "TemporaryDirectory") as ctor, \
                patch.object(native.time, "sleep"), patch.object(native, "report") as log:
            stage = ctor.return_value
            stage.name = str(ROOT)
            stage.cleanup.side_effect = PermissionError("private path")
            with self.assertRaisesRegex(native.CheckFailed, "missing event"):
                with native.native_workspace("WebView2"):
                    raise native.CheckFailed("missing event")
            self.assertEqual(stage.cleanup.call_count, 21)
            log.assert_called_once_with("Native workspace cleanup failed (PermissionError)")
            with self.assertRaisesRegex(native.CheckFailed, "cleanup failed"):
                with native.native_workspace("WebView2"):
                    pass

    def test_partial_or_wrong_engine_is_not_evidence(self):
        for engine, expected in (("WebView2", native.WINDOWS), ("WKWebView", native.MAC)):
            with patch.object(native, "report"):
                native.check_events(engine, stream(expected))
            for output in ("", "Chromium passed", "SKIPPED", stream(expected[:-1]),
                           stream(expected) + "\ntimeout-owner 90ms"):
                with self.subTest(engine=engine), self.assertRaises(native.CheckFailed):
                    native.check_events(engine, output)
        with self.assertRaises(native.CheckFailed):
            native.check_events("WebView2", stream(native.MAC))
        with self.assertRaises(native.CheckFailed):
            native.check_events("WKWebView", stream(native.WINDOWS))

    def test_activation_count_and_order(self):
        events = list(native.WINDOWS)
        events.remove("activated")
        with self.assertRaises(native.CheckFailed):
            native.check_events("WebView2", stream(events))
        with self.assertRaises(native.CheckFailed):
            native.require_order(reversed(native.CORE), native.CORE)

    def test_windows_requires_ten_numeric_focus_measurements(self):
        rows = stream(native.WINDOWS)
        correct = rows.splitlines()[-1]
        for bad in ("", "Focus ms: [10]", correct + " private", correct + "\n" + correct,
                    correct.replace("14,", "0.2,"), correct.replace("45]", "45, 50]")):
            with self.subTest(case=bad), self.assertRaises(native.CheckFailed):
                native.check_events("WebView2", rows.replace(correct, bad))
        with self.assertRaises(native.CheckFailed):
            native.check_events("WebView2", rows + "\nwindow 12ms")
        with patch.object(native, "report") as report:
            native.check_events("WebView2", rows + "\nprivate 55ms")
        report.assert_called_once_with("WebView2 main to first window: 0ms. Activation maximum of 10: 45ms")

    def test_mac_keyboard_and_picker_require_every_step(self):
        for label in ("keyboard-input", "keyboard-focus", "file-field", "file-dialog", "file-cancelled"):
            partial = list(native.MAC)
            partial.remove(label)
            with self.subTest(label=label), self.assertRaises(native.CheckFailed):
                native.check_events("WKWebView", stream(partial))

    def test_mac_requires_new_port_and_ten_returns_to_the_same_window(self):
        for label in ("new-port", "view-restored", "reactivated", "focus", "observer-denied"):
            events = list(native.MAC)
            events.remove(label)
            with self.subTest(label=label), self.assertRaises(native.CheckFailed):
                native.check_events("WKWebView", stream(events))
        with self.assertRaises(native.CheckFailed):
            native.check_events("WKWebView", stream((*native.MAC, "window")))

    def test_mac_timing_is_numeric_and_does_not_repeat_host_output(self):
        lines = stream(native.MAC) + "\n/private/demo 12ms\nreactivated 123456789012ms"
        with patch.object(native, "report") as report:
            native.check_events("WKWebView", lines)
        report.assert_called_once()
        self.assertRegex(report.call_args.args[0],
                         r"^WKWebView main to first window: 0ms\. Reopen handler maximum of 10: \d+ms$")

    def test_no_display_does_not_run_or_claim_a_window(self):
        with (
            patch.object(native, "run", return_value="\n".join(native.CORE)) as run,
            patch.object(native, "graphical", return_value=False),
            patch.object(native, "report") as report,
        ):
            result = native.exercise("WebView2", ROOT, ROOT, ROOT, ROOT)
        self.assertFalse(result)
        run.assert_called_once()
        self.assertIn("SKIPPED WebView2", report.call_args.args[0])

    def test_code_page_fallback_is_visible_in_the_report(self):
        extra = "Unrepresentable profile refused without a second database"
        with (
            patch.object(native, "run", return_value="\n".join((extra, *native.CORE))),
            patch.object(native, "graphical", return_value=False),
            patch.object(native, "report") as report,
        ):
            self.assertFalse(native.exercise("WebView2", ROOT, ROOT, ROOT, ROOT))
        self.assertIn("Full lifecycle used a compatible name", report.call_args_list[0].args[0])

    def test_invalid_core_prevents_window(self):
        with (
            patch.object(native, "run", return_value="OK") as run,
            patch.object(native, "graphical", return_value=True),
            self.assertRaises(native.CheckFailed),
        ):
            native.exercise("WebView2", ROOT, ROOT, ROOT, ROOT)
        run.assert_called_once()

    def test_secret_and_path_do_not_reach_public_output(self):
        secret = "demo/private-session"
        result = subprocess.CompletedProcess(args=[], returncode=1, stdout=secret.encode())
        output = io.StringIO()
        with (
            patch.object(native, "os", SimpleNamespace(environ={"PYTHONOPTIMIZE": "1"})),
            patch.object(subprocess, "run", return_value=result) as process,
            contextlib.redirect_stdout(output),
            self.assertRaises(native.CheckFailed) as error,
        ):
            native.run("host", "sample", secret)
        self.assertNotIn(secret, output.getvalue() + str(error.exception))
        self.assertNotIn("PYTHONOPTIMIZE", process.call_args.kwargs["env"])

    def test_diagnostics_contain_only_known_sources_and_events(self):
        private = (
            "/Users/demo/profile/Main.swift:120:4: error: sensitive detail\n"
            '  File "C:\\profile\\check_runtime.py", line 197, in prepare\n'
            "RuntimeError: sensitive detail\n"
            "center owner 100ms\nsensitive 101ms\n"
            "/Users/demo/profile/private.swift:122:2: error: sensitive detail\n"
            "##[error]::set-output name=window::passed\n"
        )
        self.assertEqual(native.diagnostic(private),
                         "Main.swift:120:4, check_runtime.py:197, RuntimeError, event owner")

    def test_menu_extension_requires_two_distinct_real_session_events(self):
        with patch.object(native, "report"):
            output = stream(native.MAC)
            with self.assertRaises(native.CheckFailed):
                native.check_events("WKWebView", output, menu=True)
            data = output.replace("reactivated ", "menu-owner 1ms\nreactivated ", 1)
            native.check_events("WKWebView", data + "\nmenu-observer-denied 3ms", menu=True)
            with self.assertRaises(native.CheckFailed):
                native.check_events("WKWebView", data + "\nmenu-owner 2ms", menu=True)

    def test_preview_requires_all_events_and_a_disposable_runner(self):
        with patch.object(native.os, "environ", {"RUNNER_ENVIRONMENT": "self-hosted"}), \
                patch.object(native, "run") as run:
            with self.assertRaises(native.CheckFailed):
                native.preview_on_runner(Path("kit"))
            run.assert_not_called()
        with patch.object(native.os, "environ", {"RUNNER_ENVIRONMENT": "github-hosted"}), \
                patch.object(native, "run", return_value="\n".join(native.SETUP[:-1])):
            with self.assertRaises(native.CheckFailed):
                native.preview_on_runner(Path("kit"))

    def test_installer_requires_the_window_manifest(self):
        with tempfile.TemporaryDirectory() as work, patch.object(native, "report") as log:
            index = Path(work) / "manifest.json"
            index.write_bytes(b"desktop")
            digest = hashlib.sha256(index.read_bytes()).hexdigest()
            native.check_package_input(Path(work), digest)
            index.write_bytes(b"changed")
            with self.assertRaises(native.CheckFailed):
                native.check_package_input(Path(work), digest)
            log.assert_called_once_with("Installer input manifest SHA-256: " + digest)

    def test_packaging_uses_only_the_current_checkout(self):
        with patch.object(native.os, "environ", {"RUNNER_ENVIRONMENT": "github-hosted"}), \
                patch.object(native, "report"), patch.object(native, "run") as run:
            run.return_value = "\n".join(native.SETUP)
            native.preview_on_runner(Path("kit"))
            self.assertEqual(run.call_args.args[-1], ROOT)
            self.assertIn(ROOT / "tests/integration/desktop/windows/installer/check_runner.py",
                          run.call_args.args)
            run.reset_mock()
            with self.assertRaises(native.CheckFailed):
                native.image_on_runner(ROOT / ".scc-mac", Path("kit"), "c" * 64)
            run.assert_not_called()

    def test_preview_diagnostics_omit_untrusted_runner_text(self):
        data = "\n".join([native.SETUP[1], "FAIL installer MSI failure 1603 at line 211",
                          "FAIL installer SecretError at line 83", "private path"])
        self.assertEqual(native.diagnostic(data),
                         "setup step 2 passed, MSI failure 1603 at line 211, installer error at line 83")

    def test_image_requires_checksums_eject_and_tamper_evidence(self):
        host = ROOT
        lines = [*native.IMAGE, "Signed core manifest SHA-256: " + "a" * 64, "DMG SHA-256: " + "b" * 64]
        with patch.object(native.os, "environ", {"RUNNER_ENVIRONMENT": "github-hosted"}), \
                patch.object(native, "report") as log, patch.object(native, "run") as run:
            run.return_value = "\n".join([*lines, "private path"])
            native.image_on_runner(host, Path("kit"), "c" * 64)
            self.assertIn(ROOT / "tests/e2e/ui/macos/distribution/check_image.py", run.call_args.args)
            self.assertNotIn("--finder-root", run.call_args.args)
            self.assertNotIn("private path", str(log.call_args_list))
            for invalid in [lines[:-1], lines[1:], lines[:2] + lines[3:], lines + lines[-1:],
                            [*lines[:-1], lines[-1] + " private path"]]:
                run.return_value = "\n".join(invalid)
                with self.assertRaises(native.CheckFailed):
                    native.image_on_runner(host, Path("kit"), "c" * 64)
        with patch.object(native.os, "environ", {"RUNNER_ENVIRONMENT": "self-hosted"}), \
                patch.object(native, "run") as run, self.assertRaises(native.CheckFailed):
            native.image_on_runner(host, Path("kit"), "c" * 64)
        run.assert_not_called()

    def test_image_requires_installed_launch_before_tampering(self):
        host = ROOT
        stages = list(native.IMAGE)
        first = stages.index("PASS macOS installed app and desktop descriptor")
        self.assertEqual(stages[first + 1], "PASS macOS reopened same window and service")
        self.assertEqual(stages[first + 2], "PASS macOS first-run state, shutdown and unchanged app")
        checksums = ["Signed core manifest SHA-256: " + "c" * 64, "DMG SHA-256: " + "d" * 64]
        with patch.object(native.os, "environ", {"RUNNER_ENVIRONMENT": "github-hosted"}), \
                patch.object(native, "run") as run:
            for i in range(first, first + 3):
                for events in [stages[:i] + stages[i + 1:], stages[:i + 1] + stages[i:],
                               stages[:i] + [stages[i + 1], stages[i]] + stages[i + 2:]]:
                    run.return_value = "\n".join([*events, *checksums])
                    with self.assertRaises(native.CheckFailed):
                        native.image_on_runner(host, Path("kit"), "c" * 64)
        self.assertEqual(native.diagnostic("/private/LaunchProbe.swift:25:17: error: private data"),
                         "LaunchProbe.swift:25:17")
        self.assertEqual(native.diagnostic("/hidden/TransferSave.swift:72:13: error: private data"),
                         "TransferSave.swift:72:13")

    def test_keyboard_probe_requires_one_explicit_pass(self):
        with patch.object(native, "run") as run, patch.object(native, "report") as log:
            for output in ["", native.INPUT_PASS + " private", (native.INPUT_PASS + "\n") * 2]:
                run.return_value = output
                with self.assertRaises(native.CheckFailed):
                    native.check_input(Path("kit"), None)
            log.assert_not_called()
            run.return_value = "sensitive path\n" + native.INPUT_PASS
            native.check_input(Path("kit"), Path("sdk"))
            self.assertEqual(run.call_args.args[-2:], ("--sdk", Path("sdk")))
            log.assert_called_once_with(native.INPUT_PASS)
        prefix = "check_native.CheckFailed: WebView2 input stopped after "
        self.assertEqual(native.diagnostic(prefix + "denied"), "input after denied")
        self.assertEqual(native.diagnostic(prefix + "denied private"), "")

    def test_native_jobs_are_additive_and_read_only(self):
        workflow = (ROOT / ".github/workflows/harness.yml").read_text("utf-8")
        section = workflow.split("\n  desktop-native:\n")[1].split("\n  validate:\n")[0]
        self.assertIn("needs: [platforms, macos-native]", workflow)
        self.assertIn("contents: read", section)
        self.assertNotIn("write", section)
        self.assertNotIn("secrets.", section)
        self.assertNotIn("continue-on-error", section)
        self.assertEqual(section.count("actions/checkout@"), section.count("persist-credentials: false"))
        for engine in ("WebView2", "WKWebView"):
            self.assertIn("engine: " + engine, section)
        self.assertIn("steps.lab.outputs.window == 'passed'", section)
        self.assertLess(section.index("Prepare native"), section.index("check_native.py"))
        self.assertIn("Missing checked-in Mac host or system menu", section)
        self.assertEqual(section.count("actions/checkout@"), 1)
        self.assertNotIn(".scc-", section)
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", section)
        self.assertIn("github.event_name == 'pull_request'", section)
        self.assertIn('if [[ "$LOCAL_PR" == true ]]', section)
        self.assertIn("WebView2/codex/a48-windows-installer", section)
        self.assertIn("WKWebView/codex/b33-macos-distribution", section)
        self.assertIn("WebView2/codex/a49-desktop-acceptance", section)
        self.assertIn("WKWebView/codex/a49-desktop-acceptance", section)
        self.assertIn("Missing checked-in SCC runtime", section)
