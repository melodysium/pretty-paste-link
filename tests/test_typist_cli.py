import io
import json
import re
import unittest
from contextlib import redirect_stdout
from unittest import mock

from tests import hermetic  # noqa: F401  (first: keeps the tests away from the real cache, log and notifications)
from pretty_paste_link import cli, typist, urls

import os
import tempfile

_EMPTY_CONFIG = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False)
_EMPTY_CONFIG.close()
os.environ["PRETTY_PASTE_LINK_CONFIG"] = _EMPTY_CONFIG.name   # hermetic: never read the developer's real config (or call a real model)


class AppleScriptGeneration(unittest.TestCase):
    def test_paste_then_select_label(self):
        link = urls.build_link("abc", "https://e.com")
        plan = typist.plan_for(link, select_label=True)
        self.assertEqual((plan.lefts, plan.select_left), (len("](https://e.com)"), 3))
        script = typist.applescript(plan, 120)
        self.assertIn('keystroke "v" using command down', script)
        self.assertIn("delay 0.120", script)
        lefts = re.search(r"key code \{([\d,]+)\}\n", script).group(1).split(",")
        self.assertEqual(len(lefts), plan.lefts)
        self.assertEqual(set(lefts), {"123"})
        self.assertIn("using shift down", script)

    def test_no_selection_when_disabled_or_empty_label(self):
        link = urls.build_link("", "https://e.com")
        plan = typist.plan_for(link, select_label=False)
        self.assertEqual(plan.select_left, 0)
        self.assertNotIn("shift", typist.applescript(plan, 100))

    def test_hop_out_uses_right_arrows_only(self):
        script = typist.applescript(typist.Plan(text="", lefts=0, select_left=0, rights=5), 0)
        self.assertNotIn("keystroke", script)
        self.assertIn("key code {124,124,124,124,124}", script)


class PlanSafety(unittest.TestCase):
    def test_inexact_label_means_no_selection(self):
        link = urls.build_link("flag \U0001F3F4\U000E0067\U000E0062\U000E007F", "https://e.com")
        plan = typist.plan_for(link, select_label=True)
        self.assertEqual(plan.select_left, 0)
        self.assertEqual(plan.lefts, link.tail_len)  # the tail is plain ASCII, so the caret may still move

    def test_inexact_tail_means_no_arrows_at_all(self):
        link = urls.build_link("x", "https://e.com/e\u0301")
        plan = typist.plan_for(link, select_label=True)
        self.assertEqual((plan.lefts, plan.select_left), (0, 0))

    def test_huge_url_means_no_arrows(self):
        link = urls.build_link("x", "https://e.com/" + "a" * 3000)
        self.assertEqual(typist.plan_for(link, select_label=True).lefts, 0)


class ModifierWait(unittest.TestCase):
    def test_returns_true_when_already_up(self):
        self.assertTrue(typist.wait_modifiers_released(100, poll=lambda: False, sleep=lambda s: None))

    def test_waits_then_succeeds(self):
        states = iter([True, True, False])
        self.assertTrue(typist.wait_modifiers_released(1000, poll=lambda: next(states), sleep=lambda s: None))

    def test_times_out(self):
        t = [0.0]
        def clock():
            t[0] += 0.5
            return t[0]
        self.assertFalse(typist.wait_modifiers_released(1000, poll=lambda: True, sleep=lambda s: None, clock=clock))

    def test_real_query_does_not_crash(self):
        self.assertIsInstance(typist.modifiers_down(), bool)  # read-only CoreGraphics call


class DryRun(unittest.TestCase):
    def run_cli(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["--dry-run", "--no-context", "--no-fetch", *argv])
        self.assertEqual(code, 0)
        return json.loads(buf.getvalue())

    def test_url_mode(self):
        out = self.run_cli("--url", "https://open.spotify.com/track/6z9vNQEWDkAmAKTNi1ulDZ")
        self.assertEqual(out["text"], "[Spotify track](https://open.spotify.com/track/6z9vNQEWDkAmAKTNi1ulDZ)")
        self.assertEqual(out["plan"]["select_left"], len("Spotify track"))

    def test_non_url_is_plain_paste(self):
        out = self.run_cli("--url", "just some words")
        self.assertEqual(out["action"], "plain-paste")

    def test_label_override_and_no_embed(self):
        out = self.run_cli("--url", "https://youtu.be/xNAQ740Ahzs", "--label", "Outer Wilds - Bonk%", "--no-embed")
        self.assertEqual(out["text"], "[Outer Wilds - Bonk%](<https://youtu.be/xNAQ740Ahzs>)")

    def test_strip_tracking_option(self):
        import os, tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write("[url]\nstrip_tracking = true\n")
        try:
            out = self.run_cli("--config", f.name, "--url", "https://youtu.be/xNAQ740Ahzs?si=abc&t=5", "--label", "x")
        finally:
            os.unlink(f.name)
        self.assertEqual(out["text"], "[x](https://youtu.be/xNAQ740Ahzs?t=5)")

    def test_llm_mode_falls_back_when_model_unreachable(self):
        import os, tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write('[llm]\nprovider = "command"\ncommand = "exit 3"\n')  # never touch a real model in tests
        self.addCleanup(os.unlink, f.name)
        out = self.run_cli("--config", f.name, "--url", "https://xkcd.com/3338/", "--mode", "llm")
        self.assertEqual(out["label"], "xkcd 3338")
        self.assertEqual(out["label_source"], "url")
        self.assertIn("llm_error", out["notes"])


