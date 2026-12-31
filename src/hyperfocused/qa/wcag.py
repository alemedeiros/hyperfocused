"""Pure-stdlib WCAG 2.2 contrast, APCA-W3 0.0.98G-4g Lc, Galliussi spacing, and grayscale diff."""

from __future__ import annotations

import re

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

# APCA-W3 0.0.98G-4g constants (Myndex reference specification)
_APCA_MAIN_TRC = 2.4
_APCA_S_RCO = 0.2126729
_APCA_S_GCO = 0.7151522
_APCA_S_BCO = 0.0721750
_APCA_NORM_BG = 0.56
_APCA_NORM_TXT = 0.57
_APCA_REV_TXT = 0.62
_APCA_REV_BG = 0.65
_APCA_BLK_THRS = 0.022
_APCA_BLK_CLMP = 1.414
_APCA_SCALE_BOW = 1.14
_APCA_SCALE_WOB = 1.14
_APCA_LO_BOW_OFFSET = 0.027
_APCA_LO_WOB_OFFSET = 0.027
_APCA_LO_CLIP = 0.1
_APCA_DELTA_Y_MIN = 0.0005

_GALLIUSSI_MIN_RATIO = 3.5


def parse_hex(color: str) -> tuple[int, int, int]:
    """Parse a `#RGB` or `#RRGGBB` hex color string into `(r, g, b)` ints in `0..255`."""
    match = _HEX_RE.match(color.strip())
    if not match:
        raise ValueError(f"Invalid hex color: {color!r}")
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    return int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)


def _srgb_channel_to_linear(channel: int) -> float:
    s = channel / 255.0
    if s <= 0.04045:
        return s / 12.92
    return ((s + 0.055) / 1.055) ** 2.4


def relative_luminance(color: str) -> float:
    """Return WCAG 2.2 relative luminance `Y` in `[0.0, 1.0]`."""
    r, g, b = parse_hex(color)
    return (
        0.2126 * _srgb_channel_to_linear(r)
        + 0.7152 * _srgb_channel_to_linear(g)
        + 0.0722 * _srgb_channel_to_linear(b)
    )


def wcag_ratio(fg: str, bg: str) -> float:
    """Return WCAG 2.2 contrast ratio `(L1 + 0.05) / (L2 + 0.05)` in `[1.0, 21.0]`."""
    l1 = relative_luminance(fg)
    l2 = relative_luminance(bg)
    lighter = max(l1, l2)
    darker = min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _apca_screen_luminance(color: str) -> float:
    r, g, b = parse_hex(color)
    return (
        _APCA_S_RCO * ((r / 255.0) ** _APCA_MAIN_TRC)
        + _APCA_S_GCO * ((g / 255.0) ** _APCA_MAIN_TRC)
        + _APCA_S_BCO * ((b / 255.0) ** _APCA_MAIN_TRC)
    )


def apca_lc(fg: str, bg: str) -> float:
    """Return APCA-W3 `0.0.98G-4g` lightness contrast `Lc`.

    Dark text on light background returns a positive `Lc`.
    Light text on dark background returns a negative `Lc`.
    """
    y_txt = _apca_screen_luminance(fg)
    y_bg = _apca_screen_luminance(bg)

    if y_txt <= _APCA_BLK_THRS:
        y_txt += (_APCA_BLK_THRS - y_txt) ** _APCA_BLK_CLMP
    if y_bg <= _APCA_BLK_THRS:
        y_bg += (_APCA_BLK_THRS - y_bg) ** _APCA_BLK_CLMP

    if abs(y_bg - y_txt) < _APCA_DELTA_Y_MIN:
        return 0.0

    if y_bg > y_txt:
        sapc = (y_bg**_APCA_NORM_BG - y_txt**_APCA_NORM_TXT) * _APCA_SCALE_BOW
        if sapc < _APCA_LO_CLIP:
            return 0.0
        return (sapc - _APCA_LO_BOW_OFFSET) * 100.0

    sapc = (y_bg**_APCA_REV_BG - y_txt**_APCA_REV_TXT) * _APCA_SCALE_WOB
    if sapc > -_APCA_LO_CLIP:
        return 0.0
    return (sapc + _APCA_LO_WOB_OFFSET) * 100.0


def galliussi_ok(letter_em: float, word_em: float) -> bool:
    """Return True iff spacing obeys Galliussi ratio: `word_em >= 3.5 * letter_em`.

    When `letter_em <= 0`, no positive letter-spacing constraint applies and True is returned.
    """
    if letter_em <= 0.0:
        return True
    return word_em >= (_GALLIUSSI_MIN_RATIO * letter_em) - 1e-9


def cie_lightness(color: str) -> float:
    """Return CIELAB lightness `L*` in `[0.0, 100.0]` from relative luminance."""
    y = relative_luminance(color)
    delta = 6.0 / 29.0
    if y > delta**3:
        f_y = y ** (1.0 / 3.0)
    else:
        f_y = (y / (3.0 * delta**2)) + (4.0 / 29.0)
    return 116.0 * f_y - 16.0


def grayscale_diff(c1: str, c2: str) -> float:
    """Return absolute achromatic CIELAB lightness difference `|L*(c1) - L*(c2)|` in `[0, 100]`.

    Useful for CVD and photocopy legibility checks where hue differences disappear.
    """
    return abs(cie_lightness(c1) - cie_lightness(c2))
