"""Local macOS Keychain storage, independent of Chrome and the open-platform key."""

from __future__ import annotations

import sys

from .models import VaultError

_SERVICE = "zhivault.zhihu.com"
_ACCOUNT = "web-session"


def _backend():
    if sys.platform != "darwin":
        raise VaultError("本地登录态仅支持 macOS 钥匙串，可显式选择 --auth env 或 --auth browser")
    try:
        import Security
    except (ImportError, OSError):
        raise VaultError("无法加载 macOS 钥匙串支持，请更新 ZhiVault 依赖") from None
    return Security


def _query(api):
    return {
        api.kSecClass: api.kSecClassGenericPassword,
        api.kSecAttrService: _SERVICE,
        api.kSecAttrAccount: _ACCOUNT,
        api.kSecAttrSynchronizable: False,
    }


def _call(operation, *args):
    try:
        return operation(*args)
    except Exception:  # noqa: BLE001 - native bridge errors may include the password data
        raise VaultError("macOS 钥匙串操作失败，请检查登录钥匙串和应用权限") from None


def read() -> str | None:
    if sys.platform != "darwin":
        return None
    api = _backend()
    query = {
        **_query(api),
        api.kSecReturnData: True,
        api.kSecMatchLimit: api.kSecMatchLimitOne,
        api.kSecUseAuthenticationUI: api.kSecUseAuthenticationUIFail,
    }
    status, data = _call(api.SecItemCopyMatching, query, None)
    if status == api.errSecItemNotFound:
        return None
    if status != api.errSecSuccess or data is None:
        raise VaultError("无法读取 ZhiVault 登录态，请解锁登录钥匙串或检查访问权限")
    try:
        return bytes(data).decode("ascii")
    except (TypeError, ValueError):
        raise VaultError("本地登录态无法解析，请执行 zhivault auth refresh") from None


def write(value: str) -> None:
    """Update in place. Failed replacement must never delete a working session."""
    api = _backend()
    query = _query(api)
    attrs = {api.kSecValueData: value.encode("ascii")}
    status = _call(api.SecItemUpdate, query, attrs)
    if status == api.errSecItemNotFound:
        status, _ = _call(api.SecItemAdd, {**query, **attrs}, None)
    if status != api.errSecSuccess:
        raise VaultError("无法保存 ZhiVault 登录态，请检查登录钥匙串和应用权限")


def clear() -> bool:
    api = _backend()
    status = _call(api.SecItemDelete, _query(api))
    if status == api.errSecItemNotFound:
        return False
    if status != api.errSecSuccess:
        raise VaultError("无法删除 ZhiVault 登录态，请检查登录钥匙串和应用权限")
    return True
