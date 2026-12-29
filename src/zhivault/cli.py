"""CLI boundary. Diagnostics go to stderr, JSON responses to stdout."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from contextlib import ExitStack
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

from filelock import Timeout

from . import auth, discussion, render, storage
from .client import Client
from .models import Target, VaultError

MATH = ("both", "latex", "svg", "none")
STATUS = {"complete": 0, "partial": 2, "failed": 1}


def formats(value: str) -> set[str]:
    if value == "all":
        return set(storage.FORMATS)
    result = set(value.split(","))
    if not result <= storage.FORMATS.keys():
        raise argparse.ArgumentTypeError("格式应为 html,md,txt,json 的组合或 all")
    return result


def positive(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("数量必须大于 0")
    return number


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Do not echo unrecognised arguments (possibly pasted credentials).
        raise VaultError(f"命令参数无效，请参阅 {self.prog} --help")


def parse() -> argparse.ArgumentParser:
    p = Parser(prog="zhivault", description="读取与离线保存知乎内容")
    p.add_argument("--version", action="version", version="%(prog)s " + version("zhivault"))
    commands = p.add_subparsers(dest="command", required=True)

    def online(parser, official=False):
        parser.add_argument(
            "--auth",
            choices=("auto", "saved", "anonymous", "browser", "env", "prompt"),
            default="auto",
            help="默认优先使用已保存的网页登录态，没有记录时匿名访问",
        )
        parser.add_argument("--proxy", action="store_true", help="网页请求采用环境中的代理设置")
        if official:
            parser.add_argument(
                "--keychain", action="store_true", help="使用 macOS 钥匙串中已有的知乎开放平台密钥"
            )

    def root(parser):
        parser.add_argument(
            "-o",
            "--output",
            type=Path,
            default=Path(os.environ.get("ZHIVAULT_ROOT") or "archive"),
            help="归档根目录，默认 ZHIVAULT_ROOT 或 ./archive",
        )

    def report(parser):
        parser.add_argument("--report", choices=("text", "json"), default="text")

    def comment_opts(parser, default):
        parser.add_argument(
            "--comments", choices=("none", "roots", "all", "selected"), default=default
        )
        parser.add_argument("--selection", type=Path, help="导入本地选择记录（JSON）")
        parser.add_argument(
            "--max-pages", type=positive, default=50, help="根评论与回复共用的分页预算"
        )

    def views(parser):
        parser.add_argument(
            "--formats",
            type=formats,
            default=storage.DEFAULT_FORMATS,
            help="html,md,txt,json 可组合，或 all",
        )
        parser.add_argument("--math", choices=MATH)

    account = commands.add_parser("auth", help="管理本机钥匙串中的知乎网页登录态")
    actions = account.add_subparsers(dest="action", required=True)
    refresh = actions.add_parser("refresh", help="导入或更新当前网页登录态")
    refresh.add_argument(
        "--source",
        choices=("browser", "prompt", "env"),
        default="browser",
        help="默认从 Chrome 导入，也可以隐藏输入或读取环境变量",
    )
    status = actions.add_parser("status", help="查看保存状态和已知过期时间，不联网")
    clear = actions.add_parser("clear", help="仅删除 ZhiVault 保存的网页登录态")
    for action in (refresh, status, clear):
        action.add_argument("--format", choices=("text", "json"), default="text")

    read = commands.add_parser("read", help="即时读取，不创建文件")
    read.add_argument("target", type=Target.parse)
    read.add_argument("--format", choices=("text", "txt", "md", "json", "html"), default="text")
    read.add_argument("--limit", type=positive, default=10, help="问题回答列表长度")
    read.add_argument("--offset", type=int, default=0)
    online(read, official=True)

    search = commands.add_parser("search", help="知乎在线关键词搜索")
    search.add_argument("query")
    search.add_argument("--type", choices=("all", "answer", "article", "question"), default="all")
    search.add_argument("--limit", type=positive, default=10)
    search.add_argument("--format", choices=("json", "text"), default="text")
    online(search, official=True)

    comments = commands.add_parser("comments", help="读取可见评论与回复")
    comments.add_argument("target", type=Target.parse)
    comments.add_argument("--scope", choices=("roots", "all"), default="roots")
    comments.add_argument("--max-pages", type=positive, default=50)
    comments.add_argument("--format", choices=("json", "text"), default="json")
    online(comments)

    archive = commands.add_parser("archive", help="保存原文、历史版本、阅读文件和可获取的资源")
    source = archive.add_mutually_exclusive_group(required=True)
    source.add_argument("target", type=Target.parse, nargs="?")
    source.add_argument("--from-file", type=Path, help="导入已保存的可信原始 JSON 快照")
    root(archive)
    online(archive)
    views(archive)
    comment_opts(archive, "none")
    archive.add_argument("--assets", choices=("local", "link", "none"), default="local")
    report(archive)

    update = commands.add_parser("update", help="仅增补讨论，不重新获取正文")
    update.add_argument("folder", type=Path)
    online(update)
    comment_opts(update, "none")
    report(update)

    export = commands.add_parser("export", help="在原目录离线增补或重建阅读格式")
    export.add_argument("folder", type=Path)
    export.add_argument(
        "--local-assets",
        action="store_true",
        help="优先使用此前已下载的资源，即使最近选择了外链或省略",
    )
    views(export)
    report(export)

    verify = commands.add_parser("verify", help="离线检查快照、阅读文件、资源和讨论")
    verify.add_argument("folder", type=Path)
    report(verify)

    listing = commands.add_parser("list", help="按问题列出本地归档")
    listing.add_argument("target", type=Target.parse)
    listing.add_argument("--offline", action="store_true", help="始终离线")
    listing.add_argument("--format", choices=("text", "json"), default="text")
    root(listing)

    recover = commands.add_parser("recover", help="只读排查本地版本、原站状态和摘要线索")
    recover.add_argument("target", type=Target.parse)
    root(recover)
    online(recover, official=True)
    recover.add_argument("--pages", type=positive, default=1, help="最多查询的官方回答列表页数")
    recover.add_argument("--offline", action="store_true", help="仅查看本地归档")
    recover.add_argument("--format", choices=("text", "json"), default="json")
    return p


def _client(args):
    return Client(auth=args.auth, proxy=args.proxy, keychain=getattr(args, "keychain", False))


def _read(args):
    if args.offset < 0:
        raise VaultError("offset 不得为负数")
    with _client(args) as client:
        record = client.fetch(args.target, limit=args.limit, offset=args.offset)
    raw = record.pop("content_html", None) or ""
    record["text"] = render.plain(raw)
    summary_only = record.get("coverage") == "summary"
    code = 2 if summary_only or record.get("warnings") else 0
    if args.format == "json":
        return record, code
    for warning in record.get("warnings", []):
        print(warning, file=sys.stderr)
    if summary_only:
        if args.format not in ("txt", "text"):
            raise VaultError("只取得问题下的回答摘要，请改用 --format json 查看列表")
        return "仅有回答摘要，暂无问题正文\n" + _items(record["answers"]), code
    if args.format in ("md", "html"):
        refs = render.prepare(raw, None, "link", [])
        content = render.render(raw, record, refs, "both", {args.format})[
            storage.FORMATS[args.format]
        ]
    else:
        content = record["text"]
        if args.target.kind == "question":
            content = f"{record['title']}\n{content}\n{_items(record.get('answers', []))}"
    return content, code


def _items(items):
    return "\n\n".join(
        f"{r.get('title') or r.get('id')}  {r.get('author') or ''}  {r.get('url') or r.get('path')}\n"
        f"{r.get('summary') or ''}".rstrip()
        for r in items
    )


def _recover(args):
    t = args.target
    root = args.output.expanduser()
    if t.kind == "answer" and not t.question_id:
        candidates = [
            f
            for f in root.glob(f"questions/*/answers/{t.id}/manifest.json")
            if f.parents[2].name.isdigit()
        ]
        if len(candidates) == 1:
            t = Target(t.kind, t.id, candidates[0].parents[2].name)
    result = {
        "target": t.as_dict(),
        "local": None,
        "online": "not_checked",
        "summary": None,
        "errors": [],
        "status": "partial",
    }
    if t.kind != "answer" or t.question_id:
        folder = storage.directory(root, t)
        if storage.child(folder, "manifest.json").is_file():
            try:
                doc = storage.load(folder)
                if doc["target"] != t.as_dict():
                    raise VaultError("本地清单与目标不一致")
                usable = []
                versions = sorted(
                    doc["versions"],
                    key=lambda v: (v == doc["version"], str(doc["versions"][v]["captured_at"])),
                    reverse=True,
                )
                for v in versions:
                    try:
                        _, meta = storage.load_source(folder, {**doc, "version": v})
                    except (VaultError, OSError, ValueError, TypeError):
                        result["errors"].append(f"无法核验本地版本 {v}")
                        continue
                    usable.append(
                        {
                            "version": v,
                            "coverage": meta.get("coverage", "unknown"),
                            "body_path": f"versions/{v}/body.txt",
                        }
                    )
                if usable:
                    result["local"] = {
                        "folder": str(folder),
                        "versions": usable,
                        "coverage": usable[0]["coverage"],
                        "body_path": usable[0]["body_path"],
                    }
                    if not result["errors"]:
                        result["status"] = "complete"
            except (VaultError, OSError):
                result["errors"].append("本地快照无法核验")
    if args.offline or result["local"]:
        return result
    with _client(args) as c:
        try:
            record = c.fetch(t, include_answers=False)
            if isinstance(record.get("content_html"), str) and record.get("coverage") != "summary":
                result.update(status="complete", online="readable", next_step="archive")
                return result
            result["online"] = "summary_only"
        except VaultError as exc:
            result["online"] = "unavailable"
            result["errors"].append(str(exc))
        if t.kind == "answer" and t.question_id:
            if args.keychain or os.getenv("ZHIVAULT_ACCESS_SECRET"):
                try:
                    result["summary"] = c.summary(t, pages=args.pages)
                except VaultError as exc:
                    result["errors"].append(str(exc))
            else:
                result["errors"].append("未选择开放平台授权，跳过摘要查询")
    result["next_step"] = "可查阅 docs/zhihu-recovery-guide.md，并单独核对评论"
    return result


def _writing(args):
    saving = args.command == "archive"
    if args.selection:
        if args.comments not in {"none", "selected"}:
            raise VaultError("--selection 不能与在线评论范围一起使用")
        args.comments = "selected"
    elif args.comments == "selected":
        raise VaultError("请提供 --selection")
    if not saving and args.comments == "none":
        raise VaultError("请指定 --selection 或 --comments roots/all")
    with ExitStack() as stack:
        client = None
        if saving:
            if args.from_file:
                snapshot = storage.read_object(args.from_file)
            else:
                client = stack.enter_context(_client(args))
                snapshot = client.fetch(args.target, include_answers=False)
            target = storage.identity(snapshot)
            folder = storage.directory(args.output.expanduser(), target)
        else:
            folder = args.folder.expanduser()
            target = Target.parse(storage.load(folder)["target"]["url"])

        # Reject a mismatched selection before creating any files.
        report = discussion.selection(args.selection, target) if args.selection else None
        if saving:
            result = storage.archive(
                args.output.expanduser(),
                snapshot,
                formats=args.formats,
                math=args.math or "both",
                assets=args.assets,
            )
        else:
            result = {
                "status": "complete",
                "key": target.key,
                "directory": str(folder),
                "errors": [],
            }
        if args.comments == "none":
            return result
        try:
            if report is None:
                if client is None:
                    client = stack.enter_context(_client(args))
                report = discussion.fetch(client, target, args.comments, args.max_pages)
            with storage.lock_existing(folder):
                saved = discussion.save(folder, report)
            result["discussion"] = {
                k: saved[k] for k in ("scope", "status", "count", "received", "errors")
            }
            if saved["status"] != "complete":
                result["status"] = "partial"
        except (VaultError, OSError, Timeout) as exc:
            if not saving:
                raise
            result["status"] = "partial"
            result["errors"].append(str(exc) if isinstance(exc, VaultError) else "讨论区写入失败")
        return result


def _auth_text(result: dict) -> str:
    if "removed" in result:
        return "已清除 ZhiVault 本地登录态。" if result["removed"] else "没有需要清除的本地登录态。"
    if result["session"] == "missing":
        return "尚未保存网页登录态。" + result["hint"]

    def local_date(value: str) -> str:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M %Z")

    lines = [f"本地登录态保存于 {local_date(result['saved_at'])}"]
    if result["session"] == "expired":
        lines.append("登录态已过期。" + result["hint"])
    elif result["expires_at"]:
        lines.append(f"浏览器标注的过期时间为 {local_date(result['expires_at'])}")
    else:
        lines.append("未提供过期时间。")
    return "\n".join(lines)


def _execute(args):
    if args.command == "read":
        return _read(args)
    if args.command == "search":
        with _client(args) as c:
            items = c.search(args.query, args.type, args.limit)
        return (items if args.format == "json" else _items(items)), 0
    if args.command == "list":
        if args.target.kind != "question":
            raise VaultError("list 需要问题链接或 question:ID")
        items = storage.listing(args.output.expanduser(), args.target.id)
        return (items if args.format == "json" else _items(items)), 0
    if args.command == "comments":
        with _client(args) as c:
            report = discussion.fetch(c, args.target, args.scope, args.max_pages)
        if args.format == "text":
            text = "\n\n".join(
                f"[{r['id']}] {r['author']}\n{r['content']}" for r in report["comments"]
            )
            for error in report["errors"]:
                print(error, file=sys.stderr)
            return text, STATUS[report["status"]]
        return report, STATUS[report["status"]]
    if args.command == "auth":
        result = auth.manage(args.action, getattr(args, "source", "browser"))
        return (result if args.format == "json" else _auth_text(result)), 0
    if args.command == "recover":
        result = _recover(args)
    elif args.command == "verify":
        result = storage.verify(args.folder.expanduser())
    elif args.command == "export":
        result = storage.export(
            args.folder.expanduser(), args.formats, args.math, args.local_assets
        )
    else:
        result = _writing(args)
    code = STATUS[result["status"]]
    if "json" not in (getattr(args, "format", None), getattr(args, "report", None)):
        fields = [
            f"{k}  {json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v}"
            for k, v in result.items()
            if v not in (None, [])
        ]
        return "\n".join(fields), code
    return result, code


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = parse().parse_args(argv)
        result, code = _execute(args)
        if isinstance(result, str):
            print(re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", result))
        else:
            print(json.dumps(result, ensure_ascii=False))
        return code
    except (
        VaultError,
        Timeout,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
        KeyboardInterrupt,
    ) as exc:
        if isinstance(exc, BrokenPipeError):
            return 1
        if isinstance(exc, VaultError):
            message = str(exc)
        elif isinstance(exc, Timeout):
            message = "归档目录正在被其他任务写入，请稍后重试"
        elif isinstance(exc, OSError):
            message = f"无法读写文件或连接服务 ({type(exc).__name__})"
        elif isinstance(exc, KeyboardInterrupt):
            message = "任务已中止"
        else:
            message = "响应或归档文件的格式无效"
        if any(
            value in ("--format=json", "--report=json")
            or (i and value == "json" and argv[i - 1] in ("--report", "--format"))
            for i, value in enumerate(argv)
        ) or (
            argv
            and argv[0] in {"recover", "comments"}
            and not any(a.startswith("--format") for a in argv)
        ):
            print(json.dumps({"status": "failed", "errors": [message]}, ensure_ascii=False))
        print(message, file=sys.stderr)
        return 1
