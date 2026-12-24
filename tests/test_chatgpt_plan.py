"""Sign in with ChatGPT and answering on the user's ChatGPT plan.

OpenAI's services are replaced by a stand-in server that follows the published contract for
open-source apps: dynamic registration through the authorize endpoint, PKCE, a signed ID token,
rotating refresh tokens, and a Responses route that only accepts the narrow streamed request.
The tests pin this client to that contract. They cannot show that the real service matches it.
"""

import base64
import hashlib
import json
import stat
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from askdb import chatgpt_plan as plan  # noqa: E402
from askdb.agent import ask  # noqa: E402
from askdb.audit import AuditLog  # noqa: E402
from askdb.db import DEFAULT_DB, build_sample_db, connect_readonly  # noqa: E402
from askdb.llm import OfflineDemoLLM, get_llm  # noqa: E402

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ISSUED = "client_issued_123"


class FakeOpenAI:
    """Just enough of auth.openai.com and api.openai.com, with switches for what can go wrong."""

    def __init__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.endpoints = plan.Endpoints(
            issuer=self.base,
            authorize=f"{self.base}/api/accounts/authorize",
            token=f"{self.base}/api/accounts/oauth/token",
            discovery=f"{self.base}/.well-known/openid-configuration",
            api=f"{self.base}/v1",
        )
        self.authorize_queries, self.token_requests, self.responses_requests, self.revoked = [], [], [], []
        self.scope = plan.SCOPES
        self.callback = {}  # overrides for what the "browser" sends back
        self.id_token = {}  # overrides for the ID token: claims, key, algorithm
        self.access, self.refresh, self.serial = None, None, 0
        self.refresh_error = None
        self.reply = "Hello."
        self.mode = "ok"  # ok | limit | cut | incomplete | http429 | http401_once | http401 | http503_twice | hidden_models
        self.failures = 0
        self.lock = threading.Lock()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    # the user in the browser: approve, and let the browser follow the redirect to the app
    def browser(self, url):
        query = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
        self.authorize_queries.append(query)
        self.pending = query
        answer = {"code": "code-1", "state": query["state"], "scope": self.scope}
        if query["client_id"] == plan.REGISTRATION_CLIENT:
            answer["client_id"] = ISSUED
        answer.update(self.callback)
        answer = {k: v for k, v in answer.items() if v is not None}
        target = f"{query['redirect_uri']}?{urllib.parse.urlencode(answer)}"
        threading.Thread(target=lambda: urllib.request.urlopen(target, timeout=10).read(), daemon=True).start()

    def new_tokens(self):
        self.serial += 1
        self.access, self.refresh = f"access-secret-{self.serial}", f"refresh-secret-{self.serial}"
        return {"access_token": self.access, "refresh_token": self.refresh, "token_type": "Bearer", "expires_in": 3600, "scope": self.scope}

    def handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send_json(self, status, body):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):  # noqa: N802
                if self.path == "/.well-known/openid-configuration":
                    self.send_json(200, {"issuer": fake.base, "jwks_uri": f"{fake.base}/jwks", "revocation_endpoint": f"{fake.base}/revoke", "id_token_signing_alg_values_supported": ["RS256"]})
                elif self.path == "/jwks":
                    key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
                    self.send_json(200, {"keys": [{**key, "kid": "k1", "use": "sig", "alg": "RS256"}]})
                elif self.path == "/v1/models":
                    if self.headers.get("Authorization") != f"Bearer {fake.access}":
                        return self.send_json(401, {"error": {"code": "subscription_sharing_invalid_user"}})
                    visible = "hide" if fake.mode == "hidden_models" else "list"
                    self.send_json(200, {"models": [{"slug": "internal-x", "visibility": "hide"}, {"slug": "model-a", "visibility": visible}, {"slug": "model-b", "visibility": visible}]})
                else:
                    self.send_json(404, {})

            def do_POST(self):  # noqa: N802
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/api/accounts/oauth/token":
                    form = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode()).items()}
                    fake.token_requests.append(form)
                    if form.get("resource") != plan.RESOURCE:
                        return self.send_json(400, {"error": "invalid_target"})
                    if form["grant_type"] == "authorization_code":
                        query = fake.pending
                        challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
                        if form["code"] != "code-1" or challenge != query["code_challenge"] or form["redirect_uri"] != query["redirect_uri"] or form["client_id"] != ISSUED:
                            return self.send_json(400, {"error": "invalid_grant"})
                        claims = {"iss": fake.base, "aud": ISSUED, "sub": "user-sub-1", "email": "ethan@example.com", "nonce": query["nonce"], "iat": int(time.time()), "exp": int(time.time()) + 600}
                        claims.update(fake.id_token.get("claims", {}))
                        if fake.id_token.get("unsigned"):
                            token = jwt.encode(claims, None, algorithm="none", headers={"kid": "k1"})
                        else:
                            token = jwt.encode(claims, fake.id_token.get("key", KEY), algorithm="RS256", headers={"kid": "k1"})
                        return self.send_json(200, {**fake.new_tokens(), "id_token": token})
                    with fake.lock:
                        if fake.refresh_error:
                            return self.send_json(400, {"error": fake.refresh_error})
                        if form.get("refresh_token") != fake.refresh or form.get("client_id") != ISSUED:
                            return self.send_json(400, {"error": "refresh_token_reused"})
                        return self.send_json(200, fake.new_tokens())
                if self.path == "/revoke":
                    fake.revoked.append({k: v[0] for k, v in urllib.parse.parse_qs(raw.decode()).items()})
                    return self.send_json(200, {})
                if self.path == "/v1/responses":
                    body = json.loads(raw)
                    fake.responses_requests.append({"body": body, "authorization": self.headers.get("Authorization")})
                    with fake.lock:
                        fake.failures += 1
                        count = fake.failures
                    if fake.mode == "http401" or (fake.mode == "http401_once" and count == 1) or self.headers.get("Authorization") != f"Bearer {fake.access}":
                        # the shape the public API really answers with (seen with a made-up token)
                        return self.send_json(401, {"error": {"code": "invalid_api_key", "message": "Incorrect API key provided", "type": "invalid_request_error"}})
                    if fake.mode == "http503_twice" and count <= 2:
                        return self.send_json(503, {"error": {"code": "subscription_sharing_usage_unavailable"}})
                    if fake.mode == "http429":
                        return self.send_json(429, {"error": {"code": "subscription_sharing_usage_limit_exceeded"}})
                    events = []
                    text = fake.reply(body) if callable(fake.reply) else fake.reply
                    half = len(text) // 2
                    events.append({"type": "response.created"})
                    events.append({"type": "response.output_text.delta", "delta": text[:half]})
                    events.append({"type": "response.output_text.delta", "delta": text[half:]})
                    if fake.mode == "limit":
                        events = events[:2] + [{"type": "response.failed", "response": {"error": {"code": "subscription_sharing_usage_limit_exceeded"}}}]
                    elif fake.mode == "incomplete":
                        events.append({"type": "response.incomplete", "response": {"incomplete_details": {"reason": "max_output_tokens"}}})
                    elif fake.mode != "cut":
                        events.append({"type": "response.completed", "response": {"output": []}})
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for event in events:
                        self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
                    return None
                return self.send_json(404, {})

        return Handler


