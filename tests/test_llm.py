import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from pretty_paste import config, llm


def make_cfg(**llm_over):
    cfg = config.load(env={"PRETTY_PASTE_CONFIG": ""})
    cfg.data["llm"].update(llm_over)
    return cfg


class Sanitize(unittest.TestCase):
    def test_variants(self):
        cases = {
            "Anthropic are the Good Guys": "Anthropic are the Good Guys",
            '  "quoted"  ': "quoted",
            "Label: this song": "this song",
            "[whole link](https://e.com)": "whole link",
            "`code`": "code",
            "first line\nsecond line": "first line",
            "": None, "   ": None, "NONE": None,
        }
        for raw, want in cases.items():
            self.assertEqual(llm.sanitize(raw), want, repr(raw))

    def test_truncates(self):
        self.assertEqual(len(llm.sanitize("x" * 500)), 100)


class Prompt(unittest.TestCase):
    def test_examples_expanded_from_fixture_and_only_real_urls(self):
        prompt = llm.build_system_prompt(make_cfg())
        self.assertNotIn("{{examples}}", prompt)
        self.assertIn("<example>", prompt)
        self.assertIn("Label: Anthropic are the Good Guys", prompt)
        self.assertNotIn("code-forge-PR-link", prompt)  # redacted examples have no URL, so they are skipped

    def test_request_format_clips_and_includes_title(self):
        req = llm.Request(url="https://e.com/a", heuristic="a", page_title="T", before="x" * 1000, after="y")
        text = llm.format_request(req, side_chars=10)
        self.assertIn("Page title: T", text)
        self.assertIn('"…' + "x" * 10 + '"', text)

    def test_request_format_can_omit_private_parts(self):
        req = llm.Request(url="https://e.com/a", page_title="T", before="secret text", after="more")
        text = llm.format_request(req, with_title=False, with_field=False)
        self.assertNotIn("secret", text)
        self.assertNotIn("Page title", text)


class _Handler(BaseHTTPRequestHandler):
    seen = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        _Handler.seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
        if self.path.endswith("/messages"):
            reply = {"content": [{"type": "text", "text": "Fake Anthropic Label"}]}
        else:
            reply = {"choices": [{"message": {"content": "Fake OpenAI Label"}}]}
        out = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class Providers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        _Handler.seen.clear()

    def test_anthropic_request_shape_and_response(self):
        cfg = make_cfg(provider="anthropic", base_url=f"{self.base}/v1/messages", api_key_command="echo test-key", model="m-1")
        got = llm.predict(llm.Request(url="https://e.com/a", before="see "), cfg)
        self.assertEqual(got, "Fake Anthropic Label")
        seen = _Handler.seen[0]
        self.assertEqual(seen["headers"]["x-api-key"], "test-key")
        self.assertEqual(seen["headers"]["anthropic-version"], "2023-06-01")
        self.assertEqual(seen["body"]["model"], "m-1")
        self.assertIn("Markdown inline link", seen["body"]["system"])
        self.assertIn("URL: https://e.com/a", seen["body"]["messages"][0]["content"])

    def test_openai_compatible(self):
        cfg = make_cfg(provider="openai_compatible", base_url=f"{self.base}/v1", api_key_command="", api_key_env="NOPE_NOT_SET", model="llama")
        self.assertEqual(llm.predict(llm.Request(url="https://e.com/a"), cfg), "Fake OpenAI Label")
        seen = _Handler.seen[0]
        self.assertTrue(seen["path"].endswith("/chat/completions"))
        self.assertNotIn("authorization", seen["headers"])
        self.assertEqual([m["role"] for m in seen["body"]["messages"]], ["system", "user"])

    def test_command_provider_gets_json_on_stdin(self):
        cfg = make_cfg(provider="command", command="python3 -c \"import sys,json; d=json.load(sys.stdin); print('cmd:' + d['user'].splitlines()[0])\"")
        self.assertEqual(llm.predict(llm.Request(url="https://e.com/a"), cfg), "cmd:URL: https://e.com/a")

    def test_claude_cli_argv_is_headless_and_toolless(self):
        argv = llm.claude_cli_argv("SYS", {"claude_command": "claude", "model": "haiku"})
        self.assertEqual(argv[:2], ["claude", "-p"])
        self.assertIn("--no-session-persistence", argv)
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
        self.assertEqual(argv[argv.index("--model") + 1], "haiku")
        self.assertEqual(argv[-2:], ["--system-prompt", "SYS"])

    def test_claude_cli_provider_with_stub_binary(self):
        import os, stat, tempfile
        with tempfile.TemporaryDirectory() as d:
            stub = os.path.join(d, "claude")
            with open(stub, "w") as f:
                f.write("#!/bin/sh\ncat >/dev/null\necho 'Stub Label'\n")
            os.chmod(stub, os.stat(stub).st_mode | stat.S_IXUSR)
            cfg = make_cfg(provider="claude_cli", claude_command=stub)
            self.assertEqual(llm.predict(llm.Request(url="https://e.com/a"), cfg), "Stub Label")

    def test_claude_cli_failure_degrades(self):
        cfg = make_cfg(provider="claude_cli", claude_command="/nonexistent/claude")
        req = llm.Request(url="https://e.com/a")
        self.assertIsNone(llm.predict(req, cfg))
        self.assertIn("llm_error", req.extras)

    def test_failures_return_none_and_record_reason(self):
        req = llm.Request(url="https://e.com/a")
        self.assertIsNone(llm.predict(req, make_cfg(provider="anthropic", api_key_command="", api_key_env="NOPE_NOT_SET")))
        self.assertIn("no Anthropic API key", req.extras["llm_error"])
        req = llm.Request(url="https://e.com/a")
        self.assertIsNone(llm.predict(req, make_cfg(provider="openai_compatible", base_url="http://127.0.0.1:9/v1", timeout_seconds=0.3)))
        self.assertIn("llm_error", req.extras)

    def test_unknown_provider_degrades(self):
        req = llm.Request(url="https://e.com/a")
        self.assertIsNone(llm.predict(req, make_cfg(provider="nope")))
        self.assertIn("llm_error", req.extras)


if __name__ == "__main__":
    unittest.main()
