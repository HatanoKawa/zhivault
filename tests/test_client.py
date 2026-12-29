"""All fixtures are synthetic. Never query a browser, a real keychain or the network."""

import sys
from types import SimpleNamespace

import httpx
import pytest

from zhivault import auth
from zhivault.client import Client
from zhivault.models import Target, VaultError

Q = Target("question", "2000000000000000001")
A = Target("answer", "2000000000000000999", Q.id)
QUESTION = {"type": "question", "id": int(Q.id), "title": "为什么？", "detail": ""}
ANSWER = {
    "type": "answer",
    "id": int(A.id),
    "question": QUESTION,
    "content": "<p>第一页</p><p>第二页</p>",
    "author": {"name": "作者"},
    "excerpt": "<em>第一</em>页…",
    "created_time": 100,
    "updated_time": 200,
}
ITEM = {"ContentType": "answer", "Url": A.url + "?ref=x", "Summary": "一句  摘要…"}


@pytest.fixture
def network(monkeypatch):
    for key in ("ZHIVAULT_ACCESS_SECRET", "ZHIVAULT_Z_C0", "ZHIVAULT_XSRF"):
        monkeypatch.delenv(key, raising=False)
    state = SimpleNamespace(requests=[], replies=[])

    def send(request):
        state.requests.append(request)
        assert request.method == "GET" and request.url.scheme == "https"
        reply = state.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    real = httpx.Client

    def session(**kwargs):
        assert not kwargs["follow_redirects"] and not kwargs["trust_env"]
        return real(transport=httpx.MockTransport(send), **kwargs)

    monkeypatch.setattr(httpx, "Client", session)
    return state


def official(items, paging=None):
    return {"Code": 0, "Data": {"Items": items, "Paging": paging or {"IsEnd": True}}}


def test_fetch_preserves_exact_answer_id_and_html(network):
    network.replies.append(ANSWER)
    with Client() as client:
        obj = client.fetch(Target.parse(A.id))
    (req,) = network.requests
    assert req.url.host == "www.zhihu.com" and req.url.path == "/api/v4/answers/" + A.id
    assert "cookie" not in req.headers and "authorization" not in req.headers
    assert (obj["question_id"], obj["id"], obj["url"]) == (Q.id, A.id, A.url)
    assert (obj["title"], obj["author"], obj["created"], obj["updated"]) == (
        "为什么？",
        "作者",
        100,
        200,
    )
    assert obj["content_html"] == ANSWER["content"] and obj["coverage"] == "unknown"


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "question"},
        {"id": int(A.id) + 1},
        {"question": {"id": 1}},
        {"question": None},
        {"is_deleted": True},
        {"is_preview": True},
        {"is_locked": True},
        {"is_truncated": True},
        {"is_full_content": False},
        {"content": None},
        {"content": "<script>not a body</script>"},
        {"content": "<p> </p>"},
        {"content": ["wrong"]},
    ],
)
def test_bad_details_never_use_excerpt(network, bad):
    network.replies.append({**ANSWER, **bad})
    with Client() as client, pytest.raises(VaultError):
        client.fetch(A)


@pytest.mark.parametrize(
    "markup",
    [
        '<a class="video-box" data-lens-id="234"></a>',
        '<iframe src="https://media.example/player"></iframe>',
    ],
)
def test_video_only_answer(network, markup):
    network.replies.append({**ANSWER, "content": markup})
    with Client() as client:
        assert client.fetch(A)["content_html"] == markup
    assert len(network.requests) == 1


def test_media_only_article_and_env_headers(monkeypatch, network):
    monkeypatch.setenv("ZHIVAULT_Z_C0", "session-example")
    monkeypatch.setenv("ZHIVAULT_XSRF", "xsrf-example")
    article = Target("article", "123")
    data = {"type": "article", "id": 123, "title": "图", "content": '<img src="image.png">'}
    network.replies.append(data)
    with Client(auth="env") as client:
        obj = client.fetch(article)
    (req,) = network.requests
    assert str(req.url) == "https://zhuanlan.zhihu.com/api/articles/123"
    assert req.headers["Cookie"] == "z_c0=session-example; _xsrf=xsrf-example"
    assert req.headers["x-xsrftoken"] == "xsrf-example"
    assert obj["question_id"] is None and obj["content_html"] == data["content"]


def test_web_question_and_paging(network):
    network.replies.extend(
        [
            QUESTION,
            {
                "paging": {"is_end": False, "totals": 70, "next": "?offset=15&limit=5"},
                "data": [ANSWER],
            },
        ]
    )
    with Client() as client:
        obj = client.fetch(Q, offset=10, limit=5)
    assert obj["content_html"] == ""
    (row,) = obj["answers"]
    assert row["url"] == A.url and row["summary"] == "第一页…" and "content" not in row
    assert obj["paging"]["next_offset"] == 15
    assert network.requests[1].url.params["offset"] == "10"


