import unittest

from pretty_paste_link import fetch, field, config


class TitleExtraction(unittest.TestCase):
    def test_prefers_og_title(self):
        doc = '<html><head><title>Fallback</title><meta property="og:title" content="Love &amp; Ponystep"></head>'
        self.assertEqual(fetch.extract_title(doc), "Love & Ponystep")

    def test_og_with_content_first_and_single_quotes(self):
        doc = "<meta content='A \"quoted\" title' property='og:title'>"
        self.assertEqual(fetch.extract_title(doc), 'A "quoted" title')

    def test_title_tag_whitespace_collapsed(self):
        self.assertEqual(fetch.extract_title("<title>\n  Hello\n   world </title>"), "Hello world")

    def test_none_when_absent(self):
        self.assertIsNone(fetch.extract_title("<p>nothing</p>"))

    def test_clean_title_drops_one_site_suffix(self):
        self.assertEqual(fetch.clean_title("Humans Need Not Apply - YouTube"), "Humans Need Not Apply")
        self.assertEqual(fetch.clean_title("Love & Ponystep | Spotify"), "Love & Ponystep")
        self.assertEqual(fetch.clean_title("Just a title"), "Just a title")
        self.assertEqual(fetch.clean_title("Outer Wilds - Bonk% - YouTube"), "Outer Wilds - Bonk%")

    def test_skip_hosts(self):
        self.assertTrue(fetch.host_skipped("https://wiki.corp.example/x", ["*.corp.example"]))
        self.assertFalse(fetch.host_skipped("https://xkcd.com/1", ["*.corp.example"]))

    def test_fetch_skips_without_network_when_host_skipped(self):
        cfg = config.defaults().data
        cfg["fetch"]["skip_hosts"] = ["*.corp.example"]
        self.assertIsNone(fetch.fetch_title("https://wiki.corp.example/x", cfg))


class FieldParsing(unittest.TestCase):
    def test_bundle_only(self):
        ctx = field.parse_output("com.apple.Notes\n")
        self.assertEqual((ctx.bundle_id, ctx.before, ctx.after), ("com.apple.Notes", "", ""))

    def test_text_split_at_caret(self):
        ctx = field.parse_output("com.x\n6\n0\nhello world")
        self.assertEqual((ctx.before, ctx.after), ("hello ", "world"))

    def test_selection_is_dropped(self):
        ctx = field.parse_output("com.x\n6\n5\nhello world!")
        self.assertEqual((ctx.before, ctx.after), ("hello ", "!"))

    def test_utf16_offsets(self):
        # 👍 is two UTF-16 code units, one Python code point
        ctx = field.parse_output("com.x\n3\n0\n👍 a")
        self.assertEqual((ctx.before, ctx.after), ("👍 ", "a"))

    def test_multiline_value_kept_whole(self):
        ctx = field.parse_output("com.x\n2\n0\nab\ncd\nef")
        self.assertEqual((ctx.before, ctx.after), ("ab", "\ncd\nef"))

    def test_garbage_range_degrades_to_bundle_only(self):
        ctx = field.parse_output("com.x\nmissing value\nmissing value\ntext")
        self.assertEqual((ctx.bundle_id, ctx.before, ctx.after), ("com.x", "", ""))


if __name__ == "__main__":
    unittest.main()


