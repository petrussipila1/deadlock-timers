"""Unspent souls counter (bottom-left "$ 1,240 SOULS") via Windows OCR.

The crop starts right after the green "$" (read as '9'/'#' otherwise), is
converted to text-likeness grey (cream digits bright, coloured scene dark),
upscaled and inverted for Windows.Media.Ocr. A value is accepted only when two
reads of two different frames agree (consistent reads), never from one read.
"""
import re

from .geometry import scale
from .policy import DETECT_POLICY

# leading number; thousands grouped by ',' (en) or ' ' / '.' (other locales); it must end
# the token (space / end / a letter as in '600SOULS'): "4'4(69" is noise, not 4
_LEAD = re.compile(r"^\s*(\d{1,3}(?:[ ,.]\d{3})+|\d{1,3})(?!\d)(?![,.]\d)(?=\s|$|[A-Za-z])")


def souls_box(w, h, policy=DETECT_POLICY):
    s = scale(h)
    l, top, r, bot = policy["souls_box"]
    return (int(l * s), int(h - top * s), int(r * s), int(h - bot * s))


PREP_MODES = ("text", "green")   # tried in order until one parses


def prepare(img, policy=DETECT_POLICY, mode="text"):
    """PIL RGB crop -> L image ready for OCR. mode 'text': cream digits bright, colour
    dark (the usual HUD); 'lum': plain luminance, for the green-tinted counter some
    HUD states draw (real 2560x1600 screenshot sample_4: '4,469' read only this way)."""
    import numpy as np
    from PIL import Image, ImageOps

    from ..clock_ocr.capture import text_gray
    if mode == "green":
        a = np.asarray(img.convert("RGB"), dtype=np.int16)
        g = Image.fromarray(np.clip(a[..., 1] - a[..., 0] // 2 - a[..., 2] // 4, 0, 255).astype(np.uint8))
    else:
        g = Image.fromarray(text_gray(img))
    k = policy["souls_upscale"]
    g = g.resize((g.width * k, g.height * k), Image.BICUBIC)
    return ImageOps.expand(ImageOps.invert(g), 12, 255)


def parse_souls(text, policy=DETECT_POLICY):
    """OCR text -> int or None. The number must lead the text and be well formed:
    >= 1000 REQUIRES a group separator ('2,520', '7 815'), so a misread '$' glued
    to the digits ('92,520' is fine-formed but '9815' is not) is rejected rather
    than trusted."""
    if not text:
        return None
    m = _LEAD.match(text)
    if not m:
        return None
    v = int(re.sub(r"[ ,.]", "", m.group(1)))
    return v if 0 <= v <= policy["souls_max"] else None