def test_web_question_wrong_parent(network):
    network.replies.extend(
        [
            QUESTION,
            {
                "paging": {"is_end": True},
                "data": [{**ANSWER, "question": {"id": 123}}],
            },
        ]
    )
    with Client() as client, pytest.raises(VaultError):
        client.fetch(Q)


def test_web_search_dedup_and_type_filter(network):
    network.replies.append(
        {
            "data": [
                {"type": "ad"},
                {"object": QUESTION},
                {"object": ANSWER},
                {"object": ANSWER},
            ]
        }
    )
    with Client() as client:
        result = client.search("搜索词", "answer", 3)
    assert len(result) == 1 and result[0]["summary"] == "第一页…"
    assert network.requests[0].url.params["q"] == "搜索词"


def test_official_search_and_question_never_present_body(monkeypatch, network):
    monkeypatch.setenv("ZHIVAULT_ACCESS_SECRET", "api-example")
    network.replies.extend(
        [
            official(
                [
                    {
                        "ContentType": "Article",
                        "Url": "https://zhuanlan.zhihu.com/p/31?ref=x",
                        "AuthorName": "作者",
                        "ContentText": "摘要",
                        "Title": "文章",
                    },
                    {"ContentType": "Article", "Url": "https://other.test/p/1"},
                    ITEM,
                ]
            ),
            official([ITEM]),
        ]
    )
    with Client() as client:
        (row,) = client.search("测试", "article", 10)
        q = client.fetch(Q)
    assert row["id"] == "31" and row["author"] == "作者" and row["summary"] == "摘要"
    assert q["coverage"] == "summary" and q["content_html"] is None
    assert q["answers"][0]["url"] == A.url
    assert network.requests[0].url.path == "/api/v1/content/zhihu_search"


def test_summary_requires_matching_url_and_follows_next_offset(monkeypatch, network):
    monkeypatch.setenv("ZHIVAULT_ACCESS_SECRET", "api-example")
    network.replies.extend(
        [
            official(
                [
                    {**ITEM, "ContentToken": A.id, "Url": A.url + "9"},
                    {**ITEM, "Url": A.url.replace(Q.id, "1")},
                    {**ITEM, "Url": A.url.replace("www.zhihu.com", "example.com")},
                ],
                {"IsEnd": False, "NextOffset": 21},
            ),
            official([], {"IsEnd": False, "NextOffset": 48}),
            official([{**ITEM, "ContentToken": "unrelated"}]),
        ]
    )
    with Client() as client:
        row = client.summary(A, pages=3)
    assert row["summary"] == ITEM["Summary"] and row["coverage"] == "summary"
    assert row["offset"] == 48 and "content_html" not in row
    assert [r.url.params["Offset"] for r in network.requests] == ["0", "21", "48"]
    assert all(r.url.params["QuestionUrl"] == Q.url for r in network.requests)


@pytest.mark.parametrize("paging", [{"IsEnd": False}, {"IsEnd": False, "NextOffset": 0}])
def test_official_paging_failure(monkeypatch, network, paging):
    monkeypatch.setenv("ZHIVAULT_ACCESS_SECRET", "api-example")
    network.replies.append(official([], paging))
    with Client() as client, pytest.raises(VaultError, match="偏移量"):
        client.summary(A, pages=4)
    assert len(network.requests) == 1


def test_web_and_official_credentials_never_mix(monkeypatch, network):
    monkeypatch.setenv("ZHIVAULT_Z_C0", "session-example")
    monkeypatch.setenv("ZHIVAULT_ACCESS_SECRET", "api-example")
    network.replies.extend(
        [
            httpx.Response(
                200, json=ANSWER, headers={"set-cookie": "other=example; Domain=.zhihu.com; Path=/"}
            ),
            official([]),
        ]
    )
    with Client(auth="env") as client:
        client.fetch(A)
        assert client.summary(A) is None
    web, api = network.requests
    assert "cookie" in web.headers and "authorization" not in web.headers
    assert api.url.host == "developer.zhihu.com" and "cookie" not in api.headers
    assert api.headers["authorization"] == "Bearer api-example"
    assert api.headers["x-request-timestamp"].isdigit()


@pytest.mark.parametrize(
    "path",
    [
        "//other.test",
        "/api/v4/../../etc",
        "https://www.zhihu.com/api/v4/test",
        "/api/v4/foo?key",
        "/api/v4/%2e%2e",
        "/api/v4/foo#fragment",
    ],
)
def test_get_json_rejects_unsafe_paths(network, path):
    with Client() as client, pytest.raises(VaultError):
        client.get_json(path, {})
    assert not network.requests


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(302, headers={"location": "https://example.test/private"}),
        httpx.Response(403, text="private"),
        httpx.Response(404),
        httpx.Response(429),
        httpx.Response(200, text="<html>private</html>"),
        httpx.Response(200, headers={"content-type": "application/json"}, text="private"),
        {"error": {"message": "private"}},
        httpx.ConnectError("private"),
        httpx.ReadTimeout("private"),
    ],
)
def test_errors_are_safe_and_never_retried(network, reply):
    network.replies.append(reply)
    with Client() as client, pytest.raises(VaultError) as error:
        client.fetch(A)
    assert len(network.requests) == 1
    assert "private" not in str(error.value)


