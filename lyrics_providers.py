"""Parallel multi-provider free online lyrics aggregator (stdlib only).

Queries 17 zero-API-key providers across word-synced (TTML, Lrcmux, QRC, YRC,
richSync), line-synced (LRC), and plain lyrics tiers, normalizing every format
to canonical LRC / Enhanced LRC for SingPack's Auto chart aligner.
"""

from __future__ import annotations

import base64
import html as _html
import json
import re
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from difflib import SequenceMatcher
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

USER_AGENT = "SingPack/1.2.0 (+https://github.com/ReLyf47/SingPack)"
BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
SIMPMUSIC_UA = "SimpMusicLyrics/1.0"
MAX_BODY = 2_000_000

_retry_lock = threading.Lock()
_retry_at: dict[str, float] = {}

_NOISE_SUFFIX_RE = re.compile(
    r"\s*[\[(](?:"
    r"official\s+(?:music\s+)?(?:video|audio|lyric\s+video|visualizer)|"
    r"lyric\s+video|lyrics?|audio|visualizer|music\s+video|"
    r"hd|4k|hq|mv|pv|m/v|explicit|clean|"
    r"\d{4}\s+remaster(?:ed)?|remaster(?:ed)?(?:\s+\d{4})?|"
    r"radio\s+edit|album\s+version|single\s+version|original\s+mix"
    r")[\])]\s*$",
    re.I,
)
_FEAT_RE = re.compile(r"\s*[\[(](?:feat\.?|ft\.?|featuring|with)\s+[^\])]+[\])]", re.I)
_FEAT_INLINE_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+.+$", re.I)
_CREDIT_LINE_RE = re.compile(
    r"^\s*(?:"
    r"作词|作曲|编曲|制作人?|混音|母带|录音|监制|和声|吉他|贝斯|鼓|键盘|弦乐|词|曲|唱|演唱|策划|统筹|出品|OP|SP|"
    r"lyrics?\s*(?:by|:)|composed?\s*(?:by|:)|written\s*(?:by|:)|produced?\s*(?:by|:)|"
    r"arranged?\s*(?:by|:)|mixed?\s*(?:by|:)|mastered?\s*(?:by|:)|songwriters?\s*:|"
    r"music\s*by|vocals?\s*by|words\s*by|by\s*:|ti:|ar:|al:|au:"
    r")\s*[:：]?\s*",
    re.I,
)
_STAGE_DIR_RE = re.compile(
    r"^\s*(?:"
    r"[\[(]\s*(?:upbeat\s+|soft\s+|slow\s+|loud\s+|dramatic\s+|gentle\s+|intense\s+)?"
    r"(?:music|instrumental|intro|outro|verse|chorus|bridge|pre[- ]?chorus|post[- ]?chorus|"
    r"hook|interlude|solo|guitar\s+solo|piano\s+solo|synth\s+solo|drum\s+solo|sax\s+solo|"
    r"applause|cheering|laughter|silence|break|spoken|whispering|sighs?|groans?|panting|humming)"
    r"[^\])]{0,30}[\])]|"
    r"[♪♫\s.\-–—*~]+"
    r")\s*$",
    re.I,
)
_GENIUS_SECTION_RE = re.compile(r"^\[(?:verse|chorus|bridge|intro|outro|pre-?chorus|post-?chorus|hook|refrain|interlude|solo|instrumental|skit|spoken|breakdown|part|drop|buildup)[^\]]*\]$", re.I)
_LRC_TAG_RE = re.compile(r"\[(\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?\]")
_WORD_TAG_RE = re.compile(r"<(\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?>")
_OFFSET_RE = re.compile(r"\[offset:\s*([+-]?\d+(?:\.\d+)?)\s*\]", re.I)
_TTML_TIME_RE = re.compile(r"^(?:(?:(\d{1,2}):)?(\d{1,3}):)?(\d{1,6}(?:\.\d+)?)(ms|s)?$")


def clean_title(title: str) -> str:
    """Strip video/remaster tags from a track title."""
    out = " ".join((title or "").split())
    for _ in range(4):
        stripped = _NOISE_SUFFIX_RE.sub("", out).strip()
        if stripped == out:
            break
        out = stripped
    return out or (title or "").strip()


def strip_feat(text: str) -> str:
    """Remove featuring suffixes for broader search matching."""
    out = _FEAT_RE.sub("", text or "")
    out = _FEAT_INLINE_RE.sub("", out)
    return " ".join(out.split()).strip()


def clean_artist(artist: str) -> str:
    """Clean channel/VEVO suffixes and return normalized artist string."""
    out = " ".join((artist or "").split())
    out = re.sub(r"\s*-\s*Topic$", "", out, flags=re.I)
    out = re.sub(r"(?<=\w)VEVO$", "", out)
    return out.strip()


def primary_artist(artist: str) -> str:
    """Return the first listed artist before feat./&/comma separators."""
    cleaned = strip_feat(clean_artist(artist))
    parts = re.split(r"\s*(?:,|;|/|\s&\s|\sx\s|\band\b)\s*", cleaned, maxsplit=1, flags=re.I)
    return parts[0].strip() or cleaned


def _norm(value: str) -> str:
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFKC", value).casefold()
    value = _NOISE_SUFFIX_RE.sub("", value)
    value = re.sub(r"[^\w\s]", " ", value)
    return " ".join(value.split())


def _token_sim(a: str, b: str) -> float:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    seq = SequenceMatcher(None, na, nb).ratio()
    ta, tb = set(na.split()), set(nb.split())
    jac = len(ta & tb) / max(1, len(ta | tb))
    contain = 0.0
    if len(na) >= 3 and len(nb) >= 3 and (na in nb or nb in na):
        contain = min(len(na), len(nb)) / max(len(na), len(nb))
    return max(seq, 0.55 * seq + 0.45 * jac, 0.85 * contain)


def match_score(target_artist: str, target_title: str, target_dur: float,
                cand_artist: str, cand_title: str, cand_dur: float | None = None,
                *, timed: bool = True) -> tuple[bool, float, float]:
    """Return (accepted, quality_score, duration_delta)."""
    t_sim = max(
        _token_sim(target_title, cand_title),
        _token_sim(strip_feat(target_title), strip_feat(cand_title)),
    )
    a_sim = max(
        _token_sim(target_artist, cand_artist),
        _token_sim(primary_artist(target_artist), primary_artist(cand_artist)),
    )
    # Handle swapped "Artist - Title" or combined title fields.
    if cand_artist and " - " in cand_title and a_sim < 0.5:
        ca, _, ct = cand_title.partition(" - ")
        t_sim = max(t_sim, _token_sim(strip_feat(target_title), strip_feat(ct)))
        a_sim = max(a_sim, _token_sim(primary_artist(target_artist), primary_artist(ca)))

    dur_delta = 999.0
    if cand_dur is not None and isinstance(cand_dur, (int, float)) and cand_dur > 0 and target_dur > 0:
        dur_delta = abs(float(cand_dur) - float(target_dur))
        if timed and dur_delta > 12.0:
            return False, 0.0, dur_delta
        if not timed and dur_delta > 25.0:
            return False, 0.0, dur_delta

    if t_sim < 0.58 or a_sim < 0.45:
        return False, 0.0, dur_delta
    if t_sim < 0.72 and a_sim < 0.72:
        return False, 0.0, dur_delta

    dur_bonus = 0.0
    if dur_delta <= 2.0:
        dur_bonus = 0.25
    elif dur_delta <= 4.0:
        dur_bonus = 0.16
    elif dur_delta <= 6.0:
        dur_bonus = 0.08
    elif dur_delta < 900.0:
        dur_bonus = -0.02 * (dur_delta - 6.0)
    score = 0.52 * t_sim + 0.48 * a_sim + dur_bonus
    return True, score, dur_delta


