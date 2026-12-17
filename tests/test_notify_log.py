"""The log (trimming, always-on errors), the notifications (what runs, de-duplication) and the configurable cache directory."""
import io
import json
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tests import hermetic  # noqa: F401  (first: keeps the tests away from the real cache, log and notifications)
from pretty_paste import cli, config, field, logfile, notify


def cfg_in(td, **sections):
    cfg = config.defaults()
    cfg.data["cache_dir"] = td
    for name, over in sections.items():
        cfg.data[name].update(over)
    return cfg


class Defaults(unittest.TestCase):
    def test_the_documented_defaults(self):
        d = config.defaults()
        self.assertEqual(d["llm"]["timeout_seconds"], 5.0)
        self.assertTrue(d["log"]["enabled"])
        self.assertEqual(d["log"]["max_lines"], 1000)
        self.assertEqual(hermetic.REAL_NOTIFY_METHODS, ["notification"])   # the harness blanks the live default for every test

    def test_cache_dir_defaults_to_the_home_cache_and_moves_everything_with_it(self):
        raw = config.Config({**config.DEFAULTS, "cache_dir": "~/.cache/pretty-paste"}, None)
        self.assertEqual(raw.cache_dir, Path.home() / ".cache" / "pretty-paste")
        self.assertEqual(raw.log_path, Path.home() / ".cache" / "pretty-paste" / "pretty-paste.log")
        with tempfile.TemporaryDirectory() as td:
            moved = cfg_in(td)
            self.assertEqual(moved.log_path, Path(td) / "pretty-paste.log")
            self.assertEqual(cli._active_path(moved), Path(td) / "active")
            self.assertEqual(cli._state_path(moved), Path(td) / "state.json")
            moved.data["log"]["file"] = "other.log"            # a bare name lives in the cache dir
            self.assertEqual(moved.log_path, Path(td) / "other.log")
            moved.data["log"]["file"] = "/var/tmp/x.log"      # an absolute path is taken as written
            self.assertEqual(moved.log_path, Path("/var/tmp/x.log"))


