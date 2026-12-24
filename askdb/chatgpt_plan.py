"""Answer on the user's own ChatGPT plan, with OpenAI's "Sign in with ChatGPT" for open-source apps.

    python -m askdb.chatgpt_plan login     # opens the browser; you approve there
    python -m askdb.chatgpt_plan status
    python -m askdb.chatgpt_plan models
    python -m askdb.chatgpt_plan logout

No API key and no client secret are involved. The first sign-in registers this installation as an
agent of your ChatGPT account (you name and approve it in the browser) and, if you allow it, lets
it send model requests that count against your plan. Requests go to the public Responses API with
a short-lived token; nothing here touches ChatGPT's private endpoints or another tool's login.

This flow is for an app a person runs for themselves, on their own machine. OpenAI's Sign in with
ChatGPT Terms (https://openai.com/policies/sign-in-with-chatgpt-terms/) apply to it: a sign-in may
only serve the person who signed in, tokens stay on that person's machine, and automated runs need
their express go-ahead. A shared or hosted deployment needs an API key, or OpenAI's approval.

The credentials are kept in ~/.config/ask-your-database/chatgpt.json (ASKDB_CHATGPT_HOME moves it),
readable by the owner only. Treat that file like a password.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

try:  # advisory lock between processes; not available on Windows
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

APP_NAME = "Ask Your Database"
RESOURCE = "https://api.openai.com/v1"  # what the token is for; also its audience
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
REGISTRATION_CLIENT = "dynamic_agent_client"
CALLBACK_PATH = "/auth/callback"
CALLBACK_PORTS = range(1455, 1461)
_SIGNING = {"RS256", "RS384", "RS512", "PS256", "ES256", "ES384"}  # never "none" or a shared-secret algorithm
_REFRESH_MARGIN = 300  # seconds before expiry at which a new access token is fetched
_SIGN_IN_AGAIN = {
    "invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
    "refresh_token_invalidated", "refresh_token_reused",
}
USAGE_URL = "https://chatgpt.com/settings/usage"
_TRY_LATER = {"subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"}
_DEFAULT_TIERS = ("-sol", "-terra")  # middle tiers of the current model family, in order of preference
_SIGN_IN_REFUSED = "ChatGPT did not accept the saved sign-in. Run: python -m askdb.chatgpt_plan login"
USAGE_HINT = f"Manage usage in your ChatGPT settings: {USAGE_URL}"
_MESSAGES = {
    "subscription_sharing_usage_limit_exceeded": f"Usage limit reached. Review your plan or this app's limit in ChatGPT settings: {USAGE_URL}",
    "subscription_sharing_user_not_eligible": "ChatGPT plan usage is not available for this account or workspace. Use an API key instead.",
    "subscription_sharing_usage_unavailable": "ChatGPT plan usage could not be checked just now. Please try again shortly.",
    "subscription_sharing_user_unavailable": "ChatGPT plan usage could not be checked just now. Please try again shortly.",
    "subscription_sharing_invalid_user": _SIGN_IN_REFUSED,
    "subscription_sharing_unsupported_capability": "ChatGPT plan usage does not support this request or model. See: python -m askdb.chatgpt_plan models",
}


@dataclass(frozen=True)
class Endpoints:
    """Where OpenAI's services are. Tests point these at a stand-in server."""

    issuer: str = "https://auth.openai.com"
    authorize: str = "https://auth.openai.com/api/accounts/authorize"
    token: str = "https://auth.openai.com/api/accounts/oauth/token"
    discovery: str = "https://auth.openai.com/.well-known/openid-configuration"
    api: str = RESOURCE


class PlanError(RuntimeError):
    """A request on the ChatGPT plan failed. ``user_message`` is safe and useful to show as it is."""

    def __init__(self, message: str, code: str | None = None, status: int | None = None) -> None:
        super().__init__(message)
        self.code, self.status, self.user_message = code, status, message


class NotSignedIn(PlanError):
    """There is no usable sign-in. The user has to run the login command."""


