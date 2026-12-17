"""The in-place label upgrade: what it sends, and every reason it must not send anything."""
import io
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from pretty_paste import activity, cli, config, fetch, field, typist, urls
from pretty_paste.modes import CONTINUE, DONE, DROPPED

_EMPTY = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False)
_EMPTY.close()
os.environ["PRETTY_PASTE_CONFIG"] = _EMPTY.name


class Args:
    url = None
    no_embed = False
    embed = False


def make_display(*, select_label=True, arrows=True, dry=False, bundle="com.example.App"):
    cfg = config.defaults()
    cfg.data["label"]["select_label"] = select_label
    ctx = field.FieldContext(bundle_id=bundle)
    once = mock.Mock()
    once.wait.return_value = ctx
    d = cli.Display(url="https://e.com/a", cfg=cfg, args=Args(), clipboard="https://e.com/a", bundle_once=once, dry=dry,
                    state_file=Path(tempfile.gettempdir()) / "pp-test-state.json")
    return d


class Typing(unittest.TestCase):
    """Patch every side effect: no clipboard, no osascript, no input queries."""

    def setUp(self):
        self.sent = []
        self.patches = [
            mock.patch.object(typist, "execute", side_effect=lambda plan, **kw: self.sent.append(("execute", plan)) or {"modifiers_released": True, "arrows_sent": self.arrows}),
            mock.patch.object(typist, "replace_label", side_effect=lambda plan, **kw: self.sent.append(("replace", plan)) or self.replace_ok),
            mock.patch.object(activity, "last_input_time", return_value=100.0),
            mock.patch.object(activity, "untouched_since", side_effect=lambda b: self.untouched),
            mock.patch.object(field, "read_selection", side_effect=lambda: self.selection),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.arrows, self.replace_ok, self.untouched = True, True, True
        self.selection = field.Selection(bundle_id="com.example.App", location=0, length=len("a b"))

    def first(self, d, label="a b", mode="url"):
        return d.show(mode, label, first=True)


class Replace(Typing):
    def test_selected_label_is_pasted_over_and_reselected(self):
        d = make_display()
        self.assertEqual(self.first(d), CONTINUE)
        self.assertEqual(d.show("title", "Better [Title]", first=False), CONTINUE)
        kind, plan = self.sent[-1]
        self.assertEqual(kind, "replace")
        self.assertEqual(plan.text, "Better \\[Title\\]")      # label only, escaped; the rest of the link stays put
        self.assertEqual((plan.pre_select, plan.lefts, plan.select_left), (0, 0, len("Better \\[Title\\]")))
        self.assertEqual(d.label, "Better [Title]")

    def test_unselected_label_is_selected_first(self):
        self.selection = field.Selection(bundle_id="com.example.App", location=0, length=0)
        d = make_display(select_label=False)
        self.assertEqual(self.first(d), CONTINUE)
        d.show("title", "Better", first=False)
        plan = self.sent[-1][1]
        self.assertEqual((plan.pre_select, plan.select_left), (len("a b"), 0))
        self.assertIn("using shift down", typist.applescript(plan, 0).split("keystroke")[0])   # selecting comes before the paste

    def test_chain_of_upgrades_tracks_the_new_label_length(self):
        d = make_display()
        self.first(d)
        d.show("title", "Longer title here", first=False)
        self.selection = field.Selection(bundle_id="com.example.App", location=0, length=len("Longer title here"))
        d.show("llm", "Model", first=False)
        self.assertEqual(self.sent[-1][1].text, "Model")

    def test_no_replacement_when_arrows_could_not_be_sent(self):
        self.arrows = False
        d = make_display()
        self.assertEqual(self.first(d), DONE)

    def test_inexact_first_label_is_never_replaced(self):
        d = make_display()
        self.assertEqual(self.first(d, label="e\u0301clair"), DONE)

    def test_inexact_new_label_ends_the_upgrades(self):
        d = make_display()
        self.first(d)
        self.assertEqual(d.show("llm", "éclair", first=False), DONE)
        self.assertEqual(self.sent[-1][1].select_left, 0)
        self.assertFalse(d.selected)


class Refusals(Typing):
    def start(self):
        d = make_display()
        self.first(d)
        self.sent.clear()
        return d

    def test_key_or_click_since_the_last_edit(self):
        d = self.start()
        self.untouched = False
        self.assertEqual(d.show("title", "T", first=False), DROPPED)
        self.assertEqual(self.sent, [])

    def test_selection_moved(self):
        d = self.start()
        self.selection = field.Selection(bundle_id="com.example.App", location=3, length=0)
        self.assertEqual(d.show("title", "T", first=False), DROPPED)
        self.assertEqual(self.sent, [])

    def test_selection_unknown_to_the_app_is_not_a_reason_to_stop(self):
        d = self.start()
        self.selection = field.Selection(bundle_id="com.example.App")   # Electron apps often say nothing
        self.assertEqual(d.show("title", "T", first=False), CONTINUE)

    def test_other_app_in_front(self):
        d = self.start()
        self.selection = field.Selection(bundle_id="com.other.App", location=0, length=3)
        self.assertEqual(d.show("title", "T", first=False), DROPPED)
        self.assertEqual(self.sent, [])

    def test_modifier_key_held(self):
        d = self.start()
        self.replace_ok = False
        self.assertEqual(d.show("title", "T", first=False), DROPPED)
        self.assertEqual(d.label, "a b")   # still what is on screen

    def test_an_exception_while_replacing_is_a_drop_not_a_crash_or_a_second_paste(self):
        d = self.start()
        with mock.patch.object(field, "read_selection", side_effect=RuntimeError("x")), mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(d.show("title", "T", first=False), DROPPED)

    def test_dry_run_checks_nothing_and_types_nothing(self):
        d = make_display(dry=True)
        self.assertEqual(self.first(d), CONTINUE)
        self.assertEqual(d.show("title", "T", first=False), CONTINUE)
        self.assertEqual(self.sent, [])


class TypistPieces(unittest.TestCase):
    def test_replace_label_sends_nothing_while_a_modifier_is_held(self):
        with mock.patch.object(typist, "wait_modifiers_released", return_value=False), \
             mock.patch.object(typist, "write_clipboard") as clip, mock.patch.object(typist, "run_applescript") as run:
            self.assertFalse(typist.replace_label(typist.Plan("x", 0, 1), settle_ms=0, modifier_timeout_ms=0, restore_text="u"))
        clip.assert_not_called()
        run.assert_not_called()

    def test_replace_label_restores_the_clipboard_even_if_the_keystrokes_fail(self):
        calls = []
        with mock.patch.object(typist, "wait_modifiers_released", return_value=True), \
             mock.patch.object(typist, "write_clipboard", side_effect=lambda t: calls.append(t)), \
             mock.patch.object(typist, "run_applescript", side_effect=typist.KeystrokeError("no")), mock.patch.object(typist.time, "sleep"):
            with self.assertRaises(typist.KeystrokeError):
                typist.replace_label(typist.Plan("new", 0, 3), settle_ms=0, modifier_timeout_ms=0, restore_text="https://u")
        self.assertEqual(calls, ["new", "https://u"])

    def test_script_order_is_select_then_paste_then_reselect(self):
        script = typist.applescript(typist.Plan("x", 0, 2, pre_select=4), 100)
        self.assertLess(script.index("{123,123,123,123} using shift"), script.index('keystroke "v"'))
        self.assertLess(script.index('keystroke "v"'), script.index("{123,123} using shift"))


class Activity(unittest.TestCase):
    def test_last_input_is_the_most_recent_of_keys_and_clicks(self):
        seconds = {1: 50.0, 3: 400.0, 10: 7.0, 25: 900.0}
        self.assertEqual(activity.last_input_time(query=seconds.__getitem__, now=lambda: 1000.0), 993.0)

    def test_untouched_until_something_newer_than_the_baseline_happens(self):
        self.assertTrue(activity.untouched_since(993.0, sample=lambda: 993.0))
        self.assertTrue(activity.untouched_since(993.0, sample=lambda: 993.01))      # clock noise
        self.assertFalse(activity.untouched_since(993.0, sample=lambda: 995.0))      # a key press later

    def test_real_query_is_stable_between_two_quick_samples(self):
        a = activity.last_input_time()
        time.sleep(0.05)
        self.assertTrue(activity.untouched_since(a) or activity.last_input_time() > a)   # (a human may have typed meanwhile)


class ReadSelection(unittest.TestCase):
    def test_parses_bundle_and_range(self):
        out = mock.Mock(returncode=0, stdout="com.x.App\n12\n5\n")
        with mock.patch.object(field.subprocess, "run", return_value=out):
            self.assertEqual(field.read_selection(), field.Selection("com.x.App", 12, 5))

    def test_apps_without_a_range_still_name_themselves(self):
        out = mock.Mock(returncode=0, stdout="com.hnc.Discord\n")
        with mock.patch.object(field.subprocess, "run", return_value=out):
            self.assertEqual(field.read_selection(), field.Selection("com.hnc.Discord", None, None))

    def test_failure_is_an_empty_selection(self):
        with mock.patch.object(field.subprocess, "run", side_effect=OSError):
            self.assertEqual(field.read_selection(), field.Selection())


class EndToEnd(unittest.TestCase):
    """cli.main with --dry-run and the slow parts replaced: checks the wiring, ordering and the shared fetch."""

    def run_cli(self, *argv, fetch_result=None, predict=None, config_text=""):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write(config_text)
        self.addCleanup(os.unlink, f.name)
        patches = [mock.patch.object(fetch, "fetch_page", return_value=fetch_result)]
        if predict is not None:
            patches.append(mock.patch("pretty_paste.llm.predict", side_effect=predict))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["--dry-run", "--no-context", "--config", f.name, "--url", "https://example.com/some-post", *argv])
        self.assertEqual(code, 0)
        return json.loads(buf.getvalue())

    def test_url_then_title_then_llm_and_the_model_saw_the_title(self):
        seen = {}

        def predict(req, cfg):
            seen["title"] = req.page_title
            time.sleep(0.3)   # slower than the fetch, as in real life
            return "Model Label"

        out = self.run_cli("--mode", "llm, title, url", fetch_result=fetch.Page("Fetched Title - YouTube"), predict=predict)
        self.assertEqual([(e["mode"], e["action"]) for e in out["events"]], [("url", "paste"), ("title", "replace"), ("llm", "replace")])
        self.assertEqual(out["label_source"], "url")           # what was pasted first
        self.assertEqual(out["final_label"], "Model Label")
        self.assertEqual(seen["title"], "Fetched Title - YouTube")   # the fetch is part of llm mode

    def test_llm_alone_waits_for_its_answer_and_falls_back_to_the_url_guess(self):
        out = self.run_cli("--mode", "llm", fetch_result=None, predict=lambda req, cfg: None)
        self.assertEqual([e["action"] for e in out["events"]], ["paste"])
        self.assertEqual((out["label"], out["label_source"]), ("some post", "url"))
        self.assertIn("no listed mode answered", out["events"][0]["detail"])

    def test_one_fetch_serves_title_and_llm(self):
        with mock.patch.object(fetch, "fetch_page", return_value=fetch.Page("T")) as fp, \
             mock.patch("pretty_paste.llm.predict", return_value="M"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.main(["--dry-run", "--no-context", "--url", "https://example.com/x", "--mode", "llm, title, url"])
        self.assertEqual(fp.call_count, 1)

    def test_no_fetch_flag_means_no_title_for_the_model_either(self):
        seen = {}
        self.run_cli("--mode", "llm", "--no-fetch", predict=lambda req, cfg: seen.setdefault("t", req.page_title) or "M")
        self.assertIsNone(seen["t"])

    def test_skipped_hosts_are_neither_fetched_nor_sent_to_the_model(self):
        called = []
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write('[fetch]\nskip_hosts = ["example.com"]\n')
        self.addCleanup(os.unlink, f.name)
        with mock.patch.object(fetch, "_get", side_effect=lambda *a, **k: called.append("fetch")) as g, \
             mock.patch("pretty_paste.llm.predict", side_effect=lambda req, cfg: called.append("model") or "M"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.main(["--dry-run", "--no-context", "--config", f.name, "--url", "https://example.com/some-post", "--mode", "llm, title, url"])
        self.assertEqual(called, [])
        self.assertEqual(json.loads(buf.getvalue())["final_label"], "some post")

    def test_bad_mode_lists_fail_loudly_not_silently(self):
        for bad in ["url, llm", "llm, llm", "nope"]:
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                code = cli.main(["--dry-run", "--no-context", "--no-fetch", "--url", "https://e.com/x", "--mode", bad])
            self.assertEqual(code, 1, bad)
            self.assertIn("ValueError", err.getvalue())

    def test_array_syntax_in_the_config_file(self):
        out = self.run_cli(fetch_result=fetch.Page("T"), config_text='mode = ["title", "url"]\n')
        self.assertEqual(out["mode"], "title, url")
        self.assertEqual(out["final_label"], "T")


if __name__ == "__main__":
    unittest.main()