class FetchHardening(unittest.TestCase):
    def test_pathological_html_is_linear(self):
        import time
        for doc in ["<meta " * 60000, "<title " * 60000, "<meta property='og:title' " * 20000, "<" * 200000]:
            t = time.monotonic()
            fetch.extract_title(doc)
            self.assertLess(time.monotonic() - t, 1.0)

    def test_only_the_head_counts(self):
        self.assertEqual(fetch.extract_title("<head><title>Real</title></head><body><title>Fake</title>"), "Real")
        self.assertIsNone(fetch.extract_title("<body><title>Late</title>"))

    def test_title_is_cleaned_and_capped(self):
        t = fetch.extract_title("<title>a\n\x00b‮c</title>")
        self.assertEqual(t, "a bc")   # controls become spaces; the bidi mark just vanishes
        self.assertLessEqual(len(fetch.extract_title("<title>" + "x" * 5000 + "</title>")), fetch.MAX_TITLE_CHARS)

    def test_hyphen_suffix_only_for_known_sites_or_the_urls_own_brand(self):
        self.assertEqual(fetch.clean_title("Spider-Man - No Way Home"), "Spider-Man - No Way Home")
        self.assertEqual(fetch.clean_title("Rust - A language empowering everyone"), "Rust - A language empowering everyone")
        self.assertEqual(fetch.clean_title("Cool post - Example Blog", brand="example blog"), "Cool post")
        self.assertEqual(fetch.clean_title("Cool post - YouTube"), "Cool post")
        self.assertEqual(fetch.clean_title("Cool post | YouTube"), "Cool post")
        self.assertEqual(fetch.clean_title("Cool post | Any Site"), "Cool post | Any Site")
        self.assertEqual(fetch.clean_title("Michelle Gurevich \u2013 There's No One Answer for Life"),
                         "Michelle Gurevich \u2013 There's No One Answer for Life")

    def test_skip_hosts_matches_bare_domain_too(self):
        self.assertTrue(fetch.host_skipped("https://corp.example/x", ["*.corp.example"]))
        self.assertTrue(fetch.host_skipped("https://WIKI.corp.example/x", ["*.CORP.example"]))
        self.assertFalse(fetch.host_skipped("https://notcorp.example/x", ["*.corp.example"]))

    def test_skip_hosts_ignores_trailing_dot_case_and_idn(self):
        for url in ["https://wiki.corp.example./x", "https://WIKI.Corp.Example/x"]:
            self.assertTrue(fetch.host_skipped(url, ["wiki.corp.example"]), url)
        self.assertTrue(fetch.host_skipped("https://m\u00fcnchen.example/x", ["xn--mnchen-3ya.example"]))
        self.assertTrue(fetch.host_skipped("https://xn--mnchen-3ya.example/x", ["m\u00fcnchen.example"]))

    def test_percent_encoded_hosts_cannot_slip_past_the_checks(self):
        import urllib.error, urllib.request
        skip = ["*.corp.example"]
        for u in ["http://%31%32%37.0.0.1/x", "http://127%2e0.0.1/", "http://%6c%6f%63%61%6c%68%6f%73%74/", "http://localhost%2e/",
                  "https://wiki.%63orp.example/"]:
            self.assertFalse(fetch._allowed(u, skip), u)
        self.assertTrue(fetch.host_skipped("https://wiki.%63orp.example/", skip))
        self.assertTrue(fetch.is_private_host(fetch._url_host("http://%31%32%37.0.0.1/x")))
        handler = fetch._CheckedRedirects(skip)
        req = urllib.request.Request("https://ok.example/a")
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(req, None, 302, "Found", {}, "http://%31%32%37.0.0.1:8080/x")

    def test_alternate_full_stops_count_as_trailing_dots(self):
        import urllib.error, urllib.request
        skip = ["*.corp.example"]
        for dot in ["\u3002", "\uff0e", "\uff61"]:
            self.assertTrue(fetch.is_private_host("localhost" + dot), dot)
            self.assertTrue(fetch.is_private_host("127.0.0.1" + dot), dot)
            self.assertTrue(fetch.host_skipped(f"https://wiki.corp.example{dot}/x", skip), dot)
            self.assertFalse(fetch._allowed(f"http://localhost{dot}/", []), dot)
            self.assertFalse(fetch._allowed(f"http://127.0.0.1{dot}/", []), dot)
        handler = fetch._CheckedRedirects(skip)
        req = urllib.request.Request("https://ok.example/a")
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(req, None, 302, "Found", {}, "http://localhost\u3002:8080/x")
        self.assertFalse(fetch._allowed("http://[::1/", []))   # malformed: refused, not an exception

    def test_numeric_and_odd_spellings_of_private_addresses_refused(self):
        for h in ["127.1", "2130706433", "0x7f.0.0.1", "0177.0.0.1", "localhost.", "100.64.0.1", "::ffff:127.0.0.1",
                  "[::ffff:10.0.0.1]", "0.0.0.0", "224.0.0.1", "fe80::1", "fd00::1"]:
            self.assertTrue(fetch.is_private_host(h), h)

    def test_private_and_local_targets_refused(self):
        for h in ["localhost", "127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "[::1]", "printer.local", "x.internal"]:
            self.assertTrue(fetch.is_private_host(h), h)
        for h in ["example.com", "8.8.8.8", "youtube.com"]:
            self.assertFalse(fetch.is_private_host(h), h)
        cfg = config.defaults().data
        self.assertIsNone(fetch.fetch_page("http://127.0.0.1:9/x", cfg))
        self.assertIsNone(fetch.fetch_page("https://localhost/x", cfg))

    def test_redirects_to_disallowed_targets_are_refused(self):
        import urllib.error, urllib.request
        handler = fetch._CheckedRedirects(["*.corp.example"])
        req = urllib.request.Request("https://ok.example/a")
        for target in ["https://wiki.corp.example/x", "http://127.0.0.1/x", "ftp://ok.example/f", "file:///etc/passwd"]:
            with self.assertRaises(urllib.error.URLError, msg=target):
                handler.redirect_request(req, None, 302, "Found", {}, target)

    def test_oembed_json_that_is_not_an_object_is_ignored(self):
        from unittest import mock
        cfg = config.defaults().data
        for body in [b"[1,2]", b"null", b'{"title": 5}', b"not json"]:
            with mock.patch.object(fetch, "_get", side_effect=[("application/json", body), None]):
                self.assertIsNone(fetch.fetch_page("https://youtu.be/xNAQ740Ahzs", cfg))


class FieldBundleOnly(unittest.TestCase):
    def test_url_mode_uses_the_cheap_query(self):
        from unittest import mock
        with mock.patch.object(field, "frontmost_bundle_id", return_value=None), mock.patch.object(field.subprocess, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "com.hnc.Discord\n"
            ctx = field.read_field(want_text=False)
        self.assertEqual(ctx.bundle_id, "com.hnc.Discord")
        self.assertNotIn("AXValue", run.call_args[0][0][-1])