class ChooseLabelPrivacy(unittest.TestCase):
    def test_skip_hosts_keeps_the_url_away_from_the_model(self):
        from pretty_paste_link import config
        cfg = config.defaults()
        cfg.data["fetch"]["skip_hosts"] = ["*.corp.example"]
        with mock.patch("pretty_paste_link.llm.predict") as predict:
            d = cli.choose_label("https://wiki.corp.example/a-b", cfg, mode="llm", fetch_enabled=False)
        predict.assert_not_called()
        self.assertEqual((d.label, d.source), ("a b", "url"))
        self.assertIn("llm_skipped", d.notes)


class ChooseLabel(unittest.TestCase):
    def cfg(self):
        from pretty_paste_link import config
        return config.defaults()

    def test_title_mode_uses_cleaned_title(self):
        d = cli.choose_label("https://youtu.be/xNAQ740Ahzs", self.cfg(), mode="title", page_title="Outer Wilds - Bonk% - YouTube", fetch_enabled=False)
        self.assertEqual((d.label, d.source), ("Outer Wilds - Bonk%", "title"))

    def test_llm_mode_uses_the_model_and_otherwise_the_url_guess_only(self):
        cfg = self.cfg()
        with mock.patch("pretty_paste_link.llm.predict", return_value="Model Label"):
            self.assertEqual(cli.choose_label("https://e.com/a-b", cfg, mode="llm", page_title="T", fetch_enabled=False).label, "Model Label")
        with mock.patch("pretty_paste_link.llm.predict", return_value=None):
            # a single mode never borrows another: list "llm, title, url" for that
            self.assertEqual(cli.choose_label("https://e.com/a-b", cfg, mode="llm", page_title="T", fetch_enabled=False).label, "a b")

    def test_llm_always_gets_the_page_title(self):
        seen = {}
        def fake_predict(req, cfg):
            seen["title"] = req.page_title
            return "L"
        with mock.patch("pretty_paste_link.llm.predict", side_effect=fake_predict):
            cli.choose_label("https://e.com/a-b", self.cfg(), mode="llm", page_title="Fetched Title", fetch_enabled=False)
        self.assertEqual(seen["title"], "Fetched Title")

    def test_single_mode_only(self):
        with self.assertRaises(ValueError) as cm:
            cli.choose_label("https://e.com/a-b", self.cfg(), mode="llm, title", fetch_enabled=False)
        self.assertIn("exactly one mode", str(cm.exception))


if __name__ == "__main__":
    unittest.main()


class FailureSafety(unittest.TestCase):
    def test_clipboard_restored_when_keystrokes_fail(self):
        calls = []
        with mock.patch.object(typist, "wait_modifiers_released", return_value=True), \
             mock.patch.object(typist, "write_clipboard", side_effect=lambda t: calls.append(("clip", t))), \
             mock.patch.object(typist, "read_clipboard", return_value="[a](u)"), \
             mock.patch.object(typist, "run_applescript", side_effect=typist.KeystrokeError("not allowed assistive access")), \
             mock.patch.object(typist.time, "sleep"):
            with self.assertRaises(typist.KeystrokeError):
                typist.execute(typist.Plan("[a](u)", 1, 1), settle_ms=0, modifier_timeout_ms=0, restore_text="https://u")
        self.assertEqual(calls, [("clip", "[a](u)"), ("clip", "https://u")])

    def test_osascript_stderr_is_surfaced(self):
        import subprocess
        err = subprocess.CalledProcessError(1, "osascript", stderr="osascript is not allowed assistive access")
        with mock.patch.object(typist.subprocess, "run", side_effect=err):
            with self.assertRaises(typist.KeystrokeError) as cm:
                typist.run_applescript("x")
        self.assertIn("not allowed assistive access", str(cm.exception))

    def test_crash_falls_back_to_plain_paste(self):
        typist.attempted_paste = False
        with mock.patch.object(cli, "_run", side_effect=RuntimeError("boom")), \
             mock.patch.object(typist, "wait_modifiers_released"), \
             mock.patch.object(typist, "plain_paste") as pp, mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(cli.main(["--no-context"]), 1)
        pp.assert_called_once()

    def test_no_second_paste_once_keystrokes_were_attempted(self):
        typist.attempted_paste = True
        try:
            with mock.patch.object(cli, "_run", side_effect=RuntimeError("boom")), \
                 mock.patch.object(typist, "plain_paste") as pp, mock.patch("sys.stderr", new_callable=io.StringIO):
                cli.main(["--no-context"])
            pp.assert_not_called()
        finally:
            typist.attempted_paste = False

    def test_dry_run_never_pastes_on_crash(self):
        with mock.patch.object(cli, "_run", side_effect=RuntimeError("boom")), \
             mock.patch.object(typist, "plain_paste") as pp, mock.patch("sys.stderr", new_callable=io.StringIO):
            cli.main(["--dry-run"])
        pp.assert_not_called()

    def test_invalid_url_is_just_not_a_url(self):
        for text in ["http://[abc", "https://[::1", "http://exa mple.com"]:
            self.assertIsNone(urls.parse_clipboard_url(text), text)
