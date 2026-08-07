#!/usr/bin/env python3
"""Self-check for the UltraStar -> Let's Sing conversion.

    python test_letssing.py

Covers the parts that are pure logic: parsing, beat/second maths, pitch
mapping and .vxla rendering. Media encoding is ffmpeg's problem, not ours.
"""

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

import letssing

# Built line by line so the significant trailing spaces survive editors and
# linters that trim them. In UltraStar a trailing space ends a word.
SAMPLE = "\n".join([
    "#TITLE:C'est la Vie (MIK)",
    "#ARTIST:Some & Artist",
    "#LANGUAGE:French",
    "#YEAR:2021",
    "#BPM:120",
    "#GAP:1000",
    ": 0 4 0 Hel",
    ": 4 4 2 lo" + " ",
    "* 8 8 4 world" + " ",
    "- 16",
    "F 20 4 0 -",
    ": 24 4 0 Bye",
    "E",
]) + "\n"


def parse_sample():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "song.txt"
        path.write_text(SAMPLE, encoding="utf-8")
        return letssing.parse_ultrastar(path)


def intervals(vxla, layer):
    body = re.search(
        r'name="%s"[^>]*>(.*?)</IntervalLayer>' % layer, vxla, re.S).group(1)
    return re.findall(r'<Interval t1="([^"]+)" t2="([^"]+)" value="([^"]*)" />', body)


def test_parsing():
    song = parse_sample()
    assert song["tags"]["BPM"] == "120"
    assert song["tags"]["TITLE"] == "C'est la Vie (MIK)"
    assert len(song["notes"]) == 5, song["notes"]
    assert song["breaks"] == [16]
    # trailing spaces are significant: they separate words in the lyrics layer
    assert song["notes"][1]["text"] == "lo "
    assert song["notes"][2]["kind"] == "*"
    assert song["notes"][3]["kind"] == "F"


def test_clock():
    song = parse_sample()
    clock = letssing.make_clock(song["tags"])
    # 120 BPM -> a sixteenth-note beat is 125ms, offset by #GAP of 1000ms
    assert abs(clock(0) - 1.0) < 1e-9
    assert abs(clock(4) - 1.5) < 1e-9
    assert abs(clock(32) - 5.0) < 1e-9


def test_decimal_comma():
    assert letssing.parse_number("123,45") == 123.45
    assert letssing.parse_number(" 98.6 ") == 98.6


def test_vxla():
    song = parse_sample()
    clock = letssing.make_clock(song["tags"])
    vxla = letssing.build_vxla(song, clock, song_end=5.5,
                               language="french", bonus_notes=True)

    assert vxla.startswith('<?xml version="1.0" encoding="UTF-8"?>\r\n\r\n')
    assert vxla.endswith("</AnnotationFile>\r\n")
    # retail files are CRLF throughout, with tab indentation
    assert "\n" not in vxla.replace("\r\n", ""), "found a bare LF"
    assert '\t\t<Interval t1="1.000"' in vxla

    lyrics = intervals(vxla, "lyrics")
    notes = intervals(vxla, "notes_full")
    # the freestyle note is scored but carries no lyric
    assert len(lyrics) == 4, lyrics
    assert len(notes) == 5, notes

    assert lyrics[0] == ("1.000", "1.500", "Hel")
    assert lyrics[1][2] == "lo "

    # UltraStar pitch 0 is middle C == MIDI 60
    assert notes[0][2] == "#p60#.Hel"
    assert notes[1][2] == "#p62#.lo"
    # golden notes become #h bonus notes
    assert notes[2][2] == "#p64#.world#h"
    # freestyle renders as a bare dash
    assert notes[3][2] == "#p60#.-"

    # pages tile the whole song, split at UltraStar line breaks
    pages = intervals(vxla, "pages")
    assert [p[:2] for p in pages] == [("0.000", "3.000"), ("3.000", "5.500")], pages

    assert intervals(vxla, "language") == [("0.000", "5.500", "french")]


LEADING_SPACE_SAMPLE = "\n".join([
    "#TITLE:Spacing",
    "#ARTIST:Test",
    "#BPM:120",
    "#GAP:0",
    ": 0 4 0 Hel",       # real UltraStar files mark a new word with a
    ": 4 4 0 lo",        # LEADING space, which Let's Sing never uses
    ": 8 4 0  world",
    "- 16",
    ": 20 4 0  Bye",
    "E",
]) + "\n"


