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
from pretty_paste_link import cli, config, field, logfile, notify

real_helper_says = hermetic.REAL_HELPER_SAYS   # the unpatched function (hermetic.py replaces the attribute)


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
        raw = config.Config({**config.DEFAULTS, "cache_dir": "~/.cache/pretty-paste-link"}, None)
        self.assertEqual(raw.cache_dir, Path.home() / ".cache" / "pretty-paste-link")
        self.assertEqual(raw.log_path, Path.home() / ".cache" / "pretty-paste-link" / "pretty-paste-link.log")
        with tempfile.TemporaryDirectory() as td:
            moved = cfg_in(td)
            self.assertEqual(moved.log_path, Path(td) / "pretty-paste-link.log")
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


class LogFileRobustness(unittest.TestCase):
    def test_a_trim_never_leaves_an_empty_file_and_cuts_to_the_new_length(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "log"
            for i in range(5):
                logfile.append(p, f"{i}" * 50, 4)
            sizes = []
            real = os.ftruncate
            with mock.patch.object(logfile.os, "ftruncate", side_effect=lambda fd, n: (sizes.append(os.fstat(fd).st_size), real(fd, n))[1]):
                logfile.append(p, "new", 4)
            self.assertGreater(sizes[0], 0)   # the content was already rewritten when the cut happened
            self.assertEqual(p.read_text().splitlines()[-1], "new")
            self.assertEqual(len(p.read_text().splitlines()), 4)

    def test_a_runaway_record_is_bounded_and_an_old_loose_mode_is_tightened(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "log"
            p.write_text("old\n")
            os.chmod(p, 0o644)
            logfile.append(p, "x" * 200000, 10)
            self.assertLess(p.stat().st_size, logfile.MAX_RECORD_CHARS + 100)
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)

    def test_never_trimming_does_not_read_the_file(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "log"
            p.write_text("a\nb")
            with mock.patch.object(logfile.os, "pread", wraps=os.pread) as pr:
                logfile.append(p, "c", 0)
            self.assertTrue(all(c.args[1] == 1 for c in pr.call_args_list))   # only the last byte was looked at
            self.assertEqual(p.read_text().splitlines(), ["a", "b", "c"])

    def test_a_log_that_cannot_be_written_never_raises(self):
        cfg = cfg_in("/proc/definitely/not/writable")
        with mock.patch("sys.stderr", new_callable=io.StringIO):
            logfile.write(cfg, "x")
            cfg.data["log"]["max_lines"] = "not a number"
            logfile.write(cfg, "x")

    def test_private_write_is_atomic_and_private(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "d" / "f.json"
            logfile.private_write(p, "{}")
            self.assertEqual((p.read_text(), stat.S_IMODE(p.stat().st_mode)), ("{}", 0o600))
            self.assertEqual([x.name for x in p.parent.iterdir()], ["f.json"])


class ErrorText(unittest.TestCase):
    def test_a_timeout_never_quotes_the_command_line(self):
        import subprocess
        from pretty_paste_link import llm
        e = subprocess.TimeoutExpired(["claude", "-p", "--system-prompt", "SECRET PROMPT" * 500], 5.0)
        self.assertEqual(llm.describe_error(e), "TimeoutExpired: timed out after 5 s")
        e = subprocess.TimeoutExpired("curl -H 'Authorization: Bearer sk-secret' https://x", 5.0)
        self.assertNotIn("sk-secret", llm.describe_error(e))
        self.assertNotIn("sk-secret", llm.describe_error(subprocess.CalledProcessError(2, "curl -H 'Authorization: Bearer sk-secret'")))

    def test_other_errors_are_one_capped_line(self):
        from pretty_paste_link import llm
        text = llm.describe_error(RuntimeError("a\nb " + "z" * 1000))
        self.assertTrue(text.startswith("RuntimeError: a b zzz"))
        self.assertLessEqual(len(text), len("RuntimeError: ") + llm.MAX_ERROR_CHARS)
        self.assertNotIn("\n", text)

    def test_predict_records_a_timeout_in_the_short_form(self):
        from pretty_paste_link import llm
        cfg = config.defaults()
        cfg.data["llm"].update(provider="command", command="sleep 30", timeout_seconds=0.2)
        req = llm.Request(url="https://example.com/a")
        self.assertIsNone(llm.predict(req, cfg))
        self.assertEqual(req.extras["llm_error"], "TimeoutExpired: timed out after 0.2 s")


class ConfigValues(unittest.TestCase):
    def load(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write(text)
        self.addCleanup(os.unlink, f.name)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            return config.load(Path(f.name)), err.getvalue()

    def test_values_of_the_wrong_type_fall_back_with_a_message(self):
        cfg, err = self.load('cache_dir = ""\n[notify]\nmethods = 3\nrepeat_after_minutes = "soon"\n[log]\nmax_lines = true\nfile = 5\n')
        self.assertEqual(cfg["cache_dir"], config.DEFAULTS["cache_dir"])   # (the harness points the default at a scratch dir)
        self.assertEqual(cfg["notify"]["methods"], config.DEFAULTS["notify"]["methods"])
        self.assertEqual((cfg["notify"]["repeat_after_minutes"], cfg["log"]["max_lines"], cfg["log"]["file"]), (0, 1000, ""))
        for name in ("cache_dir", "notify.methods", "notify.repeat_after_minutes", "log.max_lines", "log.file"):
            self.assertIn(name, err)

    def test_a_section_that_is_not_a_table_falls_back(self):
        cfg, err = self.load('notify = "x"\nlog = false\n')
        self.assertEqual(cfg["log"]["max_lines"], 1000)
        self.assertEqual(cfg["notify"]["repeat_after_minutes"], 0)
        self.assertIn("notify", err)

    def test_a_single_method_name_is_a_list_of_one(self):
        cfg, err = self.load('[notify]\nmethods = "sound"\n')
        self.assertEqual((cfg["notify"]["methods"], err), (["sound"], ""))

    def test_the_apple_helper_follows_cache_dir_and_its_error_says_where(self):
        from pretty_paste_link import llm
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td)
            cfg.data["llm"].update(provider="apple")
            req = llm.Request(url="https://example.com/a")
            self.assertIsNone(llm.predict(req, cfg))
            self.assertIn(str(Path(td) / "apple-fm"), req.extras["llm_error"])


class Announcements(unittest.TestCase):
    def setUp(self):
        self.spawned = []
        p = mock.patch.object(notify, "_spawn", side_effect=lambda argv, env=None: self.spawned.append((argv, env)))
        p.start()
        self.addCleanup(p.stop)
        self.says, self.helper_calls = "posted", []
        q = mock.patch.object(notify, "_helper_says", side_effect=lambda argv, timeout=3.0: self.helper_calls.append(argv) or self.says)
        q.start()
        self.addCleanup(q.stop)

    def build_helper(self, td):
        exe = Path(td) / notify.HELPER_NAME / "Contents" / "MacOS" / "pretty-paste-link-notify"
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("")
        return exe

    def test_dialog_passes_the_text_as_an_argument_not_inside_the_script(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["dialog"]})
            nasty = 'x" & (do shell script "touch /tmp/pwned") & "'
            notify.report_error(cfg, "model", nasty)
        (argv, _), = self.spawned
        self.assertEqual(argv[0], "osascript")
        self.assertNotIn("pwned", " ".join(argv[:argv.index("--")]))   # the script part is fixed text
        self.assertIn("pwned", argv[argv.index("--") + 1])             # the message is only data

    def test_every_error_is_logged_and_each_method_runs(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, log={"enabled": False}, notify={"methods": ["sound", "dialog", "command", "none"],
                                                              "command": "echo hi", "dialog_seconds": 7})
            notify.report_error(cfg, "crash", "boom")
            kinds = [a[0] if a[0] != "/bin/sh" else "command" for a, _ in self.spawned]
            self.assertEqual(kinds, ["afplay", "osascript", "command"])
            self.assertIn("giving up after 7", " ".join(self.spawned[1][0]))
            self.assertEqual(self.spawned[2][1]["PRETTY_PASTE_LINK_ERROR"], "boom")
            self.assertEqual(self.spawned[2][1]["PRETTY_PASTE_LINK_ERROR_KIND"], "crash")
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

    def test_the_dialog_offers_the_config_file_too(self):
        with tempfile.TemporaryDirectory() as td:
            conf = Path(td) / "config.toml"
            conf.write_text("")
            cfg = cfg_in(td, notify={"methods": ["dialog"]})
            cfg.path = conf
            notify.report_error(cfg, "crash", "boom")
            without = cfg_in(td, notify={"methods": ["dialog"]})
            notify.report_error(without, "crash", "boom again")
        with_conf, no_conf = (a for a, _ in self.spawned)
        text = " ".join(with_conf[:with_conf.index("--")])
        self.assertIn('"Open config"', text)
        self.assertEqual(with_conf[-1], str(conf.resolve()))     # a path is data, not script text
        self.assertNotIn(str(conf.resolve()), text)
        self.assertNotIn("Open config", " ".join(no_conf))
        self.assertIn('"Show log"', text)

    def test_the_notification_goes_to_the_helper_when_it_is_built(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification"]})
            cfg.path = Path(td) / "config.toml"
            cfg.path.write_text("")
            exe = self.build_helper(td)
            notify.report_error(cfg, "crash", "with helper")   # the log exists by now: errors are logged first
        helper, = self.helper_calls
        self.assertEqual(helper[0], str(exe))
        self.assertEqual(helper[helper.index("--message") + 1], "with helper")
        self.assertEqual(helper[helper.index("--log") + 1], str(cfg.log_path))
        self.assertEqual(helper[helper.index("--config") + 1], str(cfg.path.resolve()))
        self.assertEqual(self.spawned, [])   # posted: nothing else to show

    def test_buttons_only_point_at_files_that_exist(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["dialog"]})
            cfg.path = Path(td) / "missing.toml"
            notify._announce(cfg, "crash", "no log yet")           # _announce alone does not write the log
            cfg.log_path.write_text("x\n")
            notify._announce(cfg, "crash", "log now")
            exe = self.build_helper(td)
            cfg.data["notify"]["methods"] = ["notification"]
            cfg.log_path.unlink()
            notify._announce(cfg, "crash", "helper, no log")
        none, log_only = (" ".join(a[:a.index("--")]) for a, _ in self.spawned)
        self.assertNotIn("Show log", none)
        self.assertNotIn("Open config", none)
        self.assertIn("Show log", log_only)
        self.assertNotIn("Open config", log_only)
        self.assertNotIn("--log", self.helper_calls[0])          # a notification action would reveal nothing
        self.assertNotIn("--config", self.helper_calls[0])

    def test_a_denied_notification_falls_back_to_a_four_button_dialog_that_explains_itself(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification"], "dialog_seconds": 9})
            cfg.path = Path(td) / "config.toml"
            cfg.path.write_text("")
            exe = self.build_helper(td)
            self.says = "denied"
            notify.report_error(cfg, "model", "Model call failed: auth")
        alert, = (a for a, _ in self.spawned)
        self.assertEqual(alert[0], str(exe))
        self.assertIn("--alert", alert)
        self.assertIn("--settings", alert)                       # the fourth button
        self.assertIn("--log", alert)
        self.assertIn("--config", alert)
        self.assertEqual(alert[alert.index("--wait") + 1], "9")
        text = alert[alert.index("--message") + 1]
        self.assertIn("Model call failed: auth", text)
        self.assertIn("FYI", text)
        self.assertIn("turned off", text)
        self.assertIn("Notifications > pretty-paste-link-notify", text)   # where to fix it

    def test_a_missing_helper_falls_back_to_a_plain_dialog_that_says_to_build_it(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification"]})
            notify.report_error(cfg, "crash", "boom")
        dialog, = (a for a, _ in self.spawned)
        self.assertEqual(dialog[0], "osascript")
        text = dialog[dialog.index("--") + 1]
        self.assertIn("build-notify-helper.sh", text)
        self.assertIn("FYI", text)
        self.assertEqual(self.helper_calls, [])

    def test_a_posted_or_pending_notification_needs_no_dialog(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification"]})
            self.build_helper(td)
            for says in ("posted", "asking", None):               # None: still waiting for the user's answer to macOS's question
                self.says = says
                notify.report_error(cfg, "crash", f"boom {says}")
        self.assertEqual(self.spawned, [])

    def test_a_helper_error_or_crash_also_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification"]})
            self.build_helper(td)
            self.says = "error: no bundle"
            notify.report_error(cfg, "crash", "one")
            with mock.patch.object(notify, "_helper_says", side_effect=OSError("exec format error")):
                notify.report_error(cfg, "crash", "two")
        self.assertEqual(len(self.spawned), 2)
        self.assertIn("helper failed", self.spawned[0][0][self.spawned[0][0].index("--") + 1])
        self.assertIn("could not start", self.spawned[1][0][self.spawned[1][0].index("--") + 1])

    def test_a_configured_dialog_and_a_failed_notification_show_one_dialog(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["dialog", "notification"]})
            self.build_helper(td)
            self.says = "denied"
            notify.report_error(cfg, "crash", "boom")
        self.assertEqual(len(self.spawned), 1)
        self.assertIn("FYI", " ".join(self.spawned[0][0]))

    def test_a_helper_that_dies_before_saying_anything_is_a_failure_not_a_success(self):
        with tempfile.TemporaryDirectory() as td:
            dead = Path(td) / "dead.sh"
            dead.write_text("#!/bin/sh\nexit 7\n")
            os.chmod(dead, 0o755)
            self.assertEqual(real_helper_says([str(dead)], timeout=2.0), "error: the helper exited with 7 before saying anything")
            cfg = cfg_in(td, notify={"methods": ["notification"]})
            self.build_helper(td)
            self.says = "error: the helper exited with 7 before saying anything"
            notify.report_error(cfg, "crash", "boom")
        self.assertIn("helper failed", self.spawned[0][0][self.spawned[0][0].index("--") + 1])

    def test_a_method_listed_twice_runs_once_and_a_relative_config_becomes_absolute(self):
        with tempfile.TemporaryDirectory() as td:
            conf = Path(td) / "c.toml"
            conf.write_text("")
            cwd = os.getcwd()
            os.chdir(td)
            try:
                cfg = cfg_in(td, notify={"methods": ["dialog", "dialog", "notification", "notification"]})
                cfg.path = Path("c.toml")
                notify.report_error(cfg, "crash", "boom")
            finally:
                os.chdir(cwd)
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(self.spawned[0][0][-1], str(conf.resolve()))

    def test_the_helper_protocol_with_a_real_process(self):
        def reap():   # the fake helpers sleep on purpose: stop them
            for proc in notify._detached:
                proc.kill()
                proc.wait()
            notify._detached.clear()
        self.addCleanup(reap)
        with tempfile.TemporaryDirectory() as td:
            say = Path(td) / "say.sh"
            say.write_text("#!/bin/sh\necho denied\nsleep 5\n")
            slow = Path(td) / "slow.sh"
            slow.write_text("#!/bin/sh\nsleep 5\n")
            os.chmod(say, 0o755)
            os.chmod(slow, 0o755)
            t = __import__("time").monotonic()
            self.assertEqual(real_helper_says([str(say)], timeout=2.0), "denied")
            self.assertIsNone(real_helper_says([str(slow)], timeout=0.3))
            self.assertLess(__import__("time").monotonic() - t, 2.5)   # neither waited for the helper to exit

    def test_test_notify_announces_without_logging_or_running_anything_else(self):
        with tempfile.TemporaryDirectory() as td:
            with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
                f.write(f'cache_dir = "{td}"\n[notify]\nmethods = ["sound"]\n')
            self.addCleanup(os.unlink, f.name)
            self.assertEqual(cli.main(["--test-notify", "--config", f.name]), 0)
            self.assertFalse((Path(td) / "pretty-paste-link.log").exists())
        self.assertEqual(self.spawned[0][0][0], "afplay")

    def test_the_default_announces_every_time(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification"]})
            for t in (1.0, 2.0, 3.0):
                notify.report_error(cfg, "model", "Model call failed: auth", now=t)
        self.assertEqual(len(self.spawned), 3)

    def test_numbers_do_not_defeat_the_de_duplication(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification"], "repeat_after_minutes": 30})
            notify.report_error(cfg, "crash", "Boom at 0x7f3a91 line 12", now=100.0)
            notify.report_error(cfg, "crash", "Boom at 0x7c0211 line 99", now=101.0)
            self.assertEqual(len(self.spawned), 1)

    def test_a_clock_set_back_does_not_silence_an_error_forever(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["notification"], "repeat_after_minutes": 30})
            notify.report_error(cfg, "crash", "x", now=10_000_000.0)
            notify.report_error(cfg, "crash", "x", now=1000.0)
            self.assertEqual(len(self.spawned), 2)

    def test_nul_bytes_cannot_stop_the_banner(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["dialog"]})
            notify.report_error(cfg, "crash", "a\x00b")
        argv = self.spawned[0][0]
        self.assertEqual(argv[argv.index("--") + 1], "ab")

    def test_long_messages_are_cut_to_one_short_line(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_in(td, notify={"methods": ["dialog"]})
            notify.report_error(cfg, "crash", "line one\n" + "x" * 1000)
        argv = self.spawned[0][0]
        text = argv[argv.index("--") + 1]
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
        from pretty_paste_link import typist
        with tempfile.TemporaryDirectory() as td, tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write(f'cache_dir = "{td}"\n')
        self.addCleanup(os.unlink, f.name)
        with mock.patch.object(cli.typist, "execute", return_value={"modifiers_released": True, "arrows_sent": False}), \
             mock.patch("pretty_paste_link.llm.predict", side_effect=lambda req, cfg: req.extras.update(llm_error="RuntimeError: Failed to authenticate") or None), \
             mock.patch("pretty_paste_link.fetch.fetch_page", return_value=None), \
             mock.patch.object(typist, "read_clipboard", return_value="https://example.com/x"), \
             mock.patch.object(cli, "_claim", return_value="t"), mock.patch.object(cli, "_is_current", return_value=True), \
             mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = cli.main(["--config", f.name, "--mode", "llm", "--no-context"])
        self.assertEqual(code, 0)
        self.assertIn("model call failed", err.getvalue())
        self.assertEqual(self.reported, [("model", "Model call failed: RuntimeError: Failed to authenticate")])

    def test_a_crash_is_reported_after_the_fallback_paste(self):
        from pretty_paste_link import typist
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
        from pretty_paste_link import typist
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