@pytest.fixture
def fake():
    server = FakeOpenAI()
    yield server
    server.close()


@pytest.fixture
def store(tmp_path):
    return plan.Store(tmp_path / "chatgpt-home")


def sign_in(fake, store, **options):
    return plan.login(store, fake.endpoints, open_browser=fake.browser, timeout_s=10, say=lambda *_: None, **options)


def expire(store):
    record = store.load()
    record["tokens"]["expires_at"] = time.time() - 10
    store.save(record)


# --- sign-in -------------------------------------------------------------------------------------------

def test_first_sign_in_registers_this_installation_and_saves_it_privately(fake, store):
    result = sign_in(fake, store)
    assert result == {"email": "ethan@example.com", "plan_usage": True, "registered": True}
    query = fake.authorize_queries[0]
    assert query["client_id"] == "dynamic_agent_client" and query["agent_name_hint"] == "Ask Your Database"
    assert query["scope"] == "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
    assert query["resource"] == "https://api.openai.com/v1" and query["response_type"] == "code"
    assert query["code_challenge_method"] == "S256" and len(query["state"]) > 30 and len(query["nonce"]) > 30
    assert query["ext_agent_host_id"].startswith("urn:uuid:")
    redirect = urllib.parse.urlsplit(query["redirect_uri"])
    assert (redirect.scheme, redirect.hostname, redirect.path) == ("http", "127.0.0.1", "/auth/callback")  # never "localhost"
    exchange = fake.token_requests[0]
    assert exchange["grant_type"] == "authorization_code" and exchange["client_id"] == ISSUED and "client_secret" not in exchange

    record = store.load()
    assert record["account"] == {"client_id": ISSUED, "sub": "user-sub-1", "email": "ethan@example.com", "issuer": fake.base}
    assert record["tokens"]["access_token"] == fake.access and record["tokens"]["refresh_token"] == fake.refresh
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600 and stat.S_IMODE(store.folder.stat().st_mode) == 0o700
    assert plan.signed_in(store) and [f.name for f in store.folder.iterdir() if f.suffix == ".tmp"] == []


