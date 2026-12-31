"""Strict SVG safety validator rejecting active content, XXE, and external refs."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

_XINCLUDE_NS = "http://www.w3.org/2001/XInclude"
_FORBIDDEN_ELEMENTS = frozenset(
    {"include", "script", "foreignobject", "iframe", "embed", "object"}
)
_FORBIDDEN_DECL_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_ALLOWED_HREF_PREFIXES = (
    "#",
    "data:image/png;base64,",
    "data:image/jpeg;base64,",
)


class SvgSafetyError(ValueError):
    """Raised when an SVG payload violates safety invariants."""


def _split_clark(tag: str) -> tuple[str, str]:
    if tag.startswith("{") and "}" in tag:
        ns, local = tag[1:].split("}", 1)
        return ns, local
    return "", tag


def sanitize_svg(svg_bytes: bytes) -> bytes:
    """Validate and return SVG bytes if safe, else raise SvgSafetyError."""
    if not isinstance(svg_bytes, (bytes, bytearray)):
        raise SvgSafetyError("SVG input must be bytes")
    raw = bytes(svg_bytes)
    if not raw.strip():
        raise SvgSafetyError("SVG payload is empty")
    if _FORBIDDEN_DECL_RE.search(raw):
        raise SvgSafetyError("SVG contains forbidden DOCTYPE or ENTITY declaration")

    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SvgSafetyError(f"SVG is not valid UTF-8: {exc}") from exc

    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise SvgSafetyError(f"Malformed SVG XML: {exc}") from exc

    _, root_local = _split_clark(root.tag)
    if root_local.lower() != "svg":
        raise SvgSafetyError(f"Expected <svg> root element, got <{root_local}>")

    for elem in root.iter():
        ns, local = _split_clark(elem.tag)
        if ns == _XINCLUDE_NS:
            raise SvgSafetyError(f"Forbidden XInclude element: {{{ns}}}{local}")
        if local.lower() in _FORBIDDEN_ELEMENTS:
            raise SvgSafetyError(f"Forbidden SVG element: <{local}>")

        for attr_key, attr_val in elem.attrib.items():
            _, attr_local = _split_clark(attr_key)
            if attr_local.lower().startswith("on"):
                raise SvgSafetyError(f"Forbidden event handler attribute: {attr_local}")
            if attr_local.lower() == "href":
                if "\x00" in attr_val:
                    raise SvgSafetyError("Forbidden NUL byte in href attribute")
                stripped = attr_val.strip()
                if not any(stripped.startswith(prefix) for prefix in _ALLOWED_HREF_PREFIXES):
                    raise SvgSafetyError(f"Forbidden href target: {stripped!r}")

    return raw
