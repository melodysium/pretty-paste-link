import threading
import unittest
from unittest import mock

from pretty_paste_link import modes
from pretty_paste_link.modes import CONTINUE, DONE, DROPPED, orchestrate, parse_modes


class Parse(unittest.TestCase):
    def test_accepts_strings_and_arrays(self):
        self.assertEqual(parse_modes("llm, title, url"), ["llm", "title", "url"])
        self.assertEqual(parse_modes(" LLM ,Title"), ["llm", "title"])
        self.assertEqual(parse_modes(["title", "url"]), ["title", "url"])
        self.assertEqual(parse_modes("url"), ["url"])
        self.assertEqual(parse_modes("llm"), ["llm"])

    def test_rejects_nonsense_with_a_message_that_says_why(self):
        for bad, needle in [("", "empty"), ("llm,,url", "empty"), ([], "empty"), ("llm, llm", "more than once"),
                            ("llm, bogus", "unknown mode"), ("url, title", "put 'url' last"), ("url, llm, title", "put 'url' last"),
                            (7, "string or a list")]:
            with self.assertRaises(ValueError, msg=repr(bad)) as cm:
                parse_modes(bad)
            self.assertIn(needle, str(cm.exception), repr(bad))

    def test_url_may_be_last_or_alone_and_anything_else_may_come_first(self):
        for ok in ["url", "title, url", "llm, url", "llm, title, url", "title, llm", "llm, title"]:
            parse_modes(ok)


class Gates:
    """Deterministic ordering for threads: a job blocks until the test releases its gate."""
    def __init__(self, *names):
        self.ev = {n: threading.Event() for n in names}

    def job(self, name, label):
        def run():
            assert self.ev[name].wait(5), f"gate {name} never opened"
            return label() if callable(label) else label
        return run

    def open(self, name):
        self.ev[name].set()


