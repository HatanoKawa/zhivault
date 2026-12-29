"""Version and cache behaviour under CDN rotation, using only synthetic responses."""

import httpx
import pytest

from zhivault import storage
from zhivault.models import VaultError

URL = "https://pic1.zhimg.com/v2-" + "a" * 32 + "_r.png?size=large"
PNG = b"\x89PNG\r\n\x1a\nsynthetic"


@pytest.fixture(autouse=True)
def requests(monkeypatch):
    calls = []

    def fetch(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=PNG, headers={"Content-Type": "image/png"})

    client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(fetch), **kwargs)
    )
    return calls


def archive(root, raw, policy="local", **metadata):
    snapshot = {
        "type": "answer",
        "id": "22",
        "question_id": "11",
        "title": "示例",
        "content_html": raw,
        **metadata,
    }
    return storage.archive(root, snapshot, formats={"html", "md"}, assets=policy, math="both")


@pytest.mark.parametrize(
    "template",
    [
        '<img src="{}">',
        '<img data-original="{}" src="https://pic1.zhimg.com/small.png">',
        '<img data-actualsrc="{}">',
        '<img data-src="{}">',
        '<img data-lazy-src="{}">',
        '<img src="https://pic1.zhimg.com/main.png" data-thumbnail="{}">',
        '<img srcset="{} 1x, https://pic1.zhimg.com/large.png 2x">',
        '<img srcset="https://pic1.zhimg.com/small.png 1x, {} 2x">',
        '<noscript><img src="{}"></noscript><img src="https://pic1.zhimg.com/main.png">',
    ],
)
def test_rotation_reuses_snapshot_and_cached_picture(tmp_path, requests, template):
    raw = template.format(URL)
    first = archive(tmp_path, raw)
    folder = tmp_path / first["directory"]
    original = folder / "versions" / first["version"] / "content.html"
    (picture,) = (folder / "assets").iterdir()
    path = picture.relative_to(folder).as_posix()
    for host in ("picx", "pica", "pic1"):
        rotated = template.format(URL.replace("pic1", host))
        report = archive(tmp_path, rotated)
        assert not report["new_version"] and report["version"] == first["version"]
        assert report["status"] == "complete"
        assert original.read_text() == raw
        assert path in (folder / "index.html").read_text()
        assert path in (folder / "article.md").read_text()
    assert len(requests) == 1
    verified = storage.verify(folder)
    assert verified["versions"] == 1 and verified["integrity"] == "ok"


def assert_new_revision(root, before, after):
    first = archive(root, before, policy="none")
    second = archive(root, after, policy="none")
    assert second["new_version"] and second["version"] != first["version"]
    assert storage.verify(root / second["directory"])["versions"] == 2


@pytest.mark.parametrize(
    "url",
    [
        URL.replace("_r.", "_720w."),
        URL.replace("large", "small"),
        URL.replace(".com/", ".com.evil.test/"),
        URL.replace("https:", "http:"),
        URL.replace(".com/", ".com:443/"),
    ],
)
def test_rotation_preserves_path_query_and_authority_changes(tmp_path, url):
    changed = url.replace("pic1", "picx")
    assert_new_revision(tmp_path, f'<img src="{URL}">', f'<img src="{changed}">')


@pytest.mark.parametrize(
    "template",
    [
        "<p>{}</p>",
        '<a href="{}">图</a>',
        '<img alt="{}" src="https://example.org/a">',
        '<img src="https://example.org/a?url={}">',
        '<img srcset="https://example.org/a?items=abc,{} 2x">',
    ],
)
def test_host_changes_outside_image_authorities_are_edits(tmp_path, template):
    before = template.format(URL)
    assert_new_revision(tmp_path, before, before.replace("pic1", "picx"))


def test_real_edits_alongside_cdn_rotation_create_new_versions(tmp_path):
    before = f'<p>初版</p><img src="{URL}">'
    after = before.replace("初版", "新版").replace("pic1", "picx")
    assert_new_revision(tmp_path, before, after)


