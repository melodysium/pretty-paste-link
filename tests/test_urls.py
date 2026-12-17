import json
import unittest
from pathlib import Path

from pretty_paste_link import urls

ROOT = Path(__file__).resolve().parents[1]


class ParseClipboardUrl(unittest.TestCase):
    def test_plain_url(self):
        self.assertEqual(urls.parse_clipboard_url("https://xkcd.com/3338/"), "https://xkcd.com/3338/")

    def test_whitespace_and_angle_brackets(self):
        self.assertEqual(urls.parse_clipboard_url("  <https://xkcd.com/3338/>\n"), "https://xkcd.com/3338/")

    def test_rejects_prose_and_multiple_urls_and_other_schemes(self):
        for text in ["see https://xkcd.com", "https://a.com https://b.com", "ftp://x.org/f", "just words", "", "https://"]:
            self.assertIsNone(urls.parse_clipboard_url(text), text)


class Heuristics(unittest.TestCase):
    def label(self, url, **kw):
        return urls.heuristic_guess(url, **kw).label

    def test_last_path_segment_is_used_when_readable(self):
        self.assertEqual(self.label("https://code.example/repo/tests/AuthenticationWebMessageTest"), "AuthenticationWebMessageTest")

    def test_slug_becomes_words(self):
        self.assertEqual(self.label("https://getanimate.app/what-is-a-vrm-model"), "what is a vrm model")

    def test_slug_title_case_option_keeps_small_words_lower(self):
        self.assertEqual(self.label("https://x.substack.com/p/anthropic-are-the-good-guys", case="title"), "Anthropic are the Good Guys")

    def test_trailing_slash_ignored_and_extension_dropped(self):
        self.assertEqual(self.label("https://i.example/a/stevenuniversetrans.png?ex=1&hm=2"), "stevenuniversetrans")

    def test_percent_decoding_and_plus(self):
        self.assertEqual(self.label("https://w.example/wiki/pages/123/My+Page+Title"), "My Page Title")
        self.assertEqual(self.label("https://w.example/a/caf%C3%A9-menu"), "café menu")

    def test_numeric_last_segment_uses_site(self):
        self.assertEqual(self.label("https://xkcd.com/3338/"), "xkcd 3338")

    def test_opaque_id_falls_back_to_site_kind(self):
        self.assertEqual(self.label("https://open.spotify.com/track/6z9vNQEWDkAmAKTNi1ulDZ"), "Spotify track")
        self.assertEqual(self.label("https://youtu.be/DbR5eFH1PQE"), "YouTube video")
        self.assertEqual(self.label("https://youtube.com/shorts/Y056GjZUX5c?si=5qYvPT0uws7Z4B7b"), "YouTube short")
        self.assertEqual(self.label("https://youtube.com/playlist?list=PLAB-wWbHL7VvVT1LbcOIkqkowoZry6Rfd"), "YouTube playlist")
        self.assertEqual(self.label("https://www.youtube.com/watch?v=DNjeQswim-M"), "YouTube video")

    def test_root_path_uses_hostname(self):
        self.assertEqual(self.label("https://www.fuckstallman.foundation/"), "fuckstallman.foundation")

    def test_code_forge_rules(self):
        self.assertEqual(self.label("https://github.com/o/my-repo/pull/42"), "my-repo PR 42")
        self.assertEqual(self.label("https://github.com/o/my-repo/issues/7"), "my-repo issue 7")
        self.assertEqual(self.label("https://bitbucket.org/ws/my-service/pull-requests/1234/overview"), "my-service PR 1234")
        self.assertEqual(self.label("https://acme.atlassian.net/browse/PROJ-1234"), "PROJ-1234")

    def test_quality_flag(self):
        self.assertEqual(urls.heuristic_guess("https://getanimate.app/what-is-a-vrm-model").quality, "readable")
        self.assertEqual(urls.heuristic_guess("https://youtu.be/DbR5eFH1PQE").quality, "opaque")

    def test_looks_opaque(self):
        for s in ["12345", "6z9vNQEWDkAmAKTNi1ulDZ", "3mwyf45fl5s2n", "7Pq-S557XQU", "0b8f6c2e-1111-4222-8333-444455556666", "deadbeef1234"]:
            self.assertTrue(urls.looks_opaque(s), s)
        for s in ["AuthenticationWebMessageTest", "what-is-a-vrm-model", "a-letter", "comics", "anthropic-are-the-good-guys"]:
            self.assertFalse(urls.looks_opaque(s), s)


