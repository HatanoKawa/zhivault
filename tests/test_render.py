"""Synthetic articles and mock HTTP only. No browser profile or Zhihu access needed."""

import hashlib
import json

import httpx
import pytest
from bs4 import BeautifulSoup

from zhivault import assets, render

URL = "https://picx.zhimg.com/sample.png"
RAW = f'<img src="{URL}" alt="鸟">'
PNG = b"\x89PNG\r\n\x1a\nfixture"
SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
 viewBox="0 0 100 30"><defs><path id="x" d="M0 0 L1 2"/></defs>
 <use xlink:href="#x" style="fill:red"/></svg>"""
META = {
    "title": "问题",
    "author": "甲",
    "url": "https://www.zhihu.com/question/1/answer/2",
    "created": 1700000000,
    "fetched_utc": "2026-12-20T00:00:00Z",
}


def _mock(monkeypatch, handler):
    client = httpx.Client

    def new_client(**kwargs):
        assert not kwargs["trust_env"]
        assert not kwargs["follow_redirects"]
        return client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(assets.httpx, "Client", new_client)


def _offline(monkeypatch):
    monkeypatch.setattr(assets.httpx, "Client", lambda **kw: pytest.fail("opened HTTP client"))


def _image(request):
    assert "cookie" not in request.headers and "authorization" not in request.headers
    assert request.headers["accept-encoding"] == "identity"
    return httpx.Response(200, content=PNG, headers={"Content-Type": "image/png"})


def test_lazy_picture_reuse_and_repair(tmp_path, monkeypatch):
    raw = f"""<figure><picture><img data-original="{URL}" data-actualsrc="//picx.zhimg.com/small"
            src="data:image/png;base64,AAAA" alt="鸟"></picture><figcaption>图一</figcaption>
            </figure><img data-src="{URL}" alt="同一张图">"""
    calls = []

    def fetch(req):
        calls.append(str(req.url))
        return _image(req)

    _mock(monkeypatch, fetch)
    records = render.prepare(raw, tmp_path, "local", [])
    digest = hashlib.sha256(PNG).hexdigest()
    path = f"assets/{digest}.png"
    assert records == [
        {
            "url": URL,
            "kind": "image",
            "status": "saved",
            "path": path,
            "size": len(PNG),
            "sha256": digest,
        }
    ]
    target = tmp_path / path
    assert target.read_bytes() == PNG
    with monkeypatch.context() as offline:
        _offline(offline)
        assert render.prepare(raw, tmp_path, "local", records) == records
        files = render.render(raw, META, records, "both", {"md", "html", "json", "txt"})
    assert set(files) == {"index.html", "article.md", "article.txt", "article.json"}
    html = BeautifulSoup(files["index.html"], "html.parser")
    assert [im["src"] for im in html.article.find_all("img")] == [path, path]
    assert "图一" in html.article.get_text()
    assert "2023-11-15 06:13 UTC+8" in html.header.get_text()
    assert f"![鸟]({path})" in files["article.md"]
    exported = json.loads(files["article.json"])
    assert exported["resources"] == records and exported["metadata"] == META
    assert exported["text"] + "\n" == files["article.txt"]
    assert URL not in files["index.html"] and URL not in exported["content_html"]
    target.write_bytes(b"x" * len(PNG))
    assert render.prepare(raw, tmp_path, "local", records) == records
    assert target.read_bytes() == PNG and calls == [URL, URL]


def test_plain_and_formula_modes(tmp_path, monkeypatch):
    raw = """<p>变量<img class="ztext-math" src="/equation?tex=x%2By%3Cz"></p>
             <p>下一段<br>最后</p>"""
    assert render.plain(raw) == "变量x+y<z\n下一段\n最后"

    def fetch(req):
        assert req.url.host == "www.zhihu.com" and req.url.path == "/equation"
        return httpx.Response(200, content=SVG, headers={"Content-Type": "image/svg+xml"})

    _mock(monkeypatch, fetch)
    records = render.prepare(raw, tmp_path, "local", [])
    item = records[0]
    assert item["kind"] == "formula" and item["tex"] == "x+y<z"
    saved = (tmp_path / item["path"]).read_text()
    assert 'href="#x"' in saved and "style=" not in saved
    _offline(monkeypatch)
    for mode in ("both", "svg", "latex", "none"):
        files = render.render(raw, META, records, mode, {"md", "html"})
        html = BeautifulSoup(files["index.html"], "html.parser")
        assert bool(html.article.select_one("code.tex")) == (mode == "latex")
        assert bool(html.article.find("img")) == (mode in {"both", "svg"})
        if mode == "both":
            assert html.article.img["title"] == html.article.img["alt"] == "x+y<z"
            assert "$x+y" not in files["article.md"]
        assert (item["path"] in files["article.md"]) == (mode in {"both", "svg"})
        if mode in {"none", "latex"}:
            assert render.prepare(raw, tmp_path, "local", [], math=mode)[0]["status"] == "omitted"
        if mode == "none":
            assert "x+y" not in files["article.md"]


def test_math_display_copy_preserves_tex_spacing(tmp_path, monkeypatch):
    _offline(monkeypatch)
    raw = r'<p><img data-tex=" \alpha \\"></p><p>值<img data-tex="\alpha "></p>'
    records = render.prepare(raw, tmp_path, "local", [])
    files = render.render(raw, META, records, "both", {"html", "md"})
    html = BeautifulSoup(files["index.html"], "html.parser")
    assert len(html.article.select("p.formula-block")) == 1
    assert html.article.img["alt"] == r" \alpha \\"
    assert r"![ \\alpha \\\\]" in files["article.md"]


def test_math_sources_without_figures(monkeypatch):
    _offline(monkeypatch)
    raw = r"""<p><span class="ztext-math" data-tex="\frac{x}{2}">fallback</span></p>
    <p><script type="math/tex">a^2</script></p>
    <p><math><annotation encoding="application/x-tex">b^2</annotation></math></p>"""
    assert render.plain(raw) == "\\frac{x}{2}\na^2\nb^2"
    refs = render.prepare(raw, None, "local", [])
    assert all(r["status"] == "failed" for r in refs)
    assert all(r["missing"] == ["svg"] for r in refs)
    md = render.render(raw, META, refs, "both", {"md"})["article.md"]
    assert r"\frac{x}{2}" in md and "fallback" not in md


def test_nested_math_tex_is_preferred_over_fallback_and_malicious_tex_is_literal():
    raw = r"""<p><span class="ztext-math"><img data-tex="\frac{x^2}{2}"
                 alt="ignored" src="/equation?tex=old"></span>。</p>
        <p><img data-formula="\sqrt{2}"></p><p><img data-tex="x&lt;y"></p>
        <p><img data-tex="\href{javascript:alert(1)}{x}"></p>
        <p><img data-tex="\def\a{\a}\a"></p><p><img data-tex="x$abc$"></p>"""
    refs = render.prepare(raw, None, "link", [])
    files = render.render(raw, {**META, "coverage": "unknown"}, refs, "both", {"md", "html"})
    md = files["article.md"]
    assert r"$\frac{x^2}{2}$" in md and r"$\sqrt{2}$" in md and r"$x\lt y$" in md
    assert r"$\href" not in md and r"$\def" not in md and r"$x$abc$" not in md
    assert r"\href" in md and r"\def" in md
    assert "正文完整性未确认" in files["index.html"]
    assert "ignored" not in md


def test_inline_svg_is_reported_but_not_injected():
    raw = """<svg onload="bad()"><title>插图</title><script>bad()</script></svg>"""
    refs = render.prepare(raw, None, "local", [])
    assert refs[0]["status"] == "failed" and "插图" in render.plain(raw)
    output = render.render(raw, META, refs, "both", {"html"})["index.html"]
    assert "<svg" not in output and "bad()" not in output


def test_forbidden_math_falls_back_to_tex_when_typesetting_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(assets.formulas, "typeset", lambda tex: None)
    raw = '<p>公式<img src="/equation?tex=x%5E2"></p>'
    _mock(monkeypatch, lambda req: httpx.Response(403, text="private"))
    refs = render.prepare(raw, tmp_path, "local", [])
    assert refs[0]["reason"] == "http_403" and refs[0]["missing"] == ["svg"]
    files = render.render(raw, META, refs, "both", {"md", "html"})
    assert "$x^2$" in files["article.md"]
    assert '<code class="tex">x^2</code>' in files["index.html"]
    assert "private" not in str(files)


def test_forbidden_formula_renders_locally_and_reuses_verified_svg(tmp_path, monkeypatch):
    tex = r"a_{\mathrm{b}} = \frac{1}{2} \mathrm{log}\left(\frac{x}{y}\right)"
    raw = f'<p>按<img eeimg="1" src="/equation?tex=old" data-tex="{tex}">计算</p>'
    _mock(monkeypatch, lambda req: httpx.Response(403, text="private"))
    records = render.prepare(raw, tmp_path, "local", [])
    item = records[0]
    assert item["status"] == "saved" and "missing" not in item
    assert item["generated_by"] == "ziamath" and item["source_error"] == "http_403"
    svg = (tmp_path / item["path"]).read_text()
    assert "<path " in svg and "href=" not in svg and "<script" not in svg
    _offline(monkeypatch)
    monkeypatch.setattr(assets.formulas, "typeset", lambda _: pytest.fail("re-rendered"))
    assert render.prepare(raw, tmp_path, "local", records) == records
    files = render.render(raw, META, records, "both", {"md", "html", "txt", "json"})
    html = BeautifulSoup(files["index.html"], "html.parser")
    assert html.article.img["alt"] == tex and html.article.img["src"] == item["path"]
    assert html.article.p.get_text() == "按计算"
    assert files["article.md"].count(item["path"]) == 1
    assert files["article.txt"] == f"按{tex}计算\n"
    assert json.loads(files["article.json"])["resources"] == records
    assert "private" not in str(files)
    assert f"${tex}$" in render.render(raw, META, records, "latex", {"md"})["article.md"]


@pytest.mark.parametrize("tex", [r"\input{X}", r"\def\a{\a}", "x$y", "x" * 257, "a^{b"])
def test_unsafe_or_unsupported_math_is_literal(tmp_path, monkeypatch, tex):
    _offline(monkeypatch)
    raw = f'<p><img data-tex="{tex}"></p>'
    item = render.prepare(raw, tmp_path, "local", [])[0]
    assert item["status"] == "failed" and item["missing"] == ["svg"]
    assert not list(tmp_path.iterdir())
    assert tex in render.render(raw, META, [item], "both", {"html"})["index.html"]


def test_reading_text_normalizes_terminal_codes():
    raw = "<p>&#27;[31m内容\x9b</p>"
    assert "\x1b" not in render.plain(raw) and "\x9b" not in render.plain(raw)
    for output in render.render(raw, META, [], "both", {"md", "html", "txt"}).values():
        assert "\x1b" not in output and "\x9b" not in output


def test_per_document_budget_preserves_earlier_assets(tmp_path, monkeypatch):
    monkeypatch.setattr(assets, "MAX_TOTAL_BYTES", len(PNG))
    calls = []

    def fetch(req):
        calls.append(req.url.path)
        return _image(req)

    _mock(monkeypatch, fetch)
    raw = RAW + RAW.replace("sample.png", "other.png")
    saved, blocked = render.prepare(raw, tmp_path, "local", [])
    assert saved["status"] == "saved" and blocked["reason"] == "resource_limit"
    assert calls == ["/sample.png"]


def test_embedded_players_and_links_are_explicit(tmp_path, monkeypatch):
    _offline(monkeypatch)
    raw = f"""<a class="video-box" data-lens-id="120">{RAW}</a>
    <audio><source src="https://example.org/t.ogg"></audio>
    <a href="https://example.org/books.pdf?dl=1">一本书</a>{RAW}"""
    records = render.prepare(raw, None, "local", [])
    assert [r["kind"] for r in records] == ["video", "audio", "attachment", "image"]
    assert records[0]["url"] == "https://www.zhihu.com/video/120"
    assert records[0]["status"] == "referenced"
    assert [r["reason"] for r in records[1:3]] == ["unsupported_media"] * 2
    for policy, status in [("link", "linked"), ("none", "omitted")]:
        refs = render.prepare(raw, tmp_path, policy, [])
        assert refs[0]["status"] == "referenced"
        assert all(r["status"] == status for r in refs[1:])
        html = render.render(raw, META, refs, "both", {"html"})["index.html"]
        assert "<img" not in html and "<audio" not in html
        assert (URL in html) == (policy == "link")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "src",
    [
        "http://picx.zhimg.com/a",
        "https://picx.zhimg.com.evil.org/a",
        "https://user@picx.zhimg.com/a",
        "https://picx.zhimg.com:443/a",
        "https://127.0.0.1/a",
        "https://www.zhihu.com/api/v4/me",
        "//[bad",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "data:text/html,unsafe",
    ],
)
def test_never_fetch_arbitrary_urls(tmp_path, monkeypatch, src):
    _offline(monkeypatch)
    item = render.prepare(f'<img src="{src}">', tmp_path, "local", [])[0]
    assert item["status"] == "failed" and item["path"] is None
    assert not list(tmp_path.iterdir())


def test_redirect_rechecks_and_clears_cookies(tmp_path, monkeypatch):
    calls = []

    def redirect(req):
        calls.append(req.url.path)
        if req.url.path == "/sample.png":
            return httpx.Response(302, headers={"Location": "/next", "Set-Cookie": "sid=untrusted"})
        assert "cookie" not in req.headers
        return httpx.Response(302, headers={"Location": "https://pic1.zhimg.com/other"})

    _mock(monkeypatch, redirect)
    item = render.prepare(RAW, tmp_path, "local", [])[0]
    assert item["reason"] == "redirect_blocked" and calls == ["/sample.png", "/next"]


@pytest.mark.parametrize(
    ("mime", "payload", "reason"),
    [
        ("image/png", b"<html>login</html>", "unexpected_type"),
        ("text/html", PNG, "unexpected_type"),
        ("image/svg+xml", b"<svg><script>alert(1)</script></svg>", "unsafe_svg"),
        ("image/svg+xml", b'<svg onload="go()"/>', "unsafe_svg"),
        ("image/svg+xml", b'<svg><use href="https://example.org/tracking"/></svg>', "unsafe_svg"),
        ("image/svg+xml", b"<!DOCTYPE svg><svg/>", "unsafe_svg"),
        ("image/png", PNG * 20, "too_large"),
    ],
)
def test_reject_unsafe_responses(tmp_path, monkeypatch, mime, payload, reason):
    monkeypatch.setattr(assets, "MAX_BYTES", 128)
    _mock(
        monkeypatch,
        lambda req: httpx.Response(200, content=payload, headers={"Content-Type": mime}),
    )
    item = render.prepare(RAW, tmp_path, "local", [])[0]
    assert item["status"] == "failed" and item["reason"] == reason
    assert not list(tmp_path.iterdir())


def test_refuses_symlink_and_foreign_manifest_path(tmp_path, monkeypatch):
    _offline(monkeypatch)
    (tmp_path / "assets").symlink_to(tmp_path, target_is_directory=True)
    assert render.prepare(RAW, tmp_path, "local", [])[0]["reason"] == "unsafe_directory"
    record = {
        "url": URL,
        "kind": "image",
        "status": "saved",
        "path": "../../private",
        "sha256": "a" * 64,
    }
    html = render.render(RAW, META, [record], "both", {"html"})["index.html"]
    assert "../../private" not in html


def test_untrusted_html_text_and_markdown(monkeypatch):
    _offline(monkeypatch)
    raw = """<p onclick="oops()" style="color:red">正文&lt;script&gt;</p>
    <script>oops()</script><style>p {display:none}</style>
    <iframe src="javascript:alert(1)"></iframe>
    <a href="javascript:alert(2)">点击</a>
    <img src="//picx.zhimg.com/test" onerror="oops()" alt="][x](javascript:payload)">
    <p>[坏链接](javascript:payload)</p>
    <pre><code class="language-js">foo()\n```\n&lt;script&gt;</code></pre>
    <a href="https://example.org/a(b)">安全链接</a>"""
    data = {**META, "title": "</title><script>oops()</script>", "author": "</b><img>"}
    refs = render.prepare(raw, None, "link", [])
    files = render.render(raw, data, refs, "both", {"html", "md"})
    html = BeautifulSoup(files["index.html"], "html.parser")
    assert not html.select("script, img, iframe, [onclick], [style], [onerror]")
    assert html.find("meta", attrs={"http-equiv": "Content-Security-Policy"})
    assert not any(a["href"].startswith("javascript:") for a in html.select("a[href]"))
    md = files["article.md"]
    assert "[坏链接](javascript:" not in md and "[x](javascript:" not in md
    assert "````js\nfoo()\n```\n<script>\n````" in md
    assert "[安全链接](https://example.org/a%28b%29)" in md
    assert "</title><script>" not in md
