"""Shared, restricted TeX subset for Markdown and static SVG generation."""

import re
from threading import Lock

_RENDER_LOCK = Lock()

# A positive list for Markdown math renderers. In particular, never pass user
# macros, raw HTML, links or math delimiters to an unknown downstream engine.
_MATH_TOKEN = re.compile(
    r"[A-Za-z0-9{} .,+*/:=()<>^_-]"
    r"|\\(?:alpha|beta|gamma|delta|epsilon|theta|lambda|mu|sigma|pi|phi|omega|"
    r"Gamma|Delta|Theta|Sigma|Phi|Omega|mathrm|frac|dfrac|tfrac|sqrt|pm|mp|le|ge|leq|geq|"
    r"ne|neq|approx|sum|prod|lim|int|sin|cos|tan|log|ln|exp|infty|times|cdot|div|"
    r"to|rightarrow|partial|nabla|left|right|lt|gt)(?![A-Za-z])"
)


def inline_math(value: str) -> str | None:
    value = value.strip()
    if not value or len(value) > 256 or "^^" in value:
        return None
    depth = 0
    pos = 0
    while pos < len(value):
        match = _MATH_TOKEN.match(value, pos)
        if not match:
            return None
        depth += (match[0] == "{") - (match[0] == "}")
        if not 0 <= depth <= 12:
            return None
        pos = match.end()
    if depth:
        return None
    return "$" + value.replace("<", r"\lt ").replace(">", r"\gt ") + "$"


def typeset(tex: str) -> bytes | None:
    """Draw a bounded expression with packaged glyphs. Never invoke a TeX engine."""
    if not inline_math(tex):
        return None
    try:
        import ziamath

        # Emit plain glyph paths for compatibility with our static SVG sanitizer.
        # ZiaMath only exposes this setting globally; restore it after rendering.
        with _RENDER_LOCK:
            svg2 = ziamath.config.svg2
            try:
                ziamath.config.svg2 = False
                svg = ziamath.Latex(tex.strip(), size=18).svg()
            finally:
                ziamath.config.svg2 = svg2
        return svg.encode("utf-8") if "<path " in svg else None
    except Exception:  # noqa: BLE001 - the parsers have no shared parse-error base class
        # Unsupported input keeps the original TeX and failed status.
        return None
