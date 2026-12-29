"""Synthetic comment fixtures only. No network or personal data."""

import json
import os

import pytest

from zhivault import discussion
from zhivault.models import Target, VaultError

TARGET = Target("answer", "9900000000000000001", "11")
ROOT_PATH = f"/api/v4/comment_v5/answers/{TARGET.id}/root_comment"
CHILD_PATH = "/api/v4/comment_v5/comment/10/child_comment"


class FakeClient:
    def __init__(self, *pages):
        self.calls = []
        self.pages = iter(pages)

    def get_json(self, path, params):
        self.calls.append((path, params))
        response = next(self.pages)
        if isinstance(response, BaseException):
            raise response
        return response


def page(*records, **paging):
    return {"data": list(records), "paging": {"is_end": True, **paging}}


def row(cid, content="示例", **kwargs):
    return {"id": cid, "content": content, **kwargs}


def select(tmp_path, *records, target=TARGET.url):
    path = tmp_path / "chosen.json"
    path.write_text(json.dumps({"target": target, "comments": records}))
    return discussion.selection(path, Target.parse(TARGET.id))


def saved(tmp_path):
    lines = (tmp_path / "discussion/comments.jsonl").read_text().splitlines()
    return {r["id"]: r for r in map(json.loads, lines)}


@pytest.mark.parametrize("kind", ["answer", "article", "question"])
def test_roots_ignore_nested_previews(kind):
    client = FakeClient(page(row(10, child_comment_count=2, child_comments=[row(11)])))
    result = discussion.fetch(client, Target(kind, "23"), "roots", 1)
    assert result["status"] == "complete"
    assert [r["id"] for r in result["comments"]] == ["10"]
    assert client.calls == [
        (
            f"/api/v4/comment_v5/{kind}s/23/root_comment",
            {"limit": 20, "offset": "", "order_by": "score"},
        )
    ]


def test_pagination_dedup_deep_relations_and_no_preview():
    top = row("10", child_comment_count=2, child_comments=[row(999, "预览")])
    client = FakeClient(
        page(
            top,
            is_end=False,
            next=f"https://www.zhihu.com{ROOT_PATH}?offset=opaque%2B2&order_by=score",
        ),
        page(top, row(20, child_comment_count=0)),
        page(row(11, reply_comment_id=10), is_end=False, next_offset=98),
        page(row(12, reply_comment_id="11", reply_root_comment_id="10")),
    )
    report = discussion.fetch(client, TARGET, "all", 4)
    assert report["status"] == "complete"
    assert report["pages"] == 4
    assert [(p, opts["offset"]) for p, opts in client.calls] == [
        (ROOT_PATH, ""),
        (ROOT_PATH, "opaque+2"),
        (CHILD_PATH, "0"),
        (CHILD_PATH, "98"),
    ]
    assert [r["id"] for r in report["comments"]] == ["10", "20", "11", "12"]
    assert report["comments"][-1]["parent_id"] == "11"
    assert report["comments"][-1]["root_id"] == "10"
    assert "预览" not in json.dumps(report, ensure_ascii=False)


@pytest.mark.parametrize(
    "next_url",
    [
        "",
        "https://example.org/?offset=x",
        "?offset=a&offset=b",
        "?offset=",
        "/api/v4/comment_v5/answers/99/root_comment?offset=x",
        "?offset=x&order_by=time",
    ],
)
def test_bad_next_page_is_not_followed(next_url):
    client = FakeClient(page(row(10), is_end=False, next=next_url))
    report = discussion.fetch(client, TARGET, "roots", 9)
    assert report["status"] == "partial"
    assert report["count"] == 1
    assert len(client.calls) == 1


def test_repeated_offsets_stop_pagination():
    again = page(row(10), is_end=False, next="?offset=same")
    report = discussion.fetch(FakeClient(again, again), TARGET, "roots", 7)
    assert report["status"] == "partial"
    assert report["pages"] == 2
    assert report["count"] == 1


@pytest.mark.parametrize(
    "stop",
    [
        KeyboardInterrupt(),
        VaultError("private_url"),
        OSError("private_url"),
        {},
        {"data": []},
        {"error": {"message": "private_url"}},
    ],
)
def test_interruption_does_not_drop_data_or_expose_error_details(stop):
    client = FakeClient(page(row(10), is_end=False, next_offset=20), stop)
    report = discussion.fetch(client, TARGET, "roots", 2)
    assert report["count"] == 1
    assert report["status"] == "partial" and report["errors"]
    assert "private_url" not in json.dumps(report)


