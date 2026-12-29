"""Synchronous, read-only Zhihu client. Only detail endpoints can supply a body."""

from __future__ import annotations

import os
import re
import time
from datetime import UTC, datetime
from typing import Self
from urllib.parse import parse_qs, urlsplit

import httpx
from bs4 import BeautifulSoup

from .auth import access_secret, web_headers
from .models import Target, VaultError

_WEB = "https://www.zhihu.com"
_COLUMN = "https://zhuanlan.zhihu.com"
_OPEN = "https://developer.zhihu.com/api/v1/content/"
_WEB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Origin": _WEB,
    "Referer": _WEB,
}
_ANSWER_FIELDS = (
    "data[*].content,voteup_count,comment_count,is_collapsed,author,collapsed,excerpt,thanks_count"
)
_OPEN_HINT = "需要摘要时，可使用 --auth anonymous 和 --keychain 或 ZHIVAULT_ACCESS_SECRET"


class _HTTPStatusError(VaultError):
    def __init__(self, status: int, hint: str):
        self.status = status
        super().__init__(f"知乎 HTTP {status}，{hint}")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _text(value) -> str:
    if not isinstance(value, str):
        return ""
    if "<" in value or "&" in value:
        return BeautifulSoup(value, "html.parser").get_text().strip()
    return value.strip()


def _author(item: dict) -> str | None:
    author = item.get("author")
    return (_text(author.get("name")) or None) if isinstance(author, dict) else None


def _detail(target: Target, item: dict) -> dict:
    if str(item.get("id")) != target.id or item.get("type", target.kind) != target.kind:
        raise VaultError("正文接口的内容 ID 或类型与请求不符")
    if any(item.get(k) for k in ("is_deleted", "is_locked", "is_preview", "is_truncated")):
        raise VaultError("内容已标记为不可访问、预览或截断")
    if item.get("is_full_content") is False:
        raise VaultError("接口明确标记未提供完整正文")
    if target.kind == "answer":
        question = item.get("question")
        if not isinstance(question, dict) or not question.get("id"):
            raise VaultError("回答缺少所属问题 ID")
        qid = str(question["id"])
        if target.question_id and qid != target.question_id:
            raise VaultError("回答所属问题 ID 与链接不符")
        target = Target("answer", target.id, qid)
        title = _text(question.get("title"))
    else:
        title = _text(item.get("title"))
    if target.kind == "question":
        body = "" if item.get("detail") is None else item["detail"]
        if not title or not isinstance(body, str):
            raise VaultError("问题缺少标题或描述格式异常")
    else:
        body = item.get("content")
        if not isinstance(body, str) or not body.strip():
            raise VaultError("缺少 content 正文，不能用摘要代替")
        soup = BeautifulSoup(body, "html.parser")
        for tag in soup.find_all(["script", "style", "template", "noscript"]):
            tag.decompose()
        if not soup.get_text(strip=True) and not soup.select_one(
            "img[src], img[data-original], img[data-actualsrc], video, audio, math, svg, "
            "[data-tex], [data-draft-type=video], .video-box, iframe[src]"
        ):
            raise VaultError("未找到可保存的正文或媒体")
    return {
        "type": target.kind,
        "id": target.id,
        "question_id": target.question_id,
        "url": target.url,
        "title": title,
        "author": _author(item),
        "created": item.get("created_time", item.get("created")),
        "updated": item.get("updated_time", item.get("updated")),
        "fetched_utc": _now(),
        "content_html": body,
        "coverage": "full" if item.get("is_full_content") is True else "unknown",
    }


def _candidate(target: Target, title: str | None, author: str | None, summary: str) -> dict:
    return {
        "type": target.kind,
        "id": target.id,
        "question_id": target.question_id,
        "url": target.url,
        "title": title,
        "author": author,
        "summary": summary,
        "coverage": "summary",
    }


def _question_list(target: Target, source: str) -> dict:
    return {
        "type": "question",
        "id": target.id,
        "question_id": None,
        "url": target.url,
        "title": None,
        "author": None,
        "content_html": None,
        "coverage": "summary",
        "created": None,
        "updated": None,
        "fetched_utc": _now(),
        "source": source,
    }


def _web_candidate(item: dict, question: dict | None = None) -> dict:
    obj = item.get("object", item)
    if not isinstance(obj, dict):
        raise VaultError("列表缺少内容对象")
    kind = obj.get("type")
    qid = None
    title = _text(obj.get("title"))
    if kind == "answer":
        parent = obj.get("question") or {}
        if not isinstance(parent, dict):
            raise VaultError("回答的所属问题格式异常")
        qid = str(parent.get("id") or (question or {}).get("id") or "")
        title = _text(parent.get("title")) or (question or {}).get("title") or title
    target = Target(kind, str(obj.get("id")), qid)
    if question and (kind != "answer" or qid != question["id"]):
        raise VaultError("问题列表包含不属于该问题的回答")
    excerpt = _text(obj.get("excerpt") or obj.get("excerpt_new") or item.get("excerpt"))
    return _candidate(target, title, _author(obj), excerpt)