class LogFile(unittest.TestCase):
    def test_appends_and_trims_the_oldest_lines(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sub" / "log"
            for i in range(7):
                logfile.append(p, f"line {i}", 3)
            self.assertEqual(p.read_text().splitlines(), ["line 4", "line 5", "line 6"])
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)

    def test_zero_means_never_trim_and_one_keeps_only_the_newest(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "log"
            for i in range(5):
                logfile.append(p, f"l{i}", 0)
            self.assertEqual(len(p.read_text().splitlines()), 5)
            logfile.append(p, "newest", 1)
            self.assertEqual(p.read_text(), "newest\n")

    def test_a_record_is_always_one_line_and_a_torn_last_line_survives(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "log"
            p.write_text("a\nb")   # no final newline
            logfile.append(p, "multi\nline\nrecord", 3)
            self.assertEqual(p.read_text().splitlines(), ["a", "b", "multi line record"])
            logfile.append(p, "z", 3)
            self.assertEqual(p.read_text().splitlines(), ["b", "multi line record", "z"])

    def test_disabled_logging_still_records_errors(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, log={"enabled": False})
            logfile.write(cfg, "ordinary")
            self.assertFalse(cfg.log_path.exists())
            logfile.write(cfg, "an error", force=True)
            self.assertIn("an error", cfg.log_path.read_text())


class Announcements(unittest.TestCase):
    def setUp(self):
        self.spawned = []
        p = mock.patch.object(notify, "_spawn", side_effect=lambda argv, env=None: self.spawned.append((argv, env)))
        p.start()
        self.addCleanup(p.stop)

    def test_banner_passes_the_text_as_an_argument_not_inside_the_script(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification"]})
            nasty = 'x" & (do shell script "touch /tmp/pwned") & "'
            notify.report_error(cfg, "model", nasty)
        (argv, _), = self.spawned
        self.assertEqual(argv[0], "osascript")
        self.assertNotIn("pwned", " ".join(argv[:argv.index("--")]))   # the script part is fixed text
        self.assertIn("pwned", argv[argv.index("--") + 1])             # the message is only data

    def test_every_error_is_logged_and_each_method_runs(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, log={"enabled": False}, notify={"methods": ["notification", "sound", "dialog", "command", "none"],
                                                              "command": "echo hi", "dialog_seconds": 7})
            notify.report_error(cfg, "crash", "boom")
            kinds = [a[0] if a[0] != "/bin/sh" else "command" for a, _ in self.spawned]
            self.assertEqual(kinds, ["osascript", "afplay", "osascript", "command"])
            self.assertIn("giving up after 7", " ".join(self.spawned[2][0]))
            self.assertEqual(self.spawned[3][1]["PRETTY_PASTE_ERROR"], "boom")
            self.assertEqual(self.spawned[3][1]["PRETTY_PASTE_ERROR_KIND"], "crash")
            record = json.loads(cfg.log_path.read_text().split(" ", 1)[1])
            self.assertEqual(record, {"error": "crash", "message": "boom"})

    def test_the_same_error_is_announced_once_per_window_but_always_logged(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification"], "repeat_after_minutes": 30})
            notify.report_error(cfg, "model", "Model call failed: auth", now=1000.0)
            notify.report_error(cfg, "model", "Model call failed: auth", now=1000.0 + 29 * 60)
            self.assertEqual(len(self.spawned), 1)
            notify.report_error(cfg, "model", "Model call failed: something else", now=1000.0 + 60)
            self.assertEqual(len(self.spawned), 2)
            notify.report_error(cfg, "model", "Model call failed: auth", now=1000.0 + 31 * 60)
            self.assertEqual(len(self.spawned), 3)
            self.assertEqual(len(cfg.log_path.read_text().splitlines()), 4)

    def test_zero_window_announces_every_time_and_no_methods_stay_silent(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification"], "repeat_after_minutes": 0})
            notify.report_error(cfg, "model", "x")
            notify.report_error(cfg, "model", "x")
            self.assertEqual(len(self.spawned), 2)
            quiet = cfg_in(td, notify={"methods": []})
            notify.report_error(quiet, "model", "y")
            self.assertEqual(len(self.spawned), 2)

    def test_a_broken_notifier_or_unwritable_cache_never_raises(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification", "bogus"]})
            with mock.patch.object(notify, "_spawn", side_effect=OSError("no osascript")), mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                notify.report_error(cfg, "model", "x")
            self.assertIn("OSError", err.getvalue())
            unwritable = cfg_in("/proc/definitely/not/writable", notify={"methods": ["notification"]})
            with mock.patch("sys.stderr", new_callable=io.StringIO):
                notify.report_error(unwritable, "model", "x")   # must not raise

    def test_long_messages_are_cut_to_one_short_line(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification"]})
            notify.report_error(cfg, "crash", "line one\n" + "x" * 1000)
        text = self.spawned[0][0][-2]
        self.assertNotIn("\n", text)
        self.assertLessEqual(len(text), notify.MAX_CHARS)


class WiredIntoTheHotkey(unittest.TestCase):
    def setUp(self):
        self.reported = []
        p = mock.patch.object(notify, "report_error", side_effect=lambda cfg, kind, msg, **k: self.reported.append((kind, msg)))
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(field, "read_field", return_value=field.FieldContext(bundle_id="com.example.App"))
        q.start()
        self.addCleanup(q.stop)

    def test_a_failed_model_call_is_reported_not_just_printed(self):
        from pretty_paste import typist
        with tempfile.TemporaryDirectory() as td, tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write(f'cache_dir = "{td}"\n')
        self.addCleanup(os.unlink, f.name)
        with mock.patch.object(cli.typist, "execute", return_value={"modifiers_released": True, "arrows_sent": False}), \
             mock.patch("pretty_paste.llm.predict", side_effect=lambda req, cfg: req.extras.update(llm_error="RuntimeError: Failed to authenticate") or None), \
             mock.patch("pretty_paste.fetch.fetch_page", return_value=None), \
             mock.patch.object(typist, "read_clipboard", return_value="https://example.com/x"), \
             mock.patch.object(cli, "_claim", return_value="t"), mock.patch.object(cli, "_is_current", return_value=True), \
             mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = cli.main(["--config", f.name, "--mode", "llm", "--no-context"])
        self.assertEqual(code, 0)
        self.assertIn("model call failed", err.getvalue())
        self.assertEqual(self.reported, [("model", "Model call failed: RuntimeError: Failed to authenticate")])

    def test_a_crash_is_reported_after_the_fallback_paste(self):
        from pretty_paste import typist
        order = []
        with mock.patch.object(cli, "_run", side_effect=ValueError("bad mode")), \
             mock.patch.object(typist, "wait_modifiers_released"), \
             mock.patch.object(typist, "plain_paste", side_effect=lambda: order.append("paste")), \
             mock.patch("sys.stderr", new_callable=io.StringIO):
            self.reported.clear()
            self.assertEqual(cli.main(["--no-context"]), 1)
        self.assertEqual(self.reported, [("crash", "ValueError: bad mode")])
        self.assertEqual(order, ["paste"])

    def test_a_dry_run_reports_nothing(self):
        with mock.patch.object(cli, "_run", side_effect=ValueError("x")), mock.patch("sys.stderr", new_callable=io.StringIO):
            cli.main(["--dry-run"])
        self.assertEqual(self.reported, [])

    def test_an_unloadable_config_still_reports_with_the_defaults(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write("this is = not [valid toml")
        self.addCleanup(os.unlink, f.name)
        from pretty_paste import typist
        with mock.patch.object(typist, "wait_modifiers_released"), mock.patch.object(typist, "plain_paste"), \
             mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(cli.main(["--config", f.name]), 1)
        self.assertEqual([k for k, _ in self.reported], ["crash"])


class FrontmostApp(unittest.TestCase):
    def test_lsappinfo_answers_without_system_events(self):
        outs = iter(["ASN:0x0-0x339339:\n", '"CFBundleIdentifier"="com.hnc.Discord"\n'])
        with mock.patch.object(field.subprocess, "run", side_effect=lambda *a, **k: mock.Mock(stdout=next(outs), returncode=0)) as run:
            ctx = field.read_field(want_text=False)
        self.assertEqual(ctx.bundle_id, "com.hnc.Discord")
        self.assertTrue(all(c.args[0][0] == field.LSAPPINFO for c in run.call_args_list))   # osascript was never started

    def test_falls_back_to_system_events_when_lsappinfo_has_no_answer(self):
        def run(argv, **kw):
            if argv[0] == field.LSAPPINFO:
                return mock.Mock(stdout="", returncode=1)
            return mock.Mock(stdout="com.example.App\n", returncode=0)
        with mock.patch.object(field.subprocess, "run", side_effect=run):
            self.assertEqual(field.read_field(want_text=False).bundle_id, "com.example.App")

    def test_a_missing_lsappinfo_is_not_an_error(self):
        with mock.patch.object(field.subprocess, "run", side_effect=FileNotFoundError):
            self.assertIsNone(field.frontmost_bundle_id())


if __name__ == "__main__":
    unittest.main()
