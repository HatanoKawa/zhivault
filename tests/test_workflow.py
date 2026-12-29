"""End-to-end local contracts, using invented records and no external logins."""

import json
import shutil
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from zhivault import cli, render, storage
from zhivault.models import Target, VaultError


def record(aid="1122334455667788990", raw="<p>初版 &amp; 正文</p>"):
    return {
        "id": aid,
        "type": "answer",
        "question_id": "1234",
        "url": f"https://www.zhihu.com/question/1234/answer/{aid}",
        "title": "问题 <X>",
        "author": "测试员",
        "content_html": raw,
        "coverage": "unknown",
    }


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    def reject(*args, **kwargs):
        pytest.fail("unexpected HTTP request")

    monkeypatch.setattr(httpx.Client, "send", reject)
    monkeypatch.chdir(tmp_path)
    for key in ("ZHIVAULT_ACCESS_SECRET", "ZHIVAULT_Z_C0", "ZHIVAULT_ROOT"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def run(capsys):
    def invoke(*args, code=0):
        actual = cli.main([str(a) for a in args])
        result = capsys.readouterr()
        assert actual == code, result
        return json.loads(result.out)

    return invoke


def save(root, snapshot=None):
    return storage.archive(
        root, snapshot or record(), formats={"html", "md"}, assets="none", math="both"
    )


@pytest.mark.parametrize(
    "target",
    [
        "0",
        "1.23",
        "question:../2",
        "https://www.zhihu.com.evil.example/question/3",
        "https://u@www.zhihu.com/answer/10",
        "//www.zhihu.com/answer/5",
        "answer:１２３",
        "https://zhuanlan.zhihu.com/p/1%2f..",
        "article:1/2",
        "http://[",
    ],
)
def test_reject_invalid_targets(target):
    with pytest.raises(VaultError):
        Target.parse(target)


def test_precise_long_id():
    rec = record()
    parsed = Target.parse(rec["url"] + "?utm_source=example#anchor")
    assert parsed.url == rec["url"] and parsed.id == rec["id"]
    assert Target.parse(rec["id"]).kind == "answer"
    assert Target.parse("article:4").url == "https://zhuanlan.zhihu.com/p/4"


def test_read_and_search_no_writes(monkeypatch, run, tmp_path):
    monkeypatch.setattr(cli.Client, "fetch", lambda *a, **kw: record())
    monkeypatch.setattr(cli.Client, "search", lambda *a, **kw: [{"coverage": "summary"}])
    data = run("read", record()["url"], "--format", "json")
    assert data["text"] == "初版 & 正文" and "content_html" not in data
    assert run("search", "one", "--format", "json") == [{"coverage": "summary"}]
    assert not list(tmp_path.iterdir())


def test_archive_and_copy(run, tmp_path):
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps(record()))
    report = run("archive", "--from-file", snapshot, "--formats", "md", "--report", "json")
    item = tmp_path / "archive" / report["directory"]
    assert (item / "article.md").is_file() and not (item / "index.html").exists()
    copied = tmp_path / "copy"
    shutil.copytree(item, copied)
    run("export", copied, "--formats", "all", "--report", "json")
    assert "初版" in (copied / "index.html").read_text()
    assert "初版" in (copied / "article.txt").read_text()
    assert json.loads((copied / "article.json").read_text())["metadata"]["id"] == record()["id"]
    assert run("verify", copied, "--report", "json")["integrity"] == "ok"
    (copied / "index.html").write_text("damage")
    bad = run("verify", copied, "--report", "json", code=1)
    assert "index.html" in str(bad["errors"])
    run("export", copied, "--formats", "html", "--report", "json")
    assert run("verify", copied, "--report", "json")["integrity"] == "ok"


def test_history_and_idempotence(tmp_path, run):
    first = save(tmp_path)
    folder = tmp_path / first["directory"]
    old = folder / storage.load(folder)["body_path"]
    again = save(tmp_path, {**record(), "fetched_utc": "2024-04-05"})
    assert first["version"] == again["version"] and not again["new_version"]
    later = save(tmp_path, record(raw="<p>第二版</p>"))
    assert later["version"] != first["version"] and "初版" in old.read_text()
    assert "第二版" in (folder / "article.md").read_text()
    assert run("verify", folder, "--report", "json")["versions"] == 2
    for bad in [record(), record(raw=""), {**record(), "coverage": "summary"}]:
        with pytest.raises(VaultError):
            save(tmp_path, bad)
    assert storage.load(folder)["version"] == later["version"]
    old.write_text("changed")
    assert storage.verify(folder)["status"] == "failed"