def _official_candidate(item: dict) -> dict | None:
    # ContentToken is opaque and may differ from the answer ID in the URL.
    try:
        target = Target.parse(item.get("Url"))
    except VaultError:
        return None
    kind = item.get("ContentType")
    if not isinstance(kind, str) or kind.lower() != target.kind:
        return None
    summary = item.get("Summary")
    if not isinstance(summary, str):
        summary = _text(item.get("ContentText"))
    return _candidate(
        target, _text(item.get("Title")) or None, _text(item.get("AuthorName")) or None, summary
    )


def _items(data: dict, key: str) -> list[dict]:
    rows = data.get(key)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise VaultError("接口没有返回有效的列表")
    return rows


def _paging(data: dict, offset: int, limit: int, *, official: bool) -> dict:
    page = data.get("Paging" if official else "paging")
    if not isinstance(page, dict):
        raise VaultError("回答列表缺少分页信息")
    end = page.get("IsEnd" if official else "is_end")
    if type(end) is not bool:
        raise VaultError("回答列表缺少分页结束标记")
    cursor = None
    if not end:
        cursor = page.get("NextOffset" if official else "next_offset")
        if not official and cursor is None:
            # Extract the integer only. Never request an upstream-provided next URL.
            try:
                query = parse_qs(urlsplit(page.get("next", "")).query, max_num_fields=40)
                cursor = int(query["offset"][0])
            except (KeyError, ValueError, TypeError, AttributeError):
                cursor = None
        if type(cursor) is not int or cursor <= offset:
            raise VaultError("回答列表缺少有效的下一页偏移量，已停止翻页")
    total = page.get("Totals" if official else "totals")
    return {
        "offset": offset,
        "limit": limit,
        "is_end": end,
        "next_offset": cursor,
        "totals": total if type(total) is int else None,
    }