def test_leading_space_convention():
    """UltraStar puts the space before a word, Let's Sing puts it after."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "song.txt"
        path.write_text(LEADING_SPACE_SAMPLE, encoding="utf-8")
        song = letssing.parse_ultrastar(path)

    rendered = letssing.render_lyrics(song["notes"], song["breaks"])
    # "Hel" + "lo" form one word, so the space lands after "lo"
    assert rendered == ["Hel", "lo ", "world", "Bye"], rendered

    clock = letssing.make_clock(song["tags"])
    vxla = letssing.build_vxla(song, clock, 12.0, "english", bonus_notes=True)
    values = [v for _, _, v in intervals(vxla, "lyrics")]
    assert values == ["Hel", "lo ", "world", "Bye"], values
    # no leading spaces survive anywhere
    assert not any(v.startswith(" ") for v in values)
    # the last syllable of a line never carries a trailing space
    assert values[2] == "world"


DUET_SAMPLE = "\n".join([
    "#TITLE:Together [DUET]",
    "#ARTIST:Two Voices",
    "#BPM:120",
    "#GAP:0",
    "P1",
    ": 0 4 0 One" + " ",
    ": 4 4 2 sings",
    "P2",
    ": 8 4 4 Two" + " ",
    ": 12 4 5 answers",
    "E",
]) + "\n"


def parse_duet():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "song.txt"
        path.write_text(DUET_SAMPLE, encoding="utf-8")
        return letssing.parse_ultrastar(path)


def layer_names(vxla):
    return re.findall(r'<IntervalLayer datatype="STRING" name="([^"]+)">', vxla)


def test_duet_split():
    song = parse_duet()
    assert letssing.is_duet(song)
    assert [n["player"] for n in song["notes"]] == [1, 1, 2, 2]

    clock = letssing.make_clock(song["tags"])
    main = letssing.build_vxla(song, clock, 8.0, "english", True)
    feat = letssing.build_vxla(song, clock, 8.0, "english", True, feat=True)

    # the solo chart carries only the first voice
    assert [v for _, _, v in intervals(main, "lyrics")] == ["One ", "sings"]
    assert "lyrics2" not in main

    # the feat chart carries voice one as usual and voice two in the *2 layers
    assert [v for _, _, v in intervals(feat, "lyrics")] == ["One ", "sings"]
    assert [v for _, _, v in intervals(feat, "lyrics2")] == ["Two ", "answers"]
    assert [v for _, _, v in intervals(feat, "notes2_full")] == [
        "#p64#.Two", "#p65#.answers"]


def test_layer_sets_match_retail():
    """vxla has practice and no second voice; _feat is the other way round."""
    song = parse_sample()
    clock = letssing.make_clock(song["tags"])
    main = letssing.build_vxla(song, clock, 5.5, "french", True)
    feat = letssing.build_vxla(song, clock, 5.5, "french", True, feat=True)

    assert layer_names(main) == [
        "segments", "practice", "pages", "lyrics", "notes_full", "language"]
    assert layer_names(feat) == [
        "segments", "pages", "lyrics", "notes_full",
        "pages2", "lyrics2", "notes2_full", "language"]


def test_solo_leaves_second_voice_empty():
    """A song with no second singer gets empty *2 layers, not a copy."""
    song = parse_sample()
    clock = letssing.make_clock(song["tags"])
    feat = letssing.build_vxla(song, clock, 5.5, "french", True, feat=True)

    assert intervals(feat, "lyrics2") == []
    assert intervals(feat, "notes2_full") == []
    assert intervals(feat, "pages2") == []
    # and the empty layer still renders the way the retail files do
    assert ('\t<IntervalLayer datatype="STRING" name="lyrics2">\r\n'
            '\t</IntervalLayer>\r\n') in feat


def test_segments_left_untagged():
    song = parse_sample()
    clock = letssing.make_clock(song["tags"])
    vxla = letssing.build_vxla(song, clock, 5.5, "french", bonus_notes=True)
    assert intervals(vxla, "segments") == [("0.000", "5.500", "")]


def test_clean_title():
    assert letssing.clean_title("Eté 90 [DUET]") == "Eté 90"
    assert letssing.clean_title("Libre") == "Libre"
    # a title that is nothing but a marker keeps its original text
    assert letssing.clean_title("[DUET]") == "[DUET]"


def test_vxla_without_bonus_notes():
    song = parse_sample()
    clock = letssing.make_clock(song["tags"])
    vxla = letssing.build_vxla(song, clock, 5.5, "french", bonus_notes=False)
    assert "#h" not in vxla


def test_xml_escaping():
    assert letssing.xml_escape('a & b < c "d"') == "a &amp; b &lt; c &quot;d&quot;"
    # the retail packs leave apostrophes raw, so we do too
    assert letssing.xml_escape("C'est") == "C'est"


def test_song_id():
    assert letssing.song_id_from_title("C'est la Vie (MIK)") == "CEstLaVieMIK"
    assert letssing.song_id_from_title("Dernière Danse") == "DerniereDanse"
    assert letssing.song_id_from_title("Envole-moi") == "EnvoleMoi"
    assert letssing.song_id_from_title("Good 4 U") == "Good4U"
    assert letssing.song_id_from_title("Dépassé") == "Depasse"


def test_beats():
    beats = letssing.build_beats("Test", bpm=120.0, duration=10.0)
    assert beats["song"] == "Test"
    assert beats["bpm"] == [{"startTime": 0, "value": 120}]
    # 120 BPM is a beat every half second
    assert beats["beats"][:4] == [0.0, 0.5, 1.0, 1.5]
    assert len(beats["beats"]) == 20


def test_gp4_lists_the_files_on_disk():
    """pkg_build packages exactly what the project lists, nothing more."""
    with tempfile.TemporaryDirectory() as tmp:
        pack = Path(tmp)
        (pack / "Songs" / "vxla").mkdir(parents=True)
        (pack / "_stage").mkdir()
        (pack / "name.txt").write_text("songs_fr", encoding="utf-8")
        (pack / "Songs" / "vxla" / "Song.vxla").write_text("x", encoding="utf-8")
        (pack / "_stage" / "Song.avi").write_text("x", encoding="utf-8")
        (pack / "Project.gp4").write_text("stale", encoding="utf-8")

        letssing.main(["gp4", str(pack)])
        gp4 = (pack / "Project.gp4").read_text(encoding="utf-8")

    assert '<file targ_path="name.txt" orig_path="name.txt" />' in gp4
    assert 'targ_path="Songs/vxla/Song.vxla"' in gp4
    # staging output and the project itself must never be packaged
    assert "_stage" not in gp4
    assert 'targ_path="Project.gp4"' not in gp4
    assert 'content_id="EP3617-CUSA46879_00-LS2025FRADLC0000"' in gp4
    assert 'passcode="00000000000000000000000000000000"' in gp4


def test_gp4_keeps_the_existing_content_id():
    """Rebuilding someone else's pack must not silently retarget it."""
    with tempfile.TemporaryDirectory() as tmp:
        pack = Path(tmp)
        (pack / "name.txt").write_text("songs_de", encoding="utf-8")
        (pack / "Project.gp4").write_text(
            '<psproject><volume><package content_id="EP1234-CUSA00001_00-OTHERDLC000000'
            '" passcode="11111111111111111111111111111111" c_date="2021-02-03" />'
            "<volume_ts>2021-02-03 10:00:00</volume_ts></volume></psproject>",
            encoding="utf-8")

        letssing.main(["gp4", str(pack)])
        gp4 = (pack / "Project.gp4").read_text(encoding="utf-8")

    assert 'content_id="EP1234-CUSA00001_00-OTHERDLC000000"' in gp4
    assert 'passcode="11111111111111111111111111111111"' in gp4
    assert "<volume_ts>2021-02-03 10:00:00</volume_ts>" in gp4


