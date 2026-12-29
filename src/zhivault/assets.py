"""Identify Zhihu embeds and archive safe, bounded image responses without login data."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit
from xml.etree import ElementTree as ET

import httpx
from bs4 import BeautifulSoup, Comment, Tag

from . import formulas, richtext, videos
from .cdn import PICTURE_HOSTS, picture_key

MAX_BYTES = 24 * 1024 * 1024
MAX_EMBEDS = 256
MAX_TOTAL_BYTES = 256 * 1024 * 1024
_SUFFIXES = {"jpg", "png", "gif", "webp", "avif", "svg"}
_ATTACHMENT = re.compile(
    r"\.(?:pdf|docx?|pptx?|xlsx?|zip|7z|rar|tar|gz|epub|csv|txt|apk)$", re.IGNORECASE
)
_INVALID = re.compile(r'[\s\x00-\x1f\x7f-\x9f\\<>"\u202a-\u202e\u2066-\u2069]')


def safe_url(value: str | None) -> str:
    """Keep ordinary hyperlinks clickable. Download permissions are narrower."""
    url = (value or "").strip()
    if not url or len(url) > 8192 or _INVALID.search(url):
        return ""
    try:
        if url.startswith("/"):
            url = urljoin("https://www.zhihu.com/", url)
        parts = urlsplit(url)
        if (
            parts.scheme not in ("https", "http")
            or not parts.hostname
            or parts.username is not None
        ):
            return ""
        if parts.port is not None and parts.port not in {80, 443}:
            return ""
        parts.netloc.encode("ascii")
    except (ValueError, UnicodeError):
        return ""
    return url


def _permitted(url: str, kind: str) -> bool:
    if not safe_url(url):
        return False
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.port is not None:
        return False
    if parsed.netloc.lower() in PICTURE_HOSTS:
        return True
    return (
        kind == "formula"
        and parsed.netloc.lower() == "www.zhihu.com"
        and parsed.path == "/equation"
        and bool(parse_qs(parsed.query).get("tex"))
    )


def document(raw: str, *, video_refs: list[dict] | None = None) -> BeautifulSoup:
    soup = BeautifulSoup(raw, "html.parser")
    for node in soup.find_all(string=lambda text: isinstance(text, Comment)):
        node.extract()
    for tag in soup.find_all(
        ["script", "style", "template", "noscript", "svg", "head", "title", "base"]
    ):
        if not tag.parent:
            continue
        if tag.name == "script" and tag.get("type", "").startswith("math/tex"):
            tag.replace_with(soup.new_tag("img", attrs={"data-tex": tag.get_text()}))
        elif tag.name == "svg":
            # Never insert SVG markup from the source in the reader. A surrounding
            # math span can still supply TeX, and the manifest records the missing image.
            label = tag.get("aria-label") or (tag.title.get_text() if tag.title else "")
            tag.replace_with(soup.new_tag("img", attrs={"alt": label}))
        else:
            tag.decompose()
    # Zhihu cards sometimes wrap an image in a second lazy-loading container.
    for picture in soup.find_all("picture"):
        if img := picture.find("img"):
            picture.replace_with(img.extract())
    references = videos.extract(soup, safe_url)
    if video_refs is not None:
        video_refs.extend(references)
    richtext.expand(soup, safe_url)
    return soup


def _image_url(tag: Tag) -> str:
    for name in ("data-original", "data-actualsrc", "data-src", "data-lazy-src"):
        if url := safe_url(tag.get(name)):
            return url
    for candidate in reversed(tag.get("srcset", "").split(",")):
        fields = candidate.strip().split()
        if fields and (url := safe_url(fields[0])):
            return url
    return safe_url(tag.get("src"))


def _tex(tag: Tag) -> str:
    return tag.get("data-tex") or tag.get("data-latex") or tag.get("data-formula") or ""


def embeds(soup: BeautifulSoup):
    """Yield only outermost media, without double-counting a video thumbnail."""
    for tag in soup.find_all(
        ["a", "video", "audio", "iframe", "object", "embed", "img", "math", "span", "div"]
    ):
        if not tag.parent:
            continue
        classes = tag.get("class", [])
        draft = tag.get("data-draft-type", "")
        hint = _tex(tag)
        kind = ""
        url = ""
        if tag.get("data-zv-video"):
            kind = "video"
            url = safe_url(tag.get("href"))
        elif tag.name == "audio":
            kind = "audio"
            source = tag.find("source")
            url = safe_url(tag.get("src") or (source and source.get("src")))
        elif tag.name in {"object", "embed"} or draft in {"file", "attachment"}:
            kind = "attachment"
            url = safe_url(tag.get("data") or tag.get("href") or tag.get("src"))
        elif tag.name == "a":
            if tag.get("data-reference-url") == "1":
                continue
            url = safe_url(tag.get("href"))
            path = urlsplit(url).path
            if tag.has_attr("download") or _ATTACHMENT.search(path) or "file-link" in classes:
                kind = "attachment"
        elif tag.name in {"img", "math"} or hint or "ztext-math" in classes:
            inner = tag if tag.name == "img" else tag.find("img")
            url = _image_url(inner) if inner else ""
            kind = "image"
            if (
                hint
                or tag.name == "math"
                or "ztext-math" in classes
                or "ee_img" in classes
                or tag.get("eeimg") == "1"
                or urlsplit(url).path == "/equation"
            ):
                kind = "formula"
                if not hint and (ann := tag.find("annotation", encoding="application/x-tex")):
                    hint = ann.get_text()
                query = parse_qs(urlsplit(url).query)
                hint = (
                    hint
                    or (inner and _tex(inner))
                    or query.get("tex", [""])[0]
                    or (inner and inner.get("alt"))
                    or tag.get("alt", "")
                )
        if kind:
            label = (
                hint
                or tag.get("alt")
                or tag.get("title")
                or tag.get("data-caption")
                or tag.get("data-name")
                or tag.get_text(" ", strip=True)
            )
            # An embed is rendered as a single entity. Drop hidden players and fallbacks.
            tag.clear(decompose=True)
            yield tag, kind, url, label


class AssetError(Exception):
    """A fixed reason code suitable for manifests, never a response or exception dump."""


def _svg(data: bytes) -> bytes:
    """Rebuild static SVG math glyphs. Reject scripts, URL paint, CSS and XML entities."""
    if len(data) > 2 * 1024 * 1024 or b"<!DOCTYPE" in data or b"<!ENTITY" in data or b"\0" in data:
        raise AssetError("unsafe_svg")
    try:
        root = ET.fromstring(data.decode("utf-8-sig"))
    except (UnicodeError, ET.ParseError, ValueError):
        raise AssetError("invalid_svg") from None
    ns = "{http://www.w3.org/2000/svg}"
    if root.tag not in {"svg", ns + "svg"}:
        raise AssetError("invalid_svg")
    allowed = {
        "svg",
        "title",
        "desc",
        "g",
        "defs",
        "path",
        "use",
        "text",
        "tspan",
        "rect",
        "line",
        "circle",
        "ellipse",
        "polyline",
        "polygon",
    }
    attrs = {
        "id",
        "viewBox",
        "preserveAspectRatio",
        "height",
        "width",
        "x",
        "y",
        "d",
        "dx",
        "dy",
        "x1",
        "x2",
        "y1",
        "y2",
        "cx",
        "cy",
        "r",
        "rx",
        "ry",
        "points",
        "font-size",
        "font-family",
        "transform",
        "stroke",
        "fill",
        "color",
        "stroke-width",
        "fill-rule",
        "stroke-linejoin",
        "stroke-linecap",
        "text-anchor",
        "opacity",
        "role",
        "aria-label",
    }
    paths = set()
    references = set()
    for node in root.iter():
        node.tag = node.tag.removeprefix(ns)
        if node.tag not in allowed:
            raise AssetError("unsafe_svg")
        original = node.attrib.copy()
        node.attrib.clear()
        for key, value in original.items():
            if key.lower().startswith("on"):
                raise AssetError("unsafe_svg")
            if key in {"href", "{http://www.w3.org/1999/xlink}href"}:
                if node.tag != "use" or not re.fullmatch(r"#[\w.:-]+", value):
                    raise AssetError("unsafe_svg")
                references.add(value[1:])
                node.set("href", value)
            elif key in attrs:
                if key == "id" and node.tag != "path":
                    continue
                if key in {"stroke", "fill", "color"} and not re.fullmatch(
                    r"#[a-fA-F0-9]{3,8}|[A-Za-z]+", value
                ):
                    raise AssetError("unsafe_svg")
                node.set(key, value)
        if node.tag == "path":
            paths.add(node.get("id"))
    if references - paths:
        raise AssetError("unsafe_svg")
    root.set("xmlns", ns[1:-1])
    try:
        return ET.tostring(root, encoding="utf-8")
    except RecursionError:
        raise AssetError("unsafe_svg") from None


def _checked(data: bytes, mime: str) -> tuple[bytes, str]:
    if mime == "image/svg+xml":
        return _svg(data), "svg"
    accepted = {
        "image/png": ("png", data.startswith(b"\x89PNG\r\n\x1a\n")),
        "image/jpeg": ("jpg", data.startswith(b"\xff\xd8\xff")),
        "image/webp": ("webp", data[:4] == b"RIFF" and data[8:12] == b"WEBP"),
        "image/gif": ("gif", data.startswith((b"GIF87a", b"GIF89a"))),
        "image/avif": ("avif", data[4:12] in {b"ftypavif", b"ftypavis"}),
    }
    if mime in accepted and accepted[mime][1]:
        return data, accepted[mime][0]
    raise AssetError("unexpected_type")


def _fetch(client: httpx.Client, url: str, kind: str, limit: int) -> tuple[bytes, str]:
    host = urlsplit(url).netloc.lower()
    for _ in range(3):
        client.cookies.clear()
        with client.stream("GET", url) as response:
            if response.is_redirect:
                new = urljoin(url, response.headers.get("location", ""))
                if new == url or not _permitted(new, kind) or urlsplit(new).netloc.lower() != host:
                    raise AssetError("redirect_blocked")
                url = new
                continue
            if response.status_code != 200:
                raise AssetError("http_" + str(response.status_code))
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise AssetError("unexpected_encoding")
            mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if mime not in {
                "image/png",
                "image/jpeg",
                "image/webp",
                "image/avif",
                "image/gif",
                "image/svg+xml",
            }:
                raise AssetError("unexpected_type")
            if int(response.headers.get("content-length", "0")) > limit:
                raise AssetError("too_large")
            data = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                if len(data) + len(chunk) > limit:
                    raise AssetError("too_large")
                data.extend(chunk)
            return _checked(bytes(data), mime)
    raise AssetError("redirect_limit")


def resource_key(record: dict) -> tuple[str, str, str]:
    # Different formulas can share a placeholder URL, or have none at all.
    return record["kind"], record["url"], record.get("tex", "")


def asset_path(record: dict) -> str:
    path = record.get("path") or ""
    digest = record.get("sha256") or ""
    if (
        record.get("status") == "saved"
        and re.fullmatch("[a-f0-9]{64}", digest)
        and path in {f"assets/{digest}.{ext}" for ext in _SUFFIXES}
    ):
        return path
    return ""


def _reuse(directory: Path, old: dict, limit: int):
    path = asset_path(old)
    if not path:
        return None
    f = directory / path
    try:
        if f.is_symlink() or not f.is_file() or f.stat().st_size > limit:
            return None
        data = f.read_bytes()
    except OSError:
        return None
    if (
        not data
        or len(data) != old.get("size")
        or hashlib.sha256(data).hexdigest() != old["sha256"]
    ):
        return None
    return {
        key: old[key]
        for key in ("status", "sha256", "path", "size", "generated_by", "source_error")
        if key in old
    }


def _write(directory: Path, data: bytes, ext: str) -> dict:
    digest = hashlib.sha256(data).hexdigest()
    rel = f"assets/{digest}.{ext}"
    target = directory / rel
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output:
        temp = Path(output.name)
        try:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
    return {"status": "saved", "sha256": digest, "size": len(data), "path": rel}


def prepare(
    raw: str,
    directory: Path | None,
    policy: str,
    previous: list[dict],
    *,
    math: str = "both",
    video_refs: list[dict] | None = None,
    fresh_html: str | None = None,
) -> list[dict]:
    if policy not in {"local", "link", "none"}:
        raise ValueError("Unsupported resource policy")
    if math not in {"both", "latex", "svg", "none"}:
        raise ValueError("Unsupported formula mode")
    prior = {
        (r["kind"], picture_key(r["url"]), r.get("tex", "")): r
        for r in previous
        if r.get("status") == "saved"
    }
    # Keep original URLs in the manifest and views, but repair via the latest host.
    fresh = {}
    if fresh_html and policy == "local":
        for _, kind, url, _ in embeds(document(fresh_html)):
            if kind in {"image", "formula"} and _permitted(url, kind):
                fresh[picture_key(url)] = url
    result = {}
    budget = MAX_TOTAL_BYTES
    client = None
    with ExitStack() as stack:
        for _, kind, url, label in embeds(document(raw, video_refs=video_refs)):
            key = (kind, url, label if kind == "formula" or not url else "")
            if key in result:
                continue
            entry = result[key] = {
                "kind": kind,
                "url": url,
                "status": "failed",
                "path": None,
                "sha256": None,
                "size": None,
            }
            if kind == "formula":
                entry["tex"] = label
            if kind == "video":
                if url:
                    entry.update(status="referenced")
                else:
                    entry.update(reason="missing_video_source")
                continue
            if policy == "none" or (kind == "formula" and math == "none"):
                entry.update(status="omitted", reason="policy")
            elif kind == "formula" and math == "latex":
                if label:
                    entry.update(status="omitted", reason="policy")
                else:
                    entry.update(reason="missing_tex")
            elif kind == "formula" and math == "both" and formulas.text_formula(label):
                entry.update(status="inline")
                continue
            elif policy == "link" and url:
                entry.update(status="linked")
            elif kind not in {"image", "formula"}:
                entry.update(reason="unsupported_media")
            elif not url and (kind != "formula" or not label or policy != "local"):
                entry.update(reason="missing_or_invalid_url")
            elif url and not _permitted(url, kind):
                entry.update(reason="host_or_scheme_blocked")
            elif directory is None:
                entry.update(reason="no_destination")
            elif (directory / "assets").is_symlink():
                entry.update(reason="unsafe_directory")
            elif len(result) > MAX_EMBEDS or budget <= 0:
                entry.update(reason="resource_limit")
            else:
                limit = min(MAX_BYTES, budget)
                try:
                    cache_key = (kind, picture_key(url), entry.get("tex", ""))
                    cached = _reuse(directory, prior.get(cache_key, {}), limit)
                    if not cached:
                        if url and client is None:
                            client = stack.enter_context(
                                httpx.Client(
                                    headers={"Accept": "image/*", "Accept-Encoding": "identity"},
                                    timeout=12,
                                    follow_redirects=False,
                                    trust_env=False,
                                )
                            )
                        try:
                            if not url:
                                raise AssetError("missing_or_invalid_url")
                            data, ext = _fetch(
                                client, fresh.get(picture_key(url), url), kind, limit
                            )
                        except (AssetError, httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
                            if kind != "formula" or not (svg := formulas.typeset(label)):
                                raise
                            data, ext = _svg(svg), "svg"
                            entry.update(
                                generated_by="ziamath",
                                source_error=str(exc)
                                if isinstance(exc, AssetError)
                                else type(exc).__name__,
                            )
                        if len(data) > limit:
                            raise AssetError("too_large")
                        cached = _write(directory, data, ext)
                    entry.update(cached)
                    prior[cache_key] = entry
                    budget -= cached["size"]
                except AssetError as exc:
                    entry.update(reason=str(exc))
                except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError) as exc:
                    entry.update(reason=type(exc).__name__)
            if kind == "formula" and policy == "local":
                missing = []
                if math in {"both", "latex"} and not label:
                    missing.append("latex")
                if math in {"both", "svg"} and not (entry["path"] or "").endswith(".svg"):
                    missing.append("svg")
                if missing:
                    entry["missing"] = missing
    return list(result.values())
