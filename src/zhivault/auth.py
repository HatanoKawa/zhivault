"""Website sessions and open-platform keys are separate. Only refresh persists a login."""

from __future__ import annotations

import getpass
import json
import os
import subprocess
import sys
import threading
import time
import warnings
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from . import session_store
from .models import VaultError

_BROWSER_LOCK = threading.Lock()
_REFRESH = "请在 Chrome 登录知乎后执行 zhivault auth refresh"


def _check(value: str, name: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or not value.isascii()
        or not value.isprintable()
        or any(char in value for char in " ;")
    ):
        raise VaultError(f"{name} 缺失或格式错误，请只提供值")
    return value


@dataclass(frozen=True, repr=False)
class _Session:
    z_c0: str
    _xsrf: str = ""
    expires_at: int | None = None
    xsrf_expires_at: int | None = None

    def __post_init__(self):
        _check(self.z_c0, "z_c0")
        if self._xsrf != "":
            _check(self._xsrf, "_xsrf")
        for stamp in (self.expires_at, self.xsrf_expires_at):
            if stamp is not None:
                _date(stamp)

    def expired(self) -> bool:
        return self.expires_at is not None and self.expires_at <= time.time()

    def headers(self) -> dict[str, str]:
        if self.expired():
            raise VaultError("知乎登录态已过期，" + _REFRESH)
        headers = {"Cookie": "z_c0=" + self.z_c0}
        if self._xsrf and (self.xsrf_expires_at is None or self.xsrf_expires_at > time.time()):
            headers["Cookie"] += "; _xsrf=" + self._xsrf
            headers["x-xsrftoken"] = self._xsrf
        return headers


def _date(stamp: int) -> str:
    if type(stamp) is not int or not 0 <= stamp <= 253402300799:
        raise VaultError("登录态时间格式错误")
    return datetime.fromtimestamp(stamp, UTC).isoformat(timespec="seconds")


def _chrome_session() -> _Session:
    try:
        import browser_cookie3
    except ImportError:
        raise VaultError(
            "未安装浏览器支持，请安装 zhivault[browser] 或使用 --auth prompt"
        ) from None

    try:
        if sys.stderr.isatty():
            print("Chrome 可能请求系统授权，可在对话框中拒绝或按 Ctrl+C 取消。", file=sys.stderr)
        # browser-cookie3 has no public switch for its legacy, on-disk copy
        # fallback. Fail closed if it needs temporary storage or its API changes.
        # Only scope this to the library's own binding, never Python's tempfile.
        with _BROWSER_LOCK:
            tempfiles = browser_cookie3.tempfile
            try:
                browser_cookie3.tempfile = None
                jar = browser_cookie3.chrome(domain_name=".zhihu.com")
            finally:
                browser_cookie3.tempfile = tempfiles
        values = {
            cookie.name: cookie
            for cookie in jar
            if cookie.domain == ".zhihu.com"
            and cookie.path == "/"
            and cookie.name in {"z_c0", "_xsrf"}
            and not cookie.is_expired()
        }
    except KeyboardInterrupt:
        raise VaultError("已取消 Chrome 授权") from None
    except Exception:  # noqa: BLE001 - optional backends raise platform-specific, sensitive errors
        raise VaultError(
            "无法只读访问 Chrome 知乎登录态，请确认本机授权或使用 --auth prompt"
        ) from None
    if not values.get("z_c0"):
        raise VaultError("Chrome 中未找到有效的知乎登录态，请确认已登录或使用 --auth prompt")
    login = values["z_c0"]
    xsrf = values.get("_xsrf")
    return _Session(
        login.value,
        xsrf.value if xsrf else "",
        getattr(login, "expires", None),
        getattr(xsrf, "expires", None),
    )


def _source(mode: str) -> _Session:
    if mode == "env":
        return _Session(os.getenv("ZHIVAULT_Z_C0", ""), os.getenv("ZHIVAULT_XSRF", ""))
    if mode == "prompt":
        if not sys.stdin.isatty():
            raise VaultError("请在交互式终端输入登录信息")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                login = getpass.getpass("本人的知乎 z_c0 值（隐藏输入） ").strip()
        except (EOFError, OSError, getpass.GetPassWarning):
            raise VaultError("无法安全读取登录信息") from None
        return _Session(login)
    if mode == "browser":
        return _chrome_session()
    raise VaultError("未知登录方式")


def _saved() -> tuple[_Session, int] | None:
    value = session_store.read()
    if value is None:
        return None
    try:
        record = json.loads(value)
        stamp = record.pop("saved_at")
        _date(stamp)
        return _Session(**record), stamp
    except (KeyError, AttributeError, TypeError, ValueError, RecursionError, VaultError):
        raise VaultError("本地登录态格式无效，" + _REFRESH) from None


def web_headers(mode: str) -> dict[str, str]:
    if mode == "anonymous":
        return {}
    if mode in {"auto", "saved"}:
        if saved := _saved():
            return saved[0].headers()
        if mode == "saved":
            raise VaultError("没有本地登录态，" + _REFRESH)
        return {}
    return _source(mode).headers()


def manage(action: str, source: str = "browser") -> dict:
    """Return only dates and state. Never include cookie values or query Zhihu."""
    if action == "clear":
        return {"status": "complete", "session": "missing", "removed": session_store.clear()}
    if action == "refresh":
        if sys.platform != "darwin":
            raise VaultError("本地登录态仅支持 macOS 钥匙串")
        session = _source(source)
        if session.expired():
            raise VaultError("新登录态已过期，" + _REFRESH)
        stamp = int(time.time())
        session_store.write(json.dumps({**asdict(session), "saved_at": stamp}))
    elif action == "status":
        saved = _saved()
        if not saved:
            return {"status": "complete", "session": "missing", "hint": _REFRESH}
        session, stamp = saved
    else:
        raise VaultError("未知登录态操作")
    result = {
        "status": "complete",
        "session": "saved",
        "saved_at": _date(stamp),
        "expires_at": _date(session.expires_at) if session.expires_at is not None else None,
    }
    if session.expired():
        result.update(session="expired", hint=_REFRESH)
    return result


def access_secret(keychain: bool) -> str:
    if not keychain:
        secret = os.getenv("ZHIVAULT_ACCESS_SECRET", "")
        if not secret:
            raise VaultError("请设置 ZHIVAULT_ACCESS_SECRET 或显式选择 macOS 钥匙串")
    else:
        if sys.platform != "darwin":
            raise VaultError("仅 macOS 支持读取钥匙串")
        try:
            result = subprocess.run(
                [
                    "/usr/bin/security",
                    "find-generic-password",
                    "-s",
                    "zhihu-mcp",
                    "-a",
                    "codex",
                    "-w",
                ],
                capture_output=True,
                timeout=120,
                check=True,
            )
            secret = result.stdout.decode("ascii").strip()
        except (OSError, subprocess.SubprocessError, UnicodeError):
            raise VaultError("无法读取 macOS 钥匙串中的知乎开放平台密钥") from None
    return _check(secret, "Access Secret")
