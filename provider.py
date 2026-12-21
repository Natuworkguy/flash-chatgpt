"""ChatGPT and API-key models for Flash through codex app-server.

Uses the selected account, or Codex's current authentication by default.
API-key requests use API billing.
ChatGPT logins retain the included-usage and plan checks, unless the Use
credits setting lets them go on with bought credits.
Flash supplies the tools and handles their execution and approval.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import re
import shutil
import subprocess  # nosec B404 -- codex app-server, the program this speaks to
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

VERSION = "0.4.1"
HERE = Path(os.environ.get("FLASH_EXTENSION_DIR") or Path(__file__).parent)
CACHE = HERE / ".cache"
MODELS_TTL = 600

# How long Codex has to answer one request of ours (starting up, listing
# models, starting a thread), and to go quiet before a turn is given up.
ANSWER_SECONDS = 60
QUIET_SECONDS = 540
# Once the model calls a tool, how long to wait for the others it calls
# with it before handing them all to Flash.
MORE_CALLS_SECONDS = 0.3

EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")

# Plans billed by what is used, not given usage with the plan.
BILLED_BY_USE = ("self_serve_business_usage_based",
                 "enterprise_cbp_usage_based")

NOTE = "[A note from Flash]"
TOOL_ENVIRONMENT = (
    "You are running inside Flash. The read-only sandbox describes Codex's "
    "built-in execution environment, not the Flash tools supplied to this "
    "thread. Flash executes those tools and applies its own permissions and "
    "approval checks. Use the supplied Flash tools for file edits, writes, "
    "and commands when the task calls for them. Do not infer that Flash's "
    "tools are read-only from Codex's sandbox setting. If a Flash tool "
    "actually denies an operation, respect that denial and report it."
)
CONTINUE = (f"{NOTE} The results of the tools you called are above. Carry "
            "on from them.")

NO_CODEX = (
    "Codex is not installed. Press Log in in this extension's settings to "
    "install it and sign in, or install it yourself (npm install -g "
    "@openai/codex, or brew install codex) and run `codex login`. If it is "
    "installed somewhere Flash cannot see, set its path in this "
    "extension's settings (Codex program)."
)
NOT_SIGNED_IN = (
    "Codex is not signed in. Press Log in in this extension's settings, or "
    "run `codex login`, to sign in with ChatGPT "
    "or configure an API key."
)
BILLED_PLAN = (
    "Your ChatGPT workspace is billed by use, not given usage with the "
    "plan, so these models are not used from it."
)


def say(answer: dict) -> None:
    print(json.dumps(answer), flush=True)


class CodexError(Exception):
    """Something Codex refused or could not do, said for the user."""

    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


# Settings --------------------------------------------------------------------


def setting(name: str) -> str:
    return os.environ.get(f"FLASH_SETTING_{name.upper()}", "").strip()


ACCOUNT_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
FILE_AUTH = 'cli_auth_credentials_store="file"'
AUTH_OVERRIDES = (
    "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_API_KEY",
    "OPENAI_BASE_URL", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID",
)


def account_name() -> str:
    """The active account, empty for the original Codex login."""

    name = setting("account").lower()
    if name in ("", "default"):
        return ""
    if not ACCOUNT_NAME.fullmatch(name):
        raise CodexError("Use 1 to 32 letters, digits, hyphens or underscores "
                         "for Account, starting with a letter or digit.", 400)
    return name


def accounts_dir() -> Path:
    return Path.home() / ".flash" / "chatgpt-accounts"


def account_home(name: str) -> Path:
    # Prefixing also avoids reserved Windows names such as CON or AUX.
    return accounts_dir() / f"account-{name}"


def _secure_account_home(name: str) -> Path:
    home = account_home(name)
    try:
        for folder in (home.parent, home):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if folder.is_symlink() or not folder.is_dir():
                raise OSError("Not a private directory")
            if os.name != "nt":
                folder.chmod(0o700)
        if (home / "auth.json").is_symlink():
            raise OSError("Not a private credentials file")
    except OSError:
        raise CodexError(
            f"Cannot use the local Codex files for account '{name}'. "
            "Check its directory permissions.", 500) from None
    return home


def account_command(
    command: list[str], name: str,
) -> tuple[list[str], dict[str, str] | None]:
    """Use Codex's own login and refresh in an isolated Codex home."""

    if not name:
        return command, None
    home = _secure_account_home(name)
    env = dict(os.environ)
    for key in AUTH_OVERRIDES:
        env.pop(key, None)
    env["CODEX_HOME"] = str(home)
    return [command[0], "-c", FILE_AUTH, *command[1:]], env


