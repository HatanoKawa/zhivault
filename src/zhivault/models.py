"""Source identities. IDs stay strings even when they fit in a Python int."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

NUMBER = r"[1-9][0-9]{0,24}"


class VaultError(Exception):
    """A message safe to display to a user or an automation client."""


@dataclass(frozen=True, slots=True)
class Target:
    kind: str
    id: str
    question_id: str | None = None

    def __post_init__(self):
        if self.kind not in ("question", "answer", "article"):
            raise VaultError("未知内容类型")
        if not isinstance(self.id, str) or not re.fullmatch(NUMBER, self.id):
            raise VaultError("内容 ID 必须为正整数字符串")
        if self.question_id is not None and (
            self.kind != "answer"
            or not isinstance(self.question_id, str)
            or not re.fullmatch(NUMBER, self.question_id)
        ):
            raise VaultError("所属问题 ID 无效")

    @classmethod
    def parse(cls, value: str) -> Target:
        if not isinstance(value, str):
            raise VaultError("目标必须是字符串")
        value = value.strip()
        if m := re.fullmatch(rf"(?:(question|answer|article):)?({NUMBER})", value):
            return cls(m[1] or "answer", m[2])
        try:
            u = urlsplit(value)
        except ValueError:
            raise VaultError("无效的链接") from None
        if u.scheme in {"http", "https"}:
            if u.netloc.lower() in {"www.zhihu.com", "zhihu.com", "m.zhihu.com"}:
                if m := re.fullmatch(rf"/question/({NUMBER})(?:/answer/({NUMBER}))?/?", u.path):
                    return cls("answer", m[2], m[1]) if m[2] else cls("question", m[1])
                if m := re.fullmatch(rf"/answer/({NUMBER})/?", u.path):
                    return cls("answer", m[1])
            if u.netloc.lower() == "zhuanlan.zhihu.com" and (
                m := re.fullmatch(rf"/p/({NUMBER})/?", u.path)
            ):
                return cls("article", m[1])
        raise VaultError("请输入知乎问题、回答、专栏链接或 question:ID / answer:ID / article:ID")

    @property
    def key(self) -> str:
        return f"zhihu:{self.kind}:{self.id}"

    @property
    def url(self) -> str:
        if self.kind == "article":
            return f"https://zhuanlan.zhihu.com/p/{self.id}"
        prefix = f"/question/{self.question_id}" if self.question_id else ""
        return f"https://www.zhihu.com{prefix}/{self.kind}/{self.id}"

    def as_dict(self) -> dict:
        return {"kind": self.kind, "id": self.id, "question_id": self.question_id, "url": self.url}
