"""Pure: OCR text -> match seconds. Returns None whenever in doubt.

Accepted shapes (after confusion mapping):  m:ss  mm:ss  h:mm:ss
Separators ':' '.' ';' ',' are all treated as ':' (Windows OCR in some locales
returns '12.34' for '12:34'). Seconds (and minutes in h:mm:ss) must be < 60.
If the text holds several *different* valid clocks, that's doubt -> None.
"""
import re

PARSE_POLICY = {
    "version": "parse-1",
    "max_minutes": 99,         # Deadlock shows 61:23, not 1:01:23, in long games
    "max_hours": 9,
}

# common OCR letter<->digit confusions (only applied inside clock-like tokens)
_CONFUSE = str.maketrans({
    "O": "0", "o": "0", "D": "0", "Q": "0", "U": "0",
    "l": "1", "I": "1", "i": "1", "|": "1", "!": "1", "L": "1", "J": "1",
    "Z": "2", "z": "2",
    "E": "3",
    "A": "4", "h": "4",
    "S": "5", "s": "5",
    "G": "6", "b": "6",
    "T": "7",
    "B": "8",
    "g": "9", "q": "9",
    ".": ":", ";": ":", ",": ":", "∶": ":", "：": ":",
})
_TOKEN = re.compile(r"[0-9OoDQUlIi|!LJZzEAhSsGbTBgq.;,:∶：]+")
_SEPRUN = re.compile(r"(?<=[0-9A-Za-z|!])\s*[^\w\s|!]+\s*(?=[0-9A-Za-z|!])")
_CLOCK = re.compile(r"^(?:(\d):(\d{2}):(\d{2})|(\d{1,2}):(\d{2}))$")


def parse_token(tok, policy=PARSE_POLICY):
    t = tok.translate(_CONFUSE).strip(":")
    if not t or ":" not in t or not any(c.isdigit() for c in tok):
        return None   # a token with no real digit at all is just letters
    m = _CLOCK.match(t)
    if not m:
        return None
    if m.group(1) is not None:
        h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if h > policy["max_hours"] or mi >= 60 or s >= 60:
            return None
        return h * 3600 + mi * 60 + s
    mi, s = int(m.group(4)), int(m.group(5))
    if mi > policy["max_minutes"] or s >= 60:
        return None
    return mi * 60 + s


def parse_clock_text(text, policy=PARSE_POLICY):
    """Whole OCR result -> seconds or None. Spaces inside a clock ('12 : 34')
    are tolerated; when removing spaces changes the answer ('1 2:34') -> None."""
    if not text:
        return None
    # any run of punctuation between two alphanumerics is a separator:
    # '13--18', '11\ufffd.58' (mis-decoded colon), '12 .34'
    text = _SEPRUN.sub(":", text)

    def clocks(t):
        return {v for v in (parse_token(k, policy) for k in _TOKEN.findall(t)) if v is not None}
    found, squashed = clocks(text), clocks(re.sub(r"\s+", "", text))
    if found and squashed and squashed != found:
        return None   # e.g. '1 2:34' could be 2:34 or 12:34
    found = found or squashed
    return found.pop() if len(found) == 1 else None


def fmt_clock(s):
    """Seconds -> the string the HUD shows (m:ss / mm:ss)."""
    s = int(s)
    return f"{s // 60}:{s % 60:02d}"
