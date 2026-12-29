"""Identify video references from the saved DOM. Never contact the media host."""

from __future__ import annotations

import re
from collections.abc import Callable
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag

from .video_urls import identify, unwrap

_PLATFORMS = {"zhihu": "知乎视频", "youtube": "YouTube", "bilibili": "哔哩哔哩"}
_FILE = re.compile(r"\.(?:mp4|webm|mov|m4v|m3u8)$", re.IGNORECASE)
_CITATION = re.compile(r"^(?:(?:视频|原视频)\s*)?(?:出处|来源)\s*[：:]")
_LENS = re.compile("[1-9][0-9]{0,23}")


def _embedded(tag: Tag) -> bool:
    return (
        tag.name in {"video", "iframe"}
        or "video-box" in tag.get("class", [])
        or tag.get("data-draft-type") == "video"
    )


def _target(tag: Tag, embedded: bool, safe: Callable) -> dict | None:
    source = tag.find(["source", "video", "iframe"], src=True) if embedded else None
    url = safe(tag.get("href") or tag.get("src")) or safe(source and source["src"])
    target = identify(url)
    if embedded:
        lens = tag.get("data-lens-id") or tag.get("data-video-id")
        if not lens and (player := tag.find(attrs={"data-lens-id": True})):
            lens = player["data-lens-id"]
        if lens and _LENS.fullmatch(lens):
            if target and target["platform"] == "zhihu":
                return target if target["id"] == lens else None
            return identify("https://www.zhihu.com/video/" + lens)
    if target:
        return target
    # Keep ordinary external players and direct media files as references only.
    # Do not misclassify a malformed platform URL or an arbitrary link as a video.
    direct = safe(unwrap(url))
    parsed = urlsplit(direct)
    if not direct or not (embedded or _FILE.search(parsed.path)):
        return None
    host = parsed.hostname or ""
    if host == "youtu.be" or ".".join(host.split(".")[-2:]) in {
        "youtube.com",
        "youtube-nocookie.com",
        "bilibili.com",
        "zhihu.com",
    }:
        return None
    return {"platform": "external", "url": direct}


def _citation(tag: Tag) -> Tag | None:
    # Only the very next block with an explicit attribution can define a relationship.
    if (
        tag.parent
        and tag.parent.name == "p"
        and all(
            node is tag or (not isinstance(node, Tag) and not str(node).strip())
            for node in tag.parent.children
        )
    ):
        tag = tag.parent
    sibling = tag.next_sibling
    while sibling is not None and not isinstance(sibling, Tag) and not str(sibling).strip():
        sibling = sibling.next_sibling
    if not isinstance(sibling, Tag) or sibling.name not in {"p", "figcaption"}:
        return None
    if not _CITATION.match(sibling.get_text(strip=True)):
        return None
    links = sibling.select("a[href]")
    return links[0] if len(links) == 1 and not _embedded(links[0]) else None


def _label(tag: Tag, target: dict | None, embedded: bool) -> str:
    label = tag.get("data-name") or tag.get("title")
    if not embedded:
        label = tag.get_text(" ", strip=True) or label
    if not label or re.match(r"^https?://", label):
        label = _PLATFORMS.get((target or {}).get("platform"), "视频")
    return " ".join(label.split())[:256]


def extract(soup: BeautifulSoup, safe: Callable[[str | None], str]) -> list[dict]:
    """Replace recognized media with inert markers and return one record per occurrence."""
    records = []
    citations = {}
    for tag in soup.select("[data-zv-video]"):
        del tag["data-zv-video"]
    for tag in soup.select("a, video, iframe, .video-box, [data-draft-type=video]"):
        if not tag.parent:
            continue
        embedded = _embedded(tag)
        target = _target(tag, embedded, safe)
        if not embedded and not target:
            continue
        label = _label(tag, target, embedded)
        role = "embed" if embedded else "link"
        parent = tag.find_parent(attrs={"data-pid": True})
        pid = tag.get("data-pid") or (parent and parent["data-pid"])
        if id(tag) in citations:
            ref = citations[id(tag)]
            ref.update(cited_source=target, citation_label=label)
            if pid:
                ref["citation_pid"] = pid
            role = "citation"
        else:
            ref = {"position": len(records) + 1, "type": role, "target": target}
            if pid:
                ref["paragraph_pid"] = pid
            ref["label"] = label
            if not target:
                ref["error"] = "missing_video_source"
            records.append(ref)
            if embedded and (citation := _citation(tag)):
                citations[id(citation)] = ref
        marker = soup.new_tag("span", attrs={"data-zv-video": role, "data-name": label})
        if target:
            marker["href"] = target["url"]
            if "start_seconds" in target:
                marker["data-name"] += f" · {target['start_seconds']} 秒"
        tag.replace_with(marker)
        tag.decompose()
    return records