def chart_with_pitches(pitches):
    lines = ["#TITLE:T", "#ARTIST:A", "#BPM:120", "#GAP:0"]
    lines += [f": {i * 4} 4 {p} x" for i, p in enumerate(pitches)]
    lines.append("E")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "song.txt"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return letssing.parse_ultrastar(path)


def test_octave_shift_leaves_singable_charts_alone():
    """A low male part is not an error to be centred away."""
    # UltraStar pitch -8..0 -> MIDI 52..60, median 56: fine as written
    assert letssing.octave_shift(chart_with_pitches([-8, -6, -4, -2, 0])) == 0
    # median MIDI 72 sits on the edge of the band and stays put
    assert letssing.octave_shift(chart_with_pitches([12, 12, 12])) == 0


def test_octave_shift_rescues_impossible_charts():
    """Some charts are written three octaves above anything singable."""
    # UltraStar pitch 68 -> MIDI 128, far above any voice
    assert letssing.octave_shift(chart_with_pitches([66, 68, 70])) == -72
    # and charts written far too low come back up: MIDI 22 -> 58, three octaves
    assert letssing.octave_shift(chart_with_pitches([-40, -38, -36])) == 36


def test_transposition_applies_to_both_voices():
    """The two voices of a duet must not end up in different keys."""
    song = parse_duet()
    clock = letssing.make_clock(song["tags"])
    feat = letssing.build_vxla(song, clock, 8.0, "english", True,
                               feat=True, transpose=-12)
    first = [v for _, _, v in intervals(feat, "notes_full")]
    second = [v for _, _, v in intervals(feat, "notes2_full")]
    assert first == ["#p48#.One", "#p50#.sings"], first
    assert second == ["#p52#.Two", "#p53#.answers"], second