def test_limits_are_global_and_missing_children_are_reported():
    roots = page(row(10, child_comment_count=3))
    limited = discussion.fetch(FakeClient(roots), TARGET, "all", 1)
    assert limited["status"] == "partial" and limited["pages"] == 1
    missing = discussion.fetch(
        FakeClient(roots, page(row(12, reply_comment_id=10))), TARGET, "all", 3
    )
    assert missing["status"] == "partial" and missing["count"] == 2
    with pytest.raises(VaultError):
        discussion.fetch(FakeClient(), TARGET, "all", 0)


def test_exclude_restricted_or_invalid_rows_and_fields():
    records = [
        row(1, "private_data", is_delete=True),
        row(2, "private_data", is_private=True),
        row(3, "private_data", is_folded=True),
        row(4, "private_data", can_view=False),
        row(5, "private_data", is_visible=False),
        row("bad", "private_data"),
        row(6, "private_data", reply_comment_id=6),
        row(7, author={"name": "示例作者", "avatar_url": "private_data"}, token="private_data"),
    ]
    report = discussion.fetch(FakeClient(page(*records)), TARGET, "roots", 1)
    assert report["status"] == "partial" and report["count"] == 1
    assert report["comments"][0]["author"] == "示例作者"
    assert "private_data" not in json.dumps(report)


def test_selection_binding_partial_context_and_safe_render(tmp_path):
    content = (
        '<script>hidden_data</script><a href="javascript:alert(1)">内容</a><br><img alt="示意图">'
    )
    content += "![图](https://example.org/x.png)"
    report = select(
        tmp_path,
        row("9999999999999999999", content, parent_id=9, root_id=8, author='<img src="x">'),
        row(8, selected=False),
        row(9, is_private=True),
    )
    assert report["target"] == TARGET.as_dict()
    assert report["scope"] == "selected" and report["status"] == "partial"
    assert report["comments"][0]["id"] == "9999999999999999999"
    assert report["comments"][0]["content"].startswith("内容\n示意图")
    assert report["count"] == 1
    meta = discussion.save(tmp_path, report)
    assert meta["received"] == meta["count"] == 1
    assert discussion.verify(tmp_path) == []
    assert discussion.stored_target(tmp_path) == TARGET
    html = (tmp_path / "discussion/index.html").read_text()
    assert "回复 9（未收录）" in html and "起始评论未收录" in html
    assert not any(s in html for s in ["javascript:", "<img", "hidden_data", "<script"])
    md = (tmp_path / "discussion/comments.md").read_text()
    assert "![图](" not in md and "<img" not in md


@pytest.mark.parametrize(
    "target", ["article:1", {"kind": [], "id": 1}, None, {**TARGET.as_dict(), "question_id": "99"}]
)
def test_invalid_selection_target(tmp_path, target):
    with pytest.raises(VaultError):
        select(tmp_path, row(2), target=target)


def test_merge_retains_existing_comments_text_history_and_parent_links(tmp_path):
    body = tmp_path / "manifest.json"
    baseline = json.dumps({"target": TARGET.as_dict()})
    body.write_text(baseline)
    assert discussion.stored_target(tmp_path) is None and discussion.verify(tmp_path) == []
    first = select(tmp_path, row(10, "内容"), row(11, "回复", parent_id=10, root_id=10))
    discussion.save(tmp_path, first)
    patch = select(tmp_path, row(11, "更新"), row(12), target=f"answer:{TARGET.id}")
    for _ in range(2):
        meta = discussion.save(tmp_path, patch)
        assert meta["received"] == 2 and meta["count"] == 3
        assert discussion.stored_target(tmp_path) == TARGET
    rows = saved(tmp_path)
    assert rows["10"]["content"] == "内容"
    assert rows["11"]["content"] == "更新"
    assert rows["11"]["root_id"] == rows["11"]["parent_id"] == "10"
    assert [r["content"] for r in rows["11"]["history"]] == ["回复"]
    assert 'href="#c10"' in (tmp_path / "discussion/index.html").read_text()
    assert body.read_text() == baseline
    assert discussion.verify(tmp_path) == []


def test_mismatched_body_and_discussion_refused(tmp_path):
    report = select(tmp_path, row(10))
    discussion.save(tmp_path, report)
    other = Target("answer", TARGET.id, "777").as_dict()
    with pytest.raises(VaultError):
        discussion.save(tmp_path, {**report, "target": other})
    (tmp_path / "manifest.json").write_text(json.dumps({"target": other}))
    assert discussion.verify(tmp_path)
    with pytest.raises(VaultError):
        discussion.save(tmp_path, report)
    assert discussion.stored_target(tmp_path) == TARGET