def use_credits() -> bool:
    """The Use credits switch: go on with bought credits once the plan's
    included usage is used up."""

    return setting("credits").lower() in ("1", "on", "yes", "true")


def codex_program() -> str:
    """The codex program: the setting's, else the one on PATH."""

    given = setting("codex")
    if given:
        if Path(given).is_file():
            return given
        found = shutil.which(given)
        if found:
            return found
        raise CodexError(f"There is no codex program at {given}. "
                         + NO_CODEX, 404)
    found = shutil.which("codex") or shutil.which(
        "codex", path=os.pathsep.join(str(p) for p in program_places()))
    if not found:
        raise CodexError(NO_CODEX, 404)
    return found


def isolated_server_args(argv: list[str] | None = None) -> list[str]:
    """Start app-server without the user's configured tools and connectors."""

    command = list(argv) if argv is not None else [codex_program(), "app-server"]
    if argv is None:
        command += ["--disable", "plugins", "--disable", "apps",
                    "-c", "mcp_servers={}"]
    return command


def external_mcp_config(server: "AppServer") -> dict:
    """Disable every MCP server from Codex's effective configuration."""

    config = server.call("config/read", {"includeLayers": False}) or {}
    names = (config.get("config") or {}).get("mcp_servers") or {}
    if not isinstance(names, dict):
        return {}
    return {"mcp_servers": {name: {"enabled": False} for name in names}}


def require_flash_tools_only(server: "AppServer", thread_id: str) -> None:
    """Fail closed if Codex still exposes any of its own tools or apps."""

    cursor = None
    while True:
        status = server.call("mcpServerStatus/list", {
            "threadId": thread_id, "detail": "toolsAndAuthOnly",
            "cursor": cursor}) or {}
        if any(isinstance(item, dict) and item.get("tools")
               for item in status.get("data") or []):
            raise CodexError(
                "Codex exposed its own connector tools despite isolation; "
                "Flash stopped before sending the request.")
        cursor = status.get("nextCursor")
        if not cursor:
            break

    cursor = None
    while True:
        apps = server.call("app/list", {
            "threadId": thread_id, "cursor": cursor}) or {}
        if apps.get("data"):
            raise CodexError(
                "Codex exposed its own apps despite isolation; Flash stopped "
                "before sending the request.")
        cursor = apps.get("nextCursor")
        if not cursor:
            break


def program_places() -> list[Path]:
    """Where npm, Homebrew and the like put programs, off PATH when
    Flash runs as an app opened from the Finder."""

    home = Path.home()
    places = [Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
              home / ".local" / "bin", home / ".npm-global" / "bin",
              home / ".bun" / "bin", home / ".volta" / "bin"]
    places += sorted((home / ".nvm" / "versions" / "node").glob("*/bin"),
                     reverse=True)
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            places.append(Path(appdata) / "npm")
    return places


# Talking to codex app-server -------------------------------------------------


