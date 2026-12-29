"""Archive contracts for source-only video references, using synthetic content."""

import json
from urllib.parse import quote

import httpx
import pytest
from bs4 import BeautifulSoup

from zhivault import cli, storage

YT = "https://www.youtube.com/watch?v=Test_a-B123"
BILI = "https://www.bilibili.com/video/av123"
ZH = "https://www.zhihu.com/video/567"
BOX = f"""<a class="video-box" data-lens-id="567" href="{ZH}">
<img src="https://pic1.zhimg.com/poster.png">播放</a>"""


def jump(url):
    return "https://link.zhihu.com/?target=" + quote(url, safe="/")


def record(raw):
    return {"type": "answer", "id": "22", "question_id": "11", "title": "题", "content_html": raw}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("unexpected network client")

    monkeypatch.setattr(httpx, "Client", reject)


def archive(root, raw, policy="local", formats=None):
    report = storage.archive(
        root, record(raw), formats=formats or set(storage.FORMATS), assets=policy, math="both"
    )
    return root / report["directory"], report


def source(folder, report):
    path = folder / report["video_sources"]["path"]
    assert storage.file_hash(path) == report["video_sources"]["sha256"]
    return json.loads(path.read_text())


@pytest.mark.parametrize("policy", ["none", "local", "link"])
def test_references_are_complete_without_media_or_tracking(tmp_path, policy):
    raw = f"""<p data-pid="embedded">{BOX}</p>
    <p data-pid="credit">出处： <a href="{jump(YT + "&t=12s&tracking=example")}">实验</a></p>
    <p data-pid="other"><a href="{jump(BILI + "?p=2")}">教程</a></p>"""
    folder, report = archive(tmp_path, raw, policy)
    assert report["status"] == "complete" and not report["errors"]
    assert report["resources"]["referenced"] == 3
    assert report["video_sources"]["recorded"] == 2
    assert report["video_sources"]["citations"] == 1
    data = source(folder, report)
    assert data["origin"]["id"] == "22" and data["origin"]["question_id"] == "11"
    assert data["version"] == report["version"] and data["mode"] == "references_only"
    embed, link = data["references"]
    assert embed["type"] == "embed" and embed["target"]["url"] == ZH
    assert embed["cited_source"]["start_seconds"] == 12
    assert embed["citation_pid"] == "credit" and embed["paragraph_pid"] == "embedded"
    assert link["type"] == "link" and link["target"]["part"] == 2
    assert link["position"] == 2 and link["paragraph_pid"] == "other"
    assert not (folder / "assets").exists()
    for filename in ("article.md", "article.txt", "article.json"):
        body = (folder / filename).read_text()
        assert all(s in body for s in (ZH, YT + "&t=12s", BILI + "?p=2"))
        assert "tracking" not in body and "未归档" not in body
    view = BeautifulSoup((folder / "index.html").read_text(), "html.parser")
    assert [a["href"] for a in view.article.find_all("a")] == [ZH, YT + "&t=12s", BILI + "?p=2"]
    assert not view.select("video,iframe,source,img,script")
    assert storage.verify(folder)["status"] == "complete"


@pytest.mark.parametrize(
    "after",
    [
        f'<p>推荐观看 <a href="{YT}">甲</a></p>',
        f'<p>出处：<a href="{YT}">甲</a>和<a href="{BILI}">乙</a></p>',
        f'<p>文字</p><p>来源：<a href="{YT}">甲</a></p>',
        f'插入文字<p>出处：<a href="{YT}">甲</a></p>',
    ],
)
def test_no_speculative_pairing_or_deduplication(tmp_path, after):
    folder, report = archive(tmp_path, BOX + after + BOX)
    refs = source(folder, report)["references"]
    assert report["video_sources"]["citations"] == 0
    assert refs[0]["target"] == refs[-1]["target"]
    assert [r["position"] for r in refs] == list(range(1, len(refs) + 1))
    assert len(refs) >= 3


