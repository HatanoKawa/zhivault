"""Stable picture identities for comparison only. Keep fetched URLs and snapshots intact."""

from __future__ import annotations

import re
from html.parser import HTMLParser

PICTURE_HOSTS = frozenset(
    {
        "pic.zhimg.com",
        "pic1.zhimg.com",
        "pic2.zhimg.com",
        "pic3.zhimg.com",
        "pic4.zhimg.com",
        "picx.zhimg.com",
        "pica.zhimg.com",
        "picb.zhimg.com",
    }
)

# Require a whole authority. A port, userinfo or suffix cannot match.
_HOST = re.compile(r"\s*(?:https:)?//([a-z0-9.]+)(?=/)", re.ASCII | re.IGNORECASE)
_SRCSET_URL = re.compile(r"(?:^|(?<=,))\s*\S+")
_ATTR = re.compile(r"""\s+([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?""")
_PICTURE_FIELDS = {
    "img": {
        "src",
        "data-src",
        "data-original",
        "data-actualsrc",
        "data-lazy-src",
        "data-thumbnail",
        "srcset",
        "data-srcset",
    },
    "source": {"srcset", "data-srcset"},
    "a": {"data-draft-cover", "data-poster"},
    "video": {"poster", "data-poster"},
}


def picture_key(url: str) -> str:
    match = _HOST.match(url)
    if match and match[1].lower() in PICTURE_HOSTS:
        return url[: match.start(1)] + "pic.zhimg.com" + url[match.end(1) :]
    return url


class _PictureParser(HTMLParser):
    """Locate attribute spans in the exact source, without serialising the HTML tree."""

    def __init__(self, raw: str):
        super().__init__()
        self.lines = [0, *(m.end() for m in re.finditer("\n", raw))]
        self.edits: list[tuple[int, int, str]] = []

    def handle_starttag(self, tag, attrs):
        fields = _PICTURE_FIELDS.get(tag)
        if not fields:
            return
        source = self.get_starttag_text()
        line, column = self.getpos()
        offset = self.lines[line - 1] + column
        pos = 1 + len(tag)
        for name, value in attrs:
            attr = _ATTR.match(source, pos)
            if not attr or attr[1].lower() != name:
                return  # Unusual markup: keep the remaining bytes unchanged.
            pos = attr.end()
            if name not in fields or not value:
                continue
            idx = attr.lastindex
            if idx is None or idx == 1:
                continue
            original = attr[idx]
            if name.endswith("srcset"):
                # A comma inside a URL can also be part of its path or query.
                changed = _SRCSET_URL.sub(lambda m: picture_key(m[0]), original)
            else:
                changed = picture_key(original)
            if changed != original:
                self.edits.append((offset + attr.start(idx), offset + attr.end(idx), changed))


def comparison_html(raw: str) -> str:
    if ".zhimg.com/" not in raw.lower():
        return raw
    parser = _PictureParser(raw)
    parser.feed(raw)
    parser.close()
    parts = []
    cursor = 0
    for start, end, replacement in parser.edits:
        parts.extend((raw[cursor:start], replacement))
        cursor = end
    parts.append(raw[cursor:])
    return "".join(parts)