class AppServer:
    """`codex app-server`, spoken to over its stdin and stdout: JSON-RPC,
    a message a line, without the "jsonrpc" field."""

    def __init__(self, argv: list[str] | None = None, name: str = "") -> None:
        argv, env = account_command(isolated_server_args(argv), name)
        self.account_name = name
        try:
            self.process = subprocess.Popen(  # nosec B603 -- codex itself
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                errors="replace", bufsize=1, env=env,
            )
        except OSError as exc:
            raise CodexError(f"Could not start Codex: {exc}", 500) from None
        self.lines: queue.Queue = queue.Queue()
        self.errors: list[str] = []
        self.next_id = 0
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_errors, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                found = json.loads(line)
            except ValueError:
                continue
            if isinstance(found, dict):
                self.lines.put(found)
        self.lines.put(None)

    def _read_errors(self) -> None:
        for line in self.process.stderr:
            self.errors.append(line)
            del self.errors[:-40]

    def send(self, message: dict) -> None:
        try:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
        except OSError:
            raise CodexError(self._gone()) from None

    def _gone(self) -> str:
        said = "".join(self.errors).strip().splitlines()
        return "Codex stopped" + (f": {said[-1]}" if said else ".")

    def notify(self, method: str, params: dict | None = None) -> None:
        self.send({"method": method, **({"params": params}
                                        if params is not None else {})})

    def respond(self, request_id: Any, result: dict) -> None:
        self.send({"id": request_id, "result": result})

    def refuse(self, request_id: Any, message: str) -> None:
        self.send({"id": request_id,
                   "error": {"code": -32601, "message": message}})

    def receive(self, timeout: float) -> dict | None:
        """The next message from Codex; None when none came in TIMEOUT."""

        try:
            found = self.lines.get(timeout=max(timeout, 0))
        except queue.Empty:
            return None
        if found is None:
            self.lines.put(None)  # so every later read sees it too
            raise CodexError(self._gone())
        return found

    def call(self, method: str, params: dict | None = None,
             on_other: Callable[[dict], None] | None = None) -> Any:
        """METHOD's result. What else arrives meanwhile goes to ON_OTHER,
        or is answered as nothing this asks for."""

        self.next_id += 1
        mine = self.next_id
        self.send({"id": mine, "method": method, "params": params or {}})
        deadline = time.monotonic() + ANSWER_SECONDS
        while True:
            found = self.receive(deadline - time.monotonic())
            if found is None:
                raise CodexError(f"Codex did not answer {method} in time.")
            if found.get("id") == mine and "method" not in found:
                if found.get("error"):
                    error = found["error"]
                    raise CodexError(str(error.get("message") or error))
                return found.get("result")
            (on_other or self.unasked)(found)

    def unasked(self, found: dict) -> None:
        """A request of Codex's that nothing here is waiting on: turned
        down, so it never waits on us."""

        if "id" in found and "method" in found:
            decline(self, found)

    def close(self) -> None:
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


def decline(server: AppServer, found: dict) -> None:
    """Codex asking for something only a person may allow (a command, a
    file change, more permissions): no, since Flash is the one that asks
    them, and its tools are the only ones offered."""

    method = str(found.get("method") or "")
    if method in ("item/commandExecution/requestApproval",
                  "item/fileChange/requestApproval",
                  "execCommandApproval", "applyPatchApproval"):
        server.respond(found["id"], {"decision": "decline"})
    elif method == "item/permissions/requestApproval":
        server.respond(found["id"], {"permissions": {}})
    elif method == "mcpServer/elicitation/request":
        server.respond(found["id"], {"action": "decline"})
    elif method == "item/tool/requestUserInput":
        server.respond(found["id"], {"answers": {}})
    else:
        server.refuse(found["id"], f"{method} is not something Flash does.")


def start(argv: list[str] | None = None, name: str = "") -> AppServer:
    server = AppServer(argv, name)
    server.call("initialize", {
        "clientInfo": {"name": "flash", "title": "Flash",
                       "version": VERSION},
        # Handing Codex Flash's tools (dynamicTools) and leaving its own
        # out (environments) are both still marked experimental.
        "capabilities": {"experimentalApi": True},
    })
    server.notify("initialized")
    return server


# On the plan, and only on the plan ------------------------------------------


def _when(seconds: Any) -> str:
    try:
        stamp = float(seconds)
    except (TypeError, ValueError):
        return ""
    return time.strftime(" (until %a %H:%M)", time.localtime(stamp))