def test_recovery_local_first_and_summary_is_partial(tmp_path, run, monkeypatch):
    save(tmp_path)
    result = run("recover", record()["id"], "-o", tmp_path)
    assert result["local"]["coverage"] == "unknown" and result["online"] == "not_checked"

    def missing(*args, **kwargs):
        raise VaultError("HTTP 404")

    monkeypatch.setattr(cli.Client, "fetch", missing)
    monkeypatch.setattr(
        cli.Client, "summary", lambda *a, **kw: {"summary": "仅此", "coverage": "summary"}
    )
    lost = run("recover", record()["url"], "--keychain", code=2)
    assert lost["summary"]["coverage"] == "summary"
    assert not (tmp_path / "archive").exists()


def test_multiple_concurrent_answers_and_same_answer(tmp_path, run):
    ids = ["1", "2", "3", "1", "4"]
    with ThreadPoolExecutor(5) as pool:
        reports = list(pool.map(lambda aid: save(tmp_path, record(aid)), ids))
    assert sum(r["new_version"] for r in reports) == 4
    rows = run("list", "question:1234", "-o", tmp_path, "--offline", "--format", "json")
    assert [r["id"] for r in rows] == ["1", "2", "3", "4"]
    base = tmp_path / "questions" / "1234"
    assert all((base / r["path"]).is_file() for r in rows)
    assert "问题 &lt;X&gt;" in (base / "index.html").read_text()
    save(tmp_path, {"type": "question", "id": "1234", "title": "改题名", "content_html": ""})
    nav = (base / "index.html").read_text()
    assert "改题名" in nav and "answers/4/" in nav and "detail/index.html" in nav


def test_partial_media_and_retry(tmp_path, monkeypatch):
    snap = record(raw='<p>有图</p><img src="https://public.example/test.jpg">')
    result = storage.archive(tmp_path, snap, formats={"html"}, assets="local", math="both")
    assert result["status"] == "partial" and result["resources"]["failed"] == 1
    item = tmp_path / result["directory"]
    assert "有图" in (item / "index.html").read_text()
    assert storage.verify(item)["integrity"] == "ok"
    with monkeypatch.context() as patch:
        patch.setattr(
            render, "prepare", lambda *a, **kw: (_ for _ in ()).throw(KeyboardInterrupt())
        )
        with pytest.raises(KeyboardInterrupt):
            save(tmp_path, record("5"))
    interrupted = tmp_path / "questions" / "1234" / "answers" / "5"
    doc = storage.load(interrupted)
    assert doc["stage"] == "source" and "初版" in (interrupted / doc["body_path"]).read_text()
    assert save(tmp_path, record("5"))["status"] == "complete"


def test_comments_independent(run, tmp_path):
    result = save(tmp_path)
    folder = tmp_path / result["directory"]
    original = (folder / "manifest.json").read_bytes()
    selected = tmp_path / "selected.json"
    selected.write_text(
        json.dumps(
            {
                "target": record()["url"],
                "comments": [
                    {
                        "id": "11",
                        "content": "评论",
                        "parent_id": "8",
                        "root_id": "7",
                        "author": "访客",
                    }
                ],
            }
        )
    )
    data = run("update", folder, "--selection", selected, "--report", "json")
    assert data["discussion"]["count"] == 1
    assert original == (folder / "manifest.json").read_bytes()
    assert storage.verify(folder)["status"] == "complete"
    (folder / "discussion" / "comments.jsonl").write_text("oops")
    assert storage.verify(folder)["status"] == "failed"
    run("export", folder, "--formats", "txt", "--report", "json")
    assert "初版" in (folder / "article.txt").read_text()


