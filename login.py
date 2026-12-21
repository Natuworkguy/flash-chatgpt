"""Log in: install the codex program if it is not there, then sign in.

Run by the Log in button in this extension's settings (or
/extension press chatgpt login in Flash's terminal). What it prints
shows under the button as it goes.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 -- the installers and codex itself
import sys
from pathlib import Path

import provider

PACKAGE = "@openai/codex"


def say(text: str) -> None:
    print(text, flush=True)


def run(argv: list[str], *, env: dict[str, str] | None = None) -> int:
    say("$ " + " ".join(argv))
    try:
        return subprocess.run(argv, check=False,  # nosec B603
                              stdin=subprocess.DEVNULL, env=env).returncode
    except OSError as exc:
        say(f"Could not run {argv[0]}: {exc}")
        return 1


def tool(name: str) -> str | None:
    return shutil.which(name) or shutil.which(
        name, path=os.pathsep.join(str(p) for p in provider.program_places()))


def find() -> str | None:
    try:
        return provider.codex_program()
    except provider.CodexError:
        return None


def install() -> str | None:
    """Install codex with Homebrew, else npm; where it ended up."""

    brew = tool("brew")
    if brew and run([brew, "install", "codex"]) == 0 and find():
        return find()
    npm = tool("npm")
    if npm:
        if run([npm, "install", "-g", PACKAGE]) == 0 and find():
            return find()
        # A global folder this user cannot write to: one of their own.
        prefix = Path.home() / ".npm-global"
        if run([npm, "install", "-g", "--prefix", str(prefix),
                PACKAGE]) == 0 and find():
            return find()
    return None


def signed_in(codex: str, name: str = "") -> bool:
    command, env = provider.account_command([codex, "login", "status"], name)
    try:
        done = subprocess.run(  # nosec B603
            command, capture_output=True, text=True, env=env,
            timeout=30, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return False
    said = (done.stdout + done.stderr).lower()
    return done.returncode == 0 and "logged in" in said \
        and "not logged in" not in said


def list_accounts() -> int:
    active = provider.account_name()
    if provider.setting("backend") == "ChatGPT plan (direct)":
        from list_accounts import choices
        say("Saved accounts and connections:")
        for item in choices():
            say(item["label"] + (" (selected)" if item["value"] == provider.setting("account") else ""))
        return 0
    names = ["default"]
    root = provider.accounts_dir()
    if root.is_dir() and not root.is_symlink():
        for folder in sorted(root.glob("account-*")):
            name = folder.name.removeprefix("account-")
            auth = folder / "auth.json"
            if (name != "default" and provider.ACCOUNT_NAME.fullmatch(name)
                    and not folder.is_symlink()
                    and auth.is_file() and not auth.is_symlink()):
                names.append(name)
    say("Saved accounts (default uses your normal Codex login):")
    for name in names:
        say(f"{name} (selected)" if name == (active or "default") else name)
    if active and active not in names:
        say(f"{active} is selected but has no saved login. Press Log in.")
    return 0


def main() -> int:
    name = provider.account_name()
    codex = find()
    if codex:
        say(f"Codex is installed at {codex}.")
    else:
        say("Codex is not installed, so installing it first.")
        codex = install()
        if not codex:
            say("Could not install Codex: neither Homebrew nor npm worked "
                "here. Install Node.js (nodejs.org) or Homebrew (brew.sh), "
                "then press Log in again.")
            return 1
        say(f"Installed Codex at {codex}.")
    if name:
        say(f"Selected account: {name}. Choose the intended ChatGPT account "
            "in your browser if it asks.")
    if signed_in(codex, name):
        say("Codex is already signed in. Nothing more to do.")
        return 0
    say("Signing in. Your browser opens to sign in; this waits until you "
        "finish there.")
    command, env = provider.account_command([codex, "login"], name)
    code = run(command, env=env)
    if code == 0 and signed_in(codex, name):
        if name:
            for file in ("models.json", "models-credits.json"):
                try:
                    (provider.account_home(name) / file).unlink(missing_ok=True)
                except OSError:
                    pass
        say("Signed in. The models show in Flash's model picker.")
        return 0
    say("Not signed in yet. Press Log in to try again.")
    return code or 1


if __name__ == "__main__":
    try:
        sys.exit(list_accounts() if sys.argv[1:] == ["--list"] else main())
    except provider.CodexError as exc:
        say(exc.message)
        sys.exit(1)