def check_plan(server: AppServer) -> dict:
    """Accept API-key login; check included usage for ChatGPT accounts."""

    found = server.call("account/read", {}) or {}
    account = found.get("account") or {}
    if account.get("type") == "apiKey":
        return account
    if account.get("type") != "chatgpt":
        message = NOT_SIGNED_IN
        if server.account_name:
            message = (f"ChatGPT account '{server.account_name}' is not signed "
                       "in. Press Log in for this account, or explicitly "
                       "select a different Account in the extension settings.")
        raise CodexError(message, 401)
    if account.get("planType") in BILLED_BY_USE and not use_credits():
        raise CodexError(BILLED_PLAN, 402)

    limits = server.call("account/rateLimits/read", {}) or {}
    allowed = limits.get("ordinaryUsageAllowed")
    snapshots = [limits.get("rateLimits") or {}]
    snapshots += list((limits.get("rateLimitsByLimitId") or {}).values())
    full = [
        window for snap in snapshots if isinstance(snap, dict)
        for window in (snap.get("primary"), snap.get("secondary"))
        if isinstance(window, dict)
        and int(window.get("usedPercent") or 0) >= 100
    ]
    reached = any(isinstance(snap, dict) and snap.get("rateLimitReachedType")
                  for snap in snapshots)
    if allowed is False or (allowed is None and (full or reached)):
        if use_credits():
            if _has_credits(snapshots) is not False:
                return account
            raise CodexError(
                "Your ChatGPT plan's included usage is used up and there are "
                "no Codex credits left to go on with. Buy more, or pick "
                "another model with /model meanwhile.", 402)
        resets = max((w.get("resetsAt") or 0 for w in full), default=0)
        raise CodexError(
            "Your ChatGPT plan's included usage is used up for now"
            f"{_when(resets) if resets else ''}. Flash does not go on with "
            "credits or anything billed, so these models are paused until "
            "then. Turn on Use credits in this extension's settings to go on "
            "with credits, or pick another model with /model meanwhile.", 429)
    return account


def _has_credits(snapshots: list) -> bool | None:
    """Whether Codex says there are credits to spend; None when it does
    not say."""

    for snap in snapshots:
        credits = (snap or {}).get("credits") if isinstance(snap, dict) else None
        if isinstance(credits, dict):
            if credits.get("unlimited") or credits.get("hasCredits"):
                return True
            if credits.get("hasCredits") is False:
                return False
    return None


# Models ----------------------------------------------------------------------


def list_models(server: AppServer) -> list[dict]:
    found: list[dict] = []
    cursor = None
    for _ in range(20):
        page = server.call("model/list", {"cursor": cursor}) or {}
        found += [m for m in page.get("data") or [] if isinstance(m, dict)]
        cursor = page.get("nextCursor")
        if not cursor:
            break
    return [m for m in found if not m.get("hidden")]


def efforts_of(model: dict | None) -> list[str]:
    return [str(e.get("reasoningEffort")) for e in
            (model or {}).get("supportedReasoningEfforts") or []
            if isinstance(e, dict) and e.get("reasoningEffort")]


def shown(model: dict, paused: str = "") -> dict:
    capabilities = ["completion", "tools"]
    if "image" in (model.get("inputModalities") or ["text", "image"]):
        capabilities.append("vision")
    if efforts_of(model):
        capabilities.append("thinking")
    found = {"name": model.get("id") or model.get("model"),
             "capabilities": capabilities}
    if paused:
        # Still listed, so the menu has them, marked with why they can't
        # answer now.
        found.update(available=False, why=paused)
    return found


def model_cache(name: str) -> Path:
    if name:
        # The paid-credits setting changes whether a model can be shown as
        # available on some plans; don't use the other setting's result.
        file = "models-credits.json" if use_credits() else "models.json"
        return account_home(name) / file
    return CACHE / "models.json"


def _cached(path: Path) -> list[dict] | None:
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(kept, dict) or not isinstance(kept.get("models"), list):
        return None
    if time.time() - float(kept.get("at") or 0) > MODELS_TTL:
        return None
    return kept["models"]


def _keep(path: Path, models: list[dict]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"at": time.time(), "models": models}),
            encoding="utf-8")
    except OSError:
        pass


def models(argv: list[str] | None = None) -> None:
    name = account_name()
    path = model_cache(name)
    if name:
        _secure_account_home(name)
    cached = (None if name and not (path.parent / "auth.json").is_file()
              else _cached(path))
    if cached is not None:
        say({"models": [shown(m) for m in cached]})
        return
    server = start(argv, name)
    paused = ""
    try:
        try:
            check_plan(server)
        except CodexError as exc:
            # Signed in but out of usage, or on a plan billed by use: the
            # models are still listed, only paused. Not signed in, there is
            # nothing to list.
            if exc.status == 401:
                raise
            paused = exc.message
        found = list_models(server)
    finally:
        server.close()
    if not paused:
        _keep(path, found)
    say({"models": [shown(m, paused) for m in found]})


