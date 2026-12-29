"""Credential selection through the CLI, with local stores and HTTP fully stubbed."""

import json
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from zhivault import auth, cli, client, session_store

ANSWER = {
    "id": 22,
    "type": "answer",
    "question": {"id": 11, "title": "问题"},
    "content": "<p>内容</p>",
}
SECRETS = (
    "saved-example",
    "csrf-example",
    "env-example",
    "browser-example",
    "prompt-example",
    "api-example",
)


@pytest.fixture
def app(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    for name in ("ACCESS_SECRET", "ROOT", "Z_C0", "XSRF"):
        monkeypatch.delenv("ZHIVAULT_" + name, raising=False)

    def unexpected(*args, **kwargs):
        pytest.fail("unexpected access to external credentials")

    monkeypatch.setattr(auth.subprocess, "run", unexpected)
    monkeypatch.setattr(auth.getpass, "getpass", unexpected)
    monkeypatch.setitem(
        sys.modules, "browser_cookie3", SimpleNamespace(chrome=unexpected, tempfile=None)
    )
    saved = {
        "z_c0": "saved-example",
        "_xsrf": "csrf-example",
        "saved_at": int(time.time()),
        "expires_at": None,
    }
    read = Mock(return_value=json.dumps(saved))
    monkeypatch.setattr(session_store, "read", read)
    monkeypatch.setattr(session_store, "write", unexpected)
    monkeypatch.setattr(session_store, "clear", unexpected)
    requests, replies = [], []

    def send(request):
        requests.append(request)
        response = replies.pop(0)
        return (
            response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)
        )

    real_client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(send), **kw)
    )

    def run(*args, code=0):
        result = cli.main(list(args))
        stdout, stderr = capsys.readouterr()
        assert all(secret not in stdout + stderr for secret in SECRETS)
        assert result == code, (stdout, stderr)
        return json.loads(stdout)

    return SimpleNamespace(run=run, read=read, requests=requests, replies=replies)


def test_default_archive_shares_one_saved_session_with_comments(app, tmp_path):
    answer = {**ANSWER, "content": '<img src="https://picx.zhimg.com/test.png">'}
    png = httpx.Response(
        200, content=b"\x89PNG\r\n\x1a\nfixture", headers={"Content-Type": "image/png"}
    )
    app.replies.extend([answer, png, {"data": [], "paging": {"is_end": True}}])
    result = app.run("archive", "answer:22", "--comments", "roots", "--report", "json")
    assert result["status"] == "complete"
    app.read.assert_called_once()
    body, image, comments = app.requests
    assert image.url.host == "picx.zhimg.com"
    assert not {"cookie", "x-xsrftoken", "authorization"}.intersection(image.headers)
    for req in (body, comments):
        assert req.headers["cookie"] == "z_c0=saved-example; _xsrf=csrf-example"
        assert req.headers["x-xsrftoken"] == "csrf-example"
        assert "authorization" not in req.headers
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert not any(secret.encode() in path.read_bytes() for secret in SECRETS)


def test_missing_session_allows_anonymous_default_but_saved_mode_fails_closed(app):
    app.read.return_value = None
    app.replies.append(ANSWER)
    app.run("read", "answer:22", "--format", "json")
    error = app.run("read", "answer:22", "--auth", "saved", "--format", "json", code=1)
    assert "auth refresh" in str(error)
    (req,) = app.requests
    assert "cookie" not in req.headers and "x-xsrftoken" not in req.headers


def test_new_cli_invocation_observes_replaced_session(app):
    app.replies.extend([ANSWER, ANSWER])
    app.run("read", "answer:22", "--format", "json")
    replacement = json.loads(app.read.return_value)
    replacement.update(z_c0="browser-example", _xsrf="")
    app.read.return_value = json.dumps(replacement)
    app.run("read", "answer:22", "--format", "json")
    first, second = app.requests
    assert "saved-example" in first.headers["cookie"]
    assert second.headers["cookie"] == "z_c0=browser-example"
    assert "x-xsrftoken" not in second.headers


@pytest.mark.parametrize("mode", ["anonymous", "browser", "env", "prompt"])
def test_explicit_web_auth_bypasses_saved_credentials(app, monkeypatch, mode):
    monkeypatch.setenv("ZHIVAULT_Z_C0", "env-example")
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(auth.getpass, "getpass", lambda *_: "prompt-example")
    cookie = SimpleNamespace(
        domain=".zhihu.com",
        path="/",
        name="z_c0",
        value="browser-example",
        expires=None,
        is_expired=lambda: False,
    )
    monkeypatch.setattr(sys.modules["browser_cookie3"], "chrome", lambda **_: [cookie])
    app.replies.append(ANSWER)
    app.run("read", "answer:22", "--auth", mode, "--format", "json")
    app.read.assert_not_called()
    (req,) = app.requests
    assert req.headers.get("cookie") == (None if mode == "anonymous" else f"z_c0={mode}-example")
    assert "x-xsrftoken" not in req.headers


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("mode", ["auto", "saved"])
def test_rejected_saved_session_never_switches_identity_or_retries(app, mode, status):
    app.replies.append(httpx.Response(status, text="saved-example"))
    error = app.run("read", "answer:22", "--auth", mode, "--format", "json", code=1)
    assert str(status) in str(error)
    app.read.assert_called_once()
    (req,) = app.requests
    assert "saved-example" in req.headers["cookie"]


def test_offline_recover_does_not_open_store_or_make_requests(app):
    app.run("recover", "answer:22", "--offline", "--format", "json", code=2)
    app.read.assert_not_called()
    assert not app.requests


@pytest.mark.parametrize("use_keychain", [True, False])
def test_default_search_and_question_list_keep_official_route(app, monkeypatch, use_keychain):
    if not use_keychain:
        monkeypatch.setenv("ZHIVAULT_ACCESS_SECRET", "api-example")
    secret = Mock(return_value="api-example")
    monkeypatch.setattr(client, "access_secret", secret)
    options = ["--format", "json"] + (["--keychain"] if use_keychain else [])
    app.replies.extend([{"Code": 0, "Data": {"Items": [], "Paging": {"IsEnd": True}}}] * 2)
    app.run("search", "测试", *options)
    app.run("read", "question:11", *options, code=2)
    app.read.assert_not_called()
    assert len(app.requests) == 2
    for req in app.requests:
        assert req.url.host == "developer.zhihu.com"
        assert req.headers["authorization"] == "Bearer api-example"
        assert "cookie" not in req.headers and "x-xsrftoken" not in req.headers