# --- the credential file -----------------------------------------------------------------------------

class Store:
    def __init__(self, folder: Path | str | None = None) -> None:
        self.folder = Path(folder or os.environ.get("ASKDB_CHATGPT_HOME") or Path.home() / ".config" / "ask-your-database")
        self.path = self.folder / "chatgpt.json"

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def save(self, data: dict[str, Any]) -> None:
        """Write the whole record at once, readable by the owner only, never half-written."""
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.folder / f".chatgpt.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(handle, "w") as out:
                json.dump(data, out, indent=1)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, self.path)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(temporary)

    @contextlib.contextmanager
    def lock(self):
        """One refresh at a time: a refresh token is replaced each time it is used."""
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.folder / ".lock", "a") as handle:
            if fcntl is not None:
                fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def host_id(self) -> str:
        """An opaque name for this installation, made once. It identifies nobody and proves nothing."""
        data = self.load()
        if not data.get("host_id"):
            data["host_id"] = f"urn:uuid:{uuid.uuid4()}"
            self.save(data)
        return data["host_id"]


def signed_in(store: Store | None = None) -> bool:
    tokens = (store or Store()).load().get("tokens") or {}
    return bool(tokens.get("refresh_token")) and PLAN_SCOPE in tokens.get("scopes", [])


# --- HTTP ----------------------------------------------------------------------------------------------

def _read(request: urllib.request.Request, timeout: float = 30.0) -> tuple[int, Any]:
    """(status, parsed JSON body or {}). Network failures become PlanError; tokens never appear in it."""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https endpoints
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as err:
        status, raw = err.code, err.read()
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise PlanError(f"OpenAI could not be reached ({type(err).__name__}).") from None
    try:
        return status, json.loads(raw.decode("utf-8", "replace")) if raw else {}
    except ValueError:
        return status, {}


def _post_form(url: str, fields: dict[str, str]) -> tuple[int, Any]:
    body = urllib.parse.urlencode(fields).encode()
    headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    return _read(urllib.request.Request(url, data=body, headers=headers, method="POST"))


def _get_json(url: str, token: str | None = None) -> tuple[int, Any]:
    headers = {"Accept": "application/json"} | ({"Authorization": f"Bearer {token}"} if token else {})
    return _read(urllib.request.Request(url, headers=headers))


def _error_code(body: Any) -> str:
    """The error's code, wherever this endpoint puts it."""
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    if isinstance(error, dict):
        return str(error.get("code") or error.get("type") or "")
    return str(error or body.get("code") or "")


# --- sign-in -------------------------------------------------------------------------------------------