def test_a_later_sign_in_reuses_the_registration_and_the_host_id(fake, store):
    sign_in(fake, store)
    result = sign_in(fake, store)
    first, second = fake.authorize_queries
    assert result["registered"] is False and second["client_id"] == ISSUED and "agent_name_hint" not in second
    assert second["ext_agent_host_id"] == first["ext_agent_host_id"] and second["id_token_hint"]
    assert second["state"] != first["state"] and second["nonce"] != first["nonce"] and second["code_challenge"] != first["code_challenge"]
    sign_in(fake, store, new=True)
    assert fake.authorize_queries[2]["client_id"] == "dynamic_agent_client"


@pytest.mark.parametrize(
    "callback, id_token, message",
    [
        ({"state": "someone-elses"}, {}, "does not belong to this sign-in attempt"),
        ({"error": "access_denied", "code": None}, {}, "declined"),
        ({"client_id": None}, {}, "no client was issued"),
        ({"code": None}, {}, "does not belong"),
        ({}, {"claims": {"nonce": "another-attempt"}}, "does not belong to this sign-in attempt"),
        ({}, {"claims": {"aud": "some-other-client"}}, "could not be verified"),
        ({}, {"claims": {"iss": "https://evil.example"}}, "could not be verified"),
        ({}, {"claims": {"exp": 1}}, "could not be verified"),
        ({}, {"key": OTHER_KEY}, "could not be verified"),
        ({}, {"unsigned": True}, "could not be verified"),
    ],
)
def test_a_sign_in_that_does_not_check_out_saves_nothing(fake, store, callback, id_token, message):
    fake.callback, fake.id_token = callback, id_token
    with pytest.raises(plan.PlanError, match=message):
        sign_in(fake, store)
    assert "tokens" not in store.load() and "account" not in store.load() and not plan.signed_in(store)


def test_a_reply_for_another_registration_is_refused(fake, store):
    sign_in(fake, store)
    before = store.load()
    fake.callback = {"client_id": "client_of_someone_else"}
    with pytest.raises(plan.PlanError, match="different registration"):
        sign_in(fake, store)
    assert store.load() == before


def test_sign_in_without_plan_permission_is_kept_but_cannot_answer(fake, store):
    fake.scope = "openid profile email offline_access"
    assert sign_in(fake, store)["plan_usage"] is False
    assert store.load()["account"]["client_id"] == ISSUED and not plan.signed_in(store)
    with pytest.raises(plan.NotSignedIn, match="plan use isn't enabled"):
        plan.access_token(store, fake.endpoints)
    with pytest.raises(plan.NotSignedIn):
        plan.ChatGPTPlanLLM(store=store, endpoints=fake.endpoints)


def test_nothing_answers_in_time(fake, store):
    with pytest.raises(plan.PlanError, match="in time"):
        plan.login(store, fake.endpoints, open_browser=lambda url: None, timeout_s=0.3, say=lambda *_: None)
    assert "tokens" not in store.load()


# --- requests --------------------------------------------------------------------------------------------

def test_the_request_is_the_narrow_form_the_plan_route_accepts(fake, store, monkeypatch):
    monkeypatch.delenv("CHATGPT_MODEL", raising=False)
    sign_in(fake, store)
    llm = plan.ChatGPTPlanLLM(store=store, endpoints=fake.endpoints)
    assert llm.complete("You answer briefly.", "Say hello.") == "Hello."
    sent = fake.responses_requests[0]
    assert sent["authorization"] == f"Bearer {fake.access}"
    assert sent["body"] == {
        "model": "model-a",  # the first one the account lists as visible; "internal-x" is not
        "instructions": "You answer briefly.",
        "input": [{"role": "user", "content": "Say hello."}],
        "store": False,
        "stream": True,
    }
    assert store.load()["model"] == "model-a" and plan.models(store, fake.endpoints) == ["model-a", "model-b"]
    monkeypatch.setenv("CHATGPT_MODEL", "model-b")
    plan.ChatGPTPlanLLM(store=store, endpoints=fake.endpoints).complete("s", "u")
    assert fake.responses_requests[1]["body"]["model"] == "model-b"


