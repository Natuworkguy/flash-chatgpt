"""Safe display-only choices; no credentials leave the local runtime."""
import json
import provider
import siwc

def choices():
    names = {"default": []}
    root = provider.accounts_dir()
    if root.is_dir() and not root.is_symlink():
        for folder in sorted(root.glob("account-*")):
            name = folder.name.removeprefix("account-")
            auth = folder / "auth.json"
            if provider.ACCOUNT_NAME.fullmatch(name) and not folder.is_symlink() and auth.is_file() and not auth.is_symlink():
                names.setdefault(name, []).append("Codex")
    root = siwc.root()
    if root.is_dir() and not root.is_symlink():
        for folder in sorted(root.glob("account-*")):
            name = folder.name.removeprefix("account-")
            if folder.is_symlink() or not provider.ACCOUNT_NAME.fullmatch(name):
                continue
            try:
                found = siwc.read(folder / "connection.json")
            except siwc.DirectError:
                continue
            if found.get("client_id"):
                label = "ChatGPT plan"
                if not found.get("access_token"):
                    label += " (reconnect)"
                names.setdefault(name, []).append(label)
    # Account names are case-insensitive, but the picker compares literal
    # saved values. Keep the currently selected spelling (including the
    # empty alias for the original default) to avoid showing it as missing.
    active = provider.setting("account")
    canonical = active.lower() or "default"
    return [{"value": active if name == canonical else name,
             "label": name + (" - " + ", ".join(modes) if modes else "")}
            for name, modes in sorted(names.items(), key=lambda i: (i[0] != "default", i[0]))]

if __name__ == "__main__":
    print(json.dumps(choices()))
