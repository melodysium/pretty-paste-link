import io
import json
import re
import unittest
from contextlib import redirect_stdout
from unittest import mock

from pretty_paste import cli, typist, urls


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


class ChooseLabel(unittest.TestCase):
    def cfg(self):
        from pretty_paste import config
        return config.load(env={"PRETTY_PASTE_CONFIG": ""})

    def test_title_mode_uses_cleaned_title(self):
        d = cli.choose_label("https://youtu.be/xNAQ740Ahzs", self.cfg(), mode="title", page_title="Outer Wilds - Bonk% - YouTube", fetch_enabled=False)
        self.assertEqual((d.label, d.source), ("Outer Wilds - Bonk%", "title"))

    def test_llm_mode_prefers_model_then_title_then_url(self):
        cfg = self.cfg()
        with mock.patch("pretty_paste.llm.predict", return_value="Model Label"):
            self.assertEqual(cli.choose_label("https://e.com/a-b", cfg, mode="llm", page_title="T", fetch_enabled=False).label, "Model Label")
        with mock.patch("pretty_paste.llm.predict", return_value=None):
            self.assertEqual(cli.choose_label("https://e.com/a-b", cfg, mode="llm", page_title="T", fetch_enabled=False).label, "T")
            self.assertEqual(cli.choose_label("https://e.com/a-b", cfg, mode="llm", fetch_enabled=False).label, "a b")


if __name__ == "__main__":
    unittest.main()
