"""Composer status; does not make network requests or reveal credentials."""
import provider
import siwc
import direct

try:
    name = provider.account_name() or "default"
    if direct.selected():
        session = siwc.read(siwc.root() / ("account-" + name) / "connection.json")
        active = bool(session.get("access_token") and siwc.USAGE_SCOPE in session.get("scopes", []))
        print(("Using ChatGPT plan" if active else "ChatGPT plan not connected")
              + " · " + name + " · Manage usage in Settings")
    else:
        print("Codex · " + name)
except Exception:
    print("ChatGPT connection unavailable · Check Settings")