def find(found: list[dict], name: str) -> dict | None:
    return next((m for m in found if name in (m.get("id"), m.get("model"))),
                None)


def effort_for(ask: dict, model: dict | None) -> str | None:
    """How hard the model thinks: as hard as it can when Flash asks it to
    think harder, else the setting, else the model's own default (None)."""

    have = efforts_of(model)
    think = ask.get("think")
    wanted = setting("effort").lower()
    if isinstance(think, str) and think.lower() in EFFORTS:
        wanted = think.lower()
    elif think is True:
        wanted = "max"
    if wanted not in EFFORTS:
        return None
    if not have:
        return wanted if model is None else None
    if wanted in have:
        return wanted
    rank = EFFORTS.index(wanted)
    return min(have, key=lambda e: abs(EFFORTS.index(e) - rank)
               if e in EFFORTS else 99)


# The conversation, as Codex takes it -----------------------------------------


def _media_type(data: str) -> str:
    head = base64.b64decode(data[:24] + "=" * (-len(data[:24]) % 4))
    if head.startswith(b"\x89PNG"):
        return "image/png"
    if head.startswith(b"GIF8"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def image_urls(message: dict) -> list[str]:
    urls = []
    for image in message.get("images") or []:
        image = str(image)
        if image.startswith("data:"):
            urls.append(image)
            continue
        try:
            urls.append(f"data:{_media_type(image)};base64,{image}")
        except ValueError:
            continue
    return urls


def text_of(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return "".join(str(part.get("text") or "") for part in content
                       if isinstance(part, dict))
    return str(content or "")


def _arguments(raw: Any) -> str:
    return raw if isinstance(raw, str) else json.dumps(raw or {})


def _said(role: str, text: str, urls: list[str] = ()) -> dict:
    kind = "output_text" if role == "assistant" else "input_text"
    content: list[dict] = [{"type": kind, "text": text}] if text else []
    content += [{"type": "input_image", "image_url": url} for url in urls]
    return {"type": "message", "role": role, "content": content}


def split(messages: list) -> tuple[str, list[dict], list[dict]]:
    """MESSAGES as Codex takes them: the instructions (the system messages
    the conversation opens with), the history to put into the thread as
    it was, and the input that starts the turn."""

    messages = [m for m in messages or [] if isinstance(m, dict)]
    lead = 0
    while lead < len(messages) and messages[lead].get("role") == "system":
        lead += 1
    instructions = "\n\n".join(text_of(m) for m in messages[:lead]
                               if text_of(m).strip())
    rest = messages[lead:]

    # The last user message starts the turn; after a tool's result, a note
    # does, since a turn has to start with something.
    last = rest[-1] if rest else None
    opening = last if last and last.get("role") == "user" else None
    history_of = rest[:-1] if opening else rest

    history: list[dict] = []
    waiting: list[str] = []  # ids of tool calls not yet answered
    made = 0
    for message in history_of:
        role = message.get("role")
        text = text_of(message)
        if role == "assistant":
            if text.strip():
                history.append(_said("assistant", text))
            for call in message.get("tool_calls") or []:
                function = (call or {}).get("function") or {}
                made += 1
                call_id = str((call or {}).get("id") or f"call_{made}")
                waiting.append(call_id)
                history.append({
                    "type": "function_call", "call_id": call_id,
                    "name": str(function.get("name") or ""),
                    "arguments": _arguments(function.get("arguments")),
                })
        elif role == "tool":
            urls = image_urls(message)
            if waiting:
                history.append({"type": "function_call_output",
                                "call_id": waiting.pop(0), "output": text})
            else:
                history.append(_said("user", f"{NOTE} A tool's result:\n"
                                     + text))
            if urls:
                history.append(_said(
                    "user", f"{NOTE} The pictures that tool gave:", urls))
        elif role == "system":
            history.append(_said("developer", text))
        else:
            history.append(_said("user", text, image_urls(message)))
    # A call Flash never answered still needs an answer to follow it.
    for call_id in waiting:
        history.append({"type": "function_call_output", "call_id": call_id,
                        "output": "The tool was not run."})

    if opening:
        opening_input = []
        if text_of(opening):
            opening_input.append({"type": "text", "text": text_of(opening)})
        opening_input += [{"type": "image", "url": url}
                          for url in image_urls(opening)]
        if not opening_input:
            opening_input = [{"type": "text", "text": "(nothing)"}]
    else:
        opening_input = [{"type": "text", "text": CONTINUE}]
    return instructions, history, opening_input


def dynamic_tools(tools: list | None) -> list[dict]:
    found = []
    for tool in tools or []:
        function = (tool or {}).get("function") or {}
        name = str(function.get("name") or "")
        if not name:
            continue
        found.append({
            "type": "function",
            "name": name,
            "description": str(function.get("description") or ""),
            "inputSchema": function.get("parameters")
            or {"type": "object", "properties": {}},
        })
    return found


# A turn ----------------------------------------------------------------------


class Out:
    """The answer to Flash: in pieces as it is written when Flash asked
    for a stream, else at the end."""

    def __init__(self, stream: bool) -> None:
        self.stream = stream
        self.content: list[str] = []
        self.calls: list[dict] = []
        self.counts: dict = {}

    def text(self, piece: str) -> None:
        if piece:
            self.content.append(piece)
            if self.stream:
                say({"message": {"role": "assistant", "content": piece},
                     "done": False})

    def finish(self) -> None:
        message: dict = {"role": "assistant",
                         "content": "" if self.stream
                         else "".join(self.content)}
        if self.calls:
            message["tool_calls"] = self.calls
        say({"message": message, "done": True, **self.counts})


def _failure(turn: dict, said: str) -> CodexError:
    error = turn.get("error") or {}
    info = error.get("codexErrorInfo")
    message = str(error.get("message") or said or "The turn failed.")
    if info in ("usageLimitExceeded", "rateLimitExceeded"):
        if use_credits():
            return CodexError(
                "Your ChatGPT plan's included usage and your Codex credits "
                f"ran out during this answer. Codex said: {message}", 429)
        return CodexError(
            "Your ChatGPT plan's included usage ran out during this answer. "
            "Flash does not go on with credits or anything billed unless "
            "Use credits is on in this extension's settings. "
            f"Codex said: {message}", 429)
    if info == "unauthorized":
        return CodexError("Codex's sign-in has expired. Run `codex login` "
                          "again.", 401)
    if info == "modelNotFound":
        return CodexError(f"Your plan does not offer that model. {message}",
                          404)
    if info == "contextWindowExceeded":
        return CodexError("The conversation is too long for this model. "
                          "Compact it (/compact) or start a new one.", 400)
    return CodexError(message)


def run_turn(server: AppServer, ask: dict, out: Out) -> None:
    instructions, history, opening = split(ask.get("messages") or [])
    wanted = str(ask.get("model") or "")
    model = None
    if ask.get("think") or setting("effort").lower() in EFFORTS:
        try:
            model = find(list_models(server), wanted)
        except CodexError:
            model = None

    params: dict = {
        "model": wanted or None,
        "cwd": os.getcwd(),
        "ephemeral": True,
        # Flash asks before anything runs; Codex is to run nothing itself.
        "approvalPolicy": "never",
        "sandbox": "read-only",
        "environments": [],
        "dynamicTools": dynamic_tools(ask.get("tools")),
        # Codex app-server still reads the user's global configuration. Do
        # not let its MCP servers, apps, or plugins accompany Flash's tools.
        "config": external_mcp_config(server),
    }
    params["baseInstructions"] = "\n\n".join(
        part for part in (instructions, TOOL_ENVIRONMENT) if part)
    thread = (server.call("thread/start", params) or {}).get("thread") or {}
    thread_id = thread.get("id")
    if not thread_id:
        raise CodexError("Codex did not start a thread.")
    require_flash_tools_only(server, thread_id)
    if history:
        server.call("thread/inject_items",
                    {"threadId": thread_id, "items": history})

    # The model still reasons as hard as Flash asked; only the written
    # summary of it is left out, so Flash's loader keeps turning on its
    # own words instead of a thinking box taking its place.
    turn_params: dict = {"threadId": thread_id, "input": opening,
                         "summary": "none"}
    effort = effort_for(ask, model)
    if effort:
        turn_params["effort"] = effort

    state = {"turn": "", "done": None, "said": "", "streamed": set(),
             "until": None, "gap": False}

    def other(found: dict) -> None:
        handle(server, found, out, state)

    started = server.call("turn/start", turn_params, on_other=other) or {}
    state["turn"] = (started.get("turn") or {}).get("id") or state["turn"]

    quiet_until = time.monotonic() + QUIET_SECONDS
    while state["done"] is None:
        wait = quiet_until - time.monotonic()
        if state["until"] is not None:
            wait = min(wait, state["until"] - time.monotonic())
        found = server.receive(wait)
        if found is not None:
            quiet_until = time.monotonic() + QUIET_SECONDS
            handle(server, found, out, state)
            continue
        if state["until"] is not None and time.monotonic() >= state["until"]:
            # The tool calls go to Flash; this turn ends here, unanswered.
            try:
                server.call("turn/interrupt",
                            {"threadId": thread_id, "turnId": state["turn"]},
                            on_other=lambda f: None)
            except CodexError:
                pass
            return
        if time.monotonic() >= quiet_until:
            raise CodexError("Codex went quiet in the middle of the answer.")

    turn = state["done"]
    if turn.get("status") == "failed" and not out.calls:
        raise _failure(turn, state["said"])


def handle(server: AppServer, found: dict, out: Out, state: dict) -> None:
    method = str(found.get("method") or "")
    params = found.get("params") or {}
    if "id" in found and method:
        if method == "item/tool/call":
            out.calls.append({"function": {
                "name": str(params.get("tool") or ""),
                "arguments": params.get("arguments") or {},
            }})
            if state["until"] is None:
                state["until"] = time.monotonic() + MORE_CALLS_SECONDS
        else:
            decline(server, found)
        return
    if method == "turn/started":
        state["turn"] = (params.get("turn") or {}).get("id") or state["turn"]
    elif method == "item/agentMessage/delta":
        state["streamed"].add(params.get("itemId"))
        _text(out, state, str(params.get("delta") or ""))
    elif method == "item/completed":
        item = params.get("item") or {}
        if item.get("type") == "agentMessage":
            if item.get("id") not in state["streamed"]:
                _text(out, state, str(item.get("text") or ""))
            state["gap"] = True
    elif method == "thread/tokenUsage/updated":
        total = (params.get("tokenUsage") or {}).get("total") or {}
        out.counts = {"prompt_eval_count": total.get("inputTokens"),
                      "eval_count": total.get("outputTokens")}
    elif method == "error":
        if not params.get("willRetry"):
            state["said"] = str((params.get("error") or {}).get("message")
                                or "")
    elif method == "turn/completed":
        state["done"] = params.get("turn") or {}


def _text(out: Out, state: dict, piece: str) -> None:
    """PIECE of what the model says. Its messages one after another read
    as paragraphs."""

    if not piece:
        return
    if state["gap"] and out.content:
        out.text("\n\n")
    state["gap"] = False
    out.text(piece)


def chat(ask: dict, argv: list[str] | None = None) -> None:
    out = Out(bool(ask.get("stream")))
    server = start(argv, account_name())
    try:
        check_plan(server)
        run_turn(server, ask, out)
    finally:
        server.close()
    out.finish()


def main() -> None:
    ask = json.load(sys.stdin)
    import direct
    import siwc
    try:
        if direct.selected() and ask.get("action") == "models":
            direct.models()
        elif direct.selected() and ask.get("action") == "chat":
            direct.chat(ask)
        elif ask.get("action") == "models":
            models()
        elif ask.get("action") == "chat":
            chat(ask)
        else:
            say({"error": f"unknown action {ask.get('action')!r}"})
    except (CodexError, siwc.DirectError) as exc:
        say({"error": exc.message, "status": exc.status})
    except Exception as exc:  # noqa: BLE001 -- Flash wants JSON, not a trace
        say({"error": f"{type(exc).__name__}: {exc}"})


if __name__ == "__main__":
    main()
