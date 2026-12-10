"""The Log in button's program: install when missing, then sign in."""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import login  # noqa: E402,RUF100
import provider  # noqa: E402,RUF100

FAKE = """#!/bin/sh
if [ "$1 $2" = "login status" ]; then
  if [ -f "$0.in" ]; then echo "Logged in using ChatGPT"; exit 0; fi
  echo "Not logged in"; exit 1
fi
if [ "$1" = "login" ]; then touch "$0.in"; exit 0; fi
"""


@pytest.mark.skipif(os.name == "nt", reason="a shell script stands in")
def test_signs_in_with_the_codex_it_finds(tmp_path, monkeypatch, capsys):
    codex = tmp_path / "codex"
    codex.write_text(FAKE)
    codex.chmod(0o755)
    monkeypatch.setattr(provider, "codex_program", lambda: str(codex))
    assert login.main() == 0
    assert "Signed in" in capsys.readouterr().out
    assert login.main() == 0
    assert "already signed in" in capsys.readouterr().out


def test_says_how_when_nothing_can_install_it(monkeypatch, capsys):
    def missing():
        raise provider.CodexError("no", 404)

    monkeypatch.setattr(provider, "codex_program", missing)
    monkeypatch.setattr(login, "tool", lambda name: None)
    assert login.main() == 1
    assert "Could not install Codex" in capsys.readouterr().out
