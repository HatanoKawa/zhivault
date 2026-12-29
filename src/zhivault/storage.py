"""A portable per-item store. Only manifest.json publishes a version to readers."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from filelock import FileLock, Timeout

from . import render
from .assets import document, resource_key
from .cdn import comparison_html
from .models import NUMBER, Target, VaultError

FORMATS = {"html": "index.html", "md": "article.md", "txt": "article.txt", "json": "article.json"}
DEFAULT_FORMATS = {"html", "md"}
SHA = re.compile("[0-9a-f]{64}")
ASSET = re.compile(r"assets/[0-9a-f]{64}\.[a-z0-9]+")
SOURCE = ("content.html", "metadata.json", "body.txt")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def encode(data: object) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def child(root: Path, name: str) -> Path:
    """Reject symlinks and paths not owned by this archive, also on copied archives."""
    if not name or "\\" in name or ":" in name or name.startswith("/") or "\0" in name:
        raise VaultError("不安全的归档路径")
    path = root
    for part in name.split("/"):
        if part in {"", ".", ".."}:
            raise VaultError("不安全的归档路径")
        path /= part
        if path.is_symlink():
            raise VaultError(f"归档路径中含符号链接 {name}")
    return path


def write(path: Path, text: str) -> None:
    """Publish a UTF-8 file using a temp file on the same volume."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as out:
            tmp = Path(out.name)
            out.write(text.encode())
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def read_object(path: Path) -> dict:
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        raise VaultError(f"无法读取 {path.name}，请检查文件是否存在且为 UTF-8 JSON") from None
    if not isinstance(result, dict):
        raise VaultError(f"{path.name} 应包含一个 JSON 对象")
    return result