class Orchestrate(unittest.TestCase):
    def run_it(self, order, jobs, show, limit=5.0):
        return orchestrate(order, jobs, show, limit_s=limit)

    def test_url_first_then_title_then_llm_each_replacing_the_last(self):
        g = Gates("title", "llm")
        shown = []

        def show(mode, label, *, first, final=True):
            shown.append((mode, label, first))
            if mode == "url":
                g.open("title")
            if mode == "title":
                g.open("llm")
            return CONTINUE

        jobs = {"url": lambda: "u", "title": g.job("title", "t"), "llm": g.job("llm", "m")}
        events, now = self.run_it(["llm", "title", "url"], jobs, show)
        self.assertEqual(shown, [("url", "u", True), ("title", "t", False), ("llm", "m", False)])
        self.assertEqual([e.action for e in events], ["paste", "replace", "replace"])
        self.assertEqual(now, "llm")

    def test_a_later_listed_mode_never_replaces_an_earlier_one(self):
        g = Gates("title", "llm")
        shown = []

        def show(mode, label, *, first, final=True):
            shown.append(mode)
            if mode == "url":
                g.open("llm")       # the model answers before the title does
            if mode == "llm":
                g.open("title")     # title now arrives, too late to matter
            return CONTINUE

        jobs = {"url": lambda: "u", "title": g.job("title", "t"), "llm": g.job("llm", "m")}
        events, now = self.run_it(["llm", "title", "url"], jobs, show)
        self.assertEqual(shown, ["url", "llm"])
        self.assertEqual(now, "llm")

    def test_answers_that_pile_up_during_a_paste_are_judged_together(self):
        done = {"title": threading.Event(), "llm": threading.Event()}
        g = Gates("title", "llm")

        def finished(name, label):
            def run():
                g.ev[name].wait(5)
                done[name].set()
                return label
            return run

        shown = []

        def show(mode, label, *, first, final=True):
            shown.append(mode)
            if first:   # while "typing" the first label, both better answers arrive
                g.open("title"); g.open("llm")
                done["title"].wait(5); done["llm"].wait(5)
                import time; time.sleep(0.05)
            return CONTINUE

        jobs = {"url": lambda: "u", "title": finished("title", "t"), "llm": finished("llm", "m")}
        self.run_it(["llm", "title", "url"], jobs, show)
        self.assertEqual(shown, ["url", "llm"])    # no replace-with-title step in between

    def test_without_url_the_first_answer_is_pasted_whatever_it_is(self):
        g = Gates("title", "llm")
        shown = []

        def show(mode, label, *, first, final=True):
            shown.append((mode, first))
            if mode == "title":
                g.open("llm")
            return CONTINUE

        jobs = {"title": g.job("title", "t"), "llm": g.job("llm", "m")}
        g.open("title")
        self.run_it(["llm", "title"], jobs, show)
        self.assertEqual(shown, [("title", True), ("llm", False)])

    def test_dropped_stops_everything_after_it(self):
        g = Gates("title", "llm")
        shown = []

        def show(mode, label, *, first, final=True):
            shown.append(mode)
            if mode == "url":
                g.open("title")
                return CONTINUE
            g.open("llm")
            return DROPPED   # the user typed

        jobs = {"url": lambda: "u", "title": g.job("title", "t"), "llm": g.job("llm", "m")}
        events, now = self.run_it(["llm", "title", "url"], jobs, show)
        self.assertEqual(shown, ["url", "title"])
        self.assertEqual([e.action for e in events], ["paste", "dropped"])
        self.assertEqual(now, "url")

    def test_done_stops_waiting(self):
        import time
        gate = threading.Event()
        jobs = {"url": lambda: "u", "llm": lambda: gate.wait(5) and "m"}
        t0 = time.monotonic()
        events, now = self.run_it(["llm", "url"], jobs, lambda *a, **k: DONE, limit=5.0)
        self.assertLess(time.monotonic() - t0, 2.0)   # did not sit out the limit
        self.assertEqual(now, "url")
        gate.set()

    def test_url_is_always_the_first_label_even_when_the_others_answer_at_once(self):
        for _ in range(60):
            shown = []
            jobs = {"url": lambda: "u", "title": lambda: "t", "llm": lambda: "m"}
            self.run_it(["llm", "title", "url"], jobs, lambda mode, label, **k: shown.append(mode) or CONTINUE)
            self.assertEqual(shown[0], "url")

    def test_final_is_true_only_when_nothing_pending_can_beat_the_label(self):
        g = Gates("title", "llm")
        seen = []

        def show(mode, label, *, first, final):
            seen.append((mode, final))
            if mode == "url":
                g.open("title")
            if mode == "title":
                g.open("llm")
            return CONTINUE

        jobs = {"url": lambda: "u", "title": g.job("title", "t"), "llm": g.job("llm", "m")}
        self.run_it(["llm", "title", "url"], jobs, show)
        self.assertEqual(seen, [("url", False), ("title", False), ("llm", True)])

    def test_a_skipped_label_stays_eligible_until_nothing_better_can_come(self):
        from pretty_paste_link.modes import SKIPPED
        g = Gates("title", "llm")
        calls = []

        def show(mode, label, *, first, final):
            calls.append((mode, final))
            if mode == "url":
                g.open("title"); g.open("llm")
                return CONTINUE
            return SKIPPED if not final else CONTINUE   # "not countable while a better answer may come"

        jobs = {"url": lambda: "u", "title": g.job("title", "t"), "llm": g.job("llm", None)}
        events, now = self.run_it(["llm", "title", "url"], jobs, show)
        # offered again, as the last label, when the model had nothing; the title may or may not arrive before that is known
        # (the two jobs run in threads), in which case it is offered once more as a non-final label first
        self.assertEqual(calls[0], ("url", False))
        self.assertEqual(calls[-1], ("title", True))
        self.assertLessEqual(set(calls[1:-1]), {("title", False)})
        self.assertEqual(now, "title")

    def test_a_skip_that_is_final_is_not_offered_again(self):
        from pretty_paste_link.modes import SKIPPED
        g = Gates("title", "llm")
        calls = []

        def show(mode, label, *, first, final):
            calls.append(mode)
            if mode == "url":
                g.open("title")
                return CONTINUE
            g.open("llm")
            return SKIPPED   # unchanged label, say

        jobs = {"url": lambda: "u", "title": g.job("title", "t"), "llm": g.job("llm", None)}
        events, now = self.run_it(["title", "llm", "url"], jobs, show)
        self.assertEqual(calls, ["url", "title"])
        self.assertEqual([e.action for e in events], ["paste"])    # no false "replace" event
        self.assertEqual(now, "url")

    def test_after_a_final_skip_the_next_best_answer_is_still_offered(self):
        from pretty_paste_link.modes import SKIPPED
        g = Gates("title", "llm")
        calls = []

        def show(mode, label, *, first, final):
            calls.append((mode, label, final))
            if first:
                g.open("title"); g.open("llm")      # both better answers pile up while the first label is typed
                import time; time.sleep(0.2)
                return CONTINUE
            return SKIPPED if label == "u" else CONTINUE   # the model just repeated the url guess

        jobs = {"url": lambda: "u", "title": g.job("title", "Title"), "llm": g.job("llm", "u")}
        events, now = self.run_it(["llm", "title", "url"], jobs, show)
        self.assertEqual([(m, l) for m, l, _ in calls], [("url", "u"), ("llm", "u"), ("title", "Title")])
        self.assertEqual(now, "title")

    def test_a_held_back_label_is_offered_one_last_time_when_the_limit_hits(self):
        from pretty_paste_link.modes import SKIPPED
        hang = threading.Event()
        calls = []

        def show(mode, label, *, first, final):
            calls.append((mode, final))
            return SKIPPED if not final else CONTINUE

        jobs = {"url": lambda: "u", "title": lambda: "t", "llm": lambda: hang.wait(5) and "m"}
        events, now = self.run_it(["llm", "title", "url"], jobs, show, limit=0.4)
        self.assertEqual(calls[-1], ("title", True))
        self.assertEqual(now, "title")
        hang.set()

    def test_answers_already_queued_are_still_read_at_the_limit(self):
        import time
        g = Gates("title")
        shown = []

        def show(mode, label, *, first, final=True):
            shown.append(mode)
            if first:
                g.open("title")
                time.sleep(0.5)   # typing the first label takes longer than the whole budget
            return CONTINUE

        self.run_it(["title", "url"], {"url": lambda: "u", "title": g.job("title", "t")}, show, limit=0.2)
        self.assertEqual(shown, ["url", "title"])

    def test_nothing_arriving_returns_none_for_the_callers_last_resort(self):
        events, now = self.run_it(["llm", "title"], {"llm": lambda: None, "title": lambda: None}, lambda *a, **k: self.fail("shown"))
        self.assertEqual((events, now), ([], None))

    def test_a_failing_job_is_just_no_answer(self):
        def boom():
            raise RuntimeError("x")
        with mock.patch("sys.stderr"):
            events, now = self.run_it(["llm", "url"], {"llm": boom, "url": lambda: "u"}, lambda *a, **k: CONTINUE)
        self.assertEqual(now, "url")

    def test_hung_job_is_abandoned_at_the_limit(self):
        gate = threading.Event()
        jobs = {"llm": lambda: gate.wait(5) and "m", "url": lambda: "u"}
        import time
        t0 = time.monotonic()
        events, now = self.run_it(["llm", "url"], jobs, lambda *a, **k: CONTINUE, limit=0.3)
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertEqual(now, "url")
        gate.set()

    def test_stops_waiting_when_nothing_pending_can_beat_what_is_shown(self):
        gate = threading.Event()
        jobs = {"llm": lambda: "m", "title": lambda: gate.wait(5) and "t", "url": lambda: "u"}
        import time
        t0 = time.monotonic()
        events, now = self.run_it(["llm", "title", "url"], jobs, lambda *a, **k: CONTINUE, limit=5.0)
        self.assertLess(time.monotonic() - t0, 2.0)   # did not wait for the title once the model had answered
        self.assertEqual(now, "llm")
        gate.set()


class StructuredDefault(unittest.TestCase):
    def test_the_default_and_the_committed_config_are_arrays(self):
        import tomllib
        from pretty_paste_link import config
        self.assertIsInstance(config.DEFAULTS["mode"], list)
        with open(config.REPO_ROOT / "config" / "config.toml", "rb") as f:
            self.assertIsInstance(tomllib.load(f)["mode"], list)
        self.assertEqual(parse_modes(config.DEFAULTS["mode"]), ["url"])


if __name__ == "__main__":
    unittest.main()