class _Callback(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
        target = urllib.parse.urlsplit(self.path)
        if target.path != CALLBACK_PATH:
            self.send_error(404)
            return
        self.server.result = {k: v[0] for k, v in urllib.parse.parse_qs(target.query).items()}  # type: ignore[attr-defined]
        page = f"<html><body style='font-family:sans-serif'><p>{APP_NAME}: you can close this tab and go back to the terminal.</p></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(page.encode())

    def log_message(self, *args: Any) -> None:  # the query holds a one-time code: keep it out of the terminal
        pass


def _listener() -> HTTPServer:
    """A listener on this machine only. The address must be 127.0.0.1, not the name localhost."""
    for port in CALLBACK_PORTS:
        try:
            server = HTTPServer(("127.0.0.1", port), _Callback)
        except OSError:
            continue
        server.result = None  # type: ignore[attr-defined]
        return server
    raise PlanError(f"None of the ports {CALLBACK_PORTS.start} to {CALLBACK_PORTS.stop - 1} is free for the sign-in callback.")


def _verified_identity(id_token: str, client_id: str, nonce: str, endpoints: Endpoints) -> dict[str, Any]:
    """The claims of an ID token whose signature, issuer, audience, expiry and nonce all check out."""
    import jwt

    status, discovery = _get_json(endpoints.discovery)
    if status != 200 or discovery.get("issuer") != endpoints.issuer or not discovery.get("jwks_uri"):
        raise PlanError("OpenAI's sign-in configuration could not be read, so the sign-in was not accepted.")
    status, keys = _get_json(discovery["jwks_uri"])
    if status != 200:
        raise PlanError("OpenAI's signing keys could not be read, so the sign-in was not accepted.")
    try:
        header = jwt.get_unverified_header(id_token)
        algorithms = sorted(_SIGNING & set(discovery.get("id_token_signing_alg_values_supported") or ["RS256"]))
        key = next(k for k in keys.get("keys", []) if k.get("kid") == header.get("kid"))
        claims = jwt.decode(
            id_token,
            jwt.PyJWK(key).key,
            algorithms=algorithms,
            audience=client_id,
            issuer=endpoints.issuer,
            options={"require": ["exp", "iat", "sub"]},
        )
    except (jwt.PyJWTError, StopIteration, ValueError, TypeError) as err:
        raise PlanError(f"The identity returned by the sign-in could not be verified ({type(err).__name__}).") from None
    if not nonce or claims.get("nonce") != nonce:
        raise PlanError("The identity returned by the sign-in does not belong to this sign-in attempt.")
    return claims


def login(
    store: Store | None = None,
    endpoints: Endpoints | None = None,
    open_browser: Any = webbrowser.open,
    timeout_s: float = 300.0,
    new: bool = False,
    say: Any = print,
) -> dict[str, Any]:
    """Sign in through the browser and save the result. Returns {"email", "plan_usage", "registered"}."""
    store, endpoints = store or Store(), endpoints or Endpoints()
    host_id = store.host_id()
    saved = {} if new else (store.load().get("account") or {})
    registering = not saved.get("client_id")

    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    server = _listener()
    redirect_uri = f"http://127.0.0.1:{server.server_address[1]}{CALLBACK_PATH}"
    query = {
        "client_id": REGISTRATION_CLIENT if registering else saved["client_id"],
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "resource": RESOURCE,
        "ext_agent_host_id": host_id,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if registering:
        query["agent_name_hint"] = APP_NAME
    elif (store.load().get("tokens") or {}).get("id_token"):
        query["id_token_hint"] = store.load()["tokens"]["id_token"]  # says which account, proves nothing
    url = f"{endpoints.authorize}?{urllib.parse.urlencode(query)}"

    try:
        say(f"{APP_NAME} will receive your ChatGPT name, email and an account id, to show who is signed in,")
        say(f"and keeps them with the sign-in in {store.path} on this computer only.\n")
        say("Continue with ChatGPT in your browser. If it does not open, visit:\n")
        say(url + "\n")
        with contextlib.suppress(Exception):
            open_browser(url)
        deadline = time.monotonic() + timeout_s
        while server.result is None and time.monotonic() < deadline:  # type: ignore[attr-defined]
            server.timeout = max(0.1, min(1.0, deadline - time.monotonic()))
            server.handle_request()
        result = server.result  # type: ignore[attr-defined]
    finally:
        server.server_close()

    if result is None:
        raise PlanError("No answer came back from the browser in time. Run the login again.")
    if result.get("error"):
        declined = result["error"] == "access_denied"
        raise PlanError("The sign-in was declined in the browser." if declined else f"The sign-in failed: {result['error'][:80]}")
    if not secrets.compare_digest(result.get("state", ""), state) or not result.get("code"):
        raise PlanError("The answer from the browser does not belong to this sign-in attempt. Nothing was saved.")
    issued = result.get("client_id")
    if registering:
        if not issued or issued == REGISTRATION_CLIENT:
            raise PlanError("The registration did not complete: no client was issued. Nothing was saved.")
        client_id = issued
    else:
        if issued and issued != saved["client_id"]:
            raise PlanError("The browser answered for a different registration. Run: python -m askdb.chatgpt_plan login --new")
        client_id = saved["client_id"]

    status, body = _post_form(
        endpoints.token,
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": result["code"],
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "resource": RESOURCE,
        },
    )
    if status != 200 or not body.get("access_token") or not body.get("id_token"):
        raise PlanError(f"The sign-in could not be completed (HTTP {status} {_error_code(body)[:60]}). Run the login again.")
    claims = _verified_identity(body["id_token"], client_id, nonce, endpoints)
    scopes = sorted(set(str(body.get("scope") or "").split()))
    record = store.load()
    record["host_id"] = host_id
    record["account"] = {"client_id": client_id, "sub": claims["sub"], "email": claims.get("email"), "issuer": endpoints.issuer}
    record["tokens"] = {
        "access_token": body["access_token"],
        "refresh_token": body.get("refresh_token"),
        "id_token": body["id_token"],
        "expires_at": time.time() + float(body.get("expires_in") or 3600),
        "earliest_refresh_at": body.get("earliest_refresh_at"),
        "scopes": scopes,
    }
    store.save(record)
    return {"email": claims.get("email"), "plan_usage": PLAN_SCOPE in scopes and bool(body.get("refresh_token")), "registered": registering}


def logout(store: Store | None = None, endpoints: Endpoints | None = None) -> bool:
    """Revoke the sign-in at OpenAI and forget the tokens. Returns whether OpenAI confirmed the revocation.

    The registration and the host id are kept, so a later login reuses them.
    """
    store, endpoints = store or Store(), endpoints or Endpoints()
    with store.lock():
        record = store.load()
        tokens, account = record.pop("tokens", None) or {}, record.get("account") or {}
        confirmed = False
        if tokens.get("refresh_token") and account.get("client_id"):
            with contextlib.suppress(PlanError):
                status, discovery = _get_json(endpoints.discovery)
                if status == 200 and discovery.get("revocation_endpoint"):
                    fields = {"token": tokens["refresh_token"], "token_type_hint": "refresh_token", "client_id": account["client_id"]}
                    confirmed = _post_form(discovery["revocation_endpoint"], fields)[0] == 200
        store.save(record)
    return confirmed


def access_token(store: Store | None = None, endpoints: Endpoints | None = None, force: bool = False) -> str:
    """A valid access token for plan usage, refreshed when it is about to expire."""
    store, endpoints = store or Store(), endpoints or Endpoints()
    with store.lock():
        record = store.load()
        tokens, account = record.get("tokens") or {}, record.get("account") or {}
        if not tokens.get("access_token") or not account.get("client_id"):
            raise NotSignedIn("Not signed in with ChatGPT. Run: python -m askdb.chatgpt_plan login")
        if PLAN_SCOPE not in tokens.get("scopes", []):
            raise NotSignedIn("ChatGPT plan use isn't enabled for this sign-in. Run the login again and allow it, or use an API key.")
        now = time.time()
        fresh = now < float(tokens.get("expires_at") or 0) - _REFRESH_MARGIN
        too_early = now < float(tokens.get("earliest_refresh_at") or 0) and now < float(tokens.get("expires_at") or 0)
        if (fresh and not force) or too_early:
            return tokens["access_token"]
        if not tokens.get("refresh_token"):
            raise NotSignedIn("The ChatGPT sign-in has expired. Run: python -m askdb.chatgpt_plan login")
        status, body = _post_form(
            endpoints.token,
            {"grant_type": "refresh_token", "client_id": account["client_id"], "refresh_token": tokens["refresh_token"], "resource": RESOURCE},
        )
        if status == 200 and body.get("access_token"):
            # The four values change together, and the refresh token is single-use: save before anything else.
            tokens.update(
                access_token=body["access_token"],
                refresh_token=body.get("refresh_token") or tokens["refresh_token"],
                expires_at=time.time() + float(body.get("expires_in") or 3600),
                earliest_refresh_at=body.get("earliest_refresh_at"),
            )
            if body.get("scope"):
                tokens["scopes"] = sorted(set(str(body["scope"]).split()))
            if body.get("id_token"):
                tokens["id_token"] = body["id_token"]
            record["tokens"] = tokens
            store.save(record)
            if PLAN_SCOPE not in tokens["scopes"]:
                raise NotSignedIn("ChatGPT plan use isn't enabled for this sign-in any more. Run the login again.")
            return tokens["access_token"]
        if _error_code(body) in _SIGN_IN_AGAIN:
            record.pop("tokens", None)  # unusable now; the registration stays for the next login
            store.save(record)
            raise NotSignedIn("The ChatGPT sign-in is no longer valid. Run: python -m askdb.chatgpt_plan login")
        raise PlanError(f"The ChatGPT sign-in could not be renewed just now (HTTP {status}). Please try again.")


def models(store: Store | None = None, endpoints: Endpoints | None = None) -> list[str]:
    """The models this account may use on its plan, as the service lists them."""
    endpoints = endpoints or Endpoints()
    status, body = _get_json(f"{endpoints.api}/models", access_token(store, endpoints))
    if status != 200 or not isinstance(body, dict):
        raise PlanError(f"The list of models could not be read (HTTP {status} {_error_code(body)[:60]}).")
    entries = body.get("models") or body.get("data") or []
    listed = [e for e in entries if isinstance(e, dict) and e.get("visibility", "list") == "list"]
    return [str(e.get("slug") or e.get("id")) for e in listed if e.get("slug") or e.get("id")]


def default_model(available: list[str]) -> str:
    """The model to use when none was chosen: the newest middle tier, not the first one listed.

    The list starts with the flagship, which draws on a plan several times faster than the tiers
    below it. Picking a metric from a catalog does not need it, and this is someone's own allowance.
    CHATGPT_MODEL overrides the choice.
    """
    for tier in _DEFAULT_TIERS:
        for name in available:
            if name.endswith(tier):
                return name
    return available[0]


# --- the model provider ------------------------------------------------------------------------------

class ChatGPTPlanLLM:
    """complete(system, user) on the signed-in user's ChatGPT plan."""

    label = "ChatGPT plan"

    def __init__(self, model: str | None = None, store: Store | None = None, endpoints: Endpoints | None = None) -> None:
        self.store, self.endpoints = store or Store(), endpoints or Endpoints()
        self._model = model or os.environ.get("CHATGPT_MODEL") or None
        self._lock = threading.Lock()
        if not signed_in(self.store):
            raise NotSignedIn("Not signed in with ChatGPT, or plan use isn't enabled. Run: python -m askdb.chatgpt_plan login")

    def model(self) -> str:
        with self._lock:
            if not self._model:
                saved = self.store.load().get("model")
                if not saved:
                    available = models(self.store, self.endpoints)
                    if not available:
                        raise PlanError("This ChatGPT account lists no model for plan usage. Set CHATGPT_MODEL.")
                    saved = default_model(available)
                    with self.store.lock():
                        record = self.store.load()
                        record["model"] = saved
                        self.store.save(record)
                self._model = saved
            return self._model

    def complete(self, system: str, user: str) -> str:
        # The plan route accepts a narrow request: no sampling settings, no output cap, nothing stored,
        # always streamed, and the system prompt as "instructions" (a system message is rejected).
        body = {
            "model": self.model(),
            "instructions": system,
            "input": [{"role": "user", "content": user}],
            "store": False,
            "stream": True,
        }
        renewed = False
        for wait in (1.5, 3.0, None):
            try:
                return self._stream(body, access_token(self.store, self.endpoints, force=renewed))
            except PlanError as err:
                # A refused token comes back as HTTP 401 whatever code the body carries (the public API
                # answers "invalid_api_key"), so go by the status. Get a new token once, then stop.
                if (err.status == 401 or err.code == "subscription_sharing_invalid_user") and not renewed:
                    renewed = True
                    continue
                if (err.status == 503 or err.code in _TRY_LATER) and wait is not None:
                    time.sleep(wait)
                    continue
                raise
        raise PlanError("ChatGPT plan usage is not answering. Please try again shortly.")

    def _stream(self, body: dict[str, Any], token: str) -> str:
        request = urllib.request.Request(
            f"{self.endpoints.api}/responses",
            data=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "text/event-stream"},
            method="POST",
        )
        pieces: list[str] = []
        try:
            with urllib.request.urlopen(request, timeout=120.0) as response:  # noqa: S310 - fixed https endpoint
                for raw in response:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:") or line[5:].strip() in ("", "[DONE]"):
                        continue
                    try:
                        event = json.loads(line[5:])
                    except ValueError:
                        continue
                    kind = event.get("type")
                    if kind == "response.output_text.delta":
                        pieces.append(str(event.get("delta", "")))
                    elif kind == "response.completed":  # the only event that means success
                        return "".join(pieces) or _final_text(event)
                    elif kind in ("response.failed", "response.incomplete", "error"):
                        error = (event.get("response") or {}).get("error") or event.get("error") or event
                        code = str(error.get("code") or kind) if isinstance(error, dict) else kind
                        raise PlanError(_MESSAGES.get(code, f"The model did not finish its reply ({code[:60]})."), code)
        except urllib.error.HTTPError as err:
            try:
                detail = json.loads(err.read().decode("utf-8", "replace"))
            except ValueError:
                detail = {}
            code = _error_code(detail) or f"http_{err.code}"
            fallback = _SIGN_IN_REFUSED if err.code == 401 else f"ChatGPT plan usage refused the request (HTTP {err.code} {code[:60]})."
            raise PlanError(_MESSAGES.get(code, fallback), code, err.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise PlanError(f"OpenAI could not be reached ({type(err).__name__}).") from None
        raise PlanError("The reply was cut off before it was complete. Please try again.", "interrupted")


def _final_text(event: dict[str, Any]) -> str:
    """The text of a completed response, for a stream that sent no deltas."""
    parts = []
    for item in (event.get("response") or {}).get("output") or []:
        for content in item.get("content") or [] if isinstance(item, dict) else []:
            if isinstance(content, dict) and content.get("type") == "output_text":
                parts.append(str(content.get("text", "")))
    return "".join(parts)


# --- command line ------------------------------------------------------------------------------------

def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m askdb.chatgpt_plan", description="Use your ChatGPT plan for this app's model requests.")
    parser.add_argument("command", choices=["login", "status", "models", "logout"])
    parser.add_argument("--new", action="store_true", help="register again instead of reusing the saved registration")
    parser.add_argument("--wait", type=float, default=300.0, metavar="SECONDS", help="how long to wait for the browser (default 300)")
    options = parser.parse_args(arguments)
    store = Store()
    try:
        if options.command == "login":
            result = login(store, new=options.new, timeout_s=options.wait, say=lambda text: print(text, flush=True))
            print(f"Signed in as {result['email'] or 'your ChatGPT account'}.")
            if not result["plan_usage"]:
                print("ChatGPT plan use isn't enabled for this sign-in, so questions cannot run on your plan.")
                print("Run the login again and allow plan usage, or set an API key instead.")
                return 1
            print("You're using your ChatGPT plan: eligible usage in this app counts against it.")
            print(USAGE_HINT)
            print("Start the app with: streamlit run app.py")
        elif options.command == "status":
            record = store.load()
            tokens, account = record.get("tokens") or {}, record.get("account") or {}
            if not tokens:
                print("Not signed in." + (" A registration is saved; login will reuse it." if account.get("client_id") else ""))
                return 1
            minutes = max(0, int((float(tokens.get("expires_at") or 0) - time.time()) / 60))
            print(f"Signed in as {account.get('email') or account.get('sub')}.")
            print(f"Plan usage: {'enabled' if PLAN_SCOPE in tokens.get('scopes', []) else 'not enabled'}. Access token valid for {minutes} more minutes; it renews by itself.")
            print(f"Model: {os.environ.get('CHATGPT_MODEL') or record.get('model') or 'chosen at the first question'}")
        elif options.command == "models":
            print("\n".join(models(store)))
        else:
            confirmed = logout(store)
            print("Signed out." + ("" if confirmed else " OpenAI did not confirm the revocation; you can also disconnect the app in ChatGPT settings."))
    except PlanError as err:
        print(err.user_message)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
