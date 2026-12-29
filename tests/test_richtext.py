"""Synthetic, offline regression cases for citation and card metadata."""

from bs4 import BeautifulSoup

from zhivault import assets, render, richtext


def test_reference_numbers_are_preserved_and_entries_are_deduplicated():
    ref = (
        '<sup data-draft-type="reference" data-numero="7" data-text="图书甲" data-url="">[7]</sup>'
    )
    raw = f"""<p>甲{ref}乙{ref}丙<sup data-draft-type="reference" data-numero="11"
        data-text="文字乙" data-url="https://example.org/b"></sup></p>"""
    files = render.render(raw, {}, [], "both", {"html", "md", "txt"})
    article = BeautifulSoup(files["index.html"], "html.parser").article
    assert [x.get_text() for x in article.find_all("sup")] == ["[7]", "[7]", "[11]"]
    assert article.h2.get_text() == "参考文献"
    assert article.a["href"] == "https://example.org/b"
    assert files["article.txt"].splitlines() == [
        "甲[7]乙[7]丙[11]",
        "参考文献",
        "[7] 图书甲",
        "[11] 文字乙 https://example.org/b",
    ]
    for output in files.values():
        assert output.count("图书甲") == output.count("文字乙") == 1
    assert "](https://example.org/b)" in files["article.md"]


def test_reference_fields_are_text_and_unsafe_links_are_dropped():
    raw = """<sup data-draft-type="reference" data-text="&lt;img src=x&gt; 书名 &amp; 副标题"
        data-url="javascript:alert(1)">[2]</sup>
        <sup data-draft-type="reference" data-url="https://example.org/3">[3]</sup>
        <sup data-draft-type="reference" data-url="https://example.org/4"
            data-text="书名 https://example.org/4 其他信息">[4]</sup>"""
    files = render.render(raw, {}, [], "both", {"html", "md", "txt"})
    article = BeautifulSoup(files["index.html"], "html.parser").article
    assert not article.find("img")
    assert all("javascript:" not in output for output in files.values())
    assert [p.get_text() for p in article.find_all("p")] == [
        "[2] <img src=x> 书名 & 副标题",
        "[3] https://example.org/3",
        "[4] 书名 https://example.org/4 其他信息",
    ]
    assert files["article.txt"].count("https://example.org/4") == 1


def test_empty_citations_invalid_covers_and_ordinary_superscripts():
    raw = """<p>x<sup>2</sup><sup data-draft-type="reference" data-url="">[5]</sup></p>
        <a data-draft-type="link-card" data-draft-cover="data:text/plain,x">甲</a>
        <a data-draft-type="link-card" data-draft-cover="">乙</a>
        <a href="/post" data-draft-cover="https://pic1.zhimg.com/other.jpg">丙</a>"""
    soup = assets.document(raw)
    assert soup.p.get_text() == "x2[5]"
    assert not soup.find(["h2", "img"])


def test_reference_to_a_document_keeps_the_url_in_plain_text():
    raw = '<sup data-draft-type="reference" data-url="https://example.org/b.pdf">[2]</sup>'
    assert render.plain(raw).endswith("[2] https://example.org/b.pdf")
    assert not assets.prepare(raw, None, "link", [])


def test_card_covers_are_local_and_do_not_replace_existing_images():
    raw = """<a href="/question/1" data-draft-type="link-card"
        data-draft-cover="//pic1.zhimg.com/thumb.jpg">甲</a>
        <a href="/question/2" data-draft-type="link-card"
        data-draft-cover="https://pic1.zhimg.com/ignored.jpg"><img src="/other" alt="图">乙</a>"""
    soup = assets.document(raw)
    assert soup.a.img["data-card-cover"] == "1"
    richtext.expand(soup, assets.safe_url)
    assert [img["src"] for img in soup.find_all("img")] == [
        "https://pic1.zhimg.com/thumb.jpg",
        "/other",
    ]
    assert render.plain(raw) == "甲\n图乙"
    preview = render.render(raw, {}, [], "both", {"html"})
    assert BeautifulSoup(preview["index.html"], "html.parser").article.a.get_text() == "甲"
    digest = "a" * 64
    path = f"assets/{digest}.jpg"
    record = {
        "kind": "image",
        "url": "https://pic1.zhimg.com/thumb.jpg",
        "status": "saved",
        "sha256": digest,
        "path": path,
    }
    files = render.render(raw, {}, [record], "both", {"html", "md"})
    card = BeautifulSoup(files["index.html"], "html.parser").article.a
    assert card.img["src"] == path
    assert "card-cover" in card.img["class"]
    assert card["href"] == "https://www.zhihu.com/question/1"
    assert path in files["article.md"]