class MarkdownLink(unittest.TestCase):
    def test_basic(self):
        link = urls.build_link("hi", "https://e.com/x")
        self.assertEqual(link.text, "[hi](https://e.com/x)")
        self.assertEqual((link.label_len, link.tail_len), (2, len("](https://e.com/x)")))

    def test_suppress_embed_wraps_destination(self):
        link = urls.build_link("hi", "https://e.com/x", suppress_embed=True)
        self.assertEqual(link.text, "[hi](<https://e.com/x>)")
        self.assertEqual(link.tail_len, len("](<https://e.com/x>)"))

    def test_label_brackets_escaped_and_counted_as_written(self):
        link = urls.build_link("a [b]", "https://e.com")
        self.assertEqual(link.text, "[a \\[b\\]](https://e.com)")
        self.assertEqual(link.label_len, len("a \\[b\\]"))

    def test_parentheses_balanced_kept_unbalanced_encoded(self):
        self.assertEqual(urls.build_link("w", "https://en.wikipedia.org/wiki/Foo_(bar)").text, "[w](https://en.wikipedia.org/wiki/Foo_(bar))")
        self.assertEqual(urls.build_link("w", "https://e.com/a)b").text, "[w](https://e.com/a%29b)")
        self.assertEqual(urls.build_link("w", "https://e.com/a(b").text, "[w](https://e.com/a%28b)")

    def test_spaces_encoded(self):
        self.assertEqual(urls.build_link("w", "https://e.com/a b").text, "[w](https://e.com/a%20b)")

    def test_empty_label(self):
        link = urls.build_link("", "https://e.com")
        self.assertEqual(link.text, "[](https://e.com)")
        self.assertEqual(link.label_len, 0)


class StripTracking(unittest.TestCase):
    def test_removes_allow_listed_only(self):
        cases = {
            "https://open.spotify.com/track/77vR?si=lvF5&utm_source=copy-link": "https://open.spotify.com/track/77vR",
            "https://youtu.be/7Pq?si=09X&t=424": "https://youtu.be/7Pq?t=424",
            "https://e.com/a?x=1&fbclid=2&y=3": "https://e.com/a?x=1&y=3",
            "https://e.com/a?utm_source=x#frag": "https://e.com/a#frag",
        }
        for url, want in cases.items():
            self.assertEqual(urls.strip_tracking(url), want, url)

    def test_keeps_parameters_a_site_may_need(self):
        for url in [
            "https://x.substack.com/p/foo?publication_id=1234abcd&r=ab12",   # substack ids must survive
            "https://www.youtube.com/watch?v=DNjeQswim-M&list=PL1&t=9",
            "https://e.com/?si=1",                                           # `si` is only tracking on known hosts
            "https://e.com/search?q=utm_source",
        ]:
            self.assertEqual(urls.strip_tracking(url), url)

    def test_signed_urls_untouched(self):
        url = "https://media.discordapp.net/a/b.png?ex=1&is=2&hm=3&utm_source=x"
        self.assertEqual(urls.strip_tracking(url), url)
        url = "https://bucket.s3.amazonaws.com/f?X-Amz-Signature=abc&utm_medium=x"
        self.assertEqual(urls.strip_tracking(url), url)

    def test_semicolon_separated_queries_untouched_and_no_dangling_ampersand(self):
        url = "https://e.com/a?a=1&ref_src=x;y=2"
        self.assertEqual(urls.strip_tracking(url), url)
        self.assertEqual(urls.strip_tracking("https://e.com/a?x=1&&utm_source=a"), "https://e.com/a?x=1")

    def test_more_signed_url_shapes_untouched(self):
        for url in ["https://cdn.example/f?Policy=a&Key-Pair-Id=b&utm_source=x", "https://s.example/f?X-Amz-Credential=c&utm_medium=x"]:
            self.assertEqual(urls.strip_tracking(url), url)

    def test_user_extra_params(self):
        self.assertEqual(urls.strip_tracking("https://e.com/a?ref=nl&k=1", extra=("REF",)), "https://e.com/a?k=1")

    def test_everything_else_byte_identical(self):
        url = "https://e.com/a%20b?q=a%2Bb&utm_x=1&z=%E2%9C%93"
        self.assertEqual(urls.strip_tracking(url), "https://e.com/a%20b?q=a%2Bb&z=%E2%9C%93")


class Graphemes(unittest.TestCase):
    def test_counts(self):
        cases = {"abc": 3, "": 0, "é": 1, "👍🏽": 1, "👩‍👩‍👧": 1, "🇨🇦": 1, "🇨🇦🇺🇸": 2, "a👍b": 3, "❤️": 1}
        for text, n in cases.items():
            self.assertEqual(urls.grapheme_len(text), n, repr(text))


class ExamplesFixture(unittest.TestCase):
    """Guard the fixture file itself: every real example must be a parseable URL, labels must be non-empty."""

    def test_fixture_shape(self):
        rows = [json.loads(l) for l in (ROOT / "examples" / "examples.jsonl").read_text().splitlines() if l.strip()]
        self.assertGreaterEqual(len(rows), 30)
        ids = [r["id"] for r in rows]
        self.assertEqual(len(ids), len(set(ids)))
        for r in rows:
            self.assertTrue(r["label"], r["id"])
            self.assertTrue(r["url"] or r["url_redacted"], r["id"])
            if r["url"]:
                self.assertIsNotNone(urls.parse_clipboard_url(r["url"]), r["id"])