def _fmt_ts(ms: float) -> str:
    cs = max(0, round(ms / 10.0))
    mins, rem = divmod(cs, 6000)
    secs, frac = divmod(rem, 100)
    return f"{mins:02d}:{secs:02d}.{frac:02d}"


def _parse_ttml_time(raw: str) -> float | None:
    if not raw:
        return None
    m = _TTML_TIME_RE.match(raw.strip())
    if not m:
        return None
    h, mn, sec, unit = m.groups()
    if h is None and mn is None:
        val = float(sec)
        return val if unit == "ms" else val * 1000.0
    return (int(h or 0) * 3600 + int(mn or 0) * 60 + float(sec)) * 1000.0


def _local_tag(elem) -> str:
    tag = elem.tag
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _attr_local(elem, name: str) -> str:
    for k, v in elem.attrib.items():
        if k == name or k.endswith("}" + name):
            return v
    return ""


def _is_credit_or_stage(text: str, artist: str = "", title: str = "", start_ms: float | None = None) -> bool:
    stripped = text.strip().strip("♪♫").strip()
    if not stripped:
        return True
    if _STAGE_DIR_RE.match(stripped):
        return True
    if _CREDIT_LINE_RE.match(stripped):
        return True
    # Drop common Chinese/Japanese/Korean credit markers containing "：" or ":".
    if re.search(r"^(?:作词|作曲|编曲|制作|词|曲|混音|录音|和声|吉他|贝斯|鼓手?|翻唱|原唱|lyricist|composer|arranger|producer)\s*[:：]", stripped, re.I):
        return True
    # Drop opening "Title - Artist" metadata lines within first 5 seconds.
    if start_ms is not None and start_ms < 5000 and artist and title and ("-" in stripped or "–" in stripped or "—" in stripped):
        n_line = _norm(stripped)
        n_art, n_ttl = _norm(primary_artist(artist)), _norm(strip_feat(title))
        if n_art and n_ttl and n_art in n_line and n_ttl in n_line:
            return True
    # Drop pure URL / credit spam lines.
    if re.match(r"(?i)^(?:https?://|www\.)", stripped):
        return True
    return False


def _clean_word_text(word: str) -> str:
    return word.replace("♪", "").replace("♫", "").replace("\u2005", " ").replace("\xa0", " ")


def clean_lyrics_lines(text: str, artist: str = "", title: str = "") -> str:
    """Strip credit lines, stage directions, and decorative notes while keeping LRC structure."""
    if not isinstance(text, str):
        return ""
    lines_out: list[str] = []
    for raw in text.lstrip("\ufeff").replace("\x00", "").splitlines():
        line = raw.strip()
        if not line:
            if lines_out and lines_out[-1] != "":
                lines_out.append("")
            continue
        # Preserve offset header.
        if re.fullmatch(r"\[offset:\s*[+-]?\d+(?:\.\d+)?\s*\]", line, re.I):
            lines_out.append(line)
            continue
        # Drop other LRC metadata tags like [ar:...], [ti:...], [by:...].
        if re.fullmatch(r"\[[a-z]{1,10}:.*\]", line, re.I):
            continue
        stamps = list(_LRC_TAG_RE.finditer(line))
        if stamps:
            prefix = "".join(m.group(0) for m in stamps)
            first_m = stamps[0]
            start_ms = (int(first_m[1]) * 60 + int(first_m[2])) * 1000 + int((first_m[3] or "").ljust(3, "0"))
            body = line[stamps[-1].end():].strip()
            if not body:
                # Preserve empty timestamp line as explicit instrumental/end marker.
                if lines_out and not re.fullmatch(r"(?:\[\d{1,3}:[0-5]\d(?:[.:]\d{1,3})?\])+", lines_out[-1]):
                    lines_out.append(prefix)
                continue
            plain_body = _WORD_TAG_RE.sub(" ", body)
            if _is_credit_or_stage(plain_body, artist, title, start_ms):
                if lines_out and not re.fullmatch(r"(?:\[\d{1,3}:[0-5]\d(?:[.:]\d{1,3})?\])+", lines_out[-1]):
                    lines_out.append(prefix)
                continue
            # Clean ♪ around sung text while keeping <mm:ss.cc> word tags intact.
            cleaned = _clean_word_text(body)
            cleaned = re.sub(r"^\s+|\s+$", "", cleaned)
            cleaned = re.sub(r"  +", " ", cleaned)
            if cleaned and any(c.isalnum() for c in _WORD_TAG_RE.sub("", cleaned)):
                lines_out.append(f"{prefix}{cleaned}")
        else:
            if _is_credit_or_stage(line, artist, title, None):
                continue
            if _GENIUS_SECTION_RE.match(line):
                continue
            cleaned = _clean_word_text(line).strip()
            if cleaned and any(c.isalnum() for c in cleaned):
                lines_out.append(cleaned)
    while lines_out and lines_out[-1] == "":
        lines_out.pop()
    return "\n".join(lines_out)