@pytest.mark.parametrize("name", ["index.html", "comments.md", "comments.jsonl", "manifest.json"])
def test_damage_refuses_merge_and_does_not_modify_body(tmp_path, name):
    report = select(tmp_path, row(10))
    article = tmp_path / "index.html"
    article.write_text("正文")
    discussion.save(tmp_path, report)
    (tmp_path / "discussion" / name).write_text("corrupted")
    assert discussion.verify(tmp_path)
    with pytest.raises(VaultError):
        discussion.save(tmp_path, report)
    assert article.read_text() == "正文"


def test_links_are_not_followed(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "discussion").symlink_to(outside, target_is_directory=True)
    with pytest.raises(VaultError):
        discussion.save(tmp_path, select(tmp_path, row(10)))
    assert discussion.verify(tmp_path)
    assert not list(outside.iterdir())


def test_publish_rolls_back_on_io_failure(tmp_path, monkeypatch):
    discussion.save(tmp_path, select(tmp_path, row(10)))
    replace = os.replace

    def fail_publish(source, dest):
        if source.name == "manifest.json":
            raise OSError("write failure")
        replace(source, dest)

    monkeypatch.setattr(os, "replace", fail_publish)
    with pytest.raises(VaultError):
        discussion.save(tmp_path, select(tmp_path, row(20)))
    assert discussion.verify(tmp_path) == []
    assert list(saved(tmp_path)) == ["10"]


def test_reimport_cli_json_preserves_literal_tag_text_and_time(tmp_path):
    client = FakeClient(page(row(10, "<p>使用 &lt;tag&gt; 和 &amp;amp;。</p>")))
    report = discussion.fetch(client, TARGET, "roots", 1)
    path = tmp_path / "cli.json"
    path.write_text(json.dumps(report))
    selected = discussion.selection(path, TARGET)
    assert selected["captured_at"] == report["captured_at"]
    assert selected["comments"][0]["content"] == "使用 <tag> 和 &amp;。"
    assert selected["comments"] == report["comments"]


def test_queued_older_selection_does_not_replace_newer_version(tmp_path):
    new = {**select(tmp_path, row(1, "新版")), "captured_at": "2026-01-19T09:20:00+08:00"}
    old = {**select(tmp_path, row(1, "原版")), "captured_at": "2026-01-19T01:15:00Z"}
    for item in (new, old, old):
        discussion.save(tmp_path, item)
    record = saved(tmp_path)["1"]
    assert record["content"] == "新版"
    assert record["captured_at"] == "2026-01-19T01:20:00+00:00"
    assert [v["content"] for v in record["history"]] == ["原版"]
    assert discussion.verify(tmp_path) == []


def test_selection_with_invalid_capture_time_or_mixed_targets_is_rejected(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"target": TARGET.url, "comments": [], "captured_at": "tomorrow"}))
    with pytest.raises(VaultError):
        discussion.selection(path, TARGET)
    with pytest.raises(VaultError):
        select(tmp_path, row(10), row(20, target="answer:7"))


def test_plain_text_and_control_characters(tmp_path):
    result = select(tmp_path, {"id": 1, "author": "\x1b[31m作者", "text": "<html>\x07 &amp;"})
    assert result["comments"][0]["content"] == "<html> &amp;"
    assert "\x1b" not in result["comments"][0]["author"]


def test_restricted_access_preserves_http_status_only():
    client = FakeClient(VaultError("知乎 HTTP 403，secret"))
    report = discussion.fetch(client, TARGET, "roots", 2)
    assert report["status"] == "partial"
    assert "HTTP 403" in report["errors"][0]
    assert "secret" not in json.dumps(report)


def test_redact_anonymous_and_private_author_fields():
    report = discussion.fetch(
        FakeClient(
            page(
                row(1, author="private_name", is_anonymous=True),
                row(2, author={"member": {"is_anonymous": True, "name": "private_name"}}),
                row(3, author={"is_private": True, "name": "private_name"}),
                row(4, "private_data", status="HIDDEN"),
            )
        ),
        TARGET,
        "roots",
        1,
    )
    assert report["count"] == 3 and report["status"] == "partial"
    assert "private" not in json.dumps(report)


def test_bad_merge_does_not_touch_previous_version(tmp_path):
    original = select(tmp_path, row(1))
    discussion.save(tmp_path, original)
    path = tmp_path / "discussion/comments.jsonl"
    before = path.read_bytes()
    for patch in [
        {"is_private": True},
        {"id": "2/../1"},
        {"id": "1", "parent_id": "1"},
        {"target": "article:2"},
        {"content": ""},
    ]:
        with pytest.raises(VaultError):
            discussion.save(
                tmp_path, {**original, "comments": [{**original["comments"][0], **patch}]}
            )
        assert path.read_bytes() == before
    assert discussion.verify(tmp_path) == []
