import asyncio
import base64
import io
import json
import subprocess
import tarfile
import time

import httpx2
import pytest

from pi_eval import codex, evaluate, sandbox


def jwt(name, lifetime=3600):
    claims = base64.urlsafe_b64encode(json.dumps({"exp": int(time.time()) + lifetime}).encode()).decode()
    return f"{name}.{claims.rstrip('=')}.sig"


@pytest.fixture
def login(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_CODEX_HOME", str(tmp_path))
    path = tmp_path / "auth.json"

    def write(access):
        path.write_text(json.dumps({"auth_mode": "chatgpt", "tokens": {
            "id_token": "id", "access_token": access, "refresh_token": "old-refresh", "account_id": "account"}}))
        return path
    return write


def streamed(text, **headers):
    # A real upstream body arrives as a stream; a preloaded mock body cannot be streamed again.
    async def body():
        yield text.encode()
    return httpx2.Response(200, headers=headers, content=body())


def post(proxy, token=None, path="/codex/responses", **kwargs):
    return httpx2.post(f"http://127.0.0.1:{proxy.port}{path}", content=b"body", timeout=10, headers={
        "authorization": f"Bearer {token or proxy.token}", "chatgpt-account-id": "eval-placeholder",
        "session-id": "s1", "content-encoding": "zstd"}, **kwargs)


def test_proxy_swaps_credentials_and_forwards_only_codex(login):
    access = jwt("real")
    login(access)
    seen = []

    async def upstream(request):
        seen.append(request)
        return streamed("data: hi\n\n", **{"content-type": "text/event-stream", "set-cookie": "private=1"})

    with codex.Proxy(httpx2.MockTransport(upstream)) as proxy:
        assert post(proxy, "wrong").status_code == 403
        assert post(proxy, path="/codex/other").status_code == 404
        assert not seen
        response = post(proxy)
        assert response.text == "data: hi\n\n" and "set-cookie" not in response.headers
        assert proxy.statuses == {"200": 1}
    request = seen[0]
    assert str(request.url) == codex.UPSTREAM and request.content == b"body"
    assert request.headers["authorization"] == "Bearer " + access
    assert request.headers["chatgpt-account-id"] == "account"
    assert request.headers["session-id"] == "s1" and request.headers["content-encoding"] == "zstd"


def test_expired_login_is_refreshed_and_saved(login):
    path = login(jwt("old", -60))
    fresh = jwt("new")

    async def upstream(request):
        if request.url.host == "auth.openai.com":
            assert b"old-refresh" in request.content
            return httpx2.Response(200, json={"access_token": fresh, "refresh_token": "new-refresh"})
        assert request.headers["authorization"] == "Bearer " + fresh
        return streamed("ok")

    with codex.Proxy(httpx2.MockTransport(upstream)) as proxy:
        assert post(proxy).status_code == 200
    data = json.loads(path.read_text())
    assert data["tokens"] == {"id_token": "id", "access_token": fresh, "refresh_token": "new-refresh",
                              "account_id": "account"}
    assert data["auth_mode"] == "chatgpt" and [p.name for p in path.parent.iterdir()] == ["auth.json"]


def test_rejected_login_is_reported_on_the_host_only(login):
    login(jwt("old", -60))

    async def upstream(request):
        if request.url.host == "auth.openai.com":
            return httpx2.Response(400, json={"error": "invalid_grant", "error_description": "private detail"})
        return httpx2.Response(401)

    with codex.Proxy(httpx2.MockTransport(upstream)) as proxy:
        response = post(proxy)
        assert response.status_code == 401 and "private" not in response.text
        assert "private detail" in proxy.error


def test_missing_or_invalid_login_fails_before_any_run(login, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(evaluate, "JOBS", tmp_path / "jobs")
    monkeypatch.setattr(evaluate.shutil, "which", lambda _: "docker")
    monkeypatch.setattr(evaluate, "docker", lambda *a, **kw: subprocess.CompletedProcess([], 0))
    assert evaluate.main(["run", "runs", "--codex"]) == 2
    assert "eval login" in capsys.readouterr().err
    login("")
    assert evaluate.main(["run", "runs", "--codex"]) == 2
    assert not (tmp_path / "jobs").exists()


def test_login_file_is_created(login, tmp_path):
    source = codex.CodexAuthFile(tmp_path / "new" / "auth.json")
    asyncio.run(source.save(codex.OpenAICodexCredentials(access_token="a", refresh_token="r", account_id="c")))
    assert asyncio.run(source.load()).refresh_token == "r"


@pytest.mark.parametrize("item,trials", [
    ({"status": "incomplete", "upstream": {"429": 1}, "error": "limit"}, 1),
    ({"status": "incomplete", "upstream": {"200": 1}, "provider_error": True}, 1),
    ({"status": "fail", "upstream": {"200": 9, "429": 1}}, 3)])
def test_series_stops_at_the_usage_limit(login, tmp_path, monkeypatch, item, trials):
    login(jwt("real"))
    monkeypatch.setattr(evaluate, "JOBS", tmp_path / "jobs")
    monkeypatch.setattr(evaluate.shutil, "which", lambda _: "docker")
    monkeypatch.setattr(evaluate, "docker", lambda *a, **kw: subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(evaluate, "snapshot", lambda *a: {})
    seen = []
    monkeypatch.setattr(evaluate, "trial", lambda *a: seen.append(a) or dict(item))
    assert evaluate.main(["run", "runs", "--repeat", "3", "--codex"]) == 1
    assert len(seen) == trials
    assert evaluate.history()[0]["mode"] == "docker-codex"


def test_transcripts_keep_only_regular_jsonl(tmp_path, monkeypatch):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, kind in [("a/session.jsonl", tarfile.REGTYPE), ("notes.txt", tarfile.REGTYPE),
                           ("link.jsonl", tarfile.SYMTYPE)]:
            info = tarfile.TarInfo(name)
            info.type, info.linkname = kind, "/etc/passwd" if kind == tarfile.SYMTYPE else ""
            archive.addfile(info, io.BytesIO())
    monkeypatch.setattr(sandbox, "docker", lambda *a: subprocess.CompletedProcess([], 0, stdout=buffer.getvalue()))
    sandbox.keep_transcripts("cid", tmp_path / "out")
    assert [p.name for p in (tmp_path / "out").rglob("*") if p.is_file()] == ["session.jsonl"]
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        archive.addfile(tarfile.TarInfo("../evil.jsonl"), io.BytesIO())
    with pytest.raises(tarfile.TarError):
        sandbox.keep_transcripts("cid", tmp_path / "out")
    assert not (tmp_path / "evil.jsonl").exists()
