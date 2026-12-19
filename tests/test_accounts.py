"""Simulate selecting and signing into accounts via the extension entrypoints."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FAKE = Path(__file__).with_name("fake_codex.py")
TEST_CODEX = """
import json
import os
import runpy
import sys
from pathlib import Path

home = Path(os.environ["CODEX_HOME"])
args = sys.argv[1:]
name = home.name
legacy = name == "legacy"
assert legacy or args[:2] == ["-c", 'cli_auth_credentials_store="file"']
assert legacy or not any(k in os.environ for k in (
    "OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_BASE_URL"
))
if not legacy:
    args = args[2:]
marker = home / "auth.json"
if args == ["login", "status"]:
    print("Logged in using ChatGPT" if marker.exists() else "Not logged in")
    sys.exit(0 if marker.exists() else 1)
if args == ["login"]:
    marker.touch()
    sys.exit(0)

assert args[0] == "app-server"
assert args[1:] == ["--disable", "plugins", "--disable", "apps",
                    "-c", "mcp_servers={}"]
scenario = {
    "account": {"type": "chatgpt", "planType": "plus"} if marker.exists()
               else None,
    "limits": {"rateLimits": {}, "ordinaryUsageAllowed": name != "account-full"},
    "models": [{"id": name, "displayName": name}],
    "events": [{"method": "item/agentMessage/delta", "params": {
        "delta": name, "itemId": "x"
    }}, {"method": "turn/completed", "params": {
        "turn": {"status": "completed"}
    }}],
}
scenario_file = home / "scenario.json"
scenario_file.write_text(json.dumps(scenario), encoding="utf-8")
os.environ["FAKE_CODEX"] = str(scenario_file)
os.environ["FAKE_CODEX_LOG"] = str(home / "requests.jsonl")
runpy.run_path({fake})
"""


@pytest.fixture
def flash(tmp_path):
    if os.name == "nt":
        pytest.skip("generated executable uses a POSIX shebang")
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "auth.json").touch()
    codex_exe = tmp_path / "codex"
    codex_exe.write_text(f"#!{sys.executable}\n" +
                         TEST_CODEX.replace("{fake}", repr(str(FAKE))),
                         encoding="utf-8")
    codex_exe.chmod(0o700)
    data = tmp_path / "extension"
    env = dict(os.environ, HOME=str(tmp_path), FLASH_EXTENSION_DIR=str(data),
               CODEX_HOME=str(legacy), FLASH_SETTING_CODEX=str(codex_exe),
               OPENAI_API_KEY="fake-other-account",
               CODEX_API_KEY="fake-other-account",
               CODEX_ACCESS_TOKEN="fake-other-account",
               OPENAI_BASE_URL="https://not-real.invalid")

    def invoke(name, action, credit_setting="0"):
        login = action in ("login", "accounts")
        flags = ["--list"] if action == "accounts" else []
        request = {"action": action, "messages": [
            {"role": "user", "content": "Hello!"}
        ]}
        done = subprocess.run(
            [sys.executable, str(ROOT / ("login.py" if login else "provider.py")),
             *flags],
            input=json.dumps(request), capture_output=True, text=True,
            env=dict(env, FLASH_SETTING_ACCOUNT=name,
                     FLASH_SETTING_CREDITS=credit_setting),
            timeout=10, check=False,
        )
        assert "fake-other-account" not in done.stdout
        assert not done.stderr, done.stderr
        if login:
            return done
        assert done.returncode == 0
        return json.loads(done.stdout)

    invoke.home = lambda name: tmp_path / ".flash" / "chatgpt-accounts" / (
        f"account-{name}")
    invoke.legacy = legacy
    return invoke


def test_logs_in_switches_and_keeps_each_accounts_models(flash):
    assert flash("default", "models")["models"][0]["name"] == "legacy"
    missing = flash("Work", "chat")
    assert missing["status"] == 401 and "'work'" in missing["error"]
    assert not (flash.home("work") / "auth.json").exists()

    assert flash("Work", "login").returncode == 0
    assert "already signed in" in flash("work", "login").stdout
    assert flash("personal", "login").returncode == 0
    assert flash("work", "accounts").stdout.splitlines()[1:] == [
        "default", "personal", "work (selected)"]
    for name in ("work", "personal", "work"):
        data = flash(name, "models")
        assert data["models"][0]["name"] == f"account-{name}"
        assert f"account-{name}" in json.dumps(flash(name, "chat"))
        assert flash.home(name).stat().st_mode & 0o777 == 0o700
    assert flash("", "models")["models"][0]["name"] == "legacy"
    assert (flash.legacy / "auth.json").exists()


def test_unsigned_profile_does_not_fall_back_or_reuse_model_cache(flash):
    assert flash("work", "login").returncode == 0
    assert flash("work", "models")["models"]
    assert flash("unregistered", "models")["status"] == 401
    (flash.home("work") / "auth.json").unlink()
    assert flash("work", "models")["status"] == 401
    log = (flash.home("unregistered") / "requests.jsonl").read_text()
    assert '"thread/start"' not in log
    assert '"model/list"' not in log


def test_credits_policy_stays_in_force_for_selected_profile(flash):
    assert flash("other", "login").returncode == 0
    assert flash("full", "login").returncode == 0
    denied = flash("full", "chat")
    assert denied["status"] == 429
    assert not (flash.home("other") / "requests.jsonl").exists()
    log = (flash.home("full") / "requests.jsonl").read_text()
    assert '"turn/start"' not in log
    assert "account-full" in json.dumps(flash("full", "chat", "1"))
    assert flash("full", "models", "1")["models"][0].get("available", True)
    assert flash("full", "models", "0")["models"][0]["available"] is False


@pytest.mark.parametrize("name", ["../escape", "folder/name", "x" * 33,
                                  r"x\alternate", "-start", "two words"])
def test_malformed_names_are_rejected_before_codex_starts(flash, name):
    assert flash(name, "models")["status"] == 400
    assert flash(name, "login").returncode == 1
    assert not flash.home("unregistered").parent.exists()
