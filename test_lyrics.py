"""Unit tests for lyrics_providers parsers, matching, cleaning, and parallel ranking."""

import unittest
from unittest.mock import patch

import lyrics_providers as lp


class LyricsProviderTests(unittest.TestCase):
    def test_clean_title_and_artist(self):
        self.assertEqual(lp.clean_title("Blinding Lights (Official Music Video) [4K]"), "Blinding Lights")
        self.assertEqual(lp.clean_title("Song Title (2023 Remastered)"), "Song Title")
        self.assertEqual(lp.clean_artist("The Weeknd - Topic"), "The Weeknd")
        self.assertEqual(lp.clean_artist("WeekndVEVO"), "Weeknd")
        self.assertEqual(lp.primary_artist("The Weeknd feat. Ariana Grande"), "The Weeknd")

    def test_match_score_accepts_close_and_rejects_wrong_duration(self):
        ok, score, delta = lp.match_score("The Weeknd", "Blinding Lights", 200.0,
                                          "The Weeknd", "Blinding Lights", 200.5, timed=True)
        self.assertTrue(ok)
        self.assertGreater(score, 1.0)
        self.assertAlmostEqual(delta, 0.5)
        ok_bad, _, _ = lp.match_score("The Weeknd", "Blinding Lights", 200.0,
                                      "The Weeknd", "Blinding Lights (Live)", 260.0, timed=True)
        self.assertFalse(ok_bad)
        ok_wrong_art, _, _ = lp.match_score("The Weeknd", "Blinding Lights", 200.0,
                                            "Someone Else", "Blinding Lights", 200.0, timed=True)
        self.assertFalse(ok_wrong_art)

    def test_parse_ttml_word_synced_and_ignores_translations(self):
        ttml = """<?xml version="1.0" encoding="utf-8"?>
        <tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata">
          <body><div>
            <p begin="27.395" end="28.960">
              <span begin="27.395" end="27.549">I</span>
              <span begin="27.549" end="27.740">been</span>
              <span begin="27.740" end="28.960">call</span>
              <span ttm:role="x-translation">ignore me</span>
              <span ttm:role="x-roman">ignore roman</span>
            </p>
            <p begin="30.000" end="32.000">
              <span begin="30.000" end="30.500">All</span>
              <span begin="30.500" end="32.000">night</span>
            </p>
          </div></body>
        </tt>"""
        text, sync = lp.parse_ttml(ttml, "The Weeknd", "Blinding Lights")
        self.assertEqual(sync, "word")
        self.assertIn("[00:27.40]<00:27.40>I <00:27.55>been <00:27.74>call<00:28.96>", text)
        self.assertNotIn("ignore me", text)
        self.assertNotIn("ignore roman", text)

    def test_parse_lrcmux_json(self):
        data = {
            "lines": [
                {"text": "Yeah", "start": 13747, "end": 13922,
                 "words": [{"text": "Yeah", "start": 13747, "end": 13922}]},
                {"text": "I've been call", "start": 27462, "end": 28375,
                 "words": [{"text": "I've ", "start": 27462, "end": 27562},
                           {"text": "been ", "start": 27587, "end": 27675},
                           {"text": "call", "start": 28100, "end": 28375}]},
            ]
        }
        text, sync = lp.parse_lrcmux(data, "The Weeknd", "Blinding Lights")
        self.assertEqual(sync, "word")
        self.assertIn("<00:27.46>I've ", text)
        self.assertIn("<00:28.38>", text)

    def test_parse_qrc(self):
        qrc = '''<?xml version="1.0" encoding="utf-8"?>
        <QrcInfos><LyricInfo><Lyric_1 LyricType="1" LyricContent="[ti:Blinding Lights]
        [0,1756]Blinding (0,439)Lights - (439,439)The (878,439)Weeknd(1317,439)
        [1757,4829]Lyrics (1757,439)by：(2196,439)Max Martin(2635,439)
        [27400,2000]I (27400,300)call(27800,600)
        "/></LyricInfo></QrcInfos>'''
        text, sync = lp.parse_qrc(qrc, "The Weeknd", "Blinding Lights")
        self.assertEqual(sync, "word")
        self.assertNotIn("Lyrics by", text)
        self.assertNotIn("Max Martin", text)
        self.assertIn("[00:27.40]<00:27.40>I <00:27.80>call<00:29.40>", text)

    def test_parse_yrc(self):
        yrc = "[20000,1500](20000,300,0)Hello (20300,500,0)world"
        text, sync = lp.parse_yrc(yrc, "Artist", "Song")
        self.assertEqual(sync, "word")
        self.assertEqual(text, "[00:20.00]<00:20.00>Hello <00:20.30>world<00:21.50>")

    def test_parse_rich_sync_float_offset(self):
        raw = "[offset:+9.5]\n[00:13.51] <00:13.51> Yeah <00:13.88>\n[00:27.17] <00:27.17> call <00:28.00>"
        text, sync = lp.parse_rich_sync(raw, "The Weeknd", "Blinding Lights")
        self.assertEqual(sync, "word")
        self.assertIn("[00:04.01]<00:04.01> Yeah <00:04.38>", text)
        self.assertIn("[00:17.67]<00:17.67> call <00:18.50>", text)

    def test_clean_lyrics_strips_credits_and_stage_directions(self):
        raw = (
            "[00:00.00] 作词 : Test\n"
            "[00:01.00] 作曲 : Test\n"
            "[00:02.00] Test Artist - Test Song\n"
            "[00:05.00] (upbeat music)\n"
            "[00:10.00] ♪ Hello world ♪\n"
            "[00:13.00]\n"
            "[00:20.00] [Instrumental]\n"
            "[00:25.00] Second line\n"
        )
        cleaned = lp.clean_lyrics_lines(raw, "Test Artist", "Test Song")
        self.assertNotIn("作词", cleaned)
        self.assertNotIn("作曲", cleaned)
        self.assertNotIn("upbeat music", cleaned)
        self.assertNotIn("Instrumental", cleaned)
        self.assertNotIn("♪", cleaned)
        self.assertIn("[00:10.00]Hello world", cleaned)
        self.assertIn("[00:13.00]", cleaned)
        self.assertIn("[00:25.00]Second line", cleaned)

    def test_extract_genius_html_nested_divs(self):
        html = (
            '<html><body>'
            '<div data-lyrics-container="true"><div class="nested"><span>First line</span></div>'
            '<br/>[Chorus]<br/>Second &amp; line</div>'
            '<div data-lyrics-container="true">Third line<div data-exclude-from-selection="true">Contributors</div></div>'
            '</body></html>'
        )
        out = lp.extract_genius_html(html, "Artist", "Song")
        self.assertEqual(out, "First line\nSecond & line\nThird line")

    def test_orchestrator_prefers_word_over_line_over_plain_and_reports_progress(self):
        events = []
        plain = lp._candidate("Genius", "Plain line", "plain", 1.0, 999.0, 180.0)
        line = lp._candidate("LRCLIB", "[00:10.00]Line synced", "line", 1.0, 0.5, 180.0)
        word = lp._candidate("lrc.red", "[00:10.00]<00:10.00>Word <00:10.50>synced<00:11.00>", "word", 1.05, 0.2, 180.0)
        providers = [
            ("Genius", lambda a, t, d: plain),
            ("LRCLIB", lambda a, t, d: line),
            ("lrc.red", lambda a, t, d: word),
        ]
        with patch.object(lp, "PRIMARY_PROVIDERS", providers), patch.object(lp, "FALLBACK_PROVIDERS", []):
            res = lp.search_all_providers("Artist", "Song", 180.0, progress=lambda v, st, d="": events.append((v, st, d)))
        self.assertEqual(res["provider"], "lrc.red")
        self.assertEqual(res["sync"], "word")
        self.assertTrue(events)
        self.assertEqual(events[-1][0], 1.0)

    def test_orchestrator_falls_back_to_tier_c(self):
        ovh = lp._candidate("lyrics.ovh", "Fallback lyric", "plain", 0.72, 999.0, 180.0)
        with patch.object(lp, "PRIMARY_PROVIDERS", [("LRCLIB", lambda a, t, d: None)]), \
                patch.object(lp, "FALLBACK_PROVIDERS", [("lyrics.ovh", lambda a, t, d: ovh)]):
            res = lp.search_all_providers("Artist", "Song", 180.0)
        self.assertEqual(res["provider"], "lyrics.ovh")
        self.assertEqual(res["sync"], "plain")


if __name__ == "__main__":
    unittest.main()
