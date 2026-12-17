import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from pretty_paste_link import cli, config, deadline

ROOT = Path(__file__).resolve().parent.parent


class CallWithDeadline(unittest.TestCase):
    def test_returns_value_raises_and_times_out(self):
        self.assertEqual(deadline.call_with_deadline(lambda x: x + 1, 1, timeout=1.0), 2)
        with self.assertRaises(ZeroDivisionError):
            deadline.call_with_deadline(lambda: 1 / 0, timeout=1.0)
        stop = threading.Event()
        t0 = time.monotonic()
        got = deadline.call_with_deadline(stop.wait, 30, timeout=0.2)
        self.assertIs(got, deadline.TIMED_OUT)
        self.assertLess(time.monotonic() - t0, 1.0)
        stop.set()


class CallerEnforcesLimits(unittest.TestCase):
    def test_hung_model_call_falls_back_within_the_budget(self):
        cfg = config.defaults()
        cfg.data["llm"].update(provider="command", command="sleep 30", timeout_seconds=0.3)
        t0 = time.monotonic()
        d = cli.choose_label("https://example.com/some-post", cfg, mode="llm", fetch_enabled=False)
        self.assertLess(time.monotonic() - t0, 3.0)
        self.assertEqual(d.source, "url")
        self.assertIn("llm_error", d.notes)

    def test_hung_fetch_does_not_block(self):
        from pretty_paste_link import fetch
        cfg = config.defaults()
        cfg.data["fetch"]["timeout_seconds"] = 0.2
        original = fetch.fetch_page
        fetch.fetch_page = lambda *a, **k: time.sleep(30)
        try:
            t0 = time.monotonic()
            d = cli.choose_label("https://example.com/some-post", cfg, mode="title")
            self.assertLess(time.monotonic() - t0, 3.0)
            self.assertEqual(d.source, "url")
        finally:
            fetch.fetch_page = original


class EvalReachesTheProvider(unittest.TestCase):
    def test_llm_mode_calls_the_configured_command(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONDONTWRITEBYTECODE="1")
        with tempfile.TemporaryDirectory() as td:
            env["PRETTY_PASTE_LINK_CONFIG"] = str(Path(td) / "empty.toml")
            out = subprocess.run(
                [sys.executable, "-B", str(ROOT / "scripts" / "eval.py"), "--mode", "llm", "--provider", "command",
                 "--command", "echo STUBLABEL", "--only", "xkcd", "--json"],
                capture_output=True, text=True, env=env, timeout=60, cwd=td)
        self.assertEqual(out.returncode, 0, out.stderr)
        row = json.loads(out.stdout.splitlines()[-1])[0]
        self.assertEqual((row["pred"], row["source"]), ("STUBLABEL", "llm"))


if __name__ == "__main__":
    unittest.main()
