"""Offline lyric readings that leave Latin text and punctuation intact."""

import unicodedata
from functools import cache

from sen_romanizer import MAX_LINE_CHARS, detect_language as detect, romanize as reading


def detect_language(words):
    return detect(unicodedata.normalize("NFKC", "".join(words)))


def _script(char: str) -> str:
    if not char.isalpha():
        return ""
    name = unicodedata.name(char, "")
    if "LATIN" in name:
        return "LATIN"
    # Keep Japanese inflections together with the kanji they modify.
    if char == "々" or name.startswith(("HIRAGANA", "KATAKANA", "HALFWIDTH KATAKANA")):
        return "CJK"
    return name.partition(" ")[0]


@cache
def _fallback():
    from uroman import Uroman
    return Uroman()


def _read(part, language):
    roman = reading(part, language)
    if not roman:
        return _fallback().romanize_string(part) or part
    # Only transliterate letters the dictionary left unread, preserving pinyin tones.
    return "".join((_fallback().romanize_string(c) or c) if _script(c) not in ("", "LATIN")
                   else c for c in roman)


def romanize(text: str, language: str | None = None) -> str:
    """Use kana in the surrounding lyrics to distinguish Japanese from Mandarin."""
    if text.isascii():
        return text
    language = language or detect_language(text)
    result = []
    start, previous = 0, ""
    while start < len(text):
        script = _script(text[start])
        end = start + 1
        while end < len(text) and (unicodedata.category(text[end]).startswith("M")
                                   or _script(text[end]) == script):
            end += 1
        if script and previous:
            result.append(" ")
        run = text[start:end]
        if script and script != "LATIN":
            run = unicodedata.normalize("NFKC", run)
            run = " ".join(_read(run[i:i + MAX_LINE_CHARS], language)
                           for i in range(0, len(run), MAX_LINE_CHARS))
        result.append(run)
        start, previous = end, script
    return "".join(result)
