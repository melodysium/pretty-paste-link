import unittest

from pretty_paste import fetch, field, config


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
        cfg = config.load(env={"PRETTY_PASTE_CONFIG": ""}).data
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
