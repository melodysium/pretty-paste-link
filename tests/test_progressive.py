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

from tests import hermetic  # noqa: F401  (first: keeps the tests away from the real cache, log and notifications)
from pretty_paste_link import activity, cli, config, fetch, field, typist, urls
from pretty_paste_link.modes import CONTINUE, DONE, DROPPED, SKIPPED

_EMPTY = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False)
_EMPTY.close()
os.environ["PRETTY_PASTE_LINK_CONFIG"] = _EMPTY.name


class Args:
    url = None
    no_embed = False
    no_context = False


def make_display(*, select_label=True, dry=False, bundle="com.example.App", current=lambda: True, no_context=False):
    cfg = config.defaults()
    cfg.data["label"]["select_label"] = select_label
    once = mock.Mock()
    once.wait.return_value = field.FieldContext(bundle_id=bundle)
    args = Args()
    args.no_context = no_context
    return cli.Display(url="https://e.com/a", cfg=cfg, args=args, clipboard="https://e.com/a", bundle_once=once, dry=dry,
                       state_file=Path(tempfile.gettempdir()) / "pp-test-state.json", current=current)


class Typing(unittest.TestCase):
    """Patch every side effect: no clipboard, no osascript, no input queries. replace_label is faked faithfully:
    modifier wait first, then the guard, then the keystrokes."""

    def setUp(self):
        self.sent = []
        self.arrows, self.modifiers_up, self.untouched = True, True, True
        self.selection = field.Selection(bundle_id="com.example.App", location=0, length=len("a b"))
        self.keystroke_error = None

        def fake_replace(plan, *, guard, precheck=lambda: True, **kw):
            if not self.modifiers_up:
                return False
            if not precheck() or not guard():
                return False
            if self.keystroke_error:
                raise self.keystroke_error
            self.sent.append(("replace", plan))
            return True

        self.patches = [
            mock.patch.object(typist, "execute", side_effect=lambda plan, **kw: self.sent.append(("execute", plan)) or {"modifiers_released": True, "arrows_sent": self.arrows}),
            mock.patch.object(typist, "replace_label", side_effect=fake_replace),
            mock.patch.object(activity, "last_input_time", return_value=100.0),
            mock.patch.object(activity, "untouched_since", side_effect=lambda b: self.untouched),
            mock.patch.object(field, "read_selection", side_effect=lambda: self.selection),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def first(self, d, label="a b", mode="url"):
        return d.show(mode, label, first=True)

    def replace(self, d, label, mode="title", final=True):
        return d.show(mode, label, first=False, final=final)


class Replace(Typing):
    def test_selected_label_is_pasted_over_and_reselected(self):
        d = make_display()
        self.assertEqual(self.first(d), CONTINUE)
        self.assertEqual(self.replace(d, "Better [Title]"), CONTINUE)
        kind, plan = self.sent[-1]
        self.assertEqual(kind, "replace")
        self.assertEqual(plan.text, "Better \\[Title\\]")      # label only, escaped; the rest of the link stays put
        self.assertEqual((plan.pre_select, plan.lefts, plan.select_left), (0, 0, len("Better \\[Title\\]")))
        self.assertEqual(d.label, "Better [Title]")

    def test_unselected_label_is_selected_first(self):
        self.selection = field.Selection(bundle_id="com.example.App", location=3, length=0)
        d = make_display(select_label=False)
        self.assertEqual(self.first(d), CONTINUE)
        self.replace(d, "Better")
        plan = self.sent[-1][1]
        self.assertEqual((plan.pre_select, plan.select_left), (len("a b"), 0))

    def test_chain_of_upgrades_tracks_the_new_label_length(self):
        d = make_display()
        self.first(d)
        self.replace(d, "Longer title here")
        self.selection = field.Selection(bundle_id="com.example.App", location=0, length=len("Longer title here"))
        self.replace(d, "Model", mode="llm")
        self.assertEqual(self.sent[-1][1].text, "Model")

    def test_apps_that_report_no_selection_are_checked_by_app_and_activity_only(self):
        self.selection = field.Selection(bundle_id="com.hnc.Discord")
        d = make_display(bundle="com.hnc.Discord")
        self.assertEqual(self.first(d), CONTINUE)
        self.assertEqual(self.replace(d, "Better"), CONTINUE)
        self.assertEqual(self.sent[-1][0], "replace")

    def test_the_pasted_text_does_not_depend_on_the_app_in_front(self):
        for app in ("com.hnc.Discord", "com.example.App", None):
            d = make_display(bundle=app, dry=True)
            self.first(d)
            self.assertEqual(d.report["text"], "[a b](https://e.com/a)", app)
        d = make_display(bundle="com.hnc.Discord", dry=True)
        d.args.no_embed = True      # the hotkey, not the app, asks for the angle brackets
        self.first(d)
        self.assertEqual(d.report["text"], "[a b](<https://e.com/a>)")

    def test_no_replacement_when_arrows_could_not_be_sent(self):
        self.arrows = False
        self.assertEqual(self.first(make_display()), DONE)

    def test_inexact_first_label_is_never_replaced(self):
        self.assertEqual(self.first(make_display(), label="e\u0301clair"), DONE)

    def test_the_app_saying_the_selection_is_not_the_label_ends_it_before_it_starts(self):
        self.selection = field.Selection(bundle_id="com.example.App", location=0, length=99)
        d = make_display()
        self.assertEqual(self.first(d), DONE)
        self.assertIn("not_replaceable", d.notes)

    def test_no_context_means_no_replacement(self):
        self.assertEqual(self.first(make_display(no_context=True)), DONE)

    def test_an_unchanged_label_does_not_touch_the_document(self):
        d = make_display()
        self.first(d)
        self.sent.clear()
        self.assertEqual(self.replace(d, "a b"), SKIPPED)
        self.assertEqual(self.sent, [])

    def test_a_label_that_is_a_url_is_not_pasted_over_a_selection(self):
        d = make_display()
        self.first(d)
        self.sent.clear()
        self.assertEqual(self.replace(d, "https://example.com/untitled"), SKIPPED)
        self.assertEqual(self.sent, [])

    def test_an_uncountable_label_is_held_back_while_a_better_answer_can_still_come(self):
        d = make_display()
        self.first(d)
        self.sent.clear()
        self.assertEqual(self.replace(d, "Game\u2122 Title", final=False), SKIPPED)
        self.assertEqual(self.sent, [])                          # skipped, the chain goes on
        self.assertEqual(self.replace(d, "Game\u2122 Title", final=True), DONE)   # nothing better can come: apply it, then stop
        self.assertEqual(self.sent[-1][1].select_left, 0)
        self.assertFalse(d.selected)


class Refusals(Typing):
    def start(self, **kw):
        d = make_display(**kw)
        self.first(d)
        self.sent.clear()
        return d

    def test_key_or_click_since_the_last_edit(self):
        d = self.start()
        self.untouched = False
        self.assertEqual(self.replace(d, "T"), DROPPED)
        self.assertEqual(self.sent, [])
        self.assertIn("key or click", d.notes["dropped"])

    def test_selection_moved(self):
        d = self.start()
        self.selection = field.Selection(bundle_id="com.example.App", location=3, length=0)
        self.assertEqual(self.replace(d, "T"), DROPPED)

    def test_same_length_selection_somewhere_else(self):
        d = self.start()
        self.selection = field.Selection(bundle_id="com.example.App", location=10, length=3)
        self.assertEqual(self.replace(d, "T"), DROPPED)
        self.assertEqual(self.sent, [])

    def test_a_failed_selection_read_is_doubt_not_permission(self):
        d = self.start()
        self.selection = field.Selection()
        self.assertEqual(self.replace(d, "T"), DROPPED)
        self.selection = field.Selection(bundle_id="com.example.App", location=0, length=len("a b"))
        d2 = self.start()
        self.selection = field.Selection(bundle_id="com.example.App")   # the app used to report a range and now does not
        self.assertEqual(self.replace(d2, "T"), DROPPED)

    def test_other_app_in_front(self):
        d = self.start()
        self.selection = field.Selection(bundle_id="com.other.App", location=0, length=3)
        self.assertEqual(self.replace(d, "T"), DROPPED)
        self.assertEqual(self.sent, [])

    def test_a_newer_hotkey_press_takes_over(self):
        state = {"current": True}
        d = self.start(current=lambda: state["current"])
        state["current"] = False
        self.assertEqual(self.replace(d, "T"), DROPPED)
        self.assertEqual(self.sent, [])
        self.assertIn("newer hotkey press", d.notes["dropped"])

    def test_modifier_key_held(self):
        d = self.start()
        self.modifiers_up = False
        self.assertEqual(self.replace(d, "T"), DROPPED)
        self.assertEqual(d.label, "a b")   # still what is on screen

    def test_keystroke_failure_during_a_replacement_is_a_drop_not_a_crash(self):
        d = self.start()
        self.keystroke_error = typist.KeystrokeError("not allowed")
        with mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(self.replace(d, "T"), DROPPED)

    def test_an_exception_while_checking_is_a_drop_not_a_crash_or_a_second_paste(self):
        d = self.start()
        with mock.patch.object(field, "read_selection", side_effect=RuntimeError("x")), mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(self.replace(d, "T"), DROPPED)

    def test_a_failure_of_the_first_paste_is_not_swallowed(self):
        d = make_display()
        with mock.patch.object(typist, "execute", side_effect=typist.KeystrokeError("no")):
            with self.assertRaises(typist.KeystrokeError):
                d.show("url", "a b", first=True)

    def test_dry_run_checks_nothing_and_types_nothing(self):
        d = make_display(dry=True)
        self.assertEqual(self.first(d), CONTINUE)
        self.assertEqual(self.replace(d, "T"), CONTINUE)
        self.assertEqual(self.sent, [])


class TypistPieces(unittest.TestCase):
    def patched(self, **overrides):
        self.events = []
        kw = dict(
            wait_modifiers_released=mock.Mock(return_value=True),
            write_clipboard=mock.Mock(side_effect=lambda t: self.events.append(("write", t))),
            read_clipboard=mock.Mock(return_value="new"),
            run_applescript=mock.Mock(side_effect=lambda s: self.events.append(("keys", None))),
        )
        kw.update(overrides)
        stack = []
        for name, m in kw.items():
            p = mock.patch.object(typist, name, m)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(typist.time, "sleep")
        p.start()
        self.addCleanup(p.stop)
        return kw

    def test_nothing_is_sent_or_written_while_a_modifier_is_held(self):
        kw = self.patched(wait_modifiers_released=mock.Mock(return_value=False))
        guard = mock.Mock(return_value=True)
        self.assertFalse(typist.replace_label(typist.Plan("x", 0, 1), guard=guard, settle_ms=0, modifier_timeout_ms=0, restore_text="u"))
        kw["write_clipboard"].assert_not_called()
        kw["run_applescript"].assert_not_called()
        guard.assert_not_called()

    def test_the_guard_runs_after_the_modifier_wait_and_right_before_the_keystrokes(self):
        order = []
        self.patched(wait_modifiers_released=mock.Mock(side_effect=lambda t: order.append("wait") or True),
                     write_clipboard=mock.Mock(side_effect=lambda t: order.append("clip")),
                     run_applescript=mock.Mock(side_effect=lambda s: order.append("keys")))
        typist.replace_label(typist.Plan("x", 0, 1), guard=lambda: order.append("guard") or True, settle_ms=0, modifier_timeout_ms=0, restore_text=None)
        self.assertEqual(order, ["wait", "clip", "guard", "keys"])

    def test_a_refusing_guard_sends_no_keys_and_gives_the_clipboard_back(self):
        kw = self.patched(read_clipboard=mock.Mock(return_value="new"))
        self.assertFalse(typist.replace_label(typist.Plan("new", 0, 3), guard=lambda: False, settle_ms=0, modifier_timeout_ms=0, restore_text="https://u"))
        kw["run_applescript"].assert_not_called()
        self.assertEqual(self.events, [("write", "new"), ("write", "https://u")])

    def test_clipboard_restored_even_if_the_keystrokes_fail(self):
        self.patched(run_applescript=mock.Mock(side_effect=typist.KeystrokeError("no")))
        with self.assertRaises(typist.KeystrokeError):
            typist.replace_label(typist.Plan("new", 0, 3), guard=lambda: True, settle_ms=0, modifier_timeout_ms=0, restore_text="https://u")
        self.assertEqual(self.events, [("write", "new"), ("write", "https://u")])

    def test_a_clipboard_the_user_changed_meanwhile_is_left_alone(self):
        self.patched(read_clipboard=mock.Mock(return_value="something the user copied"))
        typist.replace_label(typist.Plan("new", 0, 3), guard=lambda: True, settle_ms=0, modifier_timeout_ms=0, restore_text="https://u")
        self.assertEqual(self.events, [("write", "new"), ("keys", None)])

    def test_script_order_is_select_then_paste_then_reselect(self):
        script = typist.applescript(typist.Plan("x", 0, 2, pre_select=4), 100)
        self.assertLess(script.index("{123,123,123,123} using shift"), script.index('keystroke "v"'))
        self.assertLess(script.index('keystroke "v"'), script.index("{123,123} using shift"))


class Supersession(unittest.TestCase):
    def test_a_newer_claim_supersedes_an_older_one(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(cli, "_active_path", return_value=Path(td) / "active"):
            cfg = config.defaults()
            first = cli._claim(cfg)
            self.assertTrue(cli._is_current(first, cfg))
            second = cli._claim(cfg)
            self.assertFalse(cli._is_current(first, cfg))
            self.assertTrue(cli._is_current(second, cfg))

    def test_an_unreadable_claim_counts_as_superseded(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(cli, "_active_path", return_value=Path(td) / "missing"):
            self.assertFalse(cli._is_current("x", config.defaults()))


class ChildCleanup(unittest.TestCase):
    def test_kill_outstanding_ends_a_running_model_process(self):
        from pretty_paste_link import llm
        self.addCleanup(llm.reopen)
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("r", llm._run_shell("sleep 30", None, 30)), daemon=True)
        t.start()
        for _ in range(100):
            with llm._children_lock:
                if llm._children:
                    break
            time.sleep(0.02)
        llm.kill_outstanding(close=True)
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertNotEqual(out["r"].returncode, 0)
        self.assertEqual(llm._children, set())
        with self.assertRaises(RuntimeError):   # an abandoned job thread cannot start a new child after the kill
            llm._run_shell("true", None, 5)
        llm.reopen()
        self.assertEqual(llm._run_shell("true", None, 5).returncode, 0)


class ChainsThroughTheOrchestrator(Typing):
    def run_chain(self, modes, answers, **display_kw):
        from pretty_paste_link import modes as modes_mod
        d = make_display(**display_kw)
        gates = {m: threading.Event() for m in modes}

        def job(m):
            def run():
                gates[m].wait(5)
                return answers[m]
            return run

        order_after = {"url": ["title"], "title": ["llm"]}
        shown = []

        def show(mode, label, *, first, final=True):
            for nxt in order_after.get(mode, []):
                if nxt in gates:
                    gates[nxt].set()
            v = d.show(mode, label, first=first, final=final)
            shown.append((mode, v))
            return v

        if "url" in gates:
            gates["url"].set()
        else:
            gates["title"].set()
        events, now = modes_mod.orchestrate(modes, {m: job(m) for m in modes}, show, limit_s=5)
        return d, events, now

    def test_an_uncountable_title_is_applied_once_the_model_has_nothing(self):
        d, events, now = self.run_chain(["llm", "title", "url"], {"url": "a b", "title": "Game\u2122", "llm": None})
        self.assertEqual([e.action for e in events], ["paste", "replace"])
        self.assertEqual(d.label, "Game\u2122")
        self.assertEqual(now, "title")
        self.assertEqual([k for k, _ in self.sent], ["execute", "replace"])

    def test_an_uncountable_title_is_never_applied_when_the_model_answers(self):
        self.selection = field.Selection(bundle_id="com.example.App", location=0, length=len("a b"))
        d, events, now = self.run_chain(["llm", "title", "url"], {"url": "a b", "title": "Game\u2122", "llm": "Model"})
        self.assertEqual(d.label, "Model")
        self.assertEqual([p.text for k, p in self.sent if k == "replace"], ["Model"])

    def test_without_url_an_uncountable_first_label_ends_the_chain(self):
        # known limit: the first label is pasted as soon as it arrives, countable or not
        d, events, now = self.run_chain(["llm", "title"], {"title": "Game\u2122", "llm": "Model"})
        self.assertEqual(d.label, "Game\u2122")


class LocationTracking(Typing):
    def test_unselected_chain_follows_the_caret(self):
        d = make_display(select_label=False)
        self.selection = field.Selection(bundle_id="com.example.App", location=13, length=0)   # label "a b" starts at 10
        self.assertEqual(self.first(d), CONTINUE)
        self.assertEqual(self.replace(d, "Better"), CONTINUE)
        self.selection = field.Selection(bundle_id="com.example.App", location=16, length=0)      # caret moved with the longer label
        self.assertEqual(self.replace(d, "Best of all"), CONTINUE)
        self.assertEqual([p.text for k, p in self.sent if k == "replace"], ["Better", "Best of all"])

    def test_unselected_chain_still_refuses_a_caret_that_is_somewhere_else(self):
        d = make_display(select_label=False)
        self.selection = field.Selection(bundle_id="com.example.App", location=13, length=0)
        self.first(d)
        self.replace(d, "Better")
        self.selection = field.Selection(bundle_id="com.example.App", location=13, length=0)      # stale: did not move
        self.assertEqual(self.replace(d, "Best of all"), DROPPED)


class AnchorRead(Typing):
    def test_the_app_the_early_lookup_missed_is_learned_from_the_anchor(self):
        d = make_display(bundle=None)
        self.assertEqual(self.first(d), CONTINUE)
        self.assertEqual(d.bundle, "com.example.App")

    def test_a_failed_read_after_the_paste_means_no_replacements(self):
        self.selection = field.Selection(ok=False)
        d = make_display()
        with mock.patch.object(cli.time, "sleep"):
            self.assertEqual(self.first(d), DONE)
        self.assertIn("not_replaceable", d.notes)

    def test_another_app_in_front_after_the_paste_means_no_replacements(self):
        self.selection = field.Selection(bundle_id="com.other.App", location=0, length=3)
        with mock.patch.object(cli.time, "sleep"):
            self.assertEqual(self.first(make_display()), DONE)

    def test_a_slow_accessibility_update_gets_one_retry(self):
        answers = iter([field.Selection(bundle_id="com.example.App", location=0, length=0),
                        field.Selection(bundle_id="com.example.App", location=0, length=3)])
        with mock.patch.object(field, "read_selection", side_effect=lambda: next(answers)), mock.patch.object(cli.time, "sleep"):
            self.assertEqual(self.first(make_display()), CONTINUE)


class PrecheckBeforeClipboard(unittest.TestCase):
    def test_cheap_checks_run_before_our_text_goes_on_the_clipboard(self):
        with mock.patch.object(typist, "wait_modifiers_released", return_value=True), \
             mock.patch.object(typist, "write_clipboard") as clip, mock.patch.object(typist, "run_applescript") as run:
            guard = mock.Mock(return_value=True)
            self.assertFalse(typist.replace_label(typist.Plan("x", 0, 1), guard=guard, precheck=lambda: False, settle_ms=0,
                                                  modifier_timeout_ms=0, restore_text="u"))
        clip.assert_not_called()
        guard.assert_not_called()
        run.assert_not_called()


class RemovedOption(unittest.TestCase):
    def test_send_page_title_is_called_out_not_silently_ignored(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write("[llm]\nsend_page_title = false\n")
        self.addCleanup(os.unlink, f.name)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            config.load(Path(f.name))
        self.assertIn("send_page_title", err.getvalue())


class Activity(unittest.TestCase):
    def test_last_input_is_the_most_recent_of_keys_and_clicks(self):
        seconds = {1: 50.0, 3: 400.0, 10: 7.0, 25: 900.0}
        self.assertEqual(activity.last_input_time(query=seconds.__getitem__, now=lambda: 1000.0), 993.0)

    def test_untouched_until_something_newer_than_the_baseline_happens(self):
        self.assertTrue(activity.untouched_since(993.0, sample=lambda: 993.0))
        self.assertTrue(activity.untouched_since(993.0, sample=lambda: 993.01))      # clock noise
        self.assertFalse(activity.untouched_since(993.0, sample=lambda: 995.0))      # a key press later


class RangeLongerThanText(Typing):
    """Firefox reports a selection range one longer than the text it selected (seen live: 26 for a 25 character label, in every
    run). The text is what matters, so the replacement must work there, and must still refuse a selection that is not the label."""

    def firefox(self, text, location=0, extra=1):
        return field.Selection(bundle_id="com.example.App", location=location, length=len(text) + extra, text=text)

    def test_a_range_one_longer_than_the_label_text_is_fine_when_the_text_is_the_label(self):
        self.selection = self.firefox("a b")
        d = make_display()
        self.assertEqual(self.first(d), CONTINUE)
        self.assertEqual(d.skew, 1)
        self.assertEqual(self.replace(d, "Better"), CONTINUE)   # the guard sees the old label still selected
        self.assertEqual(self.sent[-1][0], "replace")
        self.selection = self.firefox("Better")                  # the app now selects the new label; the chain goes on,
        self.assertEqual(self.replace(d, "Model", mode="llm"), CONTINUE)   # comparing text and location, not lengths

    def test_text_that_is_not_the_label_still_ends_it_and_the_note_says_what_was_seen(self):
        self.selection = self.firefox("a b c")
        d = make_display()
        self.assertEqual(self.first(d), DONE)
        self.assertIn("location 0 length 6", d.notes["not_replaceable"])
        self.assertIn("differs (5 characters)", d.notes["not_replaceable"])
        self.assertNotIn("a b c", d.notes["not_replaceable"])   # the user's own text is never written to the log

    def test_the_selection_having_moved_or_changed_before_a_replacement_stops_it(self):
        self.selection = self.firefox("a b")
        d = make_display()
        self.first(d)
        self.sent.clear()
        self.selection = self.firefox("a b", location=2)   # same text, somewhere else
        self.assertEqual(self.replace(d, "Better"), DROPPED)
        self.selection = self.firefox("a")                 # the user selected something else
        self.assertEqual(self.replace(d, "Better"), DROPPED)
        self.assertEqual(self.sent, [])

    def test_only_the_known_one_unit_quirk_is_tolerated(self):
        for extra in (-1, 2, 497):
            self.selection = self.firefox("a b", extra=extra)
            self.assertEqual(self.first(make_display()), DONE, extra)
        self.selection = self.firefox("a b", extra=0)   # an app that agrees exactly is fine too
        self.assertEqual(self.first(make_display()), CONTINUE)

    def test_a_changed_range_length_with_the_same_text_and_place_stops_a_replacement(self):
        self.selection = self.firefox("a b")
        d = make_display()
        self.first(d)
        self.selection = self.firefox("a b", extra=3)
        self.assertEqual(self.replace(d, "Better"), DROPPED)

    def test_the_label_is_compared_as_escaped_text(self):
        self.selection = self.firefox("x \\[y\\]")
        d = make_display()
        self.assertEqual(self.first(d, label="x [y]"), CONTINUE)

    def test_an_app_that_reports_no_text_keeps_the_length_rule(self):
        self.selection = field.Selection(bundle_id="com.example.App", location=0, length=len("a b") + 1)
        d = make_display()
        self.assertEqual(self.first(d), DONE)


class ReadSelection(unittest.TestCase):
    def test_the_selected_text_is_read_with_its_own_newlines_and_when_empty(self):
        for stdout, text in (("com.x.App\n12\n5\nT:hello\n", "hello"), ("com.x.App\n12\n0\nT:\n", ""),
                             ("com.x.App\n12\n5\nT:two\nlines\n", "two\nlines")):
            with mock.patch.object(field.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=stdout)):
                self.assertEqual(field.read_selection().text, text, stdout)

    def test_a_missing_selected_text_stays_none(self):
        with mock.patch.object(field.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="com.x.App\n12\n5\n")):
            self.assertIsNone(field.read_selection().text)

    def test_parses_bundle_and_range(self):
        out = mock.Mock(returncode=0, stdout="com.x.App\n12\n5\n")
        with mock.patch.object(field.subprocess, "run", return_value=out):
            self.assertEqual(field.read_selection(), field.Selection(bundle_id="com.x.App", location=12, length=5))

    def test_apps_without_a_range_still_name_themselves(self):
        out = mock.Mock(returncode=0, stdout="com.hnc.Discord\n")
        with mock.patch.object(field.subprocess, "run", return_value=out):
            self.assertEqual(field.read_selection(), field.Selection(bundle_id="com.hnc.Discord"))

    def test_a_failed_query_is_marked_failed_not_empty(self):
        with mock.patch.object(field.subprocess, "run", side_effect=OSError):
            self.assertEqual(field.read_selection(), field.Selection(ok=False))


class EndToEnd(unittest.TestCase):
    """cli.main with --dry-run and the slow parts replaced: checks the wiring, ordering and the shared fetch."""

    def setUp(self):
        p = mock.patch.object(field, "read_field", return_value=field.FieldContext(bundle_id="com.example.App"))
        p.start()
        self.addCleanup(p.stop)

    def run_cli(self, *argv, fetch_result=None, predict=None, config_text=""):
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write(config_text)
        self.addCleanup(os.unlink, f.name)
        patches = [mock.patch.object(fetch, "fetch_page", return_value=fetch_result)]
        if predict is not None:
            patches.append(mock.patch("pretty_paste_link.llm.predict", side_effect=predict))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["--dry-run", "--config", f.name, "--url", "https://example.com/some-post", *argv])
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
             mock.patch("pretty_paste_link.llm.predict", return_value="M"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.main(["--dry-run", "--url", "https://example.com/x", "--mode", "llm, title, url"])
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
             mock.patch("pretty_paste_link.llm.predict", side_effect=lambda req, cfg: called.append("model") or "M"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                cli.main(["--dry-run", "--config", f.name, "--url", "https://example.com/some-post", "--mode", "llm, title, url"])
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