@pytest.mark.parametrize(
    "mode, code, message",
    [
        ("limit", "subscription_sharing_usage_limit_exceeded", "Usage limit reached"),
        ("http429", "subscription_sharing_usage_limit_exceeded", "https://chatgpt.com/settings/usage"),
        ("cut", "interrupted", "cut off"),
        ("incomplete", "response.incomplete", "did not finish"),
    ],
)
def test_only_a_completed_stream_counts_as_an_answer(fake, store, mode, code, message):
    sign_in(fake, store)
    llm = plan.ChatGPTPlanLLM("model-a", store, fake.endpoints)
    fake.mode = mode
    with pytest.raises(plan.PlanError, match=message) as caught:
        llm.complete("s", "u")
    assert caught.value.code == code and len(fake.responses_requests) == 1  # a used-up limit is not retried


def test_the_access_token_is_renewed_and_the_new_refresh_token_saved(fake, store):
    sign_in(fake, store)
    llm = plan.ChatGPTPlanLLM("model-a", store, fake.endpoints)
    old = dict(store.load()["tokens"])
    expire(store)
    assert llm.complete("s", "u") == "Hello." and llm.complete("s", "u") == "Hello."
    renewals = [r for r in fake.token_requests if r["grant_type"] == "refresh_token"]
    assert len(renewals) == 1  # the second question used the token just fetched
    assert renewals[0] == {"grant_type": "refresh_token", "client_id": ISSUED, "refresh_token": old["refresh_token"], "resource": "https://api.openai.com/v1"}
    new = store.load()["tokens"]
    assert new["access_token"] != old["access_token"] and new["refresh_token"] != old["refresh_token"] and new["expires_at"] > time.time() + 3000
    assert fake.responses_requests[0]["authorization"] == f"Bearer {new['access_token']}"


