"""Network-free, deterministic readers for archived Zhihu content."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta, timezone
from html import escape
from urllib.parse import quote

import nh3
from bs4 import BeautifulSoup
from markdownify import MarkdownConverter

from .assets import asset_path, document, embeds, prepare, resource_key, safe_url
from .formulas import inline_math, text_formula

__all__ = ["page", "plain", "prepare", "render"]

_TAGS = {
    "p",
    "br",
    "div",
    "span",
    "strong",
    "em",
    "b",
    "i",
    "s",
    "u",
    "del",
    "ins",
    "sub",
    "sup",
    "mark",
    "q",
    "cite",
    "kbd",
    "blockquote",
    "ul",
    "ol",
    "li",
    "dl",
    "dt",
    "dd",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "pre",
    "code",
    "a",
    "figure",
    "figcaption",
    "img",
    "table",
    "caption",
    "thead",
    "tbody",
    "tfoot",
    "th",
    "tr",
    "td",
    "ruby",
    "rt",
    "rp",
}
_BLOCK = {
    "p",
    "div",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "br",
    "hr",
    "li",
    "dt",
    "dd",
    "pre",
    "tr",
    "figure",
    "figcaption",
    "blockquote",
}
_NAMES = {
    "image": "图片",
    "video": "视频",
    "audio": "音频",
    "attachment": "附件",
    "formula": "公式",
}
_LANG = re.compile(r"language-([a-zA-Z0-9_+#.-]{1,48})")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")


def _attribute(tag: str, name: str, value: str) -> str | None:
    if name == "href":
        return safe_url(value) or None
    if name == "src":
        return (
            value
            if re.fullmatch(r"assets/[a-f0-9]{64}\.(png|jpg|gif|webp|avif|svg)", value)
            else None
        )
    if name == "class":
        if value in {
            "tex",
            "formula",
            "asset-note",
            "formula-image",
            "formula-text",
            "formula-block",
            "card-cover",
            "video-source",
        } or _LANG.fullmatch(value):
            return value
        return None
    if name in {"start", "colspan", "rowspan"}:
        return value if re.fullmatch("[1-9][0-9]?", value) else None
    return value


def _clean(soup: BeautifulSoup) -> str:
    return nh3.clean(
        str(soup),
        tags=_TAGS,
        url_schemes={"https", "http"},
        attributes={
            "a": {"href"},
            "ol": {"start"},
            "p": {"class"},
            "img": {"src", "alt", "class", "title"},
            "td": {"colspan", "rowspan"},
            "th": {"colspan", "rowspan"},
            "span": {"class", "title"},
            "code": {"class"},
            "pre": {"class"},
        },
        attribute_filter=_attribute,
    )


def _body(raw: str, resources: list[dict], math: str) -> str:
    soup = document(raw)
    records = {resource_key(r): r for r in resources}
    for tag, kind, url, label in embeds(soup):
        formula = kind == "formula"
        cover = kind == "image" and tag.get("data-card-cover") == "1"
        record = records.get((kind, url, label if formula else ""), {})
        status = record.get("status")
        src = asset_path(record)
        replacement = soup.new_tag("span")
        if (formula and math == "none") or (cover and not src):
            tag.decompose()
            continue
        if kind == "video":
            if not url:
                replacement["class"] = "asset-note"
                replacement.string = "〔未能识别视频来源〕"
            else:
                if tag.get("data-zv-video") == "embed":
                    replacement["class"] = "video-source"
                    replacement.append("视频 · 仅记录来源　")
                anchor = soup.new_tag("a", href=url)
                anchor.string = (label or "视频") + " ↗"
                replacement.append(anchor)
        if formula:
            replacement["class"] = "formula"
            if tag.parent.name == "p" and len(tag.parent.contents) == 1:
                tag.parent["class"] = "formula-block"
        if src and not (formula and math == "latex" and label):
            img = soup.new_tag("img", src=src, alt=label or _NAMES[kind])
            if formula:
                img["class"] = "formula-image"
                if math == "both" and label:
                    img["title"] = label
            elif cover:
                img["class"] = "card-cover"
            replacement.append(img)
        if formula and not src and math == "both" and (flow := text_formula(label)):
            text = soup.new_tag("span", title=label, attrs={"class": "formula-text"})
            text.string = flow
            replacement.append(text)
        elif formula and label and (math == "latex" or not src):
            code = soup.new_tag("code", attrs={"class": "tex"})
            code.string = label
            replacement.append(code)
            if status == "linked" and url and math != "latex" and not tag.find_parent("a"):
                anchor = soup.new_tag("a", href=url)
                anchor.string = "公式图（在线）"
                replacement.append(anchor)
        # Links are explicit, never automatic remote subresource loads.
        if not replacement.contents:
            if status in {"linked", "failed"} and url and not tag.find_parent("a"):
                anchor = soup.new_tag("a", href=url)
                link_note = "在线" if status == "linked" else "未归档，查看原件"
                anchor.string = f"{label or _NAMES[kind]}（{link_note}）"
                replacement.append(anchor)
            else:
                replacement["class"] = "asset-note"
                note = "已略去" if status == "omitted" else "未归档"
                replacement.string = f"〔{_NAMES[kind]}{note}〕" + label
        tag.replace_with(replacement)
    return _CONTROL.sub("", _clean(soup))


def _text(raw: str, math: str) -> str:
    soup = document(raw)
    for tag, kind, url, label in embeds(soup):
        if kind == "image" and tag.get("data-card-cover") == "1":
            tag.decompose()
            continue
        value = label or f"〔{_NAMES[kind]}〕"
        if kind == "video":
            value = f"{value}（{url}）" if url else "〔未能识别视频来源〕"
            if tag.get("data-zv-video") == "embed":
                value = "\n" + value + "\n"
        if kind == "formula" and math == "none":
            value = ""
        tag.replace_with(value)
    for tag in soup.find_all([*_BLOCK, "td", "th"]):
        if tag.name in {"td", "th"}:
            tag.insert_after("\t")
        else:
            if tag.name != "br":
                tag.insert_before("\n")
            tag.insert_after("\n")
    text = _CONTROL.sub("", soup.get_text())
    return "\n".join(line.rstrip() for line in text.splitlines() if line.strip())


def plain(raw: str) -> str:
    """Plain body for indexing. Preserve alternate text, TeX and paragraph boundaries."""
    return _text(raw, "latex")


def _md(value: str) -> str:
    # Neutralise raw HTML, fences and literal Markdown links originating in text.
    text = escape(value, quote=False)
    return re.sub(r"([\\\[\]*_~|#!>\x60$])", r"\\\1", text)


def _single(value: str) -> str:
    return _md(" ".join(_CONTROL.sub("", value).split()))


def _fence(value: str, minimum: int) -> str:
    longest = max((len(m[0]) for m in re.finditer(r"\x60+", value)), default=0)
    return chr(96) * max(minimum, longest + 1)


class _Markdown(MarkdownConverter):
    def escape(self, text, parent_tags):
        return _md(text)

    def convert_pre(self, el, text, parent_tags):
        code = el.find("code") or el
        language = ""
        for cls in code.get("class", []) + el.get("class", []):
            if match := _LANG.fullmatch(cls):
                language = match[1]
                break
        source = el.get_text().strip("\n")
        fence = _fence(source, 3)
        return f"\n\n{fence}{language}\n{source}\n{fence}\n\n"

    def convert_code(self, el, text, parent_tags):
        if "pre" in parent_tags:
            return text
        if "tex" in el.get("class", []) and (tex := inline_math(el.get_text())):
            return tex
        source = el.get_text().replace("\n", " ")
        fence = _fence(source, 1)
        pad = " " if chr(96) in source else ""
        return f"{fence}{pad}{source}{pad}{fence}" if source else ""

    def convert_img(self, el, text, parent_tags):
        alt = el.get("alt", "")
        if "formula-image" in el.get("class", []):
            # Preserve TeX spacing in the Markdown image description.
            label = _md(re.sub(r"[\r\n]+", " ", _CONTROL.sub("", alt)))
        else:
            label = _single(alt)
        src = el.get("src")
        return f"![{label}]({src})" if src else label

    def convert_a(self, el, text, parent_tags):
        href = safe_url(el.get("href"))
        if not href or "_noformat" in parent_tags:
            return text
        destination = quote(href, safe=":/?#@!$&'*+,;=%-._~")
        return f"[{text.strip() or _single(href)}]({destination})"


_STYLE = """
:root{color-scheme:light dark;--bg:#faf8f3;--fg:#222a29;--quiet:#586461;
 --accent:#146351;--rule:#d8ded6;--wash:#edf0eb;--code:#843a25}
@media(prefers-color-scheme:dark){:root{--bg:#171d1c;--fg:#e0e7e3;--quiet:#adbdb6;
 --accent:#83d2b6;--rule:#38443f;--wash:#242f2b;--code:#f0b39d}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:17px/1.92 system-ui,
 "PingFang SC","Microsoft YaHei",sans-serif;overflow-wrap:anywhere}
main{max-width:48rem;padding:0 clamp(18px,5vw,44px) 4rem;margin:auto}
.imprint,footer,.byline,.facts{display:flex;flex-wrap:wrap;align-items:center;
 gap:.5em 1em;font:14px/1.65 system-ui,sans-serif;color:var(--quiet)}
.imprint,footer{justify-content:space-between;border-bottom:1px solid var(--rule);
 padding:1.6rem 0 1.1rem;margin-bottom:2.5rem;letter-spacing:.05em}
.imprint b{display:flex;align-items:center;gap:.55em;font:600 18px Georgia,serif;
 color:var(--accent);letter-spacing:.03em}
.imprint b:before{content:"";background:var(--accent);width:13px;height:20px;
 clip-path:polygon(0 0,100% 0,100% 100%,50% 75%,0 100%)}
footer{margin:3rem 0 0;border:0;border-top:1px solid var(--rule)}
header{margin:0 0 2.2rem;padding-bottom:1.4rem;border-bottom:1px solid var(--rule)}
header h1,main>h1{font:700 clamp(1.75rem,4vw,2.3rem)/1.4 "Songti SC",
 "Noto Serif CJK SC",serif;margin:0 0 1rem;text-wrap:balance}
.byline b{font-weight:600;color:var(--fg)}
.byline a{margin-inline-start:auto}
.facts{margin:.6em 0 0;font-size:13px;font-variant-numeric:tabular-nums}
article :is(h1,h2,h3,h4,h5,h6){line-height:1.55;margin:1.9em 0 .6em;font-weight:650}
article h1,article h2{font-size:1.38em}
p{margin:1.1em 0}a{color:var(--accent);text-underline-offset:.23em}
a:hover{text-decoration-thickness:2px}li+li{margin-top:.44em}ul,ol{padding-inline-start:1.5em}
blockquote{margin:1.5rem 0;padding:.1rem 1.3rem;color:var(--quiet);border-left:3px solid var(--accent)}
figure{margin:1.6rem 0}img{display:block;max-width:100%;height:auto;margin:1em auto}
figcaption,caption{font-size:.86em;color:var(--quiet);text-align:center}
table{display:block;max-width:100%;overflow:auto;border-collapse:collapse;font-size:.92em}
th,td{padding:.45em .8em;border:1px solid var(--rule);text-align:start}
th{background:var(--wash)}hr{border:0;border-top:1px solid var(--rule);margin:2em 0}
code,kbd,pre{font-family:ui-monospace,Menlo,Consolas,monospace;background:var(--wash);border-radius:5px}
code,kbd{padding:.14em .32em;font-size:.9em;color:var(--code)}
pre{padding:1rem;overflow:auto;font-size:.91em;line-height:1.65;tab-size:4}
pre code{font-size:inherit;color:inherit;padding:0}
.formula-image{display:inline-block;vertical-align:middle;margin:0 .17em;
 background:#fff;padding:.12em;border-radius:3px}
.formula-text{color:var(--accent);font-weight:600}
.formula-block{text-align:center;margin:1.45em 0}
.video-source{display:block;margin:1.5em 0 .5em;padding:.8em 1em;color:var(--quiet);
 font-size:.94em;background:var(--wash);border-left:3px solid var(--accent)}
.video-source a{font-weight:600}
.card-cover{display:inline-block;vertical-align:middle;width:4.5em;height:3em;
 object-fit:cover;margin:0 .65em 0 0;border-radius:4px}
.tex{white-space:pre-wrap;overflow-wrap:anywhere}
.formula code+a{margin-inline-start:.4em;font-size:.77em}
.asset-note{font-size:.88em;color:var(--quiet)}
@media print{body{color:#111;background:white;font-size:11pt}main{max-width:none;padding:0}
 img,pre,tr,blockquote{break-inside:avoid}pre{white-space:pre-wrap}h2,h3{break-after:avoid}}
"""


def page(title: str, content: str) -> str:
    """Wrap trusted, already sanitised article or directory markup."""
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer">
<title>{escape(title)} · ZhiVault</title>
<style>{_STYLE}</style>
</head>
<body><main><div class="imprint"><b>ZhiVault</b><span>本地归档</span></div>
{content}
</main></body></html>
"""


def _date(value) -> str:
    if value in (None, "", 0):
        return ""
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            value = datetime.fromtimestamp(int(value), tz=UTC)
        else:
            value = datetime.fromisoformat(str(value))
        if value.tzinfo is not None:
            return value.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M UTC+8")
        return value.strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError, OverflowError):
        return str(value)


def render(
    raw: str, metadata: dict, resources: list[dict], math: str, formats: set[str]
) -> dict[str, str]:
    """No downloads, authentication or file reads. Paths are relative to the article directory."""
    if math not in {"latex", "svg", "both", "none"}:
        raise ValueError("Unsupported formula mode")
    output = {}
    title = _CONTROL.sub("", str(metadata.get("title") or "无标题"))
    author = metadata.get("author")
    if isinstance(author, dict):
        author = author.get("name")
    author = _CONTROL.sub("", str(author or "作者未标注"))
    url = safe_url(metadata.get("url"))
    dates = [
        f"{key} {date}"
        for key, name in (("发布", "created"), ("更新", "updated"))
        if (date := _date(metadata.get(name)))
    ]
    captured = _date(metadata.get("fetched_utc"))
    failed = sum(r.get("status") == "failed" for r in resources)
    linked = sum(r.get("status") == "linked" for r in resources)
    missing = sum(r.get("status") == "saved" and bool(r.get("missing")) for r in resources)
    notices = []
    if failed:
        notices.append(f"{failed} 项资源未能保存")
    if linked:
        notices.append(f"{linked} 项资源需联网查看")
    if missing:
        notices.append(f"{missing} 项公式仅保存了部分格式")
    generated = sum(r.get("status") == "saved" and bool(r.get("generated_by")) for r in resources)
    if generated and math in {"both", "svg"}:
        notices.append(f"{generated} 张公式图由原文 TeX 在本地生成")
    note = " · ".join(notices)
    coverage = {
        "unknown": "正文完整性未确认",
        "excerpt": "仅有节选",
        "summary": "仅有摘要",
    }.get(metadata.get("coverage"), "")
    if coverage:
        dates.append(coverage)
    if formats & {"txt", "json"}:
        text = _text(raw, math)
    if formats & {"html", "md", "json"}:
        body = _body(raw, resources, math)
    if "html" in formats:
        source = f'<a href="{escape(url)}" rel="noreferrer noopener">原文 ↗</a>' if url else ""
        facts = "".join("<span>" + escape(date) + "</span>" for date in dates)
        stamp = f"归档于 {escape(captured)}" if captured else ""
        output["index.html"] = page(
            title,
            f"""
<header><h1>{escape(title)}</h1>
<div class="byline"><b>{escape(author)}</b>{source}</div>
<div class="facts">{facts}</div></header>
<article>{body}</article>
<footer><span>{stamp}</span><span>{note}</span></footer>""",
        )
    if "md" in formats:
        converter = _Markdown(heading_style="ATX", bullets="-", table_infer_header=True)
        source = f"[原文]({quote(url, safe=':/?&=%#')})" if url else ""
        byline = " · ".join(filter(None, [_single(author), *map(_single, dates), source]))
        try:
            converted = converter.convert(body).strip()
        except RecursionError:
            # Excessive source nesting should not prevent a readable export.
            converted = _md(_text(raw, math))
        parts = ["# " + _single(title), byline, converted, note]
        output["article.md"] = "\n\n".join(filter(None, parts)) + "\n"
    if "txt" in formats:
        output["article.txt"] = text + "\n"
    if "json" in formats:
        data = {"metadata": metadata, "text": text, "content_html": body, "resources": resources}
        output["article.json"] = (
            json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        )
    return output