def test_keychain_only_when_selected(monkeypatch, network):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        assert kwargs["capture_output"]
        return SimpleNamespace(stdout=b"api-example\n")

    monkeypatch.setattr(auth.subprocess, "run", run)
    monkeypatch.setattr(auth.sys, "platform", "darwin")
    with Client() as client, pytest.raises(VaultError):
        client.summary(A)
    assert not calls
    network.replies.append(official([]))
    with Client(keychain=True) as client:
        assert client.summary(A) is None
    assert len(calls) == 1 and "zhihu-mcp" in calls[0] and "codex" in calls[0]


def test_browser_explicit_scoped_and_lazy(monkeypatch, network):
    calls = []

    def cookie(domain, value):
        return SimpleNamespace(
            domain=domain, path="/", name="z_c0", value=value, is_expired=lambda: False
        )

    def chrome(*, domain_name):
        calls.append(domain_name)
        assert module.tempfile is None
        return [cookie(".zhihu.com", "session-example"), cookie(".zhihu.com.invalid", "other")]

    module = SimpleNamespace(chrome=chrome, tempfile=object())
    monkeypatch.setitem(sys.modules, "browser_cookie3", module)
    network.replies.extend([ANSWER, ANSWER, ANSWER])
    with Client() as anon:
        anon.fetch(A)
    assert not calls
    with Client(auth="browser") as client:
        client.fetch(A)
        client.fetch(A)
    assert calls == [".zhihu.com"] and module.tempfile is not None
    assert network.requests[-1].headers["Cookie"] == "z_c0=session-example"


def test_invalid_auth_never_sent(monkeypatch, network):
    monkeypatch.setenv("ZHIVAULT_Z_C0", "private;other=x")
    with Client(auth="env") as client, pytest.raises(VaultError) as error:
        client.fetch(A)
    assert "private" not in str(error.value)
    assert not network.requests


def test_metadata_only_archive_never_requests_list_or_spends_quota(monkeypatch, network):
    monkeypatch.setenv("ZHIVAULT_ACCESS_SECRET", "api-example")
    network.replies.append(QUESTION)
    with Client() as client:
        row = client.fetch(Q, include_answers=False)
    assert "answers" not in row and row["title"] == QUESTION["title"]
    assert len(network.requests) == 1
    assert network.requests[0].url.host == "www.zhihu.com"


def test_question_only_list_available(network):
    network.replies.extend(
        [
            httpx.Response(403),
            {"paging": {"is_end": True}, "data": [ANSWER]},
        ]
    )
    with Client() as client:
        row = client.fetch(Q)
    assert row["coverage"] == "summary" and row["content_html"] is None
    assert row["answers"][0]["id"] == A.id
    assert row["warnings"] and row["paging"]["is_end"]


def test_question_only_metadata_available(network):
    network.replies.extend([QUESTION, httpx.Response(403)])
    with Client() as client:
        row = client.fetch(Q)
    assert row["title"] == QUESTION["title"] and row["coverage"] == "unknown"
    assert row["warnings"] and row["paging"] is None


def test_question_metadata_failure_never_retries_rate_limit(network):
    network.replies.append(httpx.Response(429))
    with Client() as client, pytest.raises(VaultError, match="429"):
        client.fetch(Q)
    assert len(network.requests) == 1


def test_browser_cancel_restores_library_state(monkeypatch, network):
    def cancel(**_kwargs):
        raise KeyboardInterrupt

    original = object()
    module = SimpleNamespace(chrome=cancel, tempfile=original)
    monkeypatch.setitem(sys.modules, "browser_cookie3", module)
    with Client(auth="browser") as client, pytest.raises(VaultError, match="取消"):
        client.fetch(A)
    assert module.tempfile is original
    assert not network.requests


def test_web_search_failure_suggests_official_without_retry(network):
    network.replies.append(httpx.Response(400, text="private"))
    with Client() as client, pytest.raises(VaultError, match="--keychain"):
        client.search("关键词", "all", 3)
    assert len(network.requests) == 1


def test_official_quota_is_reported_without_web_fallback(monkeypatch, network):
    monkeypatch.setenv("ZHIVAULT_ACCESS_SECRET", "api-example")
    network.replies.append({"Code": 30001, "Message": "private"})
    with Client() as client, pytest.raises(VaultError, match="额度") as error:
        client.summary(A, pages=3)
    assert "private" not in str(error.value) and len(network.requests) == 1


def test_proxy_environment_requires_explicit_opt_in(monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy"):
        monkeypatch.setenv(name, "unsupported://name:private@invalid.test")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    with Client():
        pass
    with pytest.raises(VaultError, match="代理") as error:
        Client(proxy=True)
    assert "private" not in str(error.value)