def test_many_questions_at_once_renew_the_token_once(fake, store):
    sign_in(fake, store)
    llm = plan.ChatGPTPlanLLM("model-a", store, fake.endpoints)
    expire(store)
    answers, problems = [], []

    def one():
        try:
            answers.append(llm.complete("s", "u"))
        except Exception as err:  # noqa: BLE001
            problems.append(err)

    threads = [threading.Thread(target=one) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert problems == [] and answers == ["Hello."] * 8
    assert len([r for r in fake.token_requests if r["grant_type"] == "refresh_token"]) == 1  # a second use of the old one would be refused


@pytest.mark.parametrize("error", ["invalid_grant", "refresh_token_reused", "refresh_token_expired", "refresh_token_invalidated"])
def test_a_refused_renewal_forgets_the_tokens_and_keeps_the_registration(fake, store, error):
    sign_in(fake, store)
    host = store.load()["host_id"]
    expire(store)
    fake.refresh_error = error
    with pytest.raises(plan.NotSignedIn, match="no longer valid"):
        plan.access_token(store, fake.endpoints)
    record = store.load()
    assert "tokens" not in record and record["account"]["client_id"] == ISSUED and record["host_id"] == host


def test_a_passing_failure_of_the_renewal_keeps_the_tokens(fake, store):
    sign_in(fake, store)
    before = store.load()
    expire(store)
    fake.refresh_error = "temporarily_unavailable"
    with pytest.raises(plan.PlanError, match="could not be renewed just now"):
        plan.access_token(store, fake.endpoints)
    assert store.load()["tokens"]["refresh_token"] == before["tokens"]["refresh_token"]


def test_a_refused_token_is_replaced_once_and_no_more(fake, store):
    sign_in(fake, store)
    llm = plan.ChatGPTPlanLLM("model-a", store, fake.endpoints)
    fake.mode = "http401_once"
    assert llm.complete("s", "u") == "Hello."
    assert len([r for r in fake.token_requests if r["grant_type"] == "refresh_token"]) == 1
    fake.mode = "http401"
    with pytest.raises(plan.PlanError, match="did not accept the saved sign-in") as caught:
        llm.complete("s", "u")
    assert caught.value.status == 401 and "tokens" in store.load()  # one refusal is not proof of revocation: keep them
    assert len([r for r in fake.token_requests if r["grant_type"] == "refresh_token"]) == 2  # one more try, then it stops


def test_a_passing_outage_is_retried(fake, store, monkeypatch):
    sign_in(fake, store)
    llm = plan.ChatGPTPlanLLM("model-a", store, fake.endpoints)
    waits = []
    monkeypatch.setattr(plan.time, "sleep", waits.append)
    fake.mode = "http503_twice"
    assert llm.complete("s", "u") == "Hello." and waits == [1.5, 3.0] and len(fake.responses_requests) == 3


def test_sign_out_revokes_the_sign_in_and_keeps_the_registration(fake, store):
    sign_in(fake, store)
    refresh = store.load()["tokens"]["refresh_token"]
    assert plan.logout(store, fake.endpoints) is True
    assert fake.revoked == [{"token": refresh, "token_type_hint": "refresh_token", "client_id": ISSUED}]
    record = store.load()
    assert "tokens" not in record and record["account"]["client_id"] == ISSUED and not plan.signed_in(store)
    assert plan.logout(store, fake.endpoints) is False  # nothing left to revoke


# --- in the agent ----------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def con():
    if not DEFAULT_DB.exists():
        build_sample_db()
    connection = connect_readonly(DEFAULT_DB)
    yield connection
    connection.close()


def test_a_question_is_answered_on_the_plan(fake, store, con):
    sign_in(fake, store)
    fake.reply = lambda body: "Twenty thousand orders." if body["instructions"].startswith("[summary]") else json.dumps({"semantic": {"metrics": ["order_count"]}})
    answer = ask("How many orders are there?", con.cursor(), plan.ChatGPTPlanLLM("model-a", store, fake.endpoints))
    assert answer.answered and answer.source == "governed" and answer.rows == [(20000,)] and answer.summary == "Twenty thousand orders."
    assert all(r["body"]["store"] is False and r["body"]["stream"] is True for r in fake.responses_requests)


def test_default_model_is_a_middle_tier_not_the_flagship_listed_first():
    listed = ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6.1-sol", "gpt-6-luna"]  # as the service listed them
    assert plan.default_model(listed) == "gpt-6.2-sol"
    assert plan.default_model(["gpt-7-astra", "gpt-6.1-terra", "gpt-6-luna"]) == "gpt-6.1-terra"
    assert plan.default_model(["model-a", "model-b"]) == "model-a"  # unknown names: the first one


def test_emphasis_marks_in_a_summary_are_not_shown_as_asterisks(fake, store, con):
    """Seen with the real service: two of four models wrote **bold** numbers, which plain text shows as asterisks."""
    sign_in(fake, store)
    fake.reply = lambda body: "Total was **20,000** orders in `2025`." if body["instructions"].startswith("[summary]") else json.dumps({"semantic": {"metrics": ["order_count"]}})
    answer = ask("How many orders are there?", con.cursor(), plan.ChatGPTPlanLLM("model-a", store, fake.endpoints))
    assert answer.summary == "Total was 20,000 orders in 2025."


def test_a_used_up_plan_is_explained_and_no_token_is_written_anywhere(fake, store, con, tmp_path):
    sign_in(fake, store)
    tokens = store.load()["tokens"]
    log = AuditLog(tmp_path / "audit.jsonl")
    fake.mode = "limit"
    answer = ask("How many orders are there?", con.cursor(), plan.ChatGPTPlanLLM("model-a", store, fake.endpoints), audit=log)
    assert not answer.answered
    assert answer.summary == "Usage limit reached. Review your plan or this app's limit in ChatGPT settings: https://chatgpt.com/settings/usage"
    written = log.path.read_text() + repr(answer)
    assert not any(secret in written for secret in (tokens["access_token"], tokens["refresh_token"], tokens["id_token"]))


def test_provider_choice_keys_first_then_a_chatgpt_sign_in_then_offline(fake, store, monkeypatch):
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "LLM_PROVIDER"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ASKDB_CHATGPT_HOME", str(store.folder))
    assert isinstance(get_llm(), OfflineDemoLLM)
    monkeypatch.setenv("LLM_PROVIDER", "chatgpt")
    with pytest.raises(plan.NotSignedIn, match="python -m askdb.chatgpt_plan login"):
        get_llm()
    monkeypatch.delenv("LLM_PROVIDER")
    sign_in(fake, store)
    assert isinstance(get_llm(), plan.ChatGPTPlanLLM)


def test_command_line_reports_status_without_showing_tokens(fake, store, monkeypatch, capsys):
    monkeypatch.setenv("ASKDB_CHATGPT_HOME", str(store.folder))
    assert plan.main(["status"]) == 1 and "Not signed in." in capsys.readouterr().out
    sign_in(fake, store)
    assert plan.main(["status"]) == 0
    shown = capsys.readouterr().out
    assert "Signed in as ethan@example.com." in shown and "Plan usage: enabled" in shown
    assert not any(secret in shown for secret in store.load()["tokens"].values() if isinstance(secret, str))