def test_rotated_old_revision_cannot_replace_newer_title(tmp_path):
    raw = f'<img src="{URL}">'
    first = archive(tmp_path, raw)
    current = archive(tmp_path, raw, title="新标题")
    assert current["new_version"] and current["version"] != first["version"]
    folder = tmp_path / current["directory"]
    with pytest.raises(VaultError, match="旧版本"):
        archive(tmp_path, raw.replace("pic1", "pica"))
    assert storage.load(folder)["version"] == current["version"]
    assert storage.verify(folder)["versions"] == 2


def test_corrupt_picture_is_repaired_using_the_new_host(tmp_path, requests):
    raw = f'<img src="{URL}">'
    first = archive(tmp_path, raw)
    folder = tmp_path / first["directory"]
    (picture,) = (folder / "assets").iterdir()
    picture.write_bytes(b"x" * len(PNG))
    repaired = archive(tmp_path, raw.replace("pic1", "picx"))
    assert not repaired["new_version"] and repaired["status"] == "complete"
    assert requests == [URL, URL.replace("pic1", "picx")]
    assert picture.read_bytes() == PNG
    assert storage.verify(folder)["integrity"] == "ok"
    storage.export(folder, {"md"}, None, local_assets=True)
    assert picture.name in (folder / "article.md").read_text()


def test_old_directory_ids_and_current_version_survive_upgrade(tmp_path, monkeypatch):
    raw = f'<p>旧文</p><img src="{URL}">'
    rotated = raw.replace("pic1", "pica")
    # Simulate the raw-HTML identities used before 0.2.1, including prior duplicates.
    with monkeypatch.context() as old:
        old.setattr(storage, "comparison_html", lambda text: text)
        first = archive(tmp_path, raw)
        latest = archive(tmp_path, rotated)
    folder = tmp_path / latest["directory"]
    doc = storage.load(folder)
    assert first["version"] != latest["version"]
    for entry in doc["versions"].values():
        entry.pop("comparison_hash")
    storage.write(folder / "manifest.json", storage.encode(doc))
    snapshots = {p: p.read_bytes() for p in folder.glob("versions/*/*")}
    for source in [raw, rotated, raw.replace("pic1", "picb")]:
        reused = archive(tmp_path, source)
        assert not reused["new_version"] and reused["version"] == latest["version"]
    assert {p: p.read_bytes() for p in folder.glob("versions/*/*")} == snapshots
    assert storage.verify(folder)["versions"] == 2
    newer = archive(tmp_path, "<p>真正的新内容</p>")
    with pytest.raises(VaultError, match="旧版本"):
        archive(tmp_path, raw.replace("pic1", "picx"))
    assert storage.load(folder)["version"] == newer["version"]


def test_original_resource_urls_remain_distinct_while_sharing_bytes(tmp_path, requests):
    second = URL.replace("pic1", "picx")
    raw = f'<img src="{URL}" alt="甲"><img src="{second}" alt="乙">'
    first = archive(tmp_path, raw)
    folder = tmp_path / first["directory"]
    previous = storage.load(folder)["versions"][first["version"]]["resources"]
    assert [r["url"] for r in previous] == [URL, second]
    assert previous[0]["path"] == previous[1]["path"]
    again = archive(tmp_path, raw.replace("picx", "pic1"))
    assert not again["new_version"] and requests == [URL]
    assert storage.load(folder)["versions"][first["version"]]["resources"] == previous
    assert (folder / "article.md").read_text().count(previous[0]["path"]) == 2


def test_normalization_is_limited_to_real_picture_fields():
    from zhivault.cdn import comparison_html

    untouched = (
        f"<p title='src=\"{URL}\"'>{URL}</p>\n"
        f'<a href="{URL}">图</a><!-- <img src="{URL}"> -->\n'
        f"<script>let sample = '<img src=\"{URL}\">';</script>"
    )
    fields = """<PICTURE>\r\n<source srcset='//pic1.zhimg.com/a 1x, //picb.zhimg.com/b 2x'>
    <img hidden alt='src="https://pic1.zhimg.com/"' SRC = https://picx.zhimg.com/c></PICTURE>
    <a data-draft-cover='https://pica.zhimg.com/d'>封面</a>
    <video poster="https://pic3.zhimg.com/e"></video>"""
    expected = fields.replace("pic1.zhimg.com/a", "pic.zhimg.com/a")
    for host in ("picb.", "picx.", "pica.", "pic3."):
        expected = expected.replace(host, "pic.")
    assert comparison_html(untouched + fields) == untouched + expected
