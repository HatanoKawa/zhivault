"""Recognise stable video references without resolving redirects or fetching media."""

import re
from urllib.parse import SplitResult, parse_qs, urlsplit

# urlsplit silently strips some control characters. Check both layers before parsing.
_INVALID = re.compile(
    r'[\s\x00-\x1f\x7f-\x9f\\<>"\u202a-\u202e\u2066-\u2069\ud800-\udfff]'
    r"|%(?![a-fA-F0-9]{2})|%(?:[01][0-9a-fA-F]|7[fF]|5[cC])"
)
_HOST = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
)
_YOUTUBE = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
_BILIBILI = {"www.bilibili.com", "bilibili.com", "m.bilibili.com", "player.bilibili.com"}


def _split(url: str) -> SplitResult | None:
    if not url or len(url) > 8192 or _INVALID.search(url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    # Match the entire authority, excluding credentials, ports and encoded hostnames.
    if (
        parts.scheme not in {"http", "https"}
        or not parts.netloc.isascii()
        or not _HOST.fullmatch(parts.netloc.lower())
    ):
        return None
    return parts


def _one(query: dict[str, list[str]], name: str) -> str:
    values = query.get(name)
    return values[0] if values and len(values) == 1 else ""


def unwrap(url: str) -> str:
    """Accept a direct HTTP(S) URL or one unambiguous link.zhihu.com wrapper."""
    parts = _split(url)
    if not parts:
        return ""
    if parts.hostname != "link.zhihu.com":
        return url
    if parts.path not in ("", "/"):
        return ""
    target = _one(parse_qs(parts.query, keep_blank_values=True), "target")
    inner = _split(target)
    return target if inner and inner.hostname != "link.zhihu.com" else ""


def _seconds(value: str) -> int | None:
    if re.fullmatch(r"[0-9]{1,7}", value):
        return int(value)
    if value and (
        m := re.fullmatch(r"(?:([0-9]{1,3})h)?(?:([0-9]{1,5})m)?(?:([0-9]{1,7})s)?", value)
    ):
        h, mins, sec = (int(x or 0) for x in m.groups())
        total = h * 3600 + mins * 60 + sec
        return total if total <= 9_999_999 else None
    return None


def identify(url: str) -> dict | None:
    """Keep only validated identifiers, part numbers and playback offsets."""
    if not (target := unwrap(url)):
        return None
    parts = urlsplit(target)
    host, path = parts.hostname, parts.path
    query = parse_qs(parts.query, keep_blank_values=True)
    if host in {"www.zhihu.com", "zhihu.com", "m.zhihu.com"}:
        if not (m := re.fullmatch(r"/(z?video)/([1-9][0-9]{0,23})/?", path)):
            return None
        result = {"platform": "zhihu", "id": m[2], "url": f"https://www.zhihu.com/{m[1]}/{m[2]}"}
    elif host in _YOUTUBE or host in {
        "youtu.be",
        "www.youtube-nocookie.com",
        "youtube-nocookie.com",
    }:
        if host == "youtu.be":
            vid = path.removeprefix("/").removesuffix("/")
        elif host in _YOUTUBE and path in ("/watch", "/watch/"):
            vid = _one(query, "v")
        elif m := re.fullmatch(r"/(?:embed|shorts|live)/([^/]+)/?", path):
            vid = m[1]
        else:
            return None
        if not re.fullmatch(r"[a-zA-Z0-9_-]{11}", vid):
            return None
        result = {"platform": "youtube", "id": vid, "url": f"https://www.youtube.com/watch?v={vid}"}
    elif host in _BILIBILI:
        if host == "player.bilibili.com":
            if path != "/player.html":
                return None
            vid = _one(query, "bvid") if "bvid" in query else "av" + _one(query, "aid")
            if "bvid" in query and not vid.startswith("BV"):
                return None
            part = _one(query, "page") or _one(query, "p")
        elif m := re.fullmatch(r"/video/([^/]+)/?", path):
            vid, part = m[1], _one(query, "p")
        else:
            return None
        if not re.fullmatch(r"av[1-9][0-9]{0,19}|BV[a-zA-Z0-9]{10}", vid):
            return None
        result = {"platform": "bilibili", "id": vid, "url": f"https://www.bilibili.com/video/{vid}"}
        if re.fullmatch(r"[1-9][0-9]{0,5}", part):
            result.update(part=int(part), url=result["url"] + "?p=" + part)
    else:
        return None

    offset = _one(query, "t") or _one(query, "start") or _one(parse_qs(parts.fragment), "t")
    if (seconds := _seconds(offset)) is not None:
        separator = "&" if "?" in result["url"] else "?"
        suffix = "s" if result["platform"] == "youtube" else ""
        result.update(start_seconds=seconds, url=result["url"] + f"{separator}t={seconds}{suffix}")
    return result
