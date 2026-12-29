"""Offline checks of the restricted TeX input and its local representations."""

import pytest
import ziamath

from zhivault.assets import _svg
from zhivault.formulas import inline_math, text_formula, typeset


@pytest.mark.parametrize(
    "tex",
    [
        r"\displaystyle {a+b\over c}\,z",
        r"u\iff v\implies w",
        r"g(t)={\begin{cases}t^2 & t\ge 1\\ 1 & t\lt 1\end{cases}}",
        r"y=\frac{\alpha}{1+\beta}",
    ],
)
def test_one_display_break_removed_for_rendering_only(tex):
    source = " " + tex + r" \\ "
    assert inline_math(source) == "$" + tex + "$"
    assert text_formula(source) is None
    svg = typeset(source)
    assert svg and b"<path " in _svg(svg)
    assert svg == typeset(tex)


def test_cases_keep_inner_breaks_and_escape_angle_brackets_in_markdown():
    source = r"h(z)=\begin{cases}z & z>0\\ 0 & z<0\end{cases}\\"
    assert inline_math(source) == r"$h(z)=\begin{cases}z & z\gt 0\\ 0 & z\lt 0\end{cases}$"
    assert b"<path " in _svg(typeset(source))


def test_chinese_logic_is_text_without_math_glyph_substitution():
    source = r"甲条件 \implies 乙条件\iff丙条件\\"
    assert text_formula(source) == "甲条件 ⟹ 乙条件 ⟺ 丙条件"
    assert inline_math(source) is None and typeset(source) is None


@pytest.mark.parametrize(
    "value",
    [
        r"x\impliesFoo",
        r"\overline{x}",
        r"x\\y",
        r"x\\\\",
        r"x&y",
        r"\begin{matrix}x&y\end{matrix}",
        r"\begin{cases}1&x\\0&y",
        r"1&x\end{cases}",
        r"\begin{cases}1&x&y\end{cases}",
        r"\begin{cases}1& \\0&y\end{cases}",
        r"\begin{cases}1&{x\\0}&y\end{cases}",
        r"\begin{cases}1&x\\0\end{cases}",
        r"\begin{cases}\begin{cases}1&x\end{cases}&y\end{cases}",
        r"\begin{cases}1&\input{a}\end{cases}",
        r"\begin{cases}1&\def\b{c}\end{cases}",
        r"\begin{cases}" + r"a&b\\" * 8 + r"c&d\end{cases}",
        r"\begin{cases}1&x$y\end{cases}",
        r"甲\implies\href{x}{y}",
        r"甲\implies <b>乙</b>",
        r"甲\iff",
        r"\implies乙",
        r"甲\\乙",
        r"q^^2",
        "{" * 13 + "q" + "}" * 13,
        "x" * 255 + r"\\",
    ],
)
def test_invalid_expressions_never_enter_renderer(monkeypatch, value):
    monkeypatch.setattr(ziamath, "Latex", lambda *_a, **_kw: pytest.fail("unexpected rendering"))
    assert inline_math(value) is None
    assert text_formula(value) is None
    assert typeset(value) is None