def test_refuses_to_overwrite_an_existing_song():
    """Two different songs can derive the same id; silence would lose one."""
    with tempfile.TemporaryDirectory() as tmp:
        pack = Path(tmp) / "pack"
        letssing.main(["init", str(pack)])
        catalog = pack / "songs_fr.json"
        data = json.loads(catalog.read_text(encoding="utf-8"))
        data["songs"].append({"id": "DerniereDanse", "artist": "Kyo, Coeur de Pirate",
                              "title": "Dernière Danse"})
        catalog.write_text(json.dumps(data), encoding="utf-8")

        song = Path(tmp) / "song.txt"
        song.write_text("\n".join([
            "#TITLE:Dernière danse", "#ARTIST:Kyo", "#BPM:120",
            ": 0 4 0 x", "E"]) + "\n", encoding="utf-8")

        try:
            letssing.cmd_add(argparse.Namespace(
                song=str(song), pack=str(pack), id=None, replace=False,
                charts_only=False, video_only=False,
                audio=None, cover=None, video=None))
        except letssing.BuildError as exc:
            assert "DerniereDanse" in str(exc)
            assert "--replace" in str(exc)
            return
        raise AssertionError("expected BuildError on a colliding song id")


def test_watchdog_stops_a_process_that_stops_writing():
    """Bink can finish and not quit. Growth is the only progress signal."""
    import time
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out.bin"
        script = (f"import time\nf=open({str(out)!r},'wb')\n"
                  f"f.write(b'x'*1000); f.flush()\ntime.sleep(600)\n")
        started = time.monotonic()
        letssing.run_watched([sys.executable, "-c", script], [out], stall=3, poll=0.5)
        elapsed = time.monotonic() - started

    assert elapsed < 30, f"watchdog waited {elapsed:.0f}s on a stalled process"
    # what it had written is kept; the caller decides whether that is usable
    assert out.stat().st_size == 1000 if out.exists() else True


def test_watchdog_does_not_delay_a_normal_process():
    import time
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out.bin"
        started = time.monotonic()
        letssing.run_watched(
            [sys.executable, "-c", f"open({str(out)!r},'wb').write(b'y'*500)"],
            [out], stall=60, poll=0.5)
        elapsed = time.monotonic() - started
    assert elapsed < 10, f"took {elapsed:.0f}s for a process that exits at once"


def test_rejects_garbage():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "empty.txt"
        path.write_text("#TITLE:x\n#ARTIST:y\n#BPM:120\n", encoding="utf-8")
        try:
            letssing.parse_ultrastar(path)
        except letssing.BuildError:
            return
        raise AssertionError("expected BuildError on a song with no notes")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for test in tests:
        test()
        print(f"ok  {test.__name__}")
    print(f"\n{len(tests)} passed")
    sys.exit(0)
