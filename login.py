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


def run(argv: list[str]) -> int:
    say("$ " + " ".join(argv))
    try:
        return subprocess.run(argv, check=False,  # nosec B603
                              stdin=subprocess.DEVNULL).returncode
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


def signed_in(codex: str) -> bool:
    try:
        done = subprocess.run(  # nosec B603
            [codex, "login", "status"], capture_output=True, text=True,
            timeout=30, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return False
    said = (done.stdout + done.stderr).lower()
    return done.returncode == 0 and "logged in" in said \
        and "not logged in" not in said


def main() -> int:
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
    if signed_in(codex):
        say("Codex is already signed in. Nothing more to do.")
        return 0
    say("Signing in. Your browser opens to sign in; this waits until you "
        "finish there.")
    code = run([codex, "login"])
    if code == 0 and signed_in(codex):
        say("Signed in. The models show in Flash's model picker.")
        return 0
    say("Not signed in yet. Press Log in to try again.")
    return code or 1


if __name__ == "__main__":
    sys.exit(main())
