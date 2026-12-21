"""Explicit user actions for the direct ChatGPT-plan connection."""
import sys
import provider
import siwc

def main():
    try:
        name = provider.account_name()
        if sys.argv[1:] == ["--usage"]:
            print("Manage Flash's app usage and credit limits in ChatGPT settings: " + siwc.USAGE_URL, flush=True)
            if not siwc.open_browser(siwc.USAGE_URL):
                print("Open the link above manually.", flush=True)
        elif sys.argv[1:] == ["--logout"]:
            confirmed = siwc.sign_out(name)
            print("Signed out of the selected direct ChatGPT connection." if confirmed else
                  "Signed out locally; remote revocation was not confirmed. Disconnect Flash in ChatGPT settings.", flush=True)
        else:
            print("Opening OpenAI sign-in on this computer. Choose the account and allow ChatGPT plan usage if desired.", flush=True)
            email, enabled = siwc.sign_in(name)
            print(f"Connected: {name or 'default'} ({email}).", flush=True)
            if enabled:
                print("You're using your ChatGPT plan. Eligible requests use plan allowance or credits according to your ChatGPT app usage settings: " + siwc.USAGE_URL, flush=True)
                print("Select ChatGPT plan (direct) under Backend to use this connection.", flush=True)
            else:
                print("Signed in, but ChatGPT plan usage is disabled. Press Continue with ChatGPT to allow it.", flush=True)
        return 0
    except (siwc.DirectError, provider.CodexError) as exc:
        print(exc.message, flush=True)
        return 1
    except Exception:
        print("Could not complete the ChatGPT connection. Please try again.", flush=True)
        return 1

if __name__ == "__main__":
    sys.exit(main())
