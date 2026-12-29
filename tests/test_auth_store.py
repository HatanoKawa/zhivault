"""Session lifecycle tests. Native storage and Chrome are always simulated."""

import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from zhivault import auth, cli, session_store
from zhivault.models import VaultError

NOW = 1800000000


@pytest.fixture
def keychain(monkeypatch):
    store = {}
    monkeypatch.setattr(auth.time, "time", lambda: NOW)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(session_store, "read", lambda: store.get("data"))
    monkeypatch.setattr(session_store, "write", lambda value: store.update(data=value))
    monkeypatch.setattr(session_store, "clear", lambda: store.pop("data", None) is not None)
    monkeypatch.setitem(sys.modules, "browser_cookie3", SimpleNamespace(tempfile=object()))
    return store


def test_refresh_status_and_clear_are_scoped_and_redacted(monkeypatch, capsys, keychain):
    def run(*args, expected=0):
        assert cli.main(["auth", *args, "--format", "json"]) == expected
        out, err = capsys.readouterr()
        assert "private" not in out + err and "z_c0=" not in out + err
        return json.loads(out)

    def cookie(name, value, expires):
        return SimpleNamespace(
            domain=".zhihu.com",
            path="/",
            name=name,
            value=value,
            expires=expires,
            is_expired=lambda: False,
        )

    chrome = Mock(
        return_value=[
            cookie("z_c0", "private-login", NOW + 600),
            cookie("_xsrf", "private-csrf", NOW + 100),
            cookie("unrelated", "private-other", NOW + 800),
        ]
    )
    monkeypatch.setattr(sys.modules["browser_cookie3"], "chrome", chrome, raising=False)
    assert run("status")["session"] == "missing"
    result = run("refresh")
    assert result == run("status") and result["session"] == "saved" and result["expires_at"]
    assert "private-other" not in keychain["data"]
    assert auth.web_headers("saved")["x-xsrftoken"] == "private-csrf"
    monkeypatch.setattr(auth.time, "time", lambda: NOW + 150)
    assert auth.web_headers("auto") == {"Cookie": "z_c0=private-login"}
    monkeypatch.setattr(auth.time, "time", lambda: NOW + 600)
    assert run("status")["session"] == "expired"
    for mode in ("auto", "saved"):
        with pytest.raises(VaultError, match="auth refresh"):
            auth.web_headers(mode)
    monkeypatch.setenv("ZHIVAULT_Z_C0", "private-updated")
    assert run("refresh", "--source", "env")["session"] == "saved"
    assert auth.web_headers("auto") == {"Cookie": "z_c0=private-updated"}
    original = keychain.copy()
    monkeypatch.setenv("ZHIVAULT_Z_C0", "invalid;private")
    run("refresh", "--source", "env", expected=1)
    assert keychain == original
    assert run("clear")["removed"] and not run("clear")["removed"]
    assert not keychain and auth.web_headers("auto") == {}
    chrome.assert_called_once_with(domain_name=".zhihu.com")


@pytest.mark.parametrize(
    "value",
    [
        "private-invalid",
        "[]",
        "null",
        '{"z_c0":"private;bad","saved_at":123}',
        '{"z_c0":"private","saved_at":"private"}',
        '{"z_c0":"private","saved_at":123,"expires_at":"private"}',
        '{"z_c0":"private","saved_at":123,"_xsrf":false}',
    ],
)
def test_corrupted_session_never_echoed_or_silently_ignored(keychain, value):
    keychain["data"] = value
    for action in (lambda: auth.manage("status"), lambda: auth.web_headers("auto")):
        with pytest.raises(VaultError, match="auth refresh") as caught:
            action()
        assert "private" not in str(caught.value)
    assert auth.web_headers("anonymous") == {}


def test_canceled_browser_import_keeps_old_session(keychain, monkeypatch):
    keychain["data"] = "previous"
    monkeypatch.setattr(
        sys.modules["browser_cookie3"], "chrome", Mock(side_effect=KeyboardInterrupt), raising=False
    )
    with pytest.raises(VaultError, match="取消"):
        auth.manage("refresh")
    assert keychain["data"] == "previous"


@pytest.fixture
def native(monkeypatch):
    api = SimpleNamespace(
        kSecClass="class",
        kSecClassGenericPassword="generic",
        kSecAttrService="service",
        kSecAttrAccount="account",
        kSecAttrSynchronizable="sync",
        kSecValueData="data",
        kSecReturnData="return",
        kSecMatchLimit="limit",
        kSecMatchLimitOne=1,
        kSecUseAuthenticationUI="ui",
        kSecUseAuthenticationUIFail="fail",
        errSecItemNotFound=-25300,
        errSecSuccess=0,
        SecItemCopyMatching=Mock(),
        SecItemUpdate=Mock(),
        SecItemAdd=Mock(),
        SecItemDelete=Mock(),
    )
    monkeypatch.setattr(session_store, "_backend", lambda: api)
    monkeypatch.setattr(sys, "platform", "darwin")
    return api


def test_native_store_performs_only_targeted_operations(native):
    query = {
        "class": "generic",
        "service": "zhivault.zhihu.com",
        "account": "web-session",
        "sync": False,
    }
    native.SecItemCopyMatching.side_effect = [(-25300, None), (0, b"private"), (-25308, None)]
    assert session_store.read() is None
    assert session_store.read() == "private"
    with pytest.raises(VaultError):
        session_store.read()
    native.SecItemCopyMatching.assert_called_with(
        {**query, "return": True, "limit": 1, "ui": "fail"}, None
    )
    native.SecItemUpdate.side_effect = [-25300, 0, -25293, RuntimeError("private")]
    native.SecItemAdd.return_value = (0, None)
    session_store.write("first")
    session_store.write("next")
    native.SecItemUpdate.assert_called_with(query, {"data": b"next"})
    for _ in range(2):
        with pytest.raises(VaultError) as caught:
            session_store.write("private")
        assert "private" not in str(caught.value)
    native.SecItemAdd.assert_called_once_with({**query, "data": b"first"}, None)
    native.SecItemDelete.assert_not_called()
    native.SecItemDelete.side_effect = [0, -25300, -25293]
    assert session_store.clear()
    assert not session_store.clear()
    with pytest.raises(VaultError):
        session_store.clear()
    native.SecItemDelete.assert_called_with(query)


def test_non_macos_does_not_start_browser_or_fall_back_to_files(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(auth, "_chrome_session", lambda: pytest.fail("unexpected browser access"))
    assert auth.web_headers("auto") == {}
    with pytest.raises(VaultError, match="macOS"):
        auth.manage("refresh")
    with pytest.raises(VaultError, match="macOS"):
        auth.manage("clear")
