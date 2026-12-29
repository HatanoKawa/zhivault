"""Collect and store independent, offline comment snapshots. No credentials in reports."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import tempfile
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from .models import NUMBER, Target, VaultError

_FILES = ("comments.jsonl", "comments.md", "index.html")
_KINDS = {"answer": "answers", "article": "articles", "question": "questions"}
_REDACT = (
    "is_delete",
    "is_deleted",
    "deleted",
    "hidden",
    "is_hidden",
    "private",
    "is_private",
    "folded",
    "is_folded",
    "is_collapsed",
    "need_login",
    "is_blocked",
)
_SCOPES = ("roots", "all", "selected")


def _now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def _capture_time(value):
    if value is None:
        return _now()
    try:
        stamp = datetime.fromisoformat(value)
        if not stamp.tzinfo:
            raise ValueError
        return stamp.astimezone(UTC).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError) as exc:
        raise VaultError("captured_at 需为含时区的 ISO 8601 时间") from exc


def _id(value, optional=False):
    if optional and value in (None, "", 0, "0"):
        return None
    if not isinstance(value, (int, str)) or not re.fullmatch(NUMBER, str(value)):
        raise VaultError("评论或目标 ID 无效")
    return str(value)


def _target(value) -> Target:
    if isinstance(value, str):
        return Target.parse(value)
    if isinstance(value, Target):
        return value
    if not isinstance(value, dict) or not isinstance(value.get("kind"), str):
        raise VaultError("缺少可靠的讨论目标")
    kind = value["kind"]
    item = Target(kind, _id(value.get("id")), _id(value.get("question_id"), True))
    if value.get("url"):
        return _match(item, Target.parse(value["url"]))
    return item


def _match(a: Target, b: Target) -> Target:
    if (a.kind, a.id) != (b.kind, b.id) or (
        a.question_id and b.question_id and a.question_id != b.question_id
    ):
        raise VaultError("讨论目标与正文不一致")
    return a if a.question_id else b


def _visible(raw):
    return not (
        any(raw.get(k) in (True, 1, "1", "true", "True") for k in _REDACT)
        or any(
            raw.get(k) in (False, 0, "0", "false", "False")
            for k in ("is_visible", "visible", "can_view", "is_public")
        )
        or str(raw.get("status", "")).lower()
        in ("deleted", "hidden", "private", "folded", "blocked")
    )


def _clean(text):
    # Strip terminal control sequences' introducers before plain-text CLI output.
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]", "", text)


def _text(content, *, rich):
    if not isinstance(content, str) or not content.strip():
        raise VaultError("评论正文不可用")
    if rich and "<" in content:
        dom = BeautifulSoup(content, "html.parser")
        for tag in dom.find_all(["script", "style", "template", "noscript"]):
            tag.decompose()
        for tag in dom.find_all(["br", "p", "div", "li"]):
            tag.insert_after("\n")
        for tag in dom.find_all("img"):
            tag.replace_with(tag.get("data-tex") or tag.get("alt") or "[图片]")
        content = dom.get_text()
    elif rich:
        content = html.unescape(content)
    content = _clean(content).strip()
    if not content:
        raise VaultError("评论正文为空")
    return content


def _comment(raw, *, root=None, top=False, rich=True):
    if not isinstance(raw, dict) or not _visible(raw):
        raise VaultError("评论不可见")
    cid = _id(raw.get("id"))
    parent = _id(raw.get("parent_id", raw.get("reply_comment_id")), True)
    thread = _id(raw.get("root_id", raw.get("reply_root_comment_id")), True)
    if root and thread and root != thread:
        raise VaultError("回复属于另一讨论串")
    thread = thread or root or (cid if not parent else None)
    if parent == cid or (thread == cid and (parent or root)) or (top and (parent or thread != cid)):
        raise VaultError("评论关系异常")
    author = raw.get("author")
    if isinstance(author, dict):
        member = author.get("member") or author
        author = member.get("name") if _visible(author) and _visible(member) else ""
        if member.get("is_anonymous"):
            author = "匿名用户"
    if raw.get("is_anonymous") or raw.get("anonymous"):
        author = "匿名用户"
    created = raw.get("created_at", raw.get("created_time"))
    if isinstance(created, str):
        created = _clean(created)
    elif type(created) is not int:
        created = None
    likes = raw.get("like_count", raw.get("vote_count"))
    return {
        "id": cid,
        "root_id": thread,
        "parent_id": parent,
        "content": _text(raw.get("content", raw.get("text")), rich=rich and "content" in raw),
        "author": _clean(author) if isinstance(author, str) else "",
        "created_at": created,
        "like_count": likes if type(likes) is int and likes >= 0 else None,
    }


def _insert(rows, errors, raw, **kwargs):
    try:
        row = _comment(raw, **kwargs)
    except (VaultError, TypeError, ValueError, AttributeError, RecursionError):
        errors.add("跳过不可见、格式异常或归属不明的评论")
        return None
    cid = row["id"]
    if cid in rows and any(rows[cid][k] != row[k] for k in ("root_id", "parent_id", "content")):
        errors.add(f"评论 {cid} 的重复记录不一致，保留首次内容")
        return None
    rows[cid] = row
    return cid


def _report(target, scope, rows, errors, pages=0, *, captured_at=None):
    return {
        "target": target.as_dict(),
        "scope": scope,
        "captured_at": _capture_time(captured_at),
        "content_format": "text",
        "status": "partial" if errors else "complete",
        "errors": sorted(errors),
        "count": len(rows),
        "pages": pages,
        "comments": list(rows.values()),
    }


def selection(path: Path, target: Target) -> dict:
    """Import only explicitly supplied rows, never fetch missing relatives."""
    target = _target(target)
    try:
        if not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
            raise VaultError("选择清单必须是 16 MiB 以内的 JSON 文件")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError) as exc:
        raise VaultError("无法读取评论选择清单") from exc
    if not isinstance(data, dict) or not isinstance(data.get("comments"), list):
        raise VaultError("评论选择清单需提供 target 和 comments 数组")
    target = _match(target, _target(data.get("target")))
    content_format = data.get("content_format", "html")
    if content_format not in ("html", "text"):
        raise VaultError("选择清单中 content_format 需为 html 或 text")
    rows, errors = {}, set()
    if data.get("status") == "partial":
        errors.add("导入的选择文件已标记为部分完成")
    for raw in data["comments"]:
        if isinstance(raw, dict):
            if raw.get("selected", True) is not True:
                continue
            if "target" in raw:
                target = _match(target, _target(raw["target"]))
        _insert(rows, errors, raw, rich=content_format == "html")
    return _report(target, "selected", rows, errors, captured_at=data.get("captured_at"))


def _next_offset(paging, path, order):
    """Treat opaque offsets as data. Never visit a server-provided URL."""
    try:
        if paging.get("next"):
            url = urlsplit(paging["next"])
            if (
                url.scheme not in ("", "https")
                or url.netloc not in ("", "www.zhihu.com")
                or url.path not in ("", path)
                or url.fragment
            ):
                return None
            query = parse_qs(url.query, keep_blank_values=True, max_num_fields=32)
            if order and query.get("order_by", [order]) != [order]:
                return None
            offsets = query.get("offset", [])
            return offsets[0] if len(offsets) == 1 and offsets[0] else None
        offset = paging.get("next_offset")
        return str(offset) if type(offset) in (int, str) and str(offset) else None
    except (ValueError, TypeError, AttributeError):
        return None


def fetch(client, target: Target, scope: str, max_pages: int) -> dict:
    """Fetch roots first. Root and child pagination share one request budget."""
    if scope not in ("roots", "all") or type(max_pages) is not int or max_pages < 1:
        raise VaultError("讨论范围需为 roots 或 all，页数上限需为正整数")
    target = _target(target)
    rows, errors, threads = {}, set(), {}
    pages = 0

    def collect(path, root=None):
        nonlocal pages
        offset, order = ("0", None) if root else ("", "score")
        visited = set()
        while True:
            if pages >= max_pages:
                errors.add("已达评论总页数上限")
                return False
            if offset in visited:
                errors.add("评论分页游标重复")
                return False
            visited.add(offset)
            params = {"limit": 20, "offset": offset}
            if order:
                params["order_by"] = order
            pages += 1
            try:
                reply = client.get_json(path, params=params)
            except (VaultError, OSError, RuntimeError) as exc:
                # Transport errors may include headers, opaque offsets or private URLs.
                match = re.match(r"知乎 HTTP ([0-9]{3})，", str(exc))
                code = f" HTTP {match[1]}" if match else ""
                context = f"讨论串 {root}" if root else "一级评论"
                errors.add(f"{context}请求失败{code}，已停止采集")
                return False
            if (
                not isinstance(reply, dict)
                or reply.get("error")
                or not _visible(reply)
                or not isinstance(reply.get("data"), list)
            ):
                errors.add("评论页格式异常或当前不可访问")
                return False
            for raw in reply["data"]:
                cid = _insert(rows, errors, raw, root=root, top=not root)
                if cid and root and not rows[cid]["parent_id"]:
                    errors.add("部分回复缺少直接父评论标识")
                if cid and not root and scope == "all":
                    count = raw.get("child_comment_count")
                    if type(count) is not int or count < 0:
                        count = None
                    # Embedded replies are previews, never a completeness signal.
                    if count != 0 or raw.get("child_comments"):
                        threads[cid] = count
            paging = reply.get("paging")
            if not isinstance(paging, dict) or type(paging.get("is_end")) is not bool:
                errors.add("评论页缺少结束标志")
                return False
            if paging["is_end"]:
                return True
            offset = _next_offset(paging, path, order)
            if offset is None:
                errors.add("评论分页缺少可信的下一页游标")
                return False

    path = f"/api/v4/comment_v5/{_KINDS[target.kind]}/{target.id}/root_comment"
    try:
        if collect(path):
            for cid, expected in threads.items():
                before = len(rows)
                if not collect(f"/api/v4/comment_v5/comment/{cid}/child_comment", cid):
                    break
                if expected and len(rows) - before < expected:
                    errors.add(f"讨论串 {cid} 返回的可见回复少于标注数量")
    except KeyboardInterrupt:
        errors.add("用户中断了评论收集")
    return _report(target, scope, rows, errors, pages)


def _load_target(directory: Path) -> Target | None:
    """Use the body identity when present, without fetching the body again."""
    path = directory / "manifest.json"
    if path.is_symlink():
        raise VaultError("拒绝读取链接形式的正文清单")
    if not path.exists():
        return None
    if not path.is_file():
        raise VaultError("正文清单无效")
    try:
        return _target(json.loads(path.read_text(encoding="utf-8"))["target"])
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise VaultError("无法核对正文目标") from exc


def _hash(data: bytes):
    return hashlib.sha256(data).hexdigest()


def _checked_file(path):
    if path.is_symlink() or not path.is_file():
        raise VaultError(f"讨论文件缺失或不安全：{path.name}")
    return path.read_bytes()


def _check_row(row):
    if not isinstance(row, dict) or not _visible(row):
        raise VaultError("讨论记录无效或不可见")
    cid = _id(row.get("id"))
    root, parent = _id(row.get("root_id"), True), _id(row.get("parent_id"), True)
    if cid == parent or (root == cid and parent):
        raise VaultError("讨论关系无效")
    if not isinstance(row.get("content"), str) or not row["content"].strip():
        raise VaultError("讨论正文为空")
    if not isinstance(row.get("author", ""), str):
        raise VaultError("讨论作者无效")
    return {
        "id": cid,
        "root_id": root,
        "parent_id": parent,
        "author": row.get("author", ""),
        "content": row["content"],
        "created_at": row.get("created_at")
        if isinstance(row.get("created_at"), (int, str))
        else None,
        "like_count": row.get("like_count") if type(row.get("like_count")) is int else None,
    }


def _checked_revision(row):
    checked = _check_row(row)
    if (
        any(checked[k] != row.get(k) for k in checked)
        or row.get("scope") not in _SCOPES
        or not row.get("captured_at")
        or _capture_time(row["captured_at"]) != row["captured_at"]
    ):
        raise VaultError("讨论记录字段或 ID 不规范")
    return checked["id"]


def _read(directory):
    folder = directory / "discussion"
    if directory.is_symlink() or folder.is_symlink():
        raise VaultError("拒绝链接形式的讨论目录")
    if not folder.exists():
        return None, {}
    if not folder.is_dir():
        raise VaultError("讨论目录无效")
    try:
        meta = json.loads(_checked_file(folder / "manifest.json"))
        if (
            meta["version"] != 1
            or set(meta["files"]) != set(_FILES)
            or meta["scope"] not in _SCOPES
            or meta["status"] not in ("complete", "partial")
            or type(meta["count"]) is not int
            or type(meta["received"]) is not int
            or not 0 <= meta["received"] <= meta["count"]
            or not isinstance(meta["errors"], list)
            or not all(isinstance(message, str) for message in meta["errors"])
        ):
            raise VaultError("讨论清单结构异常")
        target = _target(meta["target"])
        if meta["target"] != target.as_dict():
            raise VaultError("讨论清单中的目标信息不完整")
        rows = {}
        for name in _FILES:
            data = _checked_file(folder / name)
            if _hash(data) != meta["files"][name]:
                raise VaultError(f"讨论文件校验失败：{name}")
            if name != "comments.jsonl":
                continue
            for line in data.splitlines():
                row = json.loads(line)
                cid = _checked_revision(row)
                if cid in rows or not isinstance(row.get("history"), list):
                    raise VaultError("讨论 ID 重复或历史记录异常")
                for old in row["history"]:
                    if _checked_revision(old) != cid:
                        raise VaultError("讨论历史记录 ID 不符")
                rows[cid] = row
        if len(rows) != meta["count"]:
            raise VaultError("讨论清单记录数不符")
        return target, rows
    except (OSError, ValueError, AttributeError, KeyError, TypeError, RecursionError) as exc:
        raise VaultError("讨论数据损坏或无法读取") from exc


def stored_target(directory: Path) -> Target | None:
    return _read(directory)[0]


def verify(directory: Path) -> list[str]:
    """An absent discussion is valid. Do not depend on body rendering or network."""
    try:
        stored = stored_target(directory)
        if stored and (body := _load_target(directory)):
            _match(stored, body)
    except VaultError as exc:
        return [str(exc)]
    except OSError:
        return ["无法访问讨论目录"]
    return []


def _md(text):
    # Each line is a quoted line. Escaping Markdown punctuation also disables embedded media.
    return re.sub(r"([\\`*_{}\[\]()#+.!|~>-])", r"\\\1", html.escape(str(text), quote=False))


def _render(target, rows, status, scope):
    group = defaultdict(list)
    for row in rows.values():
        group[row["root_id"]].append(row)
    title = f"知乎讨论 · {target.kind} {target.id}"
    summary = f"累计 {len(rows)} 条 · 最近一次 {scope} / {status}"
    md = [f"# {title}", "", summary, ""]
    page = [
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">",
        f"<title>{title}</title>",
        (
            "<style>body{font:16px/1.7 system-ui;max-width:46em;margin:2em auto;padding:0 1em;"
            "overflow-wrap:anywhere;color-scheme:light dark}article{padding:1em 0;border-bottom:1px solid #8886}"
            "p{white-space:pre-wrap}article:target{background:#8981}small{opacity:.8}</style>"
        ),
        f"<body><h1>{title}</h1><p>{summary}</p>",
    ]
    for root, members in group.items():
        heading = f"讨论串 {root}" if root else "起始评论未知"
        if root and root not in rows:
            heading += "（起始评论未收录）"
        md.extend([f"## {heading}", ""])
        page.append(f"<h2>{heading}</h2>")
        for row in sorted(members, key=lambda item: item["id"] != root):
            cid, parent = row["id"], row["parent_id"]
            name = row["author"] or "未记录作者"
            name = " ".join(name.splitlines())
            label = f"{name} · {cid}"
            if parent:
                relation = f"回复 {parent}" + ("" if parent in rows else "（未收录）")
            else:
                relation = "一级评论" if root == cid else "直接回复对象未知"
            md.extend([f"### {_md(label)}", "", relation, ""])
            md.extend("> " + _md(line) for line in row["content"].splitlines())
            md.append("")
            if parent in rows:
                relation = f'<a href="#c{parent}">{relation}</a>'
            page.append(
                f'<article id="c{cid}"><strong>{html.escape(label)}</strong> '
                f"<small>{relation}</small><p>{html.escape(row['content'])}</p></article>"
            )
    page.append("</body></html>")
    return {"comments.md": "\n".join(md).encode(), "index.html": "\n".join(page).encode()}


def _publish(folder: Path, files: dict[str, bytes]):
    """Publish staged files under the caller's lock. Replace the manifest last."""
    folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
        stage = Path(temp)
        for name, data in files.items():
            with (stage / name).open("xb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        if not folder.exists():
            os.replace(stage, folder)
            return
        done = []
        try:
            for name in files:
                dest = folder / name
                if dest.exists():
                    shutil.copyfile(dest, stage / (name + ".old"))
                os.replace(stage / name, dest)
                done.append(name)
        except BaseException:
            for name in reversed(done):
                old = stage / (name + ".old")
                if old.exists():
                    os.replace(old, folder / name)
                else:
                    (folder / name).unlink(missing_ok=True)
            raise


def save(directory: Path, report: dict) -> dict:
    """Merge by string ID, retaining previous text and never removing unobserved rows."""
    if not isinstance(report, dict):
        raise VaultError("无效的讨论报告")
    target = _target(report.get("target"))
    scope, status = report.get("scope"), report.get("status")
    errors, comments = report.get("errors"), report.get("comments")
    if (
        scope not in _SCOPES
        or status not in ("complete", "partial")
        or not isinstance(comments, list)
        or not isinstance(errors, list)
        or not all(isinstance(message, str) for message in errors)
    ):
        raise VaultError("无效的讨论报告")
    previous, rows = _read(directory)
    for known in (previous, _load_target(directory)):
        if known:
            target = _match(known, target)
    now = _now()
    captured = _capture_time(report.get("captured_at"))
    seen = set()
    for item in comments:
        row = _check_row(item)
        if "target" in item:
            target = _match(target, _target(item["target"]))
        cid = row["id"]
        if cid in seen:
            raise VaultError("讨论报告包含重复 ID")
        seen.add(cid)
        row.update(captured_at=captured, scope=scope)
        old = rows.get(cid)
        history = []
        if old:
            history = old["history"]
            if row["root_id"] == cid and old["root_id"] != cid:
                # A short text-only selection should not detach a known child.
                row["root_id"] = old["root_id"]
            for field in ("root_id", "parent_id", "created_at", "like_count", "author"):
                if row[field] is None or row[field] == "":
                    row[field] = old.get(field)
            _check_row(row)
            changed = any(
                old.get(k) != row[k] for k in ("content", "author", "root_id", "parent_id")
            )
            if captured < old["captured_at"]:
                # An extension can deliver a queued selection after a newer web fetch.
                if changed and row not in history:
                    history.append(row)
                continue
            if changed:
                history.append({k: v for k, v in old.items() if k != "history"})
        rows[cid] = {**row, "history": history}
    status = "partial" if errors else status
    files = _render(target, rows, status, scope)
    files["comments.jsonl"] = "".join(
        json.dumps(row, ensure_ascii=False) + "\n" for row in rows.values()
    ).encode()
    meta = {
        "version": 1,
        "target": target.as_dict(),
        "scope": scope,
        "status": status,
        "count": len(rows),
        "received": len(comments),
        "captured_at": captured,
        "errors": errors,
        "updated_at": now,
        "files": {name: _hash(data) for name, data in files.items()},
    }
    files["manifest.json"] = (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode()
    try:
        _publish(directory / "discussion", files)
    except OSError as exc:
        raise VaultError("无法保存独立讨论文件") from exc
    return meta