def parse_ttml(text: str, artist: str = "", title: str = "") -> tuple[str, str]:
    """Parse Apple Music / lrc.red / Binimum / Unison TTML into Enhanced LRC.

    Returns (lrc_text, sync_level) where sync_level is 'word', 'line', or 'plain'.
    """
    if not isinstance(text, str) or "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        return "", "plain"
    if re.search(r"[\x00\ud800-\udfff]", text):
        return "", "plain"
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError):
        return "", "plain"

    out_lines: list[str] = []
    word_timed_lines = 0
    line_timed_count = 0

    for p in root.iter():
        if _local_tag(p) != "p":
            continue
        p_begin = _parse_ttml_time(_attr_local(p, "begin"))
        p_end = _parse_ttml_time(_attr_local(p, "end"))

        # Collect leaf timed word/syllable spans, ignoring translation/romanization.
        parts: list[tuple[float | None, float | None, str, bool]] = []
        has_any_child_span = False

        def walk(node, skip_role=False):
            nonlocal has_any_child_span
            role = _attr_local(node, "role").lower()
            if role in ("x-translation", "x-roman"):
                return
            if role == "x-bg" and node is not p:
                # Skip nested background vocal echo inside main lead line.
                return
            if node.text:
                parts.append((_parse_ttml_time(_attr_local(node, "begin")),
                              _parse_ttml_time(_attr_local(node, "end")),
                              node.text, False))
            for child in node:
                if _local_tag(child) == "span":
                    has_any_child_span = True
                    c_role = _attr_local(child, "role").lower()
                    if c_role in ("x-translation", "x-roman", "x-bg"):
                        if child.tail:
                            parts.append((None, None, child.tail, True))
                        continue
                    sb = _parse_ttml_time(_attr_local(child, "begin"))
                    se = _parse_ttml_time(_attr_local(child, "end"))
                    inner = "".join(child.itertext())
                    if inner:
                        parts.append((sb, se, inner, False))
                    if child.tail:
                        parts.append((None, None, child.tail, True))
                elif _local_tag(child) == "br":
                    parts.append((None, None, " ", True))
                    if child.tail:
                        parts.append((None, None, child.tail, True))
                else:
                    walk(child, skip_role)
                    if child.tail:
                        parts.append((None, None, child.tail, True))

        walk(p)
        if not parts:
            continue

        # Build word tokens keeping exact timing and inter-word spaces.
        words: list[tuple[float | None, float | None, str]] = []
        for sb, se, chunk, is_sep in parts:
            if is_sep:
                if words and chunk and not words[-1][2].endswith(" "):
                    if chunk[0].isspace():
                        words[-1] = (words[-1][0], words[-1][1], words[-1][2] + " ")
                continue
            cleaned = _clean_word_text(chunk)
            if not cleaned.strip():
                if words and not words[-1][2].endswith(" "):
                    words[-1] = (words[-1][0], words[-1][1], words[-1][2] + " ")
                continue
            lead_space = cleaned[0].isspace()
            trail_space = cleaned[-1].isspace()
            tok = cleaned.strip()
            if sb is None and not has_any_child_span:
                words.append((None, None, tok + (" " if trail_space else "")))
                continue
            # Merge syllable spans without intervening whitespace into one word?
            # Keeping timed tokens separated by spaces when caller puts spaces preserves exact timing.
            if lead_space and words and not words[-1][2].endswith(" "):
                words[-1] = (words[-1][0], words[-1][1], words[-1][2] + " ")
            words.append((sb, se, tok + (" " if trail_space else "")))

        if not words:
            continue
        plain = "".join(w for _, _, w in words).strip()
        if not plain or _is_credit_or_stage(plain, artist, title, p_begin):
            continue

        timed_words = [w for w in words if w[0] is not None]
        if p_begin is None and timed_words:
            p_begin = timed_words[0][0]
        if p_end is None and timed_words and timed_words[-1][1] is not None:
            p_end = timed_words[-1][1]

        if p_begin is not None:
            line_timed_count += 1
            if timed_words and len(timed_words) >= max(1, len(words) // 2):
                word_timed_lines += 1
                segs: list[str] = [f"[{_fmt_ts(p_begin)}]"]
                last_end = None
                for wb, we, wtxt in words:
                    if wb is not None:
                        segs.append(f"<{_fmt_ts(wb)}>")
                    segs.append(wtxt)
                    if we is not None:
                        last_end = we
                if last_end is None:
                    last_end = p_end
                if last_end is not None and last_end >= p_begin:
                    segs[-1] = segs[-1].rstrip()
                    segs.append(f"<{_fmt_ts(last_end)}>")
                out_lines.append("".join(segs).strip())
            else:
                out_lines.append(f"[{_fmt_ts(p_begin)}]{plain}")
                if p_end is not None and p_end > p_begin:
                    out_lines.append(f"[{_fmt_ts(p_end)}]")
        else:
            out_lines.append(plain)

    text_out = "\n".join(out_lines)
    if line_timed_count == 0:
        return text_out, "plain"
    if word_timed_lines >= max(1, line_timed_count // 2):
        return text_out, "word"
    return text_out, "line"


def parse_lrcmux(data: dict, artist: str = "", title: str = "") -> tuple[str, str]:
    """Parse Lrcmux JSON response into canonical Enhanced LRC."""
    lines = data.get("lines") if isinstance(data, dict) else None
    if not isinstance(lines, list) or not lines:
        return "", "plain"
    out: list[str] = []
    word_lines = 0
    timed_lines = 0
    for item in lines:
        if not isinstance(item, dict):
            continue
        start = item.get("start")
        end = item.get("end")
        text = str(item.get("text") or "").strip()
        if not text or _is_credit_or_stage(text, artist, title, start if isinstance(start, (int, float)) else None):
            continue
        words = item.get("words")
        if isinstance(start, (int, float)):
            timed_lines += 1
            if isinstance(words, list) and words and all(isinstance(w, dict) and isinstance(w.get("start"), (int, float)) for w in words):
                word_lines += 1
                segs = [f"[{_fmt_ts(start)}]"]
                last_end = end if isinstance(end, (int, float)) else start
                for w in words:
                    wt = _clean_word_text(str(w.get("text") or ""))
                    if not wt.strip():
                        continue
                    segs.append(f"<{_fmt_ts(w['start'])}>{wt}")
                    if isinstance(w.get("end"), (int, float)):
                        last_end = max(last_end, w["end"])
                if last_end >= start:
                    segs.append(f"<{_fmt_ts(last_end)}>")
                out.append("".join(segs).strip())
            else:
                out.append(f"[{_fmt_ts(start)}]{_clean_word_text(text).strip()}")
                if isinstance(end, (int, float)) and end > start:
                    out.append(f"[{_fmt_ts(end)}]")
        else:
            out.append(_clean_word_text(text).strip())
    if timed_lines == 0:
        return "\n".join(out), "plain"
    return "\n".join(out), ("word" if word_lines >= max(1, timed_lines // 2) else "line")


def parse_qrc(raw: str, artist: str = "", title: str = "") -> tuple[str, str]:
    """Parse QQ Music QRC XML/text into canonical Enhanced LRC."""
    content = raw
    if "LyricContent=" in raw:
        m = re.search(r'LyricContent="([^"]*)"', raw, re.S)
        if not m:
            try:
                root = ET.fromstring(raw)
                node = root.find(".//Lyric_1")
                content = node.get("LyricContent", "") if node is not None else ""
            except ET.ParseError:
                return "", "plain"
        else:
            content = _html.unescape(m.group(1))

    line_re = re.compile(r"^\[(\d+),(\d+)\](.*)$")
    word_re = re.compile(r"([^(]*?)\((\d+),(\d+)\)")
    out: list[str] = []
    word_lines = 0
    timed_lines = 0
    for line in content.splitlines():
        m = line_re.match(line.strip())
        if not m:
            continue
        l_start, l_dur, body = int(m[1]), int(m[2]), m[3]
        matches = list(word_re.finditer(body))
        if not matches:
            plain = body.strip()
            if plain and not _is_credit_or_stage(plain, artist, title, l_start):
                timed_lines += 1
                out.append(f"[{_fmt_ts(l_start)}]{_clean_word_text(plain)}")
                if l_dur > 0:
                    out.append(f"[{_fmt_ts(l_start + l_dur)}]")
            continue
        plain = "".join(w.group(1) for w in matches).strip()
        if not plain or _is_credit_or_stage(plain, artist, title, l_start):
            continue
        if l_start < 1000 and l_dur < 1500 and " - " in plain:
            continue
        timed_lines += 1
        word_lines += 1
        segs = [f"[{_fmt_ts(l_start)}]"]
        last_end = l_start + l_dur
        for w in matches:
            wt = _clean_word_text(w.group(1))
            ws, wd = int(w.group(2)), int(w.group(3))
            if wt.strip():
                segs.append(f"<{_fmt_ts(ws)}>{wt}")
            elif wt and segs:
                segs.append(wt)
            last_end = max(last_end, ws + wd)
        segs.append(f"<{_fmt_ts(last_end)}>")
        out.append("".join(segs).strip())
    if timed_lines == 0:
        return "", "plain"
    return "\n".join(out), ("word" if word_lines else "line")


def parse_yrc(raw: str, artist: str = "", title: str = "") -> tuple[str, str]:
    """Parse NetEase YRC word-synced lyrics into canonical Enhanced LRC."""
    line_re = re.compile(r"^\[(\d+),(\d+)\](.*)$")
    word_re = re.compile(r"\((\d+),(\d+),\d+\)([^(]*)")
    out: list[str] = []
    word_lines = 0
    for line in raw.splitlines():
        m = line_re.match(line.strip())
        if not m:
            continue
        l_start, l_dur, body = int(m[1]), int(m[2]), m[3]
        matches = list(word_re.finditer(body))
        if not matches:
            continue
        plain = "".join(w.group(3) for w in matches).strip()
        if not plain or _is_credit_or_stage(plain, artist, title, l_start):
            continue
        word_lines += 1
        segs = [f"[{_fmt_ts(l_start)}]"]
        last_end = l_start + l_dur
        for w in matches:
            ws, wd, wt = int(w.group(1)), int(w.group(2)), _clean_word_text(w.group(3))
            if wt.strip():
                segs.append(f"<{_fmt_ts(ws)}>{wt}")
            elif wt:
                segs.append(wt)
            last_end = max(last_end, ws + wd)
        segs.append(f"<{_fmt_ts(last_end)}>")
        out.append("".join(segs).strip())
    return "\n".join(out), ("word" if word_lines else "plain")


def parse_rich_sync(raw: str, artist: str = "", title: str = "") -> tuple[str, str]:
    """Normalize SimpMusic richSyncLyrics (handling float [offset:+9.48] tags)."""
    if not isinstance(raw, str) or not raw.strip():
        return "", "plain"
    shift_ms = 0.0
    m = _OFFSET_RE.search(raw)
    if m:
        val = float(m.group(1))
        # SimpMusic emits offset in seconds as a float (e.g. +9.4829), standard LRC uses integer ms.
        shift_ms = val * 1000.0 if ("." in m.group(1) and abs(val) < 120) else val
    # Strip offset header and bake shift directly into timestamps for uniform downstream parsing.
    def shift_ts(tag_m):
        mins, secs, frac = int(tag_m[1]), int(tag_m[2]), tag_m[3] or ""
        ms = (mins * 60 + secs) * 1000 + int(frac.ljust(3, "0")) - shift_ms
        return f"{tag_m[0][0]}{_fmt_ts(ms)}{tag_m[0][-1]}"

    shifted = re.sub(r"\[offset:\s*[+-]?\d+(?:\.\d+)?\s*\]\s*", "", raw, flags=re.I)
    shifted = re.sub(r"[\[<](\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?[\]>]", shift_ts, shifted)
    cleaned = clean_lyrics_lines(shifted, artist, title)
    if not cleaned:
        return "", "plain"
    has_word = bool(_WORD_TAG_RE.search(cleaned))
    has_line = bool(_LRC_TAG_RE.search(cleaned))
    return cleaned, ("word" if has_word else "line" if has_line else "plain")


def extract_genius_html(page_html: str, artist: str = "", title: str = "") -> str:
    """Extract Genius lyrics across nested <div data-lyrics-container='true'> nodes."""
    marker = 'data-lyrics-container="true"'
    chunks: list[str] = []
    pos = 0
    while True:
        idx = page_html.find(marker, pos)
        if idx < 0:
            break
        start = page_html.find(">", idx)
        if start < 0:
            break
        start += 1
        depth = 1
        cursor = start
        while depth > 0:
            next_open = page_html.find("<div", cursor)
            next_close = page_html.find("</div", cursor)
            if next_close < 0:
                break
            if 0 <= next_open < next_close:
                depth += 1
                cursor = next_open + 4
            else:
                depth -= 1
                if depth == 0:
                    chunks.append(page_html[start:next_close])
                cursor = next_close + 5
        pos = cursor

    if not chunks:
        return ""
    raw_html = "\n".join(chunks)
    # Remove embedded header/contributor widgets before stripping tags.
    raw_html = re.sub(r'<div[^>]*data-exclude-from-selection="true"[^>]*>.*?</div>', "", raw_html, flags=re.S | re.I)
    raw_html = re.sub(r"<br\s*/?>", "\n", raw_html, flags=re.I)
    raw_html = re.sub(r"<[^>]+>", "", raw_html)
    text = _html.unescape(raw_html)
    text = re.sub(r"\d*\s*Embed\s*$", "", text.strip())
    text = re.sub(r"You might also like", "", text)
    return clean_lyrics_lines(text, artist, title)


def _is_usable(text: str, duration: float, sync: str) -> bool:
    if not isinstance(text, str) or not text.strip() or len(text) > 120_000:
        return False
    if re.search(r"[\x00\ud800-\udfff]", text):
        return False
    plain = _WORD_TAG_RE.sub("", _LRC_TAG_RE.sub("", text))
    if not any(c.isalnum() for c in plain):
        return False
    if sync in ("line", "word"):
        stamps = list(_LRC_TAG_RE.finditer(text))
        if not stamps:
            return False
        if duration > 0:
            max_cs = (duration + 5.0) * 100
            valid = sum(1 for m in stamps if (int(m[1]) * 60 + int(m[2])) * 100 + int((m[3] or "").ljust(3, "0")) / 10 < max_cs)
            if valid < max(1, len(stamps) // 2):
                return False
    return True


def _http_get(provider: str, url: str, *, headers: dict | None = None,
              data: bytes | None = None, timeout: float = 5.5) -> tuple[int, bytes]:
    with _retry_lock:
        if time.monotonic() < _retry_at.get(provider, 0):
            return 0, b""
    hdrs = {"User-Agent": USER_AGENT}
    if headers:
        hdrs.update(headers)
    try:
        req = Request(url, data=data, headers=hdrs)
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                return 0, b""
            return resp.status, raw
    except HTTPError as exc:
        if exc.code in (429, 503):
            delay = (exc.headers or {}).get("Retry-After", "")
            wait_s = int(delay) if delay.isdecimal() and len(delay) < 6 else 45
            with _retry_lock:
                _retry_at[provider] = time.monotonic() + min(wait_s, 180)
        return exc.code, b""
    except (OSError, HTTPException, ValueError, RecursionError):
        return 0, b""


def _get_json(provider: str, url: str, **kwargs):
    status, raw = _http_get(provider, url, **kwargs)
    if status != 200 or not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None


def _get_text(provider: str, url: str, **kwargs) -> str:
    status, raw = _http_get(provider, url, **kwargs)
    if status != 200 or not raw:
        return ""
    return raw.decode("utf-8", "replace")


def _candidate(provider: str, text: str, sync: str, score: float,
               dur_delta: float, duration: float, credit: dict | None = None):
    if not _is_usable(text, duration, sync):
        return None
    tier = {"word": 3, "line": 2, "plain": 1}[sync]
    sync_label = {"word": "word-synced", "line": "line-synced", "plain": "plain"}[sync]
    return {
        "provider": provider,
        "lyrics": text.strip(),
        "sync": sync,
        "tier": tier,
        "score": round(score, 4),
        "dur_delta": dur_delta,
        "completeness": min(len(text), 20_000),
        "status": f"Found {sync_label} lyrics on {provider}.",
        "credit": credit or {},
    }


# ------------------------------------------------------- Tier A: word-synced

def _fetch_betterlyrics_apple(artist: str, title: str, duration: float):
    params = {"s": title, "a": artist}
    if duration > 0:
        params["d"] = round(duration)
    data = _get_json("BetterLyrics (Apple Music)", "https://lyrics-api.boidu.dev/getLyrics?" + urlencode(params))
    ttml = data.get("ttml") if isinstance(data, dict) else None
    if not isinstance(ttml, str):
        return None
    text, sync = parse_ttml(ttml, artist, title)
    return _candidate("BetterLyrics (Apple Music)", text, sync, 1.15, 0.0, duration)


def _fetch_lrcred(artist: str, title: str, duration: float):
    q = f"{clean_title(title)} {primary_artist(artist)}".strip()
    data = _get_json("lrc.red", "https://lrc.red/search.json?" + urlencode({"q": q}),
                     headers={"Accept": "application/json"})
    hits = data.get("hits") if isinstance(data, dict) else None
    if not isinstance(hits, list):
        return None
    best = None
    best_key = (0.0, -999.0)
    for hit in hits[:8]:
        if not isinstance(hit, dict) or not isinstance(hit.get("isrc"), str):
            continue
        ok, score, delta = match_score(artist, title, duration,
                                       str(hit.get("artist") or ""),
                                       str(hit.get("title") or ""),
                                       hit.get("duration"), timed=True)
        if ok and (score, -delta) > best_key:
            best_key = (score, -delta)
            best = (hit["isrc"], score, delta)
    if not best:
        return None
    isrc, score, delta = best
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,32}", isrc):
        return None
    ttml = _get_text("lrc.red", f"https://lrc.red/s/{isrc}.ttml",
                     headers={"Accept": "application/ttml+xml, application/xml, text/xml"})
    text, sync = parse_ttml(ttml, artist, title)
    return _candidate("lrc.red", text, sync, score, delta, duration)


def _fetch_binimum(artist: str, title: str, duration: float):
    params = {"track": title, "artist": artist}
    if duration > 0:
        params["duration"] = round(duration)
    data = _get_json("Binimum", "https://lyrics-api.binimum.org/?" + urlencode(params),
                     headers={"Accept": "application/json"})
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        return None
    best = None
    best_key = (0, 0.0, -999.0)
    for item in results[:10]:
        if not isinstance(item, dict):
            continue
        url = item.get("lyricsUrl")
        if not isinstance(url, str) or not url.startswith("https://"):
            continue
        ok, score, delta = match_score(artist, title, duration,
                                       str(item.get("artist_name") or ""),
                                       str(item.get("track_name") or ""),
                                       item.get("duration"), timed=True)
        is_word = 1 if item.get("timing_type") == "word" else 0
        if ok and (is_word, score, -delta) > best_key:
            best_key = (is_word, score, -delta)
            best = (url, score, delta)
    if not best:
        return None
    url, score, delta = best
    ttml = _get_text("Binimum", url, headers={"Accept": "application/ttml+xml, application/xml, text/xml"})
    text, sync = parse_ttml(ttml, artist, title)
    return _candidate("Binimum", text, sync, score, delta, duration)


def _fetch_lrcmux(artist: str, title: str, duration: float):
    params = {"artist": artist, "title": title, "format": "json"}
    data = _get_json("Lrcmux", "https://api.lrcmux.dev/get?" + urlencode(params))
    if not isinstance(data, dict):
        return None
    track = data.get("track") if isinstance(data.get("track"), dict) else {}
    ok, score, delta = match_score(artist, title, duration,
                                   str(track.get("artist") or artist),
                                   str(track.get("title") or title),
                                   track.get("duration"), timed=True)
    if not ok:
        return None
    meta_src = ((data.get("meta") or {}).get("source") or {}).get("name")
    label = f"Lrcmux ({meta_src})" if isinstance(meta_src, str) and meta_src else "Lrcmux"
    text, sync = parse_lrcmux(data, artist, title)
    return _candidate(label, text, sync, score, delta, duration)


def _fetch_betterlyrics_qq(artist: str, title: str, duration: float):
    params = {"s": title, "a": artist}
    if duration > 0:
        params["d"] = round(duration)
    data = _get_json("BetterLyrics (QQ Music)", "https://lyrics-api.boidu.dev/qq/getLyrics?" + urlencode(params))
    raw = data.get("lyrics") if isinstance(data, dict) else None
    if not isinstance(raw, str):
        return None
    text, sync = parse_qrc(raw, artist, title)
    return _candidate("BetterLyrics (QQ Music)", text, sync, 1.05, 0.0, duration)


def _fetch_unison(artist: str, title: str, duration: float):
    params = {"song": title, "artist": artist, "duration": round(duration)}
    result = _get_json("Unison", "https://unison.betterlyrics.org/lyrics?" + urlencode(params))
    entry = result.get("data") if isinstance(result, dict) and result.get("success") else None
    if not isinstance(entry, dict):
        return None
    ok, score, delta = match_score(artist, title, duration,
                                   str(entry.get("artist") or ""),
                                   str(entry.get("song") or ""),
                                   entry.get("duration"), timed=True)
    if not ok:
        return None
    raw = entry.get("lyrics")
    if not isinstance(raw, str):
        return None
    if entry.get("format") == "ttml":
        text, sync = parse_ttml(raw, artist, title)
    else:
        text = clean_lyrics_lines(raw, artist, title)
        sync = "word" if _WORD_TAG_RE.search(text) else ("line" if _LRC_TAG_RE.search(text) else "plain")
    submitter = entry.get("submitter")
    credit = {}
    if isinstance(submitter, dict):
        song_vid = entry.get("videoId")
        curator = submitter.get("keyId")
        name = submitter.get("displayName")
        if (all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", v) for v in (song_vid, curator))
                and isinstance(name, str) and re.fullmatch(r"[^\x00-\x1f\ud800-\udfff]{1,80}", name)):
            credit = {"song": song_vid, "curator": curator, "name": name}
    if not credit:
        # Unison requires attribution for every served lyric entry.
        return None
    return _candidate("Unison", text, sync, score, delta, duration, credit=credit)


def _fetch_simpmusic(artist: str, title: str, duration: float):
    hdrs = {"User-Agent": SIMPMUSIC_UA, "Accept": "application/json"}
    data = _get_json("SimpMusic", "https://api-lyrics.simpmusic.org/v1/search?" + urlencode({"q": f"{title} {artist}"}),
                     headers=hdrs)
    results = data.get("data") if isinstance(data, dict) else data
    if not isinstance(results, list):
        return None
    best = None
    best_key = (0.0, -999.0)
    for item in results[:10]:
        if not isinstance(item, dict):
            continue
        vid = item.get("videoId") or item.get("id")
        if not isinstance(vid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", vid):
            continue
        ok, score, delta = match_score(artist, title, duration,
                                       str(item.get("artistName") or ""),
                                       str(item.get("songTitle") or ""),
                                       item.get("durationSeconds"), timed=True)
        if ok and (score, -delta) > best_key:
            best_key = (score, -delta)
            best = (vid, score, delta)
    if not best:
        return None
    vid, score, delta = best
    detail = _get_json("SimpMusic", f"https://api-lyrics.simpmusic.org/v1/{vid}", headers=hdrs)
    payload = detail.get("data") if isinstance(detail, dict) else None
    if isinstance(payload, list):
        payload = payload[0] if payload else None
    if not isinstance(payload, dict):
        return None
    if isinstance(payload.get("richSyncLyrics"), str) and payload["richSyncLyrics"].strip():
        text, sync = parse_rich_sync(payload["richSyncLyrics"], artist, title)
        cand = _candidate("SimpMusic", text, sync, score, delta, duration)
        if cand:
            return cand
    if isinstance(payload.get("syncedLyrics"), str) and payload["syncedLyrics"].strip():
        text = clean_lyrics_lines(payload["syncedLyrics"], artist, title)
        cand = _candidate("SimpMusic", text, "line", score, delta, duration)
        if cand:
            return cand
    plain = payload.get("plainLyric") or payload.get("plainLyrics")
    if isinstance(plain, str) and plain.strip():
        return _candidate("SimpMusic", clean_lyrics_lines(plain, artist, title), "plain", score, delta, duration)
    return None


# ------------------------------------------------------- Tier B: line-synced & regional

def _lrclib_pick(records, artist: str, title: str, duration: float):
    items = [records] if isinstance(records, dict) else (records if isinstance(records, list) else [])
    best = None
    best_key = (0, 0.0, -999.0)
    for rec in items:
        if not isinstance(rec, dict) or rec.get("instrumental"):
            continue
        ok, score, delta = match_score(artist, title, duration,
                                       str(rec.get("artistName") or ""),
                                       str(rec.get("trackName") or ""),
                                       rec.get("duration"), timed=True)
        if not ok:
            continue
        for key, sync in (("syncedLyrics", "line"), ("plainLyrics", "plain")):
            raw = rec.get(key)
            if not isinstance(raw, str) or not raw.strip():
                continue
            cleaned = clean_lyrics_lines(raw, artist, title)
            tier = 2 if sync == "line" else 1
            if (tier, score, -delta) > best_key:
                cand = _candidate("LRCLIB", cleaned, sync, score, delta, duration)
                if cand:
                    best_key = (tier, score, -delta)
                    best = cand
    return best


def _fetch_lrclib_exact(artist: str, title: str, duration: float):
    if duration <= 0:
        return None
    params = {"artist_name": artist, "track_name": title, "duration": round(duration)}
    data = _get_json("LRCLIB", "https://lrclib.net/api/get?" + urlencode(params))
    return _lrclib_pick(data, artist, title, duration)


def _fetch_lrclib_search(artist: str, title: str, duration: float):
    data = _get_json("LRCLIB", "https://lrclib.net/api/search?" + urlencode({"artist_name": artist, "track_name": title}))
    hit = _lrclib_pick(data, artist, title, duration)
    if hit:
        return hit
    data = _get_json("LRCLIB", "https://lrclib.net/api/search?" + urlencode({"q": f"{artist} {title}"}))
    return _lrclib_pick(data, artist, title, duration)


def _fetch_netease(artist: str, title: str, duration: float):
    hdrs = {"User-Agent": BROWSER_UA, "Referer": "https://music.163.com/",
            "Content-Type": "application/x-www-form-urlencoded"}
    body = urlencode({"s": f"{title} {artist}", "type": 1, "limit": 8}).encode()
    data = _get_json("NetEase", "https://music.163.com/api/cloudsearch/pc", headers=hdrs, data=body)
    songs = ((data or {}).get("result") or {}).get("songs") if isinstance(data, dict) else None
    if not isinstance(songs, list):
        return None
    best = None
    best_key = (0.0, -999.0)
    for item in songs:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        artists = " ".join(a.get("name", "") for a in (item.get("ar") or []) if isinstance(a, dict))
        dur = (item.get("dt") or 0) / 1000.0
        ok, score, delta = match_score(artist, title, duration, artists, str(item.get("name") or ""), dur, timed=True)
        if ok and (score, -delta) > best_key:
            best_key = (score, -delta)
            best = (item["id"], score, delta)
    if not best:
        return None
    song_id, score, delta = best
    lyr = _get_json("NetEase", f"https://music.163.com/api/song/lyric?id={song_id}&lv=1&yv=1&tv=1",
                    headers={"User-Agent": BROWSER_UA, "Referer": "https://music.163.com/"})
    if not isinstance(lyr, dict):
        return None
    yrc = (lyr.get("yrc") or {}).get("lyric")
    if isinstance(yrc, str) and yrc.strip():
        text, sync = parse_yrc(yrc, artist, title)
        cand = _candidate("NetEase", text, sync, score, delta, duration)
        if cand:
            return cand
    lrc = (lyr.get("lrc") or {}).get("lyric")
    if isinstance(lrc, str) and lrc.strip():
        cleaned = clean_lyrics_lines(lrc, artist, title)
        sync = "line" if _LRC_TAG_RE.search(cleaned) else "plain"
        return _candidate("NetEase", cleaned, sync, score, delta, duration)
    return None


def _fetch_kugou(artist: str, title: str, duration: float):
    hdrs = {"User-Agent": BROWSER_UA}
    params = {"ver": 1, "man": "yes", "client": "pc", "keyword": f"{artist} - {title}"}
    if duration > 0:
        params["duration"] = round(duration * 1000)
    data = _get_json("KuGou", "https://lyrics.kugou.com/search?" + urlencode(params), headers=hdrs)
    cands = data.get("candidates") if isinstance(data, dict) else None
    if not isinstance(cands, list) or not cands:
        # Try song search hash lookup as fallback.
        sdata = _get_json("KuGou", "https://mobileservice.kugou.com/api/v3/search/song?"
                          + urlencode({"version": 9108, "plat": 0, "pagesize": 5, "showtype": 0,
                                       "keyword": f"{title} - {artist}"}), headers=hdrs)
        info = ((sdata or {}).get("data") or {}).get("info") if isinstance(sdata, dict) else None
        if not isinstance(info, list):
            return None
        for song in info[:5]:
            if not isinstance(song, dict) or not song.get("hash"):
                continue
            ok, _sc, _dl = match_score(artist, title, duration,
                                       str(song.get("singername") or ""),
                                       str(song.get("songname") or ""),
                                       song.get("duration"), timed=True)
            if ok:
                data = _get_json("KuGou", "https://lyrics.kugou.com/search?"
                                 + urlencode({"ver": 1, "man": "yes", "client": "pc", "hash": song["hash"]}),
                                 headers=hdrs)
                cands = data.get("candidates") if isinstance(data, dict) else None
                if isinstance(cands, list) and cands:
                    break
    if not isinstance(cands, list):
        return None
    best = None
    best_key = (0.0, -999.0)
    for item in cands[:6]:
        if not isinstance(item, dict) or not item.get("id") or not item.get("accesskey"):
            continue
        dur_ms = item.get("duration") or 0
        ok, score, delta = match_score(artist, title, duration,
                                       str(item.get("singer") or artist),
                                       str(item.get("song") or title),
                                       dur_ms / 1000.0 if dur_ms else None, timed=True)
        if ok and (score, -delta) > best_key:
            best_key = (score, -delta)
            best = (item["id"], item["accesskey"], score, delta)
    if not best:
        return None
    lid, key, score, delta = best
    dl = _get_json("KuGou", "https://lyrics.kugou.com/download?"
                   + urlencode({"fmt": "lrc", "charset": "utf8", "client": "pc", "ver": 1,
                                "id": lid, "accesskey": key}), headers=hdrs)
    content = dl.get("content") if isinstance(dl, dict) else None
    if not isinstance(content, str):
        return None
    try:
        raw_lrc = base64.b64decode(content).decode("utf-8", "replace")
    except (ValueError, TypeError):
        return None
    cleaned = clean_lyrics_lines(raw_lrc, artist, title)
    sync = "line" if _LRC_TAG_RE.search(cleaned) else "plain"
    return _candidate("KuGou", cleaned, sync, score, delta, duration)


def _fetch_megalobiz(artist: str, title: str, duration: float):
    hdrs = {"User-Agent": BROWSER_UA}
    search_html = _get_text("Megalobiz", "https://www.megalobiz.com/searchall?" + urlencode({"qry": f"{artist} {title}"}),
                            headers=hdrs)
    if not search_html:
        return None
    matches = re.findall(r'href="(/lrc/maker/[^"]+)"[^>]*>([^<]{3,160})</a>', search_html)
    best_href = None
    best_score = 0.0
    for href, label in matches[:10]:
        if "/download/" in href:
            continue
        clean_lbl = re.sub(r"\s*\(.*?\)\s*|\s*\[.*?\]\s*", " ", _html.unescape(label)).strip()
        sim = _token_sim(f"{artist} {title}", clean_lbl)
        if sim > best_score and sim >= 0.52:
            best_score = sim
            best_href = href
    if not best_href:
        return None
    page = _get_text("Megalobiz", "https://www.megalobiz.com" + best_href, headers=hdrs)
    m = re.search(r'id="lrc_[^"]*_details"[^>]*>(.*?)</(?:div|span)>', page, re.S)
    if not m:
        return None
    raw = _html.unescape(re.sub(r"<br\s*/?>", "\n", m.group(1), flags=re.I))
    raw = re.sub(r"<[^>]+>", "", raw)
    cleaned = clean_lyrics_lines(raw, artist, title)
    sync = "line" if _LRC_TAG_RE.search(cleaned) else "plain"
    return _candidate("Megalobiz", cleaned, sync, best_score, 999.0, duration)


def _fetch_petitlyrics(artist: str, title: str, duration: float):
    body = urlencode({
        "key_artist": artist, "key_title": title,
        "lyricsType": 3, "terminalType": 10, "clientAppId": "on110000",
    }).encode()
    xml_text = _get_text("PetitLyrics", "https://p1.petitlyrics.com/api/GetPetitLyricsData.php",
                         headers={"User-Agent": BROWSER_UA, "Content-Type": "application/x-www-form-urlencoded"},
                         data=body)
    if not xml_text or "<!DOCTYPE" in xml_text.upper():
        return None
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    for song in root.findall(".//song"):
        s_art = song.findtext("artist") or ""
        s_ttl = song.findtext("title") or ""
        ok, score, delta = match_score(artist, title, duration, s_art, s_ttl, None, timed=False)
        if not ok:
            continue
        data_b64 = song.findtext("lyricsData") or ""
        if not data_b64:
            continue
        try:
            decoded = base64.b64decode(data_b64).decode("utf-8", "replace")
        except ValueError:
            continue
        if "<wsy>" in decoded or "<line>" in decoded:
            try:
                lroot = ET.fromstring(decoded)
                out = []
                for ln in lroot.findall(".//line"):
                    words = ln.findall("word")
                    if not words:
                        continue
                    t0 = words[0].findtext("starttime")
                    line_txt = "".join(w.findtext("wordstring") or "" for w in words).strip()
                    if not line_txt:
                        continue
                    if t0 and t0.isdigit():
                        out.append(f"[{_fmt_ts(int(t0))}]{line_txt}")
                    else:
                        out.append(line_txt)
                if out:
                    joined = clean_lyrics_lines("\n".join(out), artist, title)
                    sync = "line" if _LRC_TAG_RE.search(joined) else "plain"
                    return _candidate("PetitLyrics", joined, sync, score, delta, duration)
            except ET.ParseError:
                continue
        else:
            cleaned = clean_lyrics_lines(decoded, artist, title)
            sync = "line" if _LRC_TAG_RE.search(cleaned) else "plain"
            return _candidate("PetitLyrics", cleaned, sync, score, delta, duration)
    return None


# ------------------------------------------------------- Tier C: plain fallback

def _fetch_genius(artist: str, title: str, duration: float):
    hdrs = {"User-Agent": BROWSER_UA, "Accept": "application/json"}
    data = _get_json("Genius", "https://genius.com/api/search/multi?" + urlencode({"q": f"{artist} {title}"}),
                     headers=hdrs)
    sections = ((data or {}).get("response") or {}).get("sections") if isinstance(data, dict) else None
    if not isinstance(sections, list):
        return None
    best = None
    best_score = 0.0
    for sec in sections:
        if not isinstance(sec, dict) or sec.get("type") not in ("song", "top_hit"):
            continue
        for hit in sec.get("hits") or []:
            if not isinstance(hit, dict) or hit.get("type") != "song":
                continue
            res = hit.get("result") or {}
            url = res.get("url")
            if not isinstance(url, str) or not url.startswith("https://genius.com/"):
                continue
            ok, score, delta = match_score(artist, title, duration,
                                           str(res.get("artist_names") or (res.get("primary_artist") or {}).get("name") or ""),
                                           str(res.get("title") or ""), None, timed=False)
            if ok and score > best_score:
                best_score = score
                best = (url, score, delta)
    if not best:
        return None
    url, score, delta = best
    page = _get_text("Genius", url, headers={"User-Agent": BROWSER_UA, "Accept": "text/html"})
    if not page:
        return None
    text = extract_genius_html(page, artist, title)
    return _candidate("Genius", text, "plain", score, delta, duration)


def _fetch_lyrics_ovh(artist: str, title: str, duration: float):
    url = f"https://api.lyrics.ovh/v1/{quote(artist, safe='')}/{quote(title, safe='')}"
    data = _get_json("lyrics.ovh", url)
    raw = data.get("lyrics") if isinstance(data, dict) else None
    if not isinstance(raw, str):
        return None
    return _candidate("lyrics.ovh", clean_lyrics_lines(raw, artist, title), "plain", 0.72, 999.0, duration)


def _fetch_chartlyrics(artist: str, title: str, duration: float):
    xml_text = _get_text("ChartLyrics", "http://api.chartlyrics.com/apiv1.asmx/SearchLyricDirect?"
                         + urlencode({"artist": artist, "song": title}))
    if not xml_text or "<Lyric>" not in xml_text or "<!DOCTYPE" in xml_text.upper():
        return None
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    ns_lyric = root.findtext(".//{*}Lyric") or root.findtext(".//Lyric") or ""
    if not ns_lyric.strip():
        return None
    l_art = root.findtext(".//{*}LyricArtist") or root.findtext(".//LyricArtist") or ""
    l_song = root.findtext(".//{*}LyricSong") or root.findtext(".//LyricSong") or ""
    ok, score, delta = match_score(artist, title, duration, l_art, l_song, None, timed=False)
    if not ok:
        return None
    return _candidate("ChartLyrics", clean_lyrics_lines(ns_lyric, artist, title), "plain", score, delta, duration)


def _fetch_lyrist(artist: str, title: str, duration: float):
    url = f"https://lyrist.vercel.app/api/{quote(title, safe='')}/{quote(artist, safe='')}"
    data = _get_json("Lyrist", url)
    raw = data.get("lyrics") if isinstance(data, dict) else None
    if not isinstance(raw, str):
        return None
    return _candidate("Lyrist", clean_lyrics_lines(raw, artist, title), "plain", 0.7, 999.0, duration)


PRIMARY_PROVIDERS = [
    ("BetterLyrics (Apple Music)", _fetch_betterlyrics_apple),
    ("lrc.red", _fetch_lrcred),
    ("Binimum", _fetch_binimum),
    ("Lrcmux", _fetch_lrcmux),
    ("BetterLyrics (QQ Music)", _fetch_betterlyrics_qq),
    ("Unison", _fetch_unison),
    ("SimpMusic", _fetch_simpmusic),
    ("LRCLIB (exact)", _fetch_lrclib_exact),
    ("LRCLIB (search)", _fetch_lrclib_search),
    ("NetEase", _fetch_netease),
    ("KuGou", _fetch_kugou),
    ("Megalobiz", _fetch_megalobiz),
    ("PetitLyrics", _fetch_petitlyrics),
    ("Genius", _fetch_genius),
]

FALLBACK_PROVIDERS = [
    ("lyrics.ovh", _fetch_lyrics_ovh),
    ("ChartLyrics", _fetch_chartlyrics),
    ("Lyrist", _fetch_lyrist),
]

ALL_PROVIDER_COUNT = len(PRIMARY_PROVIDERS) + len(FALLBACK_PROVIDERS)


def _rank_key(item: dict):
    # Word-synced > line-synced > plain; prefer stronger match, closer duration, richer text.
    return (item["tier"], item["score"], -item["dur_delta"], item["completeness"])


def search_all_providers(artist: str, title: str, duration: float, *, progress=None) -> dict:
    """Query every free zero-key lyrics provider in parallel and return the best match."""
    cleaned_title = clean_title(title)
    cleaned_artist = clean_artist(artist)
    if not cleaned_artist or not cleaned_title or cleaned_artist.casefold() == "unknown artist":
        return {"lyrics": "", "status": "Enter the artist and title to look up lyrics.",
                "provider": "", "sync": "", "credit": {}, "checked": 0}
    if any(re.search(r"(^|\s)(?:[A-Za-z]:|~|\.{1,2})?[/\\]|file://", v, re.I)
           or v in (".", "..") or len(v) > 512 for v in (cleaned_artist, cleaned_title)):
        return {"lyrics": "", "status": "Enter the artist and title without file paths.",
                "provider": "", "sync": "", "credit": {}, "checked": 0}

    candidates: list[dict] = []
    checked = 0
    best: dict | None = None
    grace_deadline: float | None = None

    def _run_batch(batch, total_label):
        nonlocal checked, best, grace_deadline
        pool = ThreadPoolExecutor(max_workers=min(12, len(batch)))
        try:
            pending = {pool.submit(fn, cleaned_artist, cleaned_title, duration): name for name, fn in batch}
            while pending:
                timeout = 0.25
                if grace_deadline is not None:
                    left = grace_deadline - time.monotonic()
                    if left <= 0:
                        for fut in pending:
                            fut.cancel()
                        break
                    timeout = min(timeout, left)
                done, _ = wait(pending, timeout=timeout, return_when=FIRST_COMPLETED)
                for fut in done:
                    pending.pop(fut, None)
                    checked += 1
                    try:
                        result = fut.result()
                    except Exception:
                        result = None
                    if result:
                        candidates.append(result)
                        if best is None or _rank_key(result) > _rank_key(best):
                            best = result
                        if result["tier"] == 3 and result["score"] >= 0.85 and result["dur_delta"] <= 3.5 and grace_deadline is None:
                            grace_deadline = time.monotonic() + 1.0
                    if progress:
                        hint = f"best: {best['provider']} ({best['sync']})" if best else "searching…"
                        progress(min(0.95, checked / total_label), "Searching online lyrics",
                                 f"{checked} / {total_label} providers checked · {hint}")
        finally:
            # Never stall returning a verified word-synced match on slow/blocked DNS lookups.
            pool.shutdown(wait=False, cancel_futures=True)

    if progress:
        progress(0.05, "Searching online lyrics", f"0 / {ALL_PROVIDER_COUNT} providers checked")

    _run_batch(PRIMARY_PROVIDERS, ALL_PROVIDER_COUNT)
    if not candidates:
        _run_batch(FALLBACK_PROVIDERS, ALL_PROVIDER_COUNT)

    if best:
        if progress:
            progress(1.0, "Lyrics found", f"{best['provider']} ({best['sync']}-synced)")
        return {
            "lyrics": best["lyrics"],
            "status": best["status"],
            "provider": best["provider"],
            "sync": best["sync"],
            "credit": best["credit"],
            "checked": checked,
        }
    if progress:
        progress(1.0, "Online lyrics search finished", f"No match across {checked} providers")
    return {
        "lyrics": "",
        "status": f"No matching lyrics found across {checked} online providers.",
        "provider": "",
        "sync": "",
        "credit": {},
        "checked": checked,
    }
