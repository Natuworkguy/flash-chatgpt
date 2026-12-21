"""Direct ChatGPT-plan protocol fixtures; no browser sign-in/network inference."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import urllib.parse

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa, padding

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import direct
import provider
import siwc
import list_accounts


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(siwc, "root", lambda: tmp_path / "direct")
    monkeypatch.setattr(provider, "accounts_dir", lambda: tmp_path / "codex")
    monkeypatch.setenv("FLASH_SETTING_ACCOUNT", "work")
    monkeypatch.setenv("FLASH_SETTING_BACKEND", "ChatGPT plan (direct)")
    return tmp_path


def save(name, token, expiry=None, scopes=None, subject="subject"):
    folder = siwc.profile_dir(name)
    siwc.write(folder / "connection.json", {
        "issuer": siwc.ISSUER, "subject": subject, "email": "fixture@example.invalid",
        "client_id": "oaiapp_" + name, "host_id": siwc.host_id(),
        "access_token": token, "refresh_token": "refresh-" + name,
        "expires_at": expiry if expiry is not None else time.time()+3600,
        "scopes": scopes if scopes is not None else [siwc.USAGE_SCOPE],
    })


def test_authorization_reuses_host_and_registration_with_pkce(local):
    host = siwc.host_id()
    assert siwc.host_id() == host
    args = urllib.parse.parse_qs(urllib.parse.urlsplit(siwc.authorization(
        {}, host, "state", "nonce", "verifier", "http://127.0.0.1:123/auth/callback")).query)
    assert args["client_id"] == ["dynamic_agent_client"]
    assert args["agent_name_hint"] == ["Flash"]
    assert siwc.USAGE_SCOPE in args["scope"][0]
    assert args["resource"] == [siwc.RESOURCE]
    assert args["code_challenge"] == [siwc.b64(hashlib.sha256(b"verifier").digest())]
    returning = urllib.parse.parse_qs(urllib.parse.urlsplit(siwc.authorization(
        {"client_id": "oaiapp_example"}, host, "new", "nonce", "v2",
        "http://127.0.0.1:456/auth/callback")).query)
    assert returning["client_id"] == ["oaiapp_example"]
    assert returning["ext_agent_host_id"] == [host]
    assert "agent_name_hint" not in returning


@pytest.fixture
def signer(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = key.public_key().public_numbers()
    def encoded(num):
        return siwc.b64(num.to_bytes((num.bit_length()+7)//8, "big"))
    jwks = {"keys": [{"kid":"fixture", "kty":"RSA", "e":encoded(numbers.e),
                       "n":encoded(numbers.n), "use":"sig", "alg":"RS256"}]}
    def request(url, **kwargs):
        if url == siwc.DISCOVERY:
            return {"issuer": siwc.ISSUER, "jwks_uri": siwc.ISSUER+"/fixture-jwks"}
        assert url == siwc.ISSUER+"/fixture-jwks"
        return jwks
    monkeypatch.setattr(siwc, "request", request)
    def sign(**changes):
        claims = {"iss":siwc.ISSUER,"aud":"oaiapp_example","sub":"verified-user",
                  "nonce":"nonce","exp":time.time()+600,"email":"me@example.invalid",
                  "email_verified": True, **changes}
        head = siwc.b64(json.dumps({"alg":"RS256","kid":"fixture"}).encode())
        body = siwc.b64(json.dumps(claims).encode())
        signature = key.sign((head+"."+body).encode(), padding.PKCS1v15(), hashes.SHA256())
        return head+"."+body+"."+siwc.b64(signature)
    return sign


def test_identity_requires_valid_signature_and_all_claims(signer):
    tok = signer()
    assert siwc.verified_identity(tok, "oaiapp_example", "nonce")["subject"] == "verified-user"
    for wrong in (signer(nonce="wrong"), signer(aud="wrong"), signer(exp=time.time()-1),
                  signer(iss="https://invalid.example"), tok.rsplit(".",1)[0]+".AAAA"):
        with pytest.raises(siwc.DirectError, match="verifiable"):
            siwc.verified_identity(wrong, "oaiapp_example", "nonce")


def test_direct_connections_and_refresh_are_isolated(local, monkeypatch):
    save("work", "work-token", expiry=0)
    save("personal", "personal-token")
    calls = []
    def refresh(url, *, form):
        calls.append((url, form))
        return {"token_type":"Bearer","access_token":"replacement","refresh_token":"rotated",
                "expires_in":3600,"scope":siwc.USAGE_SCOPE}
    monkeypatch.setattr(siwc,"request",refresh)
    assert siwc.access_token("work") == "replacement"
    assert siwc.access_token("personal") == "personal-token"
    assert siwc.access_token("work") == "replacement"
    assert len(calls) == 1
    assert calls[0][0] == siwc.TOKEN
    assert calls[0][1]["client_id"] == "oaiapp_work"
    assert calls[0][1]["refresh_token"] == "refresh-work"
    assert siwc.read(siwc.profile_dir("work")/"connection.json")["refresh_token"] == "rotated"
    if os.name != "nt":
        assert (siwc.profile_dir("work")/"connection.json").stat().st_mode & 0o777 == 0o600


def test_no_inference_without_plan_grant_and_no_fallback(local, monkeypatch):
    save("work", "work-token", scopes=[])
    monkeypatch.setenv("OPENAI_API_KEY", "do-not-use")
    monkeypatch.setattr(siwc,"request",lambda *a, **k: pytest.fail("unexpected request"))
    with pytest.raises(siwc.DirectError, match="permission"):
        direct.models()
    with pytest.raises(siwc.DirectError, match="not connected"):
        siwc.access_token("missing")
    assert "do-not-use" not in json.dumps(list_accounts.choices())
    assert "work-token" not in json.dumps(list_accounts.choices())


def test_login_does_not_overwrite_old_account_on_identity_mismatch(local, monkeypatch):
    save("work", "work-token", subject="original")
    monkeypatch.setattr(siwc,"browser_code",lambda *args: (
        "oaiapp_work","code","verifier","nonce","http://127.0.0.1:123/auth/callback"))
    def exchange(url, *, form):
        assert url == siwc.TOKEN
        assert form["client_id"] == "oaiapp_work"
        return {"id_token":"fixture","token_type":"Bearer","access_token":"new",
                "expires_in":3600,"scope":siwc.USAGE_SCOPE}
    monkeypatch.setattr(siwc,"request",exchange)
    monkeypatch.setattr(siwc,"verified_identity",lambda *a: {"issuer":siwc.ISSUER,"subject":"different"})
    with pytest.raises(siwc.DirectError, match="different"):
        siwc.sign_in("work")
    assert siwc.access_token("work") == "work-token"


def sse(*events):
    import io
    return io.BytesIO(b"".join(b"data: "+json.dumps(event).encode()+b"\n\n"
                              for event in events))


def test_provider_direct_model_and_tool_roundtrip(local, monkeypatch, capsys):
    save("work","work-token")
    calls = []
    def req(url, **kwargs):
        calls.append((url, kwargs))
        assert kwargs["token"] == "work-token"
        if url.endswith("/models"):
            return {"models":[{"slug":"gpt-fixture","visibility":"list"},
                              {"slug":"hidden","visibility":"hidden"}]}
        assert url == siwc.RESOURCE+"/responses"
        return sse({"type":"response.completed","response":{"status":"completed",
            "output":[{"type":"function_call","namespace":"flash","name":"read",
                       "arguments":'{"path":"notes.txt"}',"call_id":"call_1"}],
            "usage":{"input_tokens":12,"output_tokens":4}}})
    monkeypatch.setattr(siwc,"request",req)
    direct.models()
    assert json.loads(capsys.readouterr().out)["models"] == [
        {"name":"gpt-fixture","capabilities":["completion","tools"]}]
    query = {"model":"gpt-fixture","messages":[{"role":"system","content":"System guidance"},
             {"role":"user","content":"Read notes."}],"tools":[{"type":"function",
             "function":{"name":"read","parameters":{"type":"object"}}}]}
    direct.chat(query)
    answer = json.loads(capsys.readouterr().out)
    assert answer["message"]["tool_calls"] == [
        {"function":{"name":"read","arguments":{"path":"notes.txt"}}}]
    body = calls[-1][1]["body"]
    assert body["store"] is False and body["stream"] is True
    assert body["tools"][0]["type"] == "namespace"
    assert body["tools"][0]["tools"][0]["name"] == "read"
    assert "System guidance" in body["instructions"]
    assert "sandbox" not in body["instructions"] and "Codex" not in body["instructions"]
    history = direct.payload({"model":"gpt-fixture","messages":query["messages"] +
        [{"role":"assistant","tool_calls":answer["message"]["tool_calls"]},
         {"role":"tool","content":"notes"}]})["input"]
    call, result = [x for x in history if x["type"] in ("function_call","function_call_output")]
    assert call["call_id"] == result["call_id"] and result["output"] == "notes"


def test_incomplete_stream_and_unknown_tool_fail_closed(local):
    out = provider.Out(False)
    with pytest.raises(siwc.DirectError, match="before a completed"):
        direct.consume(sse({"type":"response.output_text.delta","delta":"partial"}),{},out)
    with pytest.raises(siwc.DirectError, match="usage limit") as exc:
        direct.consume(sse({"type":"response.failed","response":{"error":{
            "code":"subscription_sharing_usage_limit_exceeded"}}}),{},out)
    assert exc.value.status == 429
    with pytest.raises(siwc.DirectError, match="did not offer"):
        direct.consume(sse({"type":"response.completed","response":{"status":"completed",
            "output":[{"type":"function_call","name":"shell","arguments":"{}"}]}}),{},out)


def test_main_routes_direct_explicitly(local, monkeypatch, capsys):
    import io
    save("work","work-token")
    monkeypatch.setattr(siwc,"request",lambda *a, **kw: {
        "models":[{"slug":"gpt-fixture","visibility":"list"}]})
    monkeypatch.setattr(provider,"start", lambda *a,**k: pytest.fail("Codex started"))
    monkeypatch.setattr(sys,"stdin",io.StringIO('{"action":"models"}'))
    provider.main()
    assert json.loads(capsys.readouterr().out)["models"][0]["name"] == "gpt-fixture"


def test_real_loopback_browser_callback_requires_state(local, monkeypatch):
    import threading
    import urllib.request
    attempted = []
    def launch(url):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        redirect = query["redirect_uri"][0]
        def hit():
            for state in ("wrong", query["state"][0]):
                try:
                    with urllib.request.urlopen(redirect+"?"+urllib.parse.urlencode({
                        "state":state,"client_id":"oaiapp_fixture","code":"local-code"})) as r:
                        attempted.append(r.status)
                except urllib.error.HTTPError as exc:
                    attempted.append(exc.code)
        threading.Thread(target=hit, daemon=True).start()
        return True
    monkeypatch.setattr(siwc,"open_browser",launch)
    client, code, verifier, nonce, redirect = siwc.browser_code({},siwc.host_id())
    assert client == "oaiapp_fixture" and code == "local-code"
    assert redirect.startswith("http://127.0.0.1:")
    assert verifier and nonce
    # Handler returns after bad state instead of accepting it.
    assert attempted[0] == 400


def test_direct_stream_text_and_completed_usage(local, monkeypatch, capsys):
    out = provider.Out(True)
    direct.consume(sse({"type":"response.output_text.delta","delta":"Hi"},
                       {"type":"response.completed","response":{"status":"completed",
                        "output":[{"type":"message","content":[{"type":"output_text","text":"Hi"}]}],
                        "usage":{"input_tokens":1,"output_tokens":2}}}),{},out)
    out.finish()
    a,b = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert a["message"]["content"]=="Hi" and a["done"] is False
    assert b["done"] and b["eval_count"]==2 and b["message"]["content"]==""


@pytest.mark.parametrize("selected, canonical", [
    ("", "default"), ("default", "default"), ("Default", "default"),
    ("work", "work"), ("Work", "work"),
])
def test_picker_keeps_exact_selected_alias(local, monkeypatch, capsys, selected, canonical):
    import login
    save("work", "work-token")
    monkeypatch.setenv("FLASH_SETTING_ACCOUNT", selected)
    choices = list_accounts.choices()
    current = next(item for item in choices if item["label"].startswith(canonical))
    assert current["value"] == selected
    assert sum(c["value"] == selected for c in choices) == 1
    login.list_accounts()
    matching = [line for line in capsys.readouterr().out.splitlines() if "(selected)" in line]
    assert matching == [current["label"] + " (selected)"]


@pytest.mark.parametrize("outcome", ["success", "failure", "timeout"])
def test_macos_browser_launch_is_explicit_and_bounded(monkeypatch, outcome):
    from types import SimpleNamespace
    calls = []
    monkeypatch.setattr(siwc.sys, "platform", "darwin")

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        if outcome == "timeout":
            raise siwc.subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return SimpleNamespace(returncode=0 if outcome == "success" else 1)

    monkeypatch.setattr(siwc.subprocess, "run", run)
    url = siwc.AUTHORIZE + "?state=fixture"
    assert siwc.open_browser(url) is (outcome == "success")
    argv, kwargs = calls[0]
    assert argv == ["/usr/bin/open", url]
    assert kwargs["timeout"] == siwc.BROWSER_OPEN_SECONDS
    assert kwargs["stdin"] == siwc.subprocess.DEVNULL
    assert kwargs["stderr"] == siwc.subprocess.DEVNULL


def test_manual_browser_fallback_never_prints_credentials(local, monkeypatch, capsys):
    import threading
    import urllib.request
    seen = []

    def launch(url):
        seen.append(url)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        redirect = query["redirect_uri"][0]

        def hit():
            callback = redirect + "?" + urllib.parse.urlencode({
                "state":query["state"][0], "code":"manual-code"})
            with urllib.request.urlopen(callback, timeout=5):
                pass

        # Simulate the user opening the printed fallback URL themselves.
        threading.Thread(target=hit, daemon=True).start()
        return False

    monkeypatch.setattr(siwc, "open_browser", launch)
    client, code, verifier, nonce, redirect = siwc.browser_code({
        "client_id":"oaiapp_existing", "id_token":"PRIVATE-ID-TOKEN",
        "access_token":"PRIVATE-ACCESS-TOKEN", "refresh_token":"PRIVATE-REFRESH-TOKEN",
        "email":"private@example.invalid"}, siwc.host_id())
    assert client == "oaiapp_existing" and code == "manual-code"
    output = capsys.readouterr().out
    assert seen[0] in output and "Open the link above manually" in output
    assert "PRIVATE-" not in output and "private@example.invalid" not in output
    assert verifier not in output and "manual-code" not in output
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(seen[0]).query)
    assert query["state"] and query["code_challenge"] and query["nonce"]
    assert not ({"id_token_hint","login_hint","code_verifier"} & query.keys())


def test_concurrent_login_and_logout_fail_fast_without_touching_session(local, monkeypatch):
    save("work", "work-token")
    folder = siwc.profile_dir("work")
    monkeypatch.setattr(siwc, "browser_code", lambda *a: pytest.fail("opened browser while locked"))
    monkeypatch.setattr(siwc, "request", lambda *a, **k: pytest.fail("network while locked"))
    with siwc.locked(folder):
        for operation in (siwc.sign_out, siwc.sign_in):
            start = time.monotonic()
            with pytest.raises(siwc.DirectError, match="busy") as exc:
                operation("work")
            assert exc.value.status == 409
            assert time.monotonic() - start < 1
    assert siwc.access_token("work") == "work-token"


def test_browser_timeout_reports_expired_link(local, monkeypatch, capsys):
    monkeypatch.setattr(siwc, "open_browser", lambda url: False)
    monkeypatch.setattr(siwc, "AUTH_WAIT_SECONDS", 0)
    with pytest.raises(siwc.DirectError, match="temporary link expired") as exc:
        siwc.browser_code({}, siwc.host_id())
    assert exc.value.status == 408
    assert siwc.AUTHORIZE in capsys.readouterr().out