class LabelHygiene(unittest.TestCase):
    def test_controls_become_spaces_and_invisibles_vanish(self):
        self.assertEqual(urls.clean_label("a\nb\x00c\x1bd\te"), "a b c d e")
        self.assertEqual(urls.clean_label("pay‮pal​﻿"), "paypal")
        self.assertEqual(urls.clean_label("soft\u00adhyphen tag\U000E0041\U000E0042 mark\u200e"), "softhyphen tag mark")
        self.assertEqual(urls.clean_label("  spaced   out  "), "spaced out")

    def test_joiner_kept_for_emoji_and_length_capped(self):
        self.assertEqual(urls.clean_label("👩‍👩‍👧"), "👩‍👩‍👧")
        self.assertEqual(len(urls.clean_label("x" * 500)), urls.MAX_LABEL_CHARS)

    def test_url_derived_labels_are_cleaned(self):
        self.assertEqual(urls.heuristic_guess("https://a.com/x%0Ay%00z").label, "x y z")

    def test_escaping_backticks_angle_brackets_and_backslashes_in_label(self):
        self.assertEqual(urls.build_link("a`b <i> \\c", "https://e.com").text, "[a\\`b \\<i> \\\\c](https://e.com)")

    def test_backslash_in_destination_is_encoded(self):
        self.assertEqual(urls.build_link("x", "https://e.com/a\\_b").text, "[x](https://e.com/a%5C_b)")
        self.assertEqual(urls.build_link("x", "https://e.com/a\\_b", suppress_embed=True).text, "[x](<https://e.com/a%5C_b>)")


class CaretExactness(unittest.TestCase):
    def test_simple_text(self):
        self.assertTrue(urls.is_simple_text("plain ascii and ünïcode and 😀"))
        for risky in ["é", "🏴\U000E0067\U000E0062\U000E007F", "कि", "a\r\nb", "👍🏽", "🇨🇦", "x️", "👩‍👩"]:
            self.assertFalse(urls.is_simple_text(risky), repr(risky))

    def test_link_flags_follow_text(self):
        self.assertTrue(urls.build_link("abc", "https://e.com").label_exact)
        link = urls.build_link("flag 🏴\U000E0067\U000E0062\U000E007F", "https://e.com")
        self.assertFalse(link.label_exact)
        self.assertTrue(link.tail_exact)

    def test_grapheme_len_tag_sequence_and_spacing_mark_and_crlf(self):
        self.assertEqual(urls.grapheme_len("🏴\U000E0067\U000E0062\U000E007F"), 1)
        self.assertEqual(urls.grapheme_len("कि"), 1)
        self.assertEqual(urls.grapheme_len("a\r\nb"), 3)


class AllowListInvariants(unittest.TestCase):
    def test_no_allowed_code_point_combines_or_is_invisible(self):
        import unicodedata
        for lo, hi in urls._SIMPLE_RANGES:
            for cp in range(lo, hi + 1):
                ch = chr(cp)
                self.assertFalse(unicodedata.category(ch).startswith("M") or unicodedata.combining(ch)
                                 or unicodedata.category(ch) in ("Cf", "Cc", "Zl", "Zp"), hex(cp))

    def test_zwnj_survives_label_cleaning(self):
        self.assertEqual(urls.clean_label("\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"), "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645")
        self.assertFalse(urls.is_simple_text("a\u200cb"))


class DestinationHygiene(unittest.TestCase):
    def test_control_and_format_chars_in_destination_are_percent_encoded(self):
        self.assertEqual(urls.build_link("x", "https://e.com/a\x00b\u202ec").text, "[x](https://e.com/a%00b%E2%80%AEc)")

    def test_only_real_entities_are_encoded(self):
        self.assertEqual(urls.build_link("x", "https://e.com/?a=1&b;c=2").text, "[x](https://e.com/?a=1&b;c=2)")
        self.assertEqual(urls.build_link("x", "https://e.com/?a=1&copy;x&#38;y").text, "[x](https://e.com/?a=1%26copy;x%26#38;y)")

    def test_entity_like_ampersand_stays_literal(self):
        self.assertEqual(urls.build_link("x", "https://e.com/?a=1&amp;b=2").text, "[x](https://e.com/?a=1%26amp;b=2)")
        self.assertEqual(urls.build_link("x", "https://e.com/?a=1&b=2").text, "[x](https://e.com/?a=1&b=2)")


if __name__ == "__main__":
    unittest.main()
