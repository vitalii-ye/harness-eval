"""ChatGPT subscription access for isolated trials.

The login stays on the host. The trial container gets a placeholder token and an internal Docker
network whose only exit is a relay to the proxy below. The proxy swaps in the real credentials.
"""
import asyncio
import base64
import json
import os
import secrets
import socket
import tempfile
import threading
import time
import webbrowser
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

import httpx2
import uvicorn
from pydantic_ai.exceptions import ModelAPIError, UserError
from pydantic_ai.providers.openai_codex import (OpenAICodexCredentials, OpenAICodexCredentialSource,
                                                OpenAICodexOAuthFlow, OpenAICodexProvider)
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from .sandbox import AGENT, docker

UPSTREAM = "https://chatgpt.com/backend-api/codex/responses"
LOGIN_HINT = "Run: uv run eval login"
RELAY_PORT = 8080
# The provider sets credentials and originator. The rest belongs to the container's own connection.
DROPPED = {"authorization", "chatgpt-account-id", "originator", "host", "connection", "content-length",
           "transfer-encoding", "accept-encoding", "cookie"}
RETURNED = {"content-type", "content-encoding", "retry-after", "retry-after-ms"}


def auth_path():
    home = os.environ.get("HARNESS_CODEX_HOME") or Path.home() / ".codex-harness"
    return Path(home).expanduser() / "auth.json"