def file_hash(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def directory(root: Path, target: Target) -> Path:
    if target.kind == "article":
        return child(root, f"articles/{target.id}")
    if target.kind == "question":
        return child(root, f"questions/{target.id}/detail")
    if not target.question_id:
        raise VaultError("缺少回答所属的问题 ID")
    return child(root, f"questions/{target.question_id}/answers/{target.id}")


def lock(folder: Path) -> FileLock:
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    return FileLock(str(child(folder, ".zhivault.lock")), timeout=30)


def identity(data: dict) -> Target:
    t = Target(data.get("type"), data.get("id"), data.get("question_id"))
    if t.kind == "answer" and not t.question_id:
        raise VaultError("回答快照缺少所属问题 ID")
    if data.get("url") and Target.parse(data["url"]) != t:
        raise VaultError("快照链接和 ID 不匹配")
    return t


def _source(version: str, filename: str) -> str:
    return f"versions/{version}/{filename}"


def _video_sources(folder: Path, doc: dict, references: list[dict]) -> dict | None:
    """Publish a deterministic per-version handoff, independent of the reading formats."""
    if not references:
        return None
    version = doc["version"]
    path = _source(version, "video-sources.json")
    payload = encode(
        {
            "schema": 1,
            "mode": "references_only",
            "key": doc["key"],
            "origin": doc["target"],
            "version": version,
            "references": references,
        }
    )
    dest = child(folder, path)
    checksum = digest(payload)
    if not dest.is_file() or file_hash(dest) != checksum:
        write(dest, payload)
    summary = {
        "path": path,
        "sha256": checksum,
        "recorded": sum(r["target"] is not None for r in references),
        "unresolved": sum(r["target"] is None for r in references),
        "citations": sum("cited_source" in r for r in references),
    }
    doc["versions"][version]["video_sources"] = summary
    return summary


def _validate(doc: dict) -> None:
    if doc["schema"] != 1:
        raise VaultError("不支持的清单版本")
    t = Target.parse(doc["target"]["url"])
    if doc["target"] != t.as_dict() or t.key != doc["key"]:
        raise VaultError("清单目标与链接不匹配")
    if doc["status"] not in {"complete", "partial"} or doc["stage"] not in {"source", "ready"}:
        raise VaultError("无法识别的存储状态")
    if not isinstance(doc["views"], dict) or not isinstance(doc.get("files", {}), dict):
        raise VaultError("文件清单结构损坏")
    if not isinstance(doc["title"], str) or not isinstance(doc["author"], (str, type(None))):
        raise VaultError("清单标题或作者格式不正确")
    current = doc["version"]
    versions = doc["versions"]
    if current not in versions or doc["body_path"] != _source(current, "body.txt"):
        raise VaultError("当前版本信息不一致")
    for version, entry in versions.items():
        if not SHA.fullmatch(version) or set(entry["source"]) != set(SOURCE):
            raise VaultError("快照文件清单不完整")
        if "comparison_hash" in entry and not SHA.fullmatch(entry["comparison_hash"]):
            raise VaultError("快照比对信息无效")
        if not isinstance(entry["resources"], list):
            raise VaultError("无效的资源列表")
        if "video_sources" in entry:
            video = entry["video_sources"]
            if video["path"] != _source(version, "video-sources.json") or not SHA.fullmatch(
                video["sha256"]
            ):
                raise VaultError("无效的视频来源清单")
        for res in entry["resources"] + entry.get("downloaded", []):
            if not isinstance(res, dict):
                raise VaultError("无效的资源记录")
            if res["status"] == "referenced":
                if res["kind"] != "video" or "video_sources" not in entry or not res["url"]:
                    raise VaultError("视频缺少来源记录")
            elif res["status"] == "inline":
                if res["kind"] != "formula" or not res.get("tex"):
                    raise VaultError("缺少公式源码")
            elif res["status"] not in {"saved", "linked", "omitted", "failed"}:
                raise VaultError("无效的资源状态")
            if res["status"] == "saved":
                path = res["path"]
                if not ASSET.fullmatch(path) or PurePosixPath(path).stem != res["sha256"]:
                    raise VaultError("清单中的资源路径与哈希不匹配")
            elif res.get("path"):
                raise VaultError("非本地资源不应带有本地路径")
    if set(doc["views"]) - set(FORMATS.values()):
        raise VaultError("未知导出文件名")


def load(folder: Path) -> dict:
    doc = read_object(child(folder, "manifest.json"))
    try:
        _validate(doc)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise VaultError("归档清单格式损坏") from None
    return doc


def load_source(folder: Path, doc: dict) -> tuple[str, dict]:
    version = doc["version"]
    texts = {}
    for name, checksum in doc["versions"][version]["source"].items():
        path = child(folder, _source(version, name))
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != checksum:
            raise VaultError(f"快照损坏，请从可信副本恢复 {name}")
        texts[name] = data.decode()
    metadata = json.loads(texts["metadata.json"])
    if identity(metadata).as_dict() != doc["target"]:
        raise VaultError("快照与清单的身份不一致")
    return texts["content.html"], metadata


def _views(
    folder: Path,
    doc: dict,
    raw: str,
    meta: dict,
    formats: set[str],
    math: str,
    resources: list[dict] | None = None,
) -> list[str]:
    if resources is None:
        resources = doc["versions"][doc["version"]]["resources"]
    output = render.render(raw, meta, resources, math, formats)
    if set(output) != {FORMATS[f] for f in formats}:
        raise VaultError("导出器未返回预期的文件")
    for name, text in output.items():
        write(child(folder, name), text)
        doc["views"][name] = digest(text)
    return sorted(output)


def _meta(snapshot: dict, t: Target) -> dict:
    if any(snapshot.get(k) for k in ("is_deleted", "is_locked", "is_preview", "is_truncated")):
        raise VaultError("快照明确标记为删除、锁定或节选")
    if snapshot.get("is_full_content") is False:
        raise VaultError("快照标记为不完整，已保留原有版本")
    meta = {k: snapshot.get(k) for k in ("title", "author", "created", "updated")}
    if not isinstance(meta["title"], str) or not meta["title"].strip():
        meta["title"] = t.key
    if meta["author"] is not None and not isinstance(meta["author"], str):
        raise VaultError("无效的作者字段")
    meta.update(
        type=t.kind,
        id=t.id,
        question_id=t.question_id,
        url=t.url,
        coverage=snapshot.get("coverage", "unknown"),
    )
    if meta["coverage"] not in ("unknown", "full"):
        raise VaultError("仅收到摘要或节选，不作为正文归档")
    return meta


def _version_id(folder: Path, doc: dict, comparison_hash: str) -> str:
    """Reuse the current snapshot first, even if legacy history contains CDN duplicates."""
    versions = doc["versions"]
    current = doc.get("version")
    if current is None or current == comparison_hash:
        return comparison_hash
    for version in (current, *(v for v in versions if v != current)):
        entry = versions[version]
        if "comparison_hash" not in entry:
            # Pre-0.2.1 directories are named after the unmodified source. Never
            # rename one: video references and external indexes use its original ID.
            old_raw, old_meta = load_source(folder, {**doc, "version": version})
            old_meta.pop("fetched_utc", None)
            entry["comparison_hash"] = digest(encode(old_meta) + comparison_html(old_raw))
        if entry["comparison_hash"] == comparison_hash:
            return version
    return comparison_hash


def archive(root: Path, snapshot: dict, *, formats: set[str], assets: str, math: str) -> dict:
    t = identity(snapshot)
    meta = _meta(snapshot, t)
    raw = snapshot.get("content_html")
    if not isinstance(raw, str):
        raise VaultError("没有可用的原始正文")
    plain = render.plain(raw)
    if (
        t.kind != "question"
        and not plain.strip()
        and not re.search("<(?:img|video|audio)\\b", raw, re.IGNORECASE)
    ):
        raise VaultError("没有可保存的正文")
    comparison_hash = digest(encode(meta) + comparison_html(raw))
    meta["fetched_utc"] = snapshot.get("fetched_utc") or now()
    folder = directory(root, t)
    with lock(folder):
        dest = child(folder, "manifest.json")
        if dest.exists():
            doc = load(folder)
            if doc["target"] != t.as_dict():
                raise VaultError("已有归档与输入目标不一致")
        else:
            doc = {"schema": 1, "target": t.as_dict(), "key": t.key, "versions": {}, "views": {}}
        versions = doc["versions"]
        version = _version_id(folder, doc, comparison_hash)
        new = version not in versions
        if new:
            files = {"content.html": raw, "metadata.json": encode(meta), "body.txt": plain}
            for name, text in files.items():
                write(child(folder, _source(version, name)), text)
            versions[version] = {
                "comparison_hash": comparison_hash,
                "source": {name: digest(text) for name, text in files.items()},
                "captured_at": meta["fetched_utc"],
                "resources": [],
            }
        # Make the source recoverable even if the process is interrupted while downloading.
        views = set(formats) | {fmt for fmt, name in FORMATS.items() if name in doc["views"]}
        if doc.get("version") != version:
            if not new:
                raise VaultError("收到已存档的旧版本，保留当前版本")
            doc.update(
                version=version,
                body_path=_source(version, "body.txt"),
                title=meta["title"],
                author=meta["author"],
                coverage=meta["coverage"],
                index_hash=digest(
                    encode({k: meta[k] for k in ("title", "author", "updated")}) + plain
                ),
                status="partial",
                stage="source",
                views={},
                checked_at=now(),
            )
            write(dest, encode(doc))
        else:
            raw, meta = load_source(folder, doc)
        entry = versions[version]
        previous = entry.get("downloaded", entry["resources"])
        child(folder, "assets")
        references = []
        resources = render.prepare(
            raw,
            folder,
            assets,
            previous,
            math=math,
            video_refs=references,
            fresh_html=snapshot["content_html"] if raw != snapshot["content_html"] else None,
        )
        video = _video_sources(folder, doc, references)
        entry["resources"] = resources
        # Separate the requested view policy from the durable URL-to-file mapping.
        entry["downloaded"] = list(
            {resource_key(r): r for r in previous + resources if r["status"] == "saved"}.values()
        )
        # Retain references to earlier downloads even after a later link-only export.
        saved = doc.setdefault("files", {})
        for res in resources:
            if res["status"] == "saved":
                saved[res["path"]] = res["sha256"]
        failed = [r for r in resources if r["status"] == "failed" or r.get("missing")]
        doc.update(
            status="partial" if failed else "complete",
            stage="ready",
            policy={"assets": assets, "math": math},
            checked_at=now(),
        )
        _validate(doc)
        _views(folder, doc, raw, meta, views, math)
        write(dest, encode(doc))
    report = {
        "status": doc["status"],
        "key": t.key,
        "url": t.url,
        "title": meta["title"],
        "coverage": meta["coverage"],
        "directory": folder.relative_to(root).as_posix(),
        "version": version,
        "new_version": new,
        "views": sorted(doc["views"]),
        "generated_formulas": sum(
            r["status"] == "saved" and bool(r.get("generated_by")) for r in resources
        ),
        "resources": {
            s: sum(r["status"] == s for r in resources)
            for s in ("saved", "failed", "linked", "omitted", "referenced", "inline")
        },
        "errors": [
            {
                "kind": r["kind"],
                "reason": r.get("reason") or "missing_representation",
                "missing": r.get("missing", []),
            }
            for r in failed
        ],
    }
    if video:
        report["video_sources"] = video
    if t.kind != "article":
        try:
            refresh_question(root, t.question_id or t.id)
        except (VaultError, OSError, Timeout):
            report["status"] = "partial"
            report["errors"].append("已保存正文，问题目录更新失败，请检查同题清单后重试")
    return report


def export(folder: Path, formats: set[str], math: str | None, local_assets: bool = False) -> dict:
    with lock_existing(folder):
        doc = load(folder)
        raw, meta = load_source(folder, doc)
        entry = doc["versions"][doc["version"]]
        resources = entry["resources"]
        # Recover a missing index from the verified local source, including pre-0.2 archives.
        refs = []
        if "video_sources" in entry:
            document(raw, video_refs=refs)
        else:
            scanned = render.prepare(raw, None, "none", [], video_refs=refs)
            if refs:
                resources = [r for r in resources if r["kind"] != "video"]
                resources.extend(r for r in scanned if r["kind"] == "video")
                entry["resources"] = resources
                if doc["stage"] == "ready":
                    partial = any(r["status"] == "failed" or r.get("missing") for r in resources)
                    doc["status"] = "partial" if partial else "complete"
        video = _video_sources(folder, doc, refs)
        if local_assets:
            cached = {resource_key(r): r for r in entry.get("downloaded", [])}
            resources = [cached.get(resource_key(r), r) for r in resources]
        for r in resources:
            if r["status"] == "saved":
                path = child(folder, r["path"])
                if not path.is_file() or file_hash(path) != r["sha256"]:
                    raise VaultError(f"资源缺失或损坏，请重新归档补齐 {r['path']}")
        files = _views(
            folder,
            doc,
            raw,
            meta,
            formats,
            math or doc.get("policy", {}).get("math", "both"),
            resources,
        )
        write(child(folder, "manifest.json"), encode(doc))
    report = {"status": doc["status"], "key": doc["key"], "exported": files}
    if video:
        report["video_sources"] = video
    return report


def lock_existing(folder: Path) -> FileLock:
    if not folder.is_dir() or not child(folder, "manifest.json").is_file():
        raise VaultError("请指定含 manifest.json 的已归档目录")
    return lock(folder)


def verify(folder: Path) -> dict:
    from . import discussion

    with lock_existing(folder):
        doc = load(folder)
        expected = dict(doc.get("files", {}))
        if any(not ASSET.fullmatch(p) or PurePosixPath(p).stem != h for p, h in expected.items()):
            raise VaultError("资源清单无效")
        for version, item in doc["versions"].items():
            expected.update({_source(version, k): v for k, v in item["source"].items()})
            if video := item.get("video_sources"):
                expected[video["path"]] = video["sha256"]
            for r in item["resources"] + item.get("downloaded", []):
                if r["status"] == "saved":
                    expected[r["path"]] = r["sha256"]
        expected.update(doc["views"])
        errors = []
        for name, checksum in expected.items():
            path = child(folder, name)
            if not path.is_file() or file_hash(path) != checksum:
                errors.append(f"缺失或校验失败 {name}")
        discussion_errors = discussion.verify(folder)
        errors.extend(discussion_errors)
        discussion_status = "absent"
        if discussion_errors:
            discussion_status = "damaged"
        elif (folder / "discussion").exists():
            info = read_object(child(folder, "discussion/manifest.json"))
            discussion_status = info["status"]
    incomplete = doc["status"] == "partial" or discussion_status == "partial"
    return {
        "status": "failed" if errors else "partial" if incomplete else "complete",
        "body_status": doc["status"],
        "discussion_status": discussion_status,
        "key": doc["key"],
        "errors": errors,
        "files_checked": len(expected),
        "versions": len(doc["versions"]),
        "integrity": "failed" if errors else "ok",
    }


def listing(root: Path, qid: str) -> list[dict]:
    q = Target("question", qid)
    base = child(root, f"questions/{q.id}/answers")
    result = []
    if not base.is_dir():
        return result
    for sub in sorted(base.iterdir()):
        if not re.fullmatch(NUMBER, sub.name) or sub.is_symlink():
            continue
        if not child(sub, "manifest.json").is_file():
            continue
        doc = load(sub)
        if doc["target"] != Target("answer", sub.name, q.id).as_dict():
            raise VaultError("回答清单与所在问题目录不匹配")
        link = (
            "index.html"
            if "index.html" in doc["views"]
            else next(iter(doc["views"]), doc["body_path"])
        )
        result.append(
            {
                "id": sub.name,
                "author": doc["author"],
                "title": doc["title"],
                "path": f"answers/{sub.name}/{link}",
                "status": doc["status"],
            }
        )
    return result


def refresh_question(root: Path, qid: str) -> None:
    folder = directory(root, Target("question", qid)).parent
    with lock(folder):
        answers = listing(root, qid)
        title = answers[0]["title"] if answers else qid
        intro = ""
        if child(folder, "detail/manifest.json").is_file():
            info = load(folder / "detail")
            title = info["title"]
            link = (
                "index.html"
                if "index.html" in info["views"]
                else next(iter(info["views"]), info["body_path"])
            )
            intro = f'<p><a href="detail/{link}">问题详情</a></p>'
        write(
            child(folder, "question.json"), encode({"id": qid, "title": title, "answers": answers})
        )
        rows = []
        for a in answers:
            author = html.escape(a["author"] or "未知作者")
            label = " · 部分完成" if a["status"] != "complete" else ""
            rows.append(f'<li><a href="{a["path"]}">{author} · {a["id"]}</a>{label}</li>')
        contents = f"<h1>{html.escape(title)}</h1>{intro}<h2>本地回答 · {len(rows)}</h2><ul>{''.join(rows)}</ul>"
        write(child(folder, "index.html"), render.page(title, contents))