class Client:
    """Never forward website cookies to the open platform, or vice versa."""

    def __init__(self, auth: str = "anonymous", proxy: bool = False, *, keychain: bool = False):
        if auth not in ("auto", "saved", "anonymous", "env", "browser", "prompt"):
            raise VaultError("未知登录方式")
        self._auth = auth
        self._keychain = keychain
        self._web_headers: dict | None = None
        try:
            self._http = httpx.Client(trust_env=proxy, follow_redirects=False, timeout=25.0)
        except (ValueError, ImportError, OSError, httpx.InvalidURL):
            raise VaultError("网络客户端初始化失败，请检查代理和证书设置") from None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._web_headers = None
        self._http.close()

    @property
    def _official(self) -> bool:
        return self._auth in {"auto", "anonymous"} and (
            self._keychain or bool(os.getenv("ZHIVAULT_ACCESS_SECRET"))
        )

    def _request(self, url: str, params: dict, headers: dict) -> dict:
        try:
            response = self._http.get(url, params=params, headers=headers)
        except httpx.TimeoutException:
            raise VaultError("知乎请求超时") from None
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError, OSError):
            raise VaultError("知乎网络请求失败，请检查网络或代理") from None
        finally:
            self._http.cookies.clear()
        status = response.status_code
        if status != 200:
            hint = {
                401: "登录或授权失效",
                403: "访问受限，请检查登录状态和权限",
                404: "未找到内容，无法确认原因",
                429: "已限流，请稍后再试",
            }.get(status, "未跟随重定向" if response.is_redirect else "请求失败")
            if (
                status in (401, 403)
                and self._auth in {"auto", "saved"}
                and headers is self._web_headers
            ):
                if "Cookie" in headers:
                    hint += "。若登录态已失效，重新登录 Chrome 中的知乎后运行 zhivault auth refresh"
                else:
                    hint += "。如需登录，请运行 zhivault auth refresh"
            if url == _WEB + "/api/v4/search_v3" or url.startswith(_WEB + "/api/v4/questions/"):
                hint += "。" + _OPEN_HINT
            raise _HTTPStatusError(status, hint)
        if (
            response.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            raise VaultError("知乎返回非 JSON 内容，可能需要在浏览器中验证登录")
        try:
            result = response.json()
        except (ValueError, RecursionError):
            raise VaultError("无法解析知乎返回的 JSON") from None
        if not isinstance(result, dict) or result.get("error"):
            raise VaultError("知乎没有返回可用的内容对象")
        return result

    def _web(self, url: str, params: dict) -> dict:
        if self._web_headers is None:
            self._web_headers = {**_WEB_HEADERS, **web_headers(self._auth)}
        return self._request(url, params, self._web_headers)

    def get_json(self, path: str, params: dict) -> dict:
        if not re.fullmatch(r"/api/v4/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*", path):
            raise VaultError("需要知乎站内 API 相对路径")
        return self._web(_WEB + path, params)

    def _open_api(self, name: str, params: dict, secret: str) -> dict:
        headers = {
            "Authorization": "Bearer " + secret,
            "X-Request-Timestamp": str(int(time.time())),
            "Content-Type": "application/json",
        }
        data = self._request(_OPEN + name, params, headers)
        code = data.get("Code", data.get("code"))
        if code != 0:
            hint = {
                20001: "授权失败",
                30001: "已限流或额度不足",
                30002: "额度已耗尽",
                30003: "访问受限",
            }.get(code if isinstance(code, int) else None, "请求失败")
            raise VaultError("知乎开放平台" + hint)
        body = data.get("Data", data.get("data"))
        if not isinstance(body, dict):
            raise VaultError("知乎开放平台缺少 Data 对象")
        return body

    def _answers(self, qid: str, offset: int, limit: int, secret: str) -> tuple[list, dict]:
        params = {"QuestionUrl": Target("question", qid).url, "Offset": offset, "Limit": limit}
        page = self._open_api("question_answers", params, secret)
        rows = []
        for item in _items(page, "Items"):
            row = _official_candidate(item)
            if row and row["type"] == "answer" and row["question_id"] == qid:
                rows.append(row)
        return rows, _paging(page, offset, limit, official=True)

    def fetch(
        self, target: Target, *, limit: int = 10, offset: int = 0, include_answers: bool = True
    ) -> dict:
        if target.kind == "answer":
            page = self.get_json(f"/api/v4/answers/{target.id}", {"include": _ANSWER_FIELDS})
            return _detail(target, page)
        if target.kind == "article":
            return _detail(target, self._web(f"{_COLUMN}/api/articles/{target.id}", {}))
        if type(limit) is not int or not 1 <= limit <= 50 or type(offset) is not int or offset < 0:
            raise VaultError("问题每页数量应为 1–50，偏移量不能为负数")
        if include_answers and self._official:
            rows, paging = self._answers(target.id, offset, limit, access_secret(self._keychain))
            return {**_question_list(target, "question_answers"), "answers": rows, "paging": paging}
        path = f"/api/v4/questions/{target.id}"
        try:
            meta = self.get_json(path, {"include": "detail,author,answer_count"})
        except _HTTPStatusError as exc:
            # The website handles detail and list permissions independently.
            if not include_answers or exc.status not in (403, 404):
                raise
            record = _question_list(target, "web_answers")
            record["warnings"] = [f"问题详情不可用（HTTP {exc.status}），仅列出可见回答摘要"]
        else:
            record = _detail(target, meta)
        if not include_answers:
            return record
        try:
            page = self.get_json(
                path + "/answers",
                {
                    "include": "data[*].excerpt,author,question",
                    "sort_by": "default",
                    "limit": limit,
                    "offset": offset,
                },
            )
        except VaultError as exc:
            if record["coverage"] == "summary":
                raise
            return {
                **record,
                "answers": [],
                "paging": None,
                "warnings": [f"回答列表不可用（{exc}）"],
            }
        record["answers"] = [_web_candidate(item, record) for item in _items(page, "data")]
        record["paging"] = _paging(page, offset, limit, official=False)
        return record

    def search(self, query: str, kind: str, limit: int) -> list[dict]:
        if not query.strip() or kind not in ("all", "answer", "article", "question"):
            raise VaultError("请输入有效的搜索词和类型")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise VaultError("搜索数量应为 1–50")
        results = {}
        if self._official:
            data = self._open_api(
                "zhihu_search",
                {
                    "Query": query.strip(),
                    "Count": min(limit, 10) if kind == "all" else 10,
                },
                access_secret(self._keychain),
            )
            candidates = [_official_candidate(item) for item in _items(data, "Items")]
        else:
            data = self.get_json(
                "/api/v4/search_v3",
                {
                    "q": query.strip(),
                    "t": "question" if kind == "question" else "general",
                    "limit": max(limit, 10),
                    "offset": 0,
                    "correction": 1,
                    "gk_version": "gz-gaokao",
                },
            )
            candidates = []
            for item in _items(data, "data"):
                try:
                    candidates.append(_web_candidate(item))
                except VaultError:
                    continue  # Other search objects include ads, accounts and topics.
        for row in candidates:
            if row and kind in ("all", row["type"]):
                results.setdefault((row["type"], row["id"]), row)
                if len(results) >= limit:
                    break
        return list(results.values())

    def summary(self, target: Target, pages: int = 1) -> dict | None:
        if target.kind != "answer" or not target.question_id:
            return None
        if type(pages) is not int or pages < 1:
            raise VaultError("页数必须为正整数")
        secret = access_secret(self._keychain)
        offset = 0
        for _ in range(pages):
            rows, paging = self._answers(target.question_id, offset, 50, secret)
            for row in rows:
                if row["id"] == target.id and row["summary"].strip():
                    return {
                        **row,
                        "fetched_utc": _now(),
                        "source": "question_answers",
                        "offset": offset,
                    }
            if paging["is_end"]:
                break
            offset = paging["next_offset"]
        return None