class CodexAuthFile(OpenAICodexCredentialSource):
    """A `codex login` file. Kept separate from the normal Codex login so token rotation cannot clash."""

    def __init__(self, path):
        self.path = path

    def read(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise RuntimeError(f"No ChatGPT login for evaluations at {self.path}. {LOGIN_HINT}") from None
        except (OSError, ValueError):
            raise RuntimeError(f"Unreadable ChatGPT login at {self.path}. {LOGIN_HINT}") from None

    async def load(self):
        try:
            return OpenAICodexCredentials.from_codex_cli_auth(self.read())
        except UserError:
            raise RuntimeError(f"Invalid ChatGPT login at {self.path}. {LOGIN_HINT}") from None

    async def save(self, credentials):
        data = self.read() if self.path.is_file() else {"auth_mode": "chatgpt"}
        data.setdefault("tokens", {}).update(access_token=credentials.access_token,
                                             refresh_token=credentials.refresh_token,
                                             account_id=credentials.account_id)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # mkstemp creates a private file and replace() makes the swap atomic.
        handle, tmp = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(data, stream, indent=2)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def login():
    async def run():
        flow = OpenAICodexOAuthFlow()
        url = flow.authorization_url()
        print("Sign in with ChatGPT in the browser. If it does not open, visit:\n" + url, flush=True)
        webbrowser.open(url)
        async with asyncio.timeout(600):
            credentials = await flow.exchange_code_from_callback()
        await CodexAuthFile(auth_path()).save(credentials)

    try:
        asyncio.run(run())
    except TimeoutError:
        raise RuntimeError("Login timed out after 10 minutes") from None
    except (UserError, ModelAPIError) as error:
        raise RuntimeError(f"Login failed: {error}") from None
    print("Saved the evaluation login to", auth_path())


def placeholder_token():
    # Pi reads an account ID from the token, so the placeholder is JWT-shaped. The nonce makes it
    # a per-run password for the proxy, which other processes on this computer could also reach.
    claims = {"https://api.openai.com/auth": {"chatgpt_account_id": "eval-placeholder"},
              "exp": int(time.time()) + 7 * 86400, "nonce": secrets.token_urlsafe(32)}
    return ".".join(base64.b64encode(json.dumps(part).encode()).decode().rstrip("=")
                    for part in ({"alg": "none"}, claims)) + ".placeholder"


class Proxy:
    """Forwards one endpoint to Codex from a background thread. `transport` replaces the network in tests."""

    def __init__(self, transport=None):
        self.token = placeholder_token()
        self.statuses = Counter()
        self.error = None
        self._transport = transport
        self._source = CodexAuthFile(auth_path())

    async def _forward(self, request):
        given = request.headers.get("authorization", "")
        if not secrets.compare_digest(given.encode(), f"Bearer {self.token}".encode()):
            return JSONResponse({"error": {"message": "Invalid evaluation token"}}, 403)
        headers = {k: v for k, v in request.headers.items() if k not in DROPPED}
        outgoing = self._client.build_request("POST", UPSTREAM, headers=headers, content=await request.body())
        try:
            response = await self._client.send(outgoing, stream=True)
        except httpx2.TransportError as error:
            self.statuses["unreachable"] += 1
            return JSONResponse({"error": {"message": f"Codex unreachable: {type(error).__name__}"}}, 502)
        except (ModelAPIError, UserError, RuntimeError) as error:
            # Details stay on the host. The container only learns that the login failed.
            self.error = str(error)
            self.statuses["login"] += 1
            return JSONResponse({"error": {"message": "The host could not use its ChatGPT login"}}, 401)
        self.statuses[str(response.status_code)] += 1
        return StreamingResponse(response.aiter_raw(), response.status_code,
                                 {k: v for k, v in response.headers.items() if k in RETURNED},
                                 background=BackgroundTask(response.aclose))

    def __enter__(self):
        asyncio.run(self._source.load())  # Fail before any container starts.
        self._client = httpx2.AsyncClient(timeout=httpx2.Timeout(600, connect=15), transport=self._transport)
        # The provider attaches its credentials to this client, for the HTTPS Codex origin only.
        self._provider = OpenAICodexProvider(credential_source=self._source, http_client=self._client)
        app = Starlette(routes=[Route("/codex/responses", self._forward, methods=["POST"])])
        self._server = uvicorn.Server(uvicorn.Config(app, log_level="critical", access_log=False, ws="none",
                                                     lifespan="off", timeout_graceful_shutdown=2))
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.port = self._socket.getsockname()[1]
        self._thread = threading.Thread(target=self._server.run, kwargs={"sockets": [self._socket]}, daemon=True)
        self._thread.start()
        while not self._server.started:
            if not self._thread.is_alive():
                raise RuntimeError("The Codex proxy did not start")
            time.sleep(0.02)
        return self

    def __exit__(self, *exc):
        self._server.should_exit = True
        self._thread.join(15)
        self._socket.close()

    @contextmanager
    def network(self, image):
        """An internal network whose only reachable service is a relay to this proxy."""
        name = "pi-eval-" + secrets.token_hex(6)
        script = (f"require('net').createServer(c=>{{const u=require('net').connect({self.port},'host.docker.internal');"
                  "for(const s of [c,u])s.on('error',()=>{c.destroy();u.destroy()});c.pipe(u).pipe(c)})"
                  f".listen({RELAY_PORT})")
        docker("network", "create", "--internal",
               "-o", "com.docker.network.bridge.gateway_mode_ipv4=isolated", name)
        relay = None
        try:
            relay = docker("run", "-d", "--init", "--read-only", "--cap-drop=ALL", "--memory=128m", "--pids-limit=64",
                           "--add-host=host.docker.internal:host-gateway", "--entrypoint", "node", image,
                           "-e", script).stdout.decode().strip()
            docker("network", "connect", "--alias", "relay", name, relay)
            yield name
        finally:
            if relay:
                docker("rm", "-f", relay, check=False)
            docker("network", "rm", name, check=False)

    def configure(self, cid):
        """Point the harness's `openai` models at the proxy, using the pinned Pi's own Codex catalog."""
        script = """
import {readFileSync, writeFileSync} from 'node:fs';
import {OPENAI_CODEX_MODELS} from '/opt/pi/node_modules/@earendil-works/pi-ai/dist/providers/openai-codex.models.js';
const {agent, url, token} = JSON.parse(readFileSync(0, 'utf8'));
const {roles} = JSON.parse(readFileSync(agent + '/harness/models.json', 'utf8'));
const models = [...new Set(Object.values(roles).map(role => role.model))].map(id => {
  if (!OPENAI_CODEX_MODELS[id]) { console.error('missing:' + id); process.exit(3); }
  const {provider, baseUrl, ...model} = OPENAI_CODEX_MODELS[id];
  return model;
});
writeFileSync(agent + '/models.json', JSON.stringify({providers: {openai: {
  baseUrl: url, api: 'openai-codex-responses', apiKey: token, models}}}));
const settings = JSON.parse(readFileSync(agent + '/settings.json', 'utf8'));
writeFileSync(agent + '/settings.json', JSON.stringify({...settings, transport: 'sse'}, null, 2));
"""
        data = json.dumps({"agent": AGENT, "url": f"http://relay:{RELAY_PORT}", "token": self.token}).encode()
        result = docker("exec", "-i", cid, "node", "--input-type=module", "-e", script, data=data, check=False)
        if result.returncode:
            missing = result.stderr.decode(errors="replace").strip()
            raise RuntimeError("Not available on the Codex subscription: " + missing.removeprefix("missing:")
                               if result.returncode == 3 else "Could not configure Pi for Codex")