@pytest.mark.parametrize(
    "raw",
    [
        "<video></video>",
        '<iframe src="javascript:alert(1)"></iframe>',
        '<a class="video-box" href="/video/222" data-lens-id="555"></a>',
    ],
)
def test_unidentified_player_is_partial(tmp_path, raw):
    folder, report = archive(tmp_path, raw)
    assert report["status"] == "partial" and report["video_sources"]["unresolved"] == 1
    assert source(folder, report)["references"][0]["target"] is None
    assert report["errors"][0]["reason"] == "missing_video_source"
    assert storage.verify(folder)["integrity"] == "ok"
    assert "javascript:" not in (folder / "index.html").read_text()


def test_external_sources_and_non_video_links(tmp_path):
    raw = f"""<div data-draft-type="video"><iframe src="{YT}"></iframe></div>
        <video><source src="https://media.example/a.mp4"></video>
        <a href="https://example.org/video/123">页面</a>
        <span data-zv-video="embed" href="{YT}">文本</span>"""
    folder, report = archive(tmp_path, raw)
    a, b = source(folder, report)["references"]
    assert a["target"]["platform"] == "youtube"
    assert b["target"] == {"platform": "external", "url": "https://media.example/a.mp4"}
    assert "页面" in (folder / "article.md").read_text()


def test_versioned_index_integrity_and_offline_repair(tmp_path):
    folder, report = archive(tmp_path, BOX, formats={"txt"})
    path = folder / report["video_sources"]["path"]
    original = path.read_bytes()
    path.write_bytes(b"{}")
    assert storage.verify(folder)["status"] == "failed"
    assert storage.export(folder, {"txt"}, None)["status"] == "complete"
    assert path.read_bytes() == original
    _, new = archive(tmp_path, f'<a href="{BILI}">另一版</a>')
    assert new["version"] != report["version"]
    assert new["video_sources"]["path"] != report["video_sources"]["path"]
    assert path.read_bytes() == original
    _, latest = archive(tmp_path, "<p>不含视频</p>")
    assert "video_sources" not in latest
    assert storage.verify(folder)["status"] == "complete"
    path.unlink()
    assert storage.verify(folder)["status"] == "failed"


def test_legacy_video_failure_can_be_upgraded_offline(tmp_path):
    folder, report = archive(tmp_path, BOX)
    (folder / report["video_sources"]["path"]).unlink()
    doc = storage.load(folder)
    entry = doc["versions"][doc["version"]]
    del entry["video_sources"]
    entry["resources"][0].update(status="failed", reason="unsupported_media")
    doc["status"] = "partial"
    storage.write(folder / "manifest.json", storage.encode(doc))
    assert storage.verify(folder)["status"] == "partial"
    upgraded = storage.export(folder, {"html"}, None)
    assert upgraded["video_sources"]["recorded"] == 1
    assert storage.verify(folder)["status"] == "complete"


def test_cli_default_text_formula_and_video(tmp_path, capsys):
    formula = r"甲 \implies 乙\iff 丙\\"
    file = tmp_path / "input.json"
    file.write_text(json.dumps(record(BOX + f'<p><img data-tex="{formula}"></p>')))
    args = [
        "archive",
        "--from-file",
        str(file),
        "-o",
        str(tmp_path),
        "--formats",
        "all",
        "--report",
        "json",
    ]
    assert cli.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["resources"]["inline"] == 1
    folder = tmp_path / report["directory"]
    assert formula in (folder / "article.txt").read_text()
    assert "甲 ⟹ 乙 ⟺ 丙" in (folder / "article.md").read_text()
    html = BeautifulSoup((folder / "index.html").read_text(), "html.parser")
    assert html.select_one(".formula-text")["title"] == formula
    assert cli.main(args) == 0
    again = json.loads(capsys.readouterr().out)
    assert not again["new_version"] and again["video_sources"] == report["video_sources"]