def test_symlink_and_manifest_guards(tmp_path):
    folder = tmp_path / save(tmp_path)["directory"]
    marker = tmp_path / "marker"
    marker.write_text("private")
    (folder / "article.txt").symlink_to(marker)
    with pytest.raises(VaultError):
        storage.export(folder, {"txt"}, None)
    assert marker.read_text() == "private"
    doc = storage.load(folder)
    doc["views"]["../../marker"] = "evil"
    (folder / "manifest.json").write_text(json.dumps(doc))
    with pytest.raises(VaultError):
        storage.verify(folder)


def test_json_usage_error_does_not_echo_inputs(run):
    res = run("archive", "answer:1", "--cookie", "secret_value", "--report", "json", code=1)
    assert res["status"] == "failed" and "secret_value" not in str(res)


def test_recover_damaged_current_does_not_hide_older_copy(tmp_path, run):
    first = save(tmp_path)
    later = save(tmp_path, record(raw="<p>第二次保存</p>"))
    folder = tmp_path / later["directory"]
    doc = storage.load(folder)
    (folder / doc["body_path"]).unlink()
    status = run("recover", record()["url"], "--offline", "-o", tmp_path, code=2)
    local = status["local"]
    assert first["version"] in local["body_path"]
    assert "初版" in (folder / local["body_path"]).read_text()
    assert storage.load(folder) == doc


def test_export_keeps_previous_local_images(tmp_path, monkeypatch):
    from zhivault import assets

    monkeypatch.setattr(assets, "_fetch", lambda *args: (b"placeholder", "jpg"))
    item = record(raw='<p>本地图</p><img src="https://pic1.zhimg.com/example.jpg">')
    result = storage.archive(tmp_path, item, formats={"html"}, assets="local", math="both")
    folder = tmp_path / result["directory"]
    stored = next((folder / "assets").iterdir())
    assert stored.name in (folder / "index.html").read_text()
    save(tmp_path, item)
    assert stored.name not in (folder / "index.html").read_text()
    storage.export(folder, {"html"}, None, local_assets=True)
    assert stored.name in (folder / "index.html").read_text()
    stored.write_text("changed")
    assert storage.verify(folder)["status"] == "failed"
    with pytest.raises(VaultError):
        storage.export(folder, {"html"}, None, local_assets=True)


def test_verified_files_do_not_imply_all_comments_were_captured(run, tmp_path):
    folder = tmp_path / save(tmp_path)["directory"]
    chosen = tmp_path / "chosen.json"
    chosen.write_text(json.dumps({"target": record()["url"], "comments": [], "status": "partial"}))
    run("update", folder, "--selection", chosen, "--report", "json", code=2)
    data = run("verify", folder, "--report", "json", code=2)
    assert data["discussion_status"] == "partial" and data["integrity"] == "ok"


def test_wrong_question_and_marked_truncated_are_rejected(tmp_path):
    for bad in [{**record(), "is_preview": True}, {**record(), "question_id": "2"}]:
        with pytest.raises(VaultError):
            save(tmp_path, bad)
    assert not list(tmp_path.iterdir())


def test_sourceless_equations_survive_asset_policy_changes(tmp_path):
    raw = '<p><img data-tex="a^2"><img data-tex="b^2"><img data-tex="a^2"></p>'
    snap = record(raw=raw)
    report = storage.archive(
        tmp_path, snap, formats=set(storage.FORMATS), assets="local", math="both"
    )
    assert report["status"] == "complete" and report["generated_formulas"] == 2
    folder = tmp_path / report["directory"]
    baseline = (folder / "index.html").read_text()
    manifest = storage.load(folder)
    storage.export(folder, set(storage.FORMATS), "both", local_assets=True)
    assert manifest["views"] == storage.load(folder)["views"]
    a, b = manifest["versions"][report["version"]]["resources"]
    assert a["path"] != b["path"]
    assert baseline.count(a["path"]) == 2 and baseline.count(b["path"]) == 1
    storage.archive(tmp_path, snap, formats={"html"}, assets="none", math="both")
    assert "assets/" not in (folder / "index.html").read_text()
    storage.export(folder, {"html", "md"}, "both", local_assets=True)
    assert baseline == (folder / "index.html").read_text()
    assert storage.verify(folder)["integrity"] == "ok"
