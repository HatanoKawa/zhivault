"""Opt-in, process-local credentials. Website sessions and API keys are separate."""

from __future__ import annotations

import getpass
import os
import subprocess
import sys
import threading
import warnings

from .models import VaultError

_BROWSER_LOCK = threading.Lock()


def _check(value: str, name: str) -> str:
    if (
        not value
        or not value.isascii()
        or not value.isprintable()
        or any(char in value for char in " ;")
    ):
        raise VaultError(f"{name} 缺失或格式错误，请只提供值")
    return value


def _chrome_session() -> tuple[str, str]:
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
            cookie.name: cookie.value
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
    return values["z_c0"], values.get("_xsrf", "")


def web_headers(mode: str) -> dict[str, str]:
    if mode == "anonymous":
        return {}
    if mode == "env":
        login = os.getenv("ZHIVAULT_Z_C0", "")
        xsrf = os.getenv("ZHIVAULT_XSRF", "")
    elif mode == "prompt":
        if not sys.stdin.isatty():
            raise VaultError("请在交互式终端输入登录信息")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                login = getpass.getpass("本人的知乎 z_c0 值（隐藏，不保存） ").strip()
        except (EOFError, OSError, getpass.GetPassWarning):
            raise VaultError("无法安全读取登录信息") from None
        xsrf = ""
    elif mode == "browser":
        login, xsrf = _chrome_session()
    else:
        raise VaultError("未知登录方式")
    headers = {"Cookie": "z_c0=" + _check(login, "z_c0")}
    if xsrf:
        headers["Cookie"] += "; _xsrf=" + _check(xsrf, "_xsrf")
        headers["x-xsrftoken"] = xsrf
    return headers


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
