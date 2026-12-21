"""Sign in with ChatGPT for local open-source clients (official public OAuth).

No Codex credentials, API keys, or private ChatGPT endpoints are reused.
The user explicitly authorizes each account in their browser.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.server
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path

ISSUER = "https://auth.openai.com"
AUTHORIZE = ISSUER + "/api/accounts/authorize"
TOKEN = ISSUER + "/api/accounts/oauth/token"
DISCOVERY = ISSUER + "/.well-known/openid-configuration"
RESOURCE = "https://api.openai.com/v1"
USAGE_URL = "https://chatgpt.com/settings/usage"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
USAGE_SCOPE = "chatgpt.tokens.use.direct"
DYNAMIC = "dynamic_agent_client"
APP = "Flash"
BROWSER_OPEN_SECONDS = 8
AUTH_WAIT_SECONDS = 300
AUTH_PROGRESS_SECONDS = 30
BUSY_MESSAGE = ("This ChatGPT account is busy signing in or refreshing. "
                "Finish the running sign-in, or wait for its timeout before trying again.")
UNUSABLE = {"invalid_grant", "invalid_refresh_token", "token_expired",
            "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused"}


class DirectError(Exception):
    def __init__(self, message, status=502, code=""):
        super().__init__(message)
        self.message, self.status, self.code = message, status, code


def root():
    return Path.home() / ".flash" / "chatgpt-direct"


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise DirectError("ChatGPT connection directory is not private.", 500)
    if os.name != "nt":
        path.chmod(0o700)
    return path


def profile_dir(name):
    import provider
    name = name or "default"
    if not provider.ACCOUNT_NAME.fullmatch(name):
        raise DirectError("Invalid account name.", 400)
    private_dir(root())
    return private_dir(root() / ("account-" + name))


def read(path):
    if path.is_symlink():
        raise DirectError("ChatGPT credential file is not private.", 500)
    try:
        if os.name != "nt" and path.stat().st_mode & 0o077:
            raise DirectError("ChatGPT credential file permissions are too open.", 500)
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise DirectError("Could not read the saved ChatGPT connection.", 500) from None


def write(path, data):
    if path.is_symlink():
        raise DirectError("ChatGPT credential file is not private.", 500)
    fd, temporary = tempfile.mkstemp(prefix=".connection-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def locked(folder, wait=5):
    """Serialize rotating credentials, without making other settings hang.

    An interactive login holds this lock through the browser flow. A second
    login or logout uses wait=0 and reports busy instead of waiting minutes.
    Refreshes can wait briefly for another request's refresh to finish.
    """
    file = folder / "session.lock"
    if file.is_symlink():
        raise DirectError("ChatGPT credential lock is not private.", 500)
    fd = os.open(file, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "r+b") as handle:
        if os.name == "nt":
            import msvcrt
            if os.fstat(handle.fileno()).st_size == 0:
                handle.write(b"0")
                handle.flush()

            def acquire():
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

            def release():
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            def release():
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

        end = time.monotonic() + max(0, wait)
        while True:
            try:
                acquire()
                break
            except OSError:
                if time.monotonic() >= end:
                    raise DirectError(BUSY_MESSAGE, 409) from None
                time.sleep(min(0.1, max(0, end - time.monotonic())))
        try:
            yield
        finally:
            release()


def host_id():
    folder = private_dir(root())
    with locked(folder):
        path = folder / "host.json"
        found = read(path)
        if not found:
            found = {"host_id": "urn:uuid:" + str(uuid.uuid4())}
            write(path, found)
        return found["host_id"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def error_for(status, data, request_id=""):
    item = data.get("error") if isinstance(data, dict) else None
    code = item.get("code", "") if isinstance(item, dict) else item
    if not isinstance(code, str) or not code.replace("_", "").isalnum():
        code = ""
    pretty = {
        "subscription_sharing_usage_limit_exceeded":
            "ChatGPT plan or app usage limit reached. Manage usage: " + USAGE_URL,
        "subscription_sharing_user_not_eligible":
            "This ChatGPT account or workspace is not eligible for direct plan usage.",
        "subscription_sharing_usage_unavailable":
            "ChatGPT plan usage is temporarily unavailable. Try later.",
        "subscription_sharing_unsupported_capability":
            "The selected model rejected an input or tool capability. Choose a compatible model.",
    }.get(code)
    if not pretty:
        pretty = {
            401: "ChatGPT rejected the selected connection. Reconnect this account.",
            403: "ChatGPT denied this request. Check account permissions or eligibility.",
            429: "ChatGPT usage limit reached. Manage usage: " + USAGE_URL,
        }.get(status, "ChatGPT direct request failed.")
    if code:
        pretty += " (" + code + ")"
    if request_id and all(c.isalnum() or c in "_-" for c in request_id):
        pretty += " Request ID: " + request_id[:100]
    return DirectError(pretty, status, code)


def request(url, form=None, body=None, token=None, stream=False):
    # Never send credentials to a configurable URL, proxy redirect, or Codex.
    if not (url.startswith(ISSUER + "/") or url.startswith(RESOURCE + "/")):
        raise DirectError("Untrusted ChatGPT endpoint.", 500)
    headers = {"Accept": "text/event-stream" if stream else "application/json"}
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        response = urllib.request.build_opener(NoRedirect()).open(
            req, timeout=20 if url.startswith(ISSUER + "/") else 120)
        if stream:
            return response
        with response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read(65536))
        except (ValueError, OSError):
            payload = {}
        raise error_for(exc.code, payload, exc.headers.get("x-request-id", "")) from None
    except (urllib.error.URLError, OSError, ValueError):
        raise DirectError("Cannot reach the official ChatGPT endpoint. Try again later.", 503) from None


def b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def unb64(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def verified_identity(id_token, client, nonce):
    """Validate the RS256 signature and OIDC claims before accepting a login.
    cryptography is a required dependency of Flash itself.
    """
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import rsa, padding
        header, payload, sig = id_token.split(".")
        head = json.loads(unb64(header))
        claims = json.loads(unb64(payload))
        if head.get("alg") != "RS256" or not head.get("kid"):
            raise ValueError()
        metadata = request(DISCOVERY)
        if metadata.get("issuer") != ISSUER:
            raise ValueError()
        keys = request(metadata["jwks_uri"]).get("keys", [])
        jwk = next(k for k in keys if k.get("kid") == head["kid"]
                   and k.get("kty") == "RSA"
                   and k.get("use", "sig") == "sig"
                   and k.get("alg", "RS256") == "RS256")
        pub = rsa.RSAPublicNumbers(int.from_bytes(unb64(jwk["e"]), "big"),
                                  int.from_bytes(unb64(jwk["n"]), "big")).public_key()
        pub.verify(unb64(sig), (header + "." + payload).encode(),
                   padding.PKCS1v15(), hashes.SHA256())
        aud = claims.get("aud")
        if claims.get("iss") != ISSUER or (aud != client and
                not (isinstance(aud, list) and client in aud)):
            raise ValueError()
        if (isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != client
                or claims.get("azp", client) != client):
            raise ValueError()
        if (float(claims["exp"]) <= time.time() or
                float(claims.get("iat", 0)) > time.time() + 60 or
                float(claims.get("nbf", 0)) > time.time() + 60 or
                not hmac.compare_digest(str(claims.get("nonce", "")), nonce) or
                not isinstance(claims.get("sub"), str) or not claims["sub"]):
            raise ValueError()
        return {"issuer": ISSUER, "subject": claims["sub"],
                "email": claims.get("email", "") if claims.get("email_verified") is True else ""}
    except Exception:
        raise DirectError("OpenAI did not return a verifiable ChatGPT identity. Sign in again.", 401) from None


def authorization(registration, host, state, nonce, verifier, redirect, reconsent=False):
    client = registration.get("client_id") or DYNAMIC
    params = {"client_id": client, "ext_agent_host_id": host,
              "response_type": "code", "redirect_uri": redirect,
              "scope": SCOPES, "resource": RESOURCE, "state": state,
              "nonce": nonce, "code_challenge_method": "S256",
              "code_challenge": b64(hashlib.sha256(verifier.encode()).digest())}
    if client == DYNAMIC:
        params["agent_name_hint"] = APP
    else:
        if registration.get("id_token"):
            params["id_token_hint"] = registration["id_token"]
        if registration.get("email"):
            params["login_hint"] = registration["email"]
        if reconsent:
            params["prompt"] = "consent"
    return AUTHORIZE + "?" + urllib.parse.urlencode(params)


def open_browser(url):
    """Launch the system browser without AppleScript or unbounded waiting."""
    if sys.platform == "darwin":
        command = ["/usr/bin/open", url]
    elif os.name == "nt":
        windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        command = [str(windows / "System32" / "rundll32.exe"),
                   "url.dll,FileProtocolHandler", url]
    else:
        xdg = shutil.which("xdg-open")
        gio = shutil.which("gio")
        if xdg:
            command = [xdg, url]
        elif gio:
            command = [gio, "open", url]
        else:
            return False
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=BROWSER_OPEN_SECONDS, check=False)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def browser_code(registration, host, reconsent=False):
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    callback = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()

        def log_message(self, *args):
            pass  # OAuth codes and tokens never enter logs

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(url.query)
            received = query.get("state", [""])[0]
            good = (url.path == "/auth/callback" and len(query.get("state", [])) == 1
                    and hmac.compare_digest(received, state))
            if good:
                callback.update({k: values[0] for k, values in query.items()
                                 if len(values) == 1})
            self.send_response(200 if good else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"Return to Flash to see the sign-in result." if good
                             else b"Invalid sign-in callback.")

    class LocalServer(http.server.HTTPServer):
        def handle_error(self, request, client_address):
            pass  # Never print a callback request or its credentials.

    with LocalServer(("127.0.0.1", 0), Handler) as server:
        redirect = f"http://127.0.0.1:{server.server_port}/auth/callback"
        server.timeout = 1
        # Reauthorization works via account selection without identity hints.
        # The exact same URL is safe to offer as a manual fallback: never
        # put an ID/access/refresh token, email, or PKCE verifier in output.
        public_registration = {"client_id": registration.get("client_id")}
        url = authorization(public_registration, host, state, nonce,
                            verifier, redirect, reconsent)
        print("If the browser does not open, use this temporary link in a browser ON THIS COMPUTER:", flush=True)
        print("Open this sign-in link: " + url, flush=True)
        opened = open_browser(url)
        if not opened:
            print("Could not launch your default browser automatically. Open the link above manually.", flush=True)
        print(f"Waiting for ChatGPT authorization (up to {AUTH_WAIT_SECONDS // 60} minutes).", flush=True)
        end = time.monotonic() + AUTH_WAIT_SECONDS
        progress = time.monotonic() + AUTH_PROGRESS_SECONDS
        while not callback and time.monotonic() < end:
            server.handle_request()
            now = time.monotonic()
            if not callback and now >= progress:
                print(f"Still waiting for browser authorization ({max(0, int(end - now))} seconds left).", flush=True)
                progress = now + AUTH_PROGRESS_SECONDS
    if not callback:
        raise DirectError("ChatGPT sign-in timed out. The temporary link expired. Press Continue with ChatGPT to start again.", 408)
    if callback.get("error") or not callback.get("code"):
        raise DirectError("ChatGPT sign-in was declined or incomplete.", 401)
    previous = registration.get("client_id")
    client = callback.get("client_id") or previous
    if (not isinstance(client, str) or not client.startswith("oaiapp_")
            or (previous and client != previous)):
        raise DirectError("ChatGPT returned an invalid client registration.", 401)
    return client, callback["code"], verifier, nonce, redirect


def token_fields(data, prior=None):
    prior = prior or {}
    scope = data.get("scope")
    scopes = scope.split() if isinstance(scope, str) else prior.get("scopes", [])
    try:
        valid = data.get("token_type", "").lower() == "bearer"
        access, refresh = data["access_token"], data.get("refresh_token") or prior.get("refresh_token")
        seconds = float(data["expires_in"])
        if not valid or not isinstance(access, str) or not access or seconds <= 0:
            raise ValueError()
    except (TypeError, ValueError, KeyError, AttributeError):
        raise DirectError("ChatGPT returned incomplete session credentials.", 401) from None
    return {"access_token": access, "refresh_token": refresh,
            "expires_at": time.time() + seconds, "scopes": scopes}


def sign_in(name):
    host = host_id()
    folder = profile_dir(name)
    with locked(folder, wait=0):
        path = folder / "connection.json"
        old = read(path)
        client, code, verifier, nonce, redirect = browser_code(
            old, host, bool(old.get("client_id") and USAGE_SCOPE not in old.get("scopes", [])))
        print("Browser authorization received. Checking the selected ChatGPT account.", flush=True)
        if not old.get("client_id"):
            # Keep the registration if exchanging the one-time code fails.
            write(path, {"client_id": client, "host_id": host})
        data = request(TOKEN, form={"grant_type": "authorization_code",
                       "client_id": client, "code": code, "code_verifier": verifier,
                       "redirect_uri": redirect, "resource": RESOURCE})
        identity = verified_identity(data.get("id_token", ""), client, nonce)
        if old.get("subject") and (old.get("subject"), old.get("issuer")) != (
                identity["subject"], identity["issuer"]):
            raise DirectError("This is a different ChatGPT account. Add it with a new account name.", 401)
        session = {**identity, "client_id": client, "host_id": host,
                   "id_token": data["id_token"], **token_fields(data)}
        write(path, session)
        return identity.get("email") or name or "default", USAGE_SCOPE in session["scopes"]


def clear_tokens(session):
    return {k: v for k, v in session.items()
            if k not in ("access_token", "refresh_token", "id_token", "expires_at", "scopes")}


def access_token(name):
    folder = profile_dir(name)
    with locked(folder):
        path = folder / "connection.json"
        saved = read(path)
        if not saved.get("access_token") or not saved.get("subject"):
            raise DirectError("This ChatGPT account is not connected. Press Continue with ChatGPT.", 401)
        if USAGE_SCOPE not in saved.get("scopes", []):
            raise DirectError("ChatGPT plan permission is disabled. Reconnect and allow plan usage.", 403)
        if time.time() + 90 < saved.get("expires_at", 0):
            return saved["access_token"]
        if not saved.get("refresh_token"):
            raise DirectError("ChatGPT login expired. Reconnect the selected account.", 401)
        try:
            data = request(TOKEN, form={"grant_type": "refresh_token",
                           "client_id": saved["client_id"],
                           "refresh_token": saved["refresh_token"], "resource": RESOURCE})
        except DirectError as exc:
            if exc.code in UNUSABLE:
                write(path, clear_tokens(saved))
            raise
        saved.update(token_fields(data, saved))
        write(path, saved)
        if USAGE_SCOPE not in saved["scopes"]:
            raise DirectError("ChatGPT plan permission was removed. Reconnect.", 403)
        return saved["access_token"]


def sign_out(name):
    folder = profile_dir(name)
    with locked(folder, wait=0):
        path = folder / "connection.json"
        saved = read(path)
        confirmed = True
        if saved.get("refresh_token"):
            try:
                metadata = request(DISCOVERY)
                endpoint = metadata["revocation_endpoint"]
                # Revocation returns an empty 200 (not JSON).
                req = urllib.request.Request(endpoint, data=urllib.parse.urlencode({
                    "client_id": saved["client_id"], "token": saved["refresh_token"],
                    "token_type_hint": "refresh_token"}).encode(),
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
                if not endpoint.startswith(ISSUER + "/"):
                    raise ValueError()
                with urllib.request.build_opener(NoRedirect()).open(req, timeout=15):
                    pass
            except (OSError, ValueError, KeyError):
                confirmed = False
        write(path, clear_tokens(saved))
        return confirmed
