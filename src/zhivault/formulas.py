"""Shared, restricted TeX subset for Markdown and static SVG generation."""

import re
from threading import Lock

_RENDER_LOCK = Lock()

# A positive list for Markdown math renderers. In particular, never pass user
# macros, raw HTML, links or math delimiters to an unknown downstream engine.
_MATH_TOKEN = re.compile(
    r"[A-Za-z0-9{} .,+*/:=()<>^_-]"
    r"|\\(?:begin|end)\{cases\}|\\\\|&|\\,"
    r"|\\(?:alpha|beta|gamma|delta|epsilon|theta|lambda|mu|sigma|pi|phi|omega|"
    r"Gamma|Delta|Theta|Sigma|Phi|Omega|mathrm|frac|dfrac|tfrac|sqrt|pm|mp|le|ge|leq|geq|"
    r"ne|neq|approx|sum|prod|lim|int|sin|cos|tan|log|ln|exp|infty|times|cdot|div|"
    r"to|rightarrow|partial|nabla|left|right|lt|gt|displaystyle|over|iff|implies)(?![A-Za-z])"
)
_ARROW = re.compile(r"\\(implies|iff)(?![A-Za-z])")
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_TERM = re.compile(r"[A-Za-z0-9 \u3400-\u4dbf\u4e00-\u9fff]+")


def _normalized(value: str) -> str:
    """Drop one trailing Zhihu display break only in the presentation copy."""
    value = value.strip()
    if not value or len(value) > 256 or "^^" in value:
        return ""
    return value.removesuffix(r"\\").rstrip()


def text_formula(tex: str) -> str | None:
    """Render short Chinese implication chains as text, without a math font."""
    value = _normalized(tex)
    if not _HAN.search(value):
        return None
    parts = _ARROW.split(value)
    if len(parts) < 3:
        return None
    parts[::2] = [word.strip() for word in parts[::2]]
    if not all(_TERM.fullmatch(word) for word in parts[::2]):
        return None
    arrows = {"implies": "⟹", "iff": "⟺"}
    parts[1::2] = [arrows[op] for op in parts[1::2]]
    return " ".join(parts)


def _math_input(value: str) -> str | None:
    value = _normalized(value)
    if not value:
        return None
    # Only a two-column cases block may use & and internal row separators.
    # Cells cannot close their enclosing braces or contain other environments.
    depth = 0
    case_depth = None
    rows = 0
    column = 0
    cell_start = 0
    pos = 0
    while pos < len(value):
        match = _MATH_TOKEN.match(value, pos)
        if not match:
            return None
        token = match[0]
        if token == r"\begin{cases}":
            if case_depth is not None:
                return None
            case_depth, rows, column, cell_start = depth, 1, 0, match.end()
        elif token in {"&", r"\\", r"\end{cases}"}:
            if depth != case_depth or not value[cell_start:pos].strip():
                return None
            if token == "&":
                if column != 0:
                    return None
                column = 1
            elif column != 1:
                return None
            elif token == r"\\":
                rows += 1
                if rows > 8:
                    return None
                column = 0
            else:
                case_depth = None
            cell_start = match.end()
        depth += (token == "{") - (token == "}")
        if not (case_depth or 0) <= depth <= 12:
            return None
        pos = match.end()
    return value if depth == 0 and case_depth is None else None


def inline_math(value: str) -> str | None:
    if not (value := _math_input(value)):
        return None
    return "$" + value.replace("<", r"\lt ").replace(">", r"\gt ") + "$"


def typeset(tex: str) -> bytes | None:
    """Draw a bounded expression with packaged glyphs. Never invoke a TeX engine."""
    if not (value := _math_input(tex)):
        return None
    try:
        import ziamath

        # Emit plain glyph paths for compatibility with our static SVG sanitizer.
        # ZiaMath only exposes this setting globally; restore it after rendering.
        with _RENDER_LOCK:
            svg2 = ziamath.config.svg2
            try:
                ziamath.config.svg2 = False
                svg = ziamath.Latex(value, size=18).svg()
            finally:
                ziamath.config.svg2 = svg2
        return svg.encode("utf-8") if "<path " in svg else None
    except Exception:  # noqa: BLE001 - the parsers have no shared parse-error base class
        # Unsupported input keeps the original TeX and failed status.
        return None
